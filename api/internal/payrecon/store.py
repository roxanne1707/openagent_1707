import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .domain import Entry, csv_records, parse
from .import_quality import request_digest, summarize
from .workday import check_scope


def now():
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS files(source TEXT, hash TEXT, name TEXT, raw BLOB, mapping TEXT,
 created_at TEXT, PRIMARY KEY(source,hash));
CREATE TABLE IF NOT EXISTS file_coverage(source TEXT, hash TEXT, channel TEXT, currency TEXT,
 from_day TEXT, to_day TEXT, PRIMARY KEY(source,hash,channel,currency,from_day,to_day),
 FOREIGN KEY(source,hash) REFERENCES files(source,hash));
CREATE TABLE IF NOT EXISTS file_quality(source TEXT, hash TEXT, report TEXT NOT NULL,
 PRIMARY KEY(source,hash), FOREIGN KEY(source,hash) REFERENCES files(source,hash));
CREATE TABLE IF NOT EXISTS import_requests(request_key TEXT PRIMARY KEY, payload TEXT NOT NULL,
 source TEXT NOT NULL, hash TEXT NOT NULL, FOREIGN KEY(source,hash) REFERENCES files(source,hash));
CREATE TABLE IF NOT EXISTS entries(channel TEXT, kind TEXT, id TEXT, data TEXT NOT NULL,
 PRIMARY KEY(channel,kind,id));
CREATE TABLE IF NOT EXISTS origins(source TEXT, hash TEXT, row INTEGER, channel TEXT, kind TEXT, id TEXT,
 PRIMARY KEY(source,hash,row));
CREATE INDEX IF NOT EXISTS origins_by_entry ON origins(channel,kind,id,hash);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, created_at TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS snapshot(run TEXT,channel TEXT,currency TEXT,kind TEXT,id TEXT,data TEXT, PRIMARY KEY(run,channel,kind,id));
CREATE TABLE IF NOT EXISTS edges(run TEXT,channel TEXT,currency TEXT,src TEXT,dst TEXT,basis TEXT, PRIMARY KEY(run,channel,currency,src,dst,basis));
CREATE INDEX IF NOT EXISTS reverse_edges ON edges(run,channel,currency,dst);
CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 state TEXT NOT NULL, detail TEXT NOT NULL, report TEXT, version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY, case_id TEXT REFERENCES cases(id),
 stamp TEXT, actor TEXT, state TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS cases_by_run ON cases(run_id);
CREATE TABLE IF NOT EXISTS investigation_claims(case_id TEXT, version INTEGER, PRIMARY KEY(case_id,version));
CREATE TABLE IF NOT EXISTS reviews(case_id TEXT,version INTEGER,root_cause TEXT,evidence_ids TEXT,PRIMARY KEY(case_id,version));
CREATE TABLE IF NOT EXISTS case_report_history(case_id TEXT REFERENCES cases(id), version INTEGER,
 report TEXT NOT NULL, PRIMARY KEY(case_id,version));
CREATE TABLE IF NOT EXISTS workday_requests(request_key TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id));
CREATE TABLE IF NOT EXISTS case_rechecks(case_id TEXT REFERENCES cases(id), run_id TEXT REFERENCES runs(id),
 result TEXT NOT NULL, PRIMARY KEY(case_id,run_id));
CREATE TABLE IF NOT EXISTS case_recheck_schedule(
 case_id TEXT PRIMARY KEY REFERENCES cases(id), due REAL NOT NULL, completed_run TEXT REFERENCES runs(id));
CREATE INDEX IF NOT EXISTS pending_rechecks ON case_recheck_schedule(due) WHERE completed_run IS NULL;
CREATE TABLE IF NOT EXISTS case_conversations(
 case_id TEXT PRIMARY KEY REFERENCES cases(id), conversation_id TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS case_turns(
 id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES case_conversations(case_id), request_id TEXT NOT NULL,
 snapshot TEXT NOT NULL REFERENCES runs(id), question TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
 lease TEXT, lease_until REAL, attempts INTEGER NOT NULL DEFAULT 0, result TEXT, issue TEXT,
 UNIQUE(case_id,request_id));
CREATE TABLE IF NOT EXISTS case_turn_steps(
 turn_id TEXT REFERENCES case_turns(id), attempt INTEGER, step_no INTEGER, event TEXT NOT NULL,
 PRIMARY KEY(turn_id,attempt,step_no));
CREATE INDEX IF NOT EXISTS turns_active ON case_turns(state,lease_until);
CREATE TABLE IF NOT EXISTS case_turn_decisions(
 turn_id TEXT NOT NULL REFERENCES case_turns(id), attempt INTEGER NOT NULL, decision INTEGER NOT NULL,
 reserved_tokens INTEGER NOT NULL, actual_tokens INTEGER,
 PRIMARY KEY(turn_id,attempt,decision));
CREATE TABLE IF NOT EXISTS case_turn_dispatch(
 turn_id TEXT PRIMARY KEY REFERENCES case_turns(id), attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt REAL NOT NULL DEFAULT 0, token TEXT, last_error TEXT);
CREATE TABLE IF NOT EXISTS case_turn_auth(
 turn_id TEXT PRIMARY KEY REFERENCES case_turns(id), session_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS case_match_reviews(
 turn_id TEXT REFERENCES case_turns(id), candidate INTEGER, actor TEXT NOT NULL, decision TEXT NOT NULL,
 note TEXT NOT NULL, stamp TEXT NOT NULL, PRIMARY KEY(turn_id,candidate));
CREATE TABLE IF NOT EXISTS case_match_claims(
 channel TEXT, currency TEXT, record_key TEXT, group_key TEXT NOT NULL, case_id TEXT REFERENCES cases(id),
 PRIMARY KEY(channel,currency,record_key));
CREATE TABLE IF NOT EXISTS case_match_acceptances(
 case_id TEXT PRIMARY KEY REFERENCES cases(id), channel TEXT NOT NULL, currency TEXT NOT NULL, group_key TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS active_match_group ON case_match_acceptances(channel,currency,group_key);
CREATE TABLE IF NOT EXISTS memories(case_id TEXT PRIMARY KEY REFERENCES cases(id), channel TEXT, currency TEXT,
 category TEXT, version TEXT, conclusion TEXT, recorded TEXT, expires TEXT);
"""


# A pre-calendar binary can read a new ledger but must never complete a review
# without recording ownership. SQLite resolves trigger functions on the *writing*
# connection, including connections opened before the upgrade.
_LEDGER_TABLES = (
    "files", "file_coverage", "file_quality", "import_requests", "entries", "origins",
    "runs", "snapshot", "edges", "cases", "audit", "investigation_claims", "reviews",
    "case_report_history", "workday_requests", "case_rechecks", "case_recheck_schedule",
    "case_conversations", "case_turns", "case_turn_steps", "case_turn_decisions",
    "case_turn_dispatch", "case_turn_auth", "case_match_reviews", "case_match_claims",
    "case_match_acceptances", "memories",
)
_GUARDS = {
    f"pr_v2_{table}_{op}": f"""CREATE TRIGGER IF NOT EXISTS pr_v2_{table}_{op}
        BEFORE {op} ON {table} WHEN payrecon_writer_v2() IS NOT 1
        BEGIN SELECT RAISE(ABORT,'incompatible PayRecon ledger writer'); END;"""
    for table in _LEDGER_TABLES for op in ("INSERT", "UPDATE", "DELETE")
}


class Store:
    @staticmethod
    def account_path(root,account):
        return Path(root)/(hashlib.sha256(str(account).encode()).hexdigest()+".sqlite3")

    def __init__(self, root, account):
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)
        self.path = self.account_path(path,account)
        with self.connect() as db:
            installed = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND name GLOB 'pr_v2_*'"
            )}
            if not installed.issuperset(_GUARDS):
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\n".join(_GUARDS.values()) + "\nCOMMIT;")
            else:
                db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.create_function("payrecon_writer_v2", 0, lambda: 1, deterministic=True)
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, source, name, raw, mapping=None, *, coverage=(), actor=None, request_key=None):
        scopes = [check_scope({**scope, "source":source}) for scope in coverage]
        digest, rows = parse(source, raw, mapping, allow_empty=bool(scopes))
        if scopes and any(not any(scope["channel"] == row.channel and scope["currency"] == row.currency
                                  and scope["from"] <= row.business_date <= scope["to"] for scope in scopes)
                          for row in rows):
            raise ValueError("文件有记录落在声明的渠道、币种或日期之外")
        config = json.dumps(mapping or {}, sort_keys=True)
        payload = request_digest(source,digest,config,scopes) if request_key else None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if request_key:
                prior=db.execute("SELECT payload FROM import_requests WHERE request_key=?",(request_key,)).fetchone()
                if prior and prior[0]!=payload:
                    raise ValueError("此导入请求编号已关联其他账单或覆盖范围")
            old = db.execute("SELECT mapping FROM files WHERE source=? AND hash=?", (source,digest)).fetchone()
            if old:
                if old["mapping"] != config:
                    raise ValueError("同一文件已有不同字段映射")
            else:
                db.execute("INSERT INTO files VALUES(?,?,?,?,?,?)", (source,digest,name,raw,config,now()))
                db.execute("INSERT INTO file_quality VALUES(?,?,?)",
                           (source,digest,json.dumps(summarize(source,digest,rows,scopes,actor),ensure_ascii=False)))
            db.executemany("INSERT OR IGNORE INTO file_coverage VALUES(?,?,?,?,?,?)",
                           [(source,digest,r["channel"],r["currency"],r["from"],r["to"]) for r in scopes])
            if request_key:
                db.execute("INSERT OR IGNORE INTO import_requests VALUES(?,?,?,?)",(request_key,payload,source,digest))
            if old:
                return {"file":digest, "inserted":0, "replayed":True}
            inserted = 0
            for entry in rows:
                key = (entry.channel, entry.kind, entry.id)
                data = entry.dict()
                cur = db.execute("INSERT OR IGNORE INTO entries VALUES(?,?,?,?)", (*key,json.dumps(data)))
                if not cur.rowcount:
                    old_data = json.loads(db.execute("SELECT data FROM entries WHERE channel=? AND kind=? AND id=?",key).fetchone()[0])
                    if any(old_data.get(k, None if k=='settled_gross' else '') != v for k,v in data.items() if k not in {"row","file"}):
                        raise ValueError(f"第 {entry.row} 行与已导入业务标识冲突，整份文件未写入")
                inserted += cur.rowcount
                db.execute("INSERT INTO origins VALUES(?,?,?,?,?,?)", (source,digest,entry.row,*key))
        return {"file":digest, "inserted":inserted, "replayed":False}

    def import_quality(self, source, digest):
        with self.connect() as db:
            file = db.execute("""SELECT f.created_at,q.report FROM files f LEFT JOIN file_quality q
                                 USING(source,hash) WHERE f.source=? AND f.hash=?""",
                              (source,digest)).fetchone()
            if not file:
                raise KeyError(digest)
            scopes = db.execute("""SELECT channel,currency,from_day AS 'from',to_day AS 'to'
                                   FROM file_coverage WHERE source=? AND hash=? ORDER BY 1,2,3,4""",
                                (source,digest)).fetchall()
        report = json.loads(file["report"]) if file["report"] else {"source":source,"sha256":digest,"parser":"legacy"}
        return {**report,"created_at":file["created_at"],"coverage_declarations":[dict(row) for row in scopes]}

    def run(self, evaluate, as_of, coverage, files=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.save_run(db,evaluate,as_of,coverage,files)

    def save_run(self, db, evaluate, as_of, coverage, files, *, recheck_for=None, channel=None):
        if files is not None:
            selector="source || ':' || hash" if channel is not None else "hash"
            if not files or len(files)>200 or not all(isinstance(f,str) for f in files):
                raise ValueError("请选择有效的导入文件")
            if channel is None and any(len(f)!=64 for f in files):
                raise ValueError("请选择有效的导入文件")
            markers=",".join("?" for _ in files)
            owned=db.execute(f"SELECT count(DISTINCT {selector}) FROM files WHERE {selector} IN ({markers})",files).fetchone()[0]
            if owned!=len(set(files)):
                raise ValueError("文件不属于本商户")
            query=f"""WITH selected AS (
                SELECT *,row_number() OVER(PARTITION BY channel,kind,id ORDER BY hash,row) seq
                FROM origins WHERE {selector} IN ({markers}) AND (? IS NULL OR channel=?)
                ) SELECT json_set(e.data,'$.file',s.hash,'$.row',s.row)
                FROM selected s JOIN entries e USING(channel,kind,id)
                WHERE s.seq=1 ORDER BY e.channel,e.kind,e.id"""
            cursor=db.execute(query,(*files,channel,channel))
        else:
            cursor=db.execute("SELECT data FROM entries ORDER BY channel,kind,id")
        entries=[Entry(**json.loads(r[0])) for r in cursor]
        result = evaluate(entries, as_of, coverage)
        result["input_files"]=files if files is not None else [r[0] for r in db.execute("SELECT DISTINCT hash FROM files")]
        cases = result.pop("cases")
        run = uuid4().hex
        db.execute("INSERT INTO runs VALUES(?,?,?)", (run,now(),json.dumps(result)))
        snapshot = [e for e in entries if datetime.fromisoformat(e.time) <= datetime.fromisoformat(as_of)]
        db.executemany("INSERT INTO snapshot VALUES(?,?,?,?,?,?)", ((run,e.channel,e.currency,e.kind,e.id,json.dumps(e.dict())) for e in snapshot))
        index = {(e.channel,e.kind,e.id):e for e in snapshot}
        tx = {}
        for e in snapshot:
            if e.kind=="payment":
                tx.setdefault((e.channel,e.currency,e.transaction),[]).append(e.id)
        edges = set()
        for e in snapshot:
            origin = e.kind+"/"+e.id
            if e.kind!="order" and (e.channel,"order",e.order) in index:
                edges.add((run,e.channel,e.currency,origin,"order/"+e.order,"merchant_order_id"))
            payments = tx.get((e.channel,e.currency,e.transaction),[])
            if e.transaction and len(payments)==1 and e.kind in {"event","refund","chargeback","fee","refund_line","chargeback_line"}:
                edges.add((run,e.channel,e.currency,origin,"payment/"+payments[0],"channel_transaction_id"))
        for group in result["matches"]:
            channel,kind,key = group["left"]
            for _,dest,target in group["right"]:
                edges.add((run,channel,index[channel,kind,key].currency,kind+"/"+key,dest+"/"+target,group["basis"]))
        db.executemany("INSERT INTO edges VALUES(?,?,?,?,?,?)",edges)
        if recheck_for:
            result["recheck_for"] = recheck_for
            db.execute("UPDATE runs SET result=? WHERE id=?",(json.dumps(result),run))
            return {"run":run, **result, "cases":cases}
        for case in cases:
            case["severity"]="REVIEW" if not case["sufficient"] else "HIGH" if case["type"] in {"PAYOUT_MISMATCH","BANK_MISSING","DUPLICATE_TRANSACTION"} else "STANDARD"
            key = uuid4().hex
            state = "WAITING_FOR_DATA" if case.get("missing") or case.get("needs_timing") or case.get("wait_until") else "NEW"
            db.execute("INSERT INTO cases(id,run_id,state,detail) VALUES(?,?,?,?)",(key,run,state,json.dumps(case)))
            if case.get("wait_until"):
                db.execute("INSERT INTO case_recheck_schedule(case_id,due) VALUES(?,?)",
                           (key,datetime.fromisoformat(case["wait_until"]).timestamp()))
            db.execute("INSERT INTO audit(case_id,stamp,actor,state,note) VALUES(?,?,?,?,?)",
                       (key,now(),"reconciliation",state,case["type"]))
        return {"run":run, **result, "case_count":len(cases)}

    def original(self,key,evidence_id):
        import csv
        import io
        case = self.case(key)
        report = case["report"] or {}
        evidence = report.get("evidence",{}).get(evidence_id,{})
        if evidence_id.startswith("A:"):
            _, version, reference = evidence_id.split(":",2)
            with self.connect() as db:
                previous=db.execute("SELECT report FROM case_report_history WHERE case_id=? AND version=?",
                                    (key,version)).fetchone()
            if previous:
                evidence=json.loads(previous[0]).get("evidence",{}).get(reference,{})
        if evidence_id.startswith("R:"):
            _, run, _ = evidence_id.split(":",2)
            with self.connect() as db:
                revision=db.execute("SELECT result FROM case_rechecks WHERE case_id=? AND run_id=?",(key,run)).fetchone()
            if revision:
                evidence=next((item for item in json.loads(revision[0])["evidence"] if item["id"]==evidence_id), {})
        if evidence_id.startswith("T:"):
            from .followup_state import turn_evidence
            evidence=turn_evidence(self,key,evidence_id)
        if evidence.get("evidence_type")!="original_record":
            raise KeyError(evidence_id)
        with self.connect() as db:
            f=db.execute("""SELECT f.raw,f.name,q.report FROM files f LEFT JOIN file_quality q
                            USING(source,hash) WHERE f.source=? AND f.hash=?""",
                         (evidence["source_system"],evidence["file"])).fetchone()
        if not f:
            raise KeyError(evidence_id)
        if hashlib.sha256(f["raw"]).hexdigest()!=evidence["file"]:
            raise ValueError("原始凭证摘要不一致，无法读取")
        if f["report"]:
            columns,records=csv_records(bytes(f["raw"]))
            for start,cells in records:
                if start==evidence["row"]:
                    return dict(name=f["name"],sha256=evidence["file"],row=start,columns=columns,
                                values=dict(zip(columns,cells)))
            raise KeyError(evidence_id)
        reader=csv.DictReader(io.StringIO(bytes(f["raw"]).decode("utf-8-sig"),newline=""))
        columns=reader.fieldnames
        start=reader.line_num+1
        for row in reader:
            if start==evidence["row"]:
                return dict(name=f["name"],sha256=evidence["file"],row=start,columns=columns,values=row)
            start=reader.line_num+1
        raise KeyError(evidence_id)

    def claim(self,key,version):
        with self.connect() as db:
            cursor=db.execute("""INSERT OR IGNORE INTO investigation_claims
                SELECT id,version FROM cases WHERE id=? AND version=? AND state='INVESTIGATING'""",(key,version))
            return cursor.rowcount==1

    def board(self,run_id=None,page=0):
        if page<0 or page>100000:
            raise ValueError("分页超出范围")

        with self.connect() as db:
            return {"files":[dict(r) for r in db.execute("SELECT source,name,hash,created_at FROM files ORDER BY created_at DESC")],
                    "distribution":[dict(r) for r in db.execute("""SELECT json_extract(detail,'$.type') type,count(*) count
                        FROM cases WHERE run_id=coalesce(?,(SELECT id FROM runs ORDER BY created_at DESC LIMIT 1)) GROUP BY type ORDER BY count DESC""",(run_id,))],
                    "runs":[dict(r) for r in db.execute("""SELECT r.id,r.created_at,json_extract(result,'$.payments') payments,
                         (SELECT count(*) FROM json_each(result,'$.matches') WHERE json_extract(value,'$.stage')='payment') matched,
                         json_array_length(result,'$.waiting') waiting_count,(SELECT count(*) FROM cases c WHERE c.run_id=r.id) case_count,
                         (SELECT count(*) FROM cases c WHERE c.run_id=r.id AND state='RESOLVED') resolved
                         FROM runs r WHERE json_extract(result,'$.recheck_for') IS NULL ORDER BY r.created_at DESC LIMIT 100""")],
                    "cases":[dict(id=r[0],run=r[1],state=r[2],**{k:v for k,v in json.loads(r[3]).items() if k!='records'})
                             for r in db.execute("SELECT id,run_id,state,detail FROM cases WHERE (? IS NULL OR run_id=?) ORDER BY rowid DESC LIMIT 500 OFFSET ?",(run_id,run_id,page*500))]}

    def case(self, key):
        with self.connect() as db:
            row = db.execute("SELECT * FROM cases WHERE id=?",(key,)).fetchone()
            if row is None:
                raise KeyError(key)
            review=db.execute("SELECT root_cause,evidence_ids FROM reviews WHERE case_id=? ORDER BY version DESC LIMIT 1",(key,)).fetchone()
            check = db.execute("SELECT result FROM case_rechecks WHERE case_id=? ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
            newer = json.loads(check[0]) if check else None
            archives=[]
            for history in db.execute("SELECT version,report FROM case_report_history WHERE case_id=? ORDER BY version DESC",(key,)):
                old=json.loads(history["report"])
                refs=[{"id":f"A:{history['version']}:{key}","document":item["document_id"],"row":item["row"]}
                      for key,item in old.get("evidence",{}).items() if item.get("evidence_type")=="original_record"]
                archives.append(dict(version=history["version"],run=old.get("run"),conclusion=old.get("conclusion"),evidence=refs))
            confirmed={}
            if row["state"]=="CONFIRMED":
                from .followup_state import has_current_match_review
                snapshot=newer["run"] if newer else row["run_id"]
                if has_current_match_review(db,key,snapshot):
                    confirmed["followup_confirmed"]=True
            return dict(**confirmed,**({"recheck":newer} if newer else {}),**({"report_history":archives} if archives else {}),human_review=dict(root_cause=review[0],evidence_ids=json.loads(review[1])) if review else None,id=key,run=row["run_id"],state=row["state"],version=row["version"],detail=json.loads(row["detail"]),
                        report=json.loads(row["report"]) if row["report"] else None,
                        audit=[dict(r) for r in db.execute("SELECT stamp,actor,state,note FROM audit WHERE case_id=? ORDER BY seq",(key,))])

    def review_recheck(self,key,version,run,state,actor,note):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current=db.execute("SELECT version,state,detail FROM cases WHERE id=?",(key,)).fetchone()
            if current is None:
                raise KeyError(key)
            review=db.execute("SELECT run_id,result FROM case_rechecks WHERE case_id=? ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
            if current["version"]!=version or not review or review["run_id"]!=run:
                raise ValueError("请刷新工单并核对最新复查证据")
            result=json.loads(review["result"])
            if state=="RESOLVED":
                if current["state"] in {"RESOLVED","FALSE_POSITIVE","INVESTIGATING"} or result["outcome"]!="MATCHED":
                    raise ValueError("当前工单不能按匹配结果关闭")
                from .followup_state import _claim_match
                evidence=result["evidence"]
                bank=sorted(row["record"] for row in evidence if row["kind"]=="deposit")
                payouts=sorted(row["record"] for row in evidence if row["kind"]=="payout")
                if not bank or not payouts:
                    raise ValueError("复查缺少可核对的银行及出款原始凭证")
                detail=json.loads(current["detail"])
                _claim_match(db,key,detail["channel"],{"bank_references":bank,"payout_ids":payouts,
                                                      "currency":detail["currency"]})
                action="人工确认复查匹配"
            elif state=="NEW":
                if (current["state"] not in {"RESOLVED","FALSE_POSITIVE","CONFIRMED"} or result["outcome"]=="MATCHED"
                        or result.get("case_version",version)!=version):
                    raise ValueError("当前工单无需重新打开")
                action="人工重新打开工单"
                db.execute("DELETE FROM memories WHERE case_id=?",(key,))
                from .followup_state import release_case_match
                release_case_match(db,key)
            else:
                raise ValueError("复查状态无效")
            db.execute("UPDATE cases SET state=?,version=version+1 WHERE id=?",(state,key))
            db.execute("INSERT INTO audit(case_id,stamp,actor,state,note) VALUES(?,?,?,?,?)",
                       (key,now(),actor,state,f"{action} · 批次 {run} · {note}"))

    def transition(self, key, version, state, actor, note, report=None, review=None):
        allowed = {"NEW":{"INVESTIGATING"}, "INVESTIGATING":{"PENDING_REVIEW","WAITING_FOR_DATA"},
                   "WAITING_FOR_DATA":{"INVESTIGATING","FALSE_POSITIVE","CONFIRMED"}, "PENDING_REVIEW":{"CONFIRMED","FALSE_POSITIVE","INVESTIGATING"},
                   "CONFIRMED":{"RESOLVED"}}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state,version,report FROM cases WHERE id=?",(key,)).fetchone()
            if not row or row["version"] != version or state not in allowed.get(row["state"],set()):
                raise ValueError("工单版本或状态不允许此操作")
            current_detail = None
            if state in {"CONFIRMED","RESOLVED"}:
                check=db.execute("SELECT result FROM case_rechecks WHERE case_id=? ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
                if check:
                    recent=json.loads(check[0])
                    latest=json.loads(row["report"] or "{}")
                    if recent["outcome"]!="INVESTIGATE" or latest.get("run")!=recent["run"]:
                        from .followup_state import has_current_match_review
                        if state!="RESOLVED" or not has_current_match_review(db,key,recent["run"]):
                            raise ValueError("请核对最新复查批次后再确认根因")
                    current_detail=next((finding for finding in recent["findings"]
                                         if finding["type"]==latest.get("exception_type")), None)
            if state=="CONFIRMED" and row["state"]=="WAITING_FOR_DATA" and not review:
                raise ValueError("待补证工单须提供人工根因及证据")
            if review:
                from .adjudication import LABELS
                saved=db.execute("SELECT report FROM cases WHERE id=?",(key,)).fetchone()[0]
                refs=review.get("evidence_ids")
                root=review.get("root_cause")
                if state!="CONFIRMED" or root not in LABELS or root=="review" or not isinstance(refs,list) or not refs or not all(isinstance(v,str) and v in json.loads(saved or "{}").get("evidence",{}) for v in refs):
                    raise ValueError("人工裁决需要有效根因和本工单证据编号")
                db.execute("INSERT INTO reviews VALUES(?,?,?,?)",(key,version+1,root,json.dumps(refs)))
            if state=="CONFIRMED":
                from datetime import timedelta
                detail=current_detail or json.loads(db.execute("SELECT detail FROM cases WHERE id=?",(key,)).fetchone()[0])
                expires=(datetime.now(timezone.utc)+timedelta(days=90)).isoformat()
                db.execute("INSERT OR REPLACE INTO memories VALUES(?,?,?,?,?,?,?,?)",
                           (key,detail["channel"],detail["currency"],detail["type"],detail.get("rule") or "",note,now(),expires))
            if report and row["report"]:
                db.execute("INSERT INTO case_report_history VALUES(?,?,?)",(key,version,row["report"]))
            db.execute("UPDATE cases SET state=?,version=version+1,report=coalesce(?,report) WHERE id=?",
                       (state,json.dumps(report) if report else None,key))
            db.execute("INSERT INTO audit(case_id,stamp,actor,state,note) VALUES(?,?,?,?,?)",(key,now(),actor,state,note))
