"""File-backed coverage and workday projection for the existing reconciliation engine."""
from collections import defaultdict
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .domain import KINDS, SCALES
from .reconcile import RULES, reconcile, rule_for
from .settlement_calendar import bank_due, snapshot_profile

# One statement stream per channel/currency in the current CSV contract.
BANK_DAYS = {"JadePay": 1, "CedarPay": 2}
GAP_TYPES = {"BANK_MISSING", "UNMATCHED_REFERENCE", "AMBIGUOUS_MATCH"}


def bank_deadline(payout, rule, calendar=None):
    if payout.kind != "payout" or payout.channel not in BANK_DAYS or not rule:
        return None
    if calendar:
        return bank_due(payout,rule,calendar)
    local = datetime.fromisoformat(payout.time).astimezone(ZoneInfo(rule["tz"]))
    return local + timedelta(days=BANK_DAYS[payout.channel])


def check_scope(scope, require_source=True):
    if require_source and scope["source"] not in KINDS:
        raise ValueError("账单来源无效")
    start, end = (date.fromisoformat(scope[k]) for k in ("from", "to"))
    if end < start or (end - start).days > 365 or not scope["channel"].strip() or scope["currency"] not in SCALES:
        raise ValueError("请检查渠道、币种和日期范围（最长 366 天）")
    return {**scope, "from": start.isoformat(), "to": end.isoformat()}


def merge_coverage(scopes):
    groups = defaultdict(list)
    for scope in scopes:
        source, channel, currency = (scope[k] for k in ("source", "channel", "currency"))
        groups[source, channel, currency].append(tuple(date.fromisoformat(scope[k]).toordinal() for k in ("from","to")))
    for (source, channel, currency), periods in sorted(groups.items()):
        merged = []
        for start, end in sorted(periods):
            if merged and start <= merged[-1][1] + 1:
                merged[-1][1] = max(end, merged[-1][1])
            else:
                merged.append([start, end])
        for start, end in merged:
            yield {"source": source, "channel": channel, "currency": currency,
                   "from": date.fromordinal(start).isoformat(), "to": date.fromordinal(end).isoformat()}


def gaps(scope, coverage):
    start, end = (date.fromisoformat(scope[k]).toordinal() for k in ("from","to"))
    uncovered = []
    for segment in coverage:
        if any(segment[k] != scope[k] for k in ("source","channel","currency")):
            continue
        left, right = (date.fromisoformat(segment[k]).toordinal() for k in ("from","to"))
        if right < start or left > end:
            continue
        if left > start:
            uncovered.append([start,left-1])
        start = max(start, right+1)
    if start <= end:
        uncovered.append([start,end])
    return [{**scope,"from":date.fromordinal(first).isoformat(),"to":date.fromordinal(last).isoformat()}
            for first,last in uncovered]


def reconcile_workday(entries, as_of, coverage, scope, calendar=None):
    # Keep raw input in the run snapshot. Only intersect workday candidates for its queue.
    result = reconcile(entries, as_of, coverage, include_waiting_details=True,calendar=calendar)
    observed = datetime.fromisoformat(as_of)
    seen = {(row.channel,row.kind,row.id): row for row in entries}

    def in_scope(row):
        return (row["channel"] == scope["channel"] and row["currency"] == scope["currency"]
                and scope["from"] <= row["date"] <= scope["to"])

    waiting = [item for item in result.pop("waiting_details") if in_scope(item)]
    for item in waiting:
        item["missing"] = gaps({"source":"channel","channel":item["channel"],"currency":item["currency"],
                                "from":item["date"],"to":item["date"]},coverage)
    cases = []
    for case in result["cases"]:
        if not in_scope(case):
            continue
        first = case["records"][0]
        row = seen[case["channel"],first["kind"],case["reference"]]
        sources = ()
        if row.kind == "payout" and case["type"] in GAP_TYPES:
            sources = ("bank",)
        elif case["type"] == "MISSING_TRANSACTION":
            sources = ("merchant",) if row.kind == "charge" else ("channel",)
        elif case["type"] == "SETTLEMENT_DELAY":
            sources = ("channel",)
        elif not case["sufficient"]:
            if case["type"] == "REFUND_MISMATCH":
                sources = ("merchant", "channel")
            elif case["type"] == "FEE_MISMATCH" or row.kind == "batch":
                sources = ("channel",)
        rule = rule_for(row,calendar["rules"] if calendar else None)
        observed_day = observed.astimezone(ZoneInfo(rule["tz"])).date() if rule else observed.date()
        due = bank_deadline(row,rule,calendar) if "bank" in sources else None
        deadline_day = max(row.business_date, observed_day.isoformat())
        case["missing"] = [
            gap for source in sources
            for gap in gaps({"source":source,"channel":row.channel,"currency":case["currency"],
                             "from":row.business_date,"to":deadline_day},coverage)
        ]
        if due and observed < due:
            waiting.append({k:case[k] for k in ("channel","currency","reference","date","missing")} |
                           {"due_at":due.isoformat(),"kind":row.kind})
            if calendar:
                cases.append({**case,"wait_until":due.isoformat(),"sufficient":False})
            continue
        case["needs_timing"] = "bank" in sources and due is None
        # A positive reference/amount mismatch can be investigated even with partial coverage.
        if case["missing"] or case["needs_timing"]:
            case["sufficient"] = False
        cases.append(case)
    return {**result,**({"calendar":calendar} if calendar else {}),"workday":scope,
            "waiting":[w["reference"] for w in waiting], "waiting_details":waiting,
            "source_status":[{"source":s,"missing":gaps({**scope,"source":s}, coverage),
                              "covered":[c for c in coverage if c["source"] == s and
                                         c["channel"] == scope["channel"] and c["currency"] == scope["currency"]]}
                             for s in KINDS], "cases":cases}

def resolve_files(db, files):
    """Canonicalize workday selections without merging equal files from different sources."""
    if not files or len(files)>200 or not all(isinstance(value,str) for value in files):
        raise ValueError("请选择有效的账单文件，最多 200 份")
    parts=[value.partition(":") for value in files]
    hashes=[tail if separator else head for head,separator,tail in parts]
    if any(len(value)!=64 for value in hashes):
        raise ValueError("账单文件编号无效")
    placeholders=",".join("?" for _ in hashes)
    known=defaultdict(set)
    for row in db.execute(f"SELECT source,hash FROM files WHERE hash IN ({placeholders})",hashes):
        known[row["hash"]].add(row["source"])
    qualified=[]
    for (head,separator,_),digest in zip(parts,hashes):
        sources=known[digest]
        if separator:
            source=head
        elif len(sources)==1:
            source=next(iter(sources))
        elif sources:
            raise ValueError("多个来源有相同的文件摘要，请按来源选择")
        else:
            raise ValueError("有文件不属于本账户")
        if source not in sources:
            raise ValueError("有文件不属于本账户或所选来源")
        qualified.append(f"{source}:{digest}")
    return sorted(set(qualified))


def read_scopes(db, files):
    markers=",".join("?" for _ in files)
    rows=db.execute("SELECT source,channel,currency,from_day AS 'from',to_day AS 'to' "
                    f"FROM file_coverage WHERE source || ':' || hash IN ({markers})",files)
    return [dict(row) for row in rows]


def run_workday(store, as_of, scope, files, case_id=None, actor="reconciliation", *, scheduled=False):
    from .store import now

    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        files=resolve_files(db,files) if not scheduled else []
        declared=read_scopes(db,files) if files else []
        calendar=None
        if case_id:
            current=db.execute("SELECT run_id,state,detail,version FROM cases WHERE id=?",(case_id,)).fetchone()
            if current is None:
                raise KeyError(case_id)
            if current["state"] == "INVESTIGATING":
                if scheduled:
                    return None
                raise ValueError("请等待本次调查完成")
            previous=db.execute("SELECT run_id FROM case_rechecks WHERE case_id=? ORDER BY rowid DESC LIMIT 1",(case_id,)).fetchone()
            source=previous[0] if previous else current["run_id"]
            old=json.loads(db.execute("SELECT result FROM runs WHERE id=?",(source,)).fetchone()[0])
            if "workday" not in old:
                raise ValueError("请对带账单覆盖声明的工作台批次执行复查")
            scope=old["workday"]
            calendar=old.get("calendar")
            if scheduled:
                schedule=db.execute("SELECT due,completed_run FROM case_recheck_schedule WHERE case_id=?",
                                    (case_id,)).fetchone()
                if not schedule or schedule["completed_run"] or not calendar:
                    return None
                as_of=datetime.fromtimestamp(schedule["due"],timezone.utc).isoformat()
                if datetime.fromisoformat(old["as_of"])>=datetime.fromisoformat(as_of):
                    db.execute("UPDATE case_recheck_schedule SET completed_run=? WHERE case_id=?",(source,case_id))
                    return None
            elif not any(r["channel"]==scope["channel"] and r["currency"]==scope["currency"] for r in declared):
                raise ValueError("请选择已登记覆盖区间且与工单渠道、币种一致的账单")
            declared=old["coverage"]+declared
            if not as_of:
                as_of=old["as_of"]
            elif datetime.fromisoformat(as_of).utcoffset() is None or datetime.fromisoformat(as_of)<datetime.fromisoformat(old["as_of"]):
                raise ValueError("复查观察时间须含时区，且不早于上一次")
            files=resolve_files(db,sorted(set(old["input_files"]) | set(files)))
        scope=check_scope(scope,require_source=False)
        if not case_id and scope.get("calendar_profile"):
            calendar=snapshot_profile(scope["channel"],scope["calendar_profile"],RULES)
        coverage=list(merge_coverage(scope_row for scope_row in declared if scope_row["channel"]==scope["channel"]))
        request=[as_of,scope,sorted(set(files)),coverage,case_id]
        if calendar:
            request.append(calendar)
        fingerprint=hashlib.sha256(json.dumps(request,
                                               sort_keys=True).encode()).hexdigest()
        repeat=db.execute("SELECT run_id FROM workday_requests WHERE request_key=?",(fingerprint,)).fetchone()
        if repeat:
            cached=json.loads(db.execute("SELECT result FROM runs WHERE id=?",(repeat[0],)).fetchone()[0])
            if case_id:
                saved=db.execute("SELECT result FROM case_rechecks WHERE case_id=? AND run_id=?",(case_id,repeat[0])).fetchone()
                return {"run":repeat[0],"case_id":case_id,"recheck":json.loads(saved[0]),"replayed":True}
            return {"run":repeat[0],**cached,"replayed":True,"case_count":db.execute(
                "SELECT count(*) FROM cases WHERE run_id=?",(repeat[0],)).fetchone()[0]}
        result=store.save_run(db,lambda rows, stamp, spans:reconcile_workday(rows,stamp,spans,scope,calendar),
                              as_of,coverage,files,recheck_for=case_id,channel=scope["channel"])
        db.execute("INSERT INTO workday_requests VALUES(?,?)",(fingerprint,result["run"]))
        if not case_id:
            return result
        review=recheck_summary(db,json.loads(current["detail"]),result)
        review["case_version"]=current["version"]+1
        db.execute("INSERT INTO case_rechecks VALUES(?,?,?)",(case_id,result["run"],json.dumps(review)))
        db.execute("UPDATE cases SET version=version+1 WHERE id=?",(case_id,))
        db.execute("""UPDATE case_recheck_schedule SET completed_run=? WHERE case_id=? AND completed_run IS NULL
                      AND (due<=? OR ?='MATCHED')""",
                   (result["run"],case_id,datetime.fromisoformat(as_of).timestamp(),review["outcome"]))
        action="到期复查" if scheduled else "补传后复查"
        db.execute("INSERT INTO audit(case_id,stamp,actor,state,note) VALUES(?,?,?,?,?)",
                   (case_id,now(),actor,current["state"],f"{action} · {review['label']} · 批次 {result['run'][:8]}"))
        return {"run":result["run"],"case_id":case_id,"recheck":review}


def recheck_due(store, observed=None, *, limit=20):
    stamp=(observed or datetime.now(timezone.utc)).timestamp()
    with store.connect() as db:
        due=db.execute("""SELECT s.case_id FROM case_recheck_schedule s JOIN cases c ON c.id=s.case_id
                          WHERE s.completed_run IS NULL AND s.due<=? AND c.state<>'INVESTIGATING'
                          ORDER BY s.due,s.case_id LIMIT ?""",(stamp,limit)).fetchall()
    completed=[]
    for (case_id,) in due:
        result=run_workday(store,None,{},[],case_id,"scheduler",scheduled=True)
        if result:
            completed.append(result)
    return completed


def recheck_summary(db, original, result):
    first=original["records"][0]
    anchor=[first["channel"],first["kind"],first["id"]]
    findings=[case for case in result["cases"] if case["records"][0]["kind"]==anchor[1]
              and case["reference"]==anchor[2] and case["channel"]==anchor[0]
              and case["currency"]==original["currency"]]
    relations=[m for m in result["matches"] if
               (m["stage"]=="bank" and m["left"]==anchor) or (m["stage"]=="bank_bundle" and anchor in m["right"])]
    missing=[gap for case in findings for gap in case["missing"]]
    evidence=[]
    matched_amount=None
    for link in relations:
        bank_nodes=link["right"] if link["stage"]=="bank" else [link["left"]]
        payouts=[link["left"]] if link["stage"]=="bank" else link["right"]
        def records(nodes):
            for channel,kind,ref in nodes:
                stored=db.execute("SELECT data FROM snapshot WHERE run=? AND channel=? AND kind=? AND id=?",
                                  (result["run"],channel,kind,ref)).fetchone()
                if stored:
                    yield json.loads(stored[0])
        deposits=list(records(bank_nodes))
        related_payouts=list(records(payouts))
        if (len(related_payouts)==len(payouts) and len(deposits)==len(bank_nodes)
                and sum(row["amount"] for row in deposits)==sum(row["amount"] for row in related_payouts)
                and all(row["currency"]==original["currency"] for row in deposits+related_payouts)):
            matched_amount=first["amount"]
            evidence=[dict(row,id=f"R:{result['run']}:{i}",record=row["id"],source_system="bank" if row["kind"]=="deposit" else "channel",
                           evidence_type="original_record") for i,row in enumerate(deposits+related_payouts)]
            break
    if not findings and matched_amount is not None and original["type"] in GAP_TYPES:
        outcome,label = "MATCHED","新批次已匹配，待人工确认"
    elif missing:
        outcome,label = "MISSING","仍需补充账单"
    elif findings and not any(case["needs_timing"] for case in findings):
        outcome,label = "INVESTIGATE","已复查，仍有差异"
    else:
        outcome,label = "UNKNOWN","需人工核对本次复查结果"
    return {"run":result["run"],"as_of":result["as_of"],"outcome":outcome,"label":label,"missing":missing,
            "evidence":evidence,"matched_amount":matched_amount,"findings":findings}


def read_workday(store, run=None):
    with store.connect() as db:
        if run is None:
            row=db.execute("SELECT id FROM runs WHERE json_type(result,'$.workday') IS NOT NULL "
                           "AND json_type(result,'$.recheck_for') IS NULL ORDER BY created_at DESC LIMIT 1").fetchone()
            run=row[0] if row else None
        row=db.execute("SELECT result FROM runs WHERE id=?",(run,)).fetchone()
        if not row:
            return None
        result=json.loads(row[0])
        if "workday" not in result or "recheck_for" in result:
            return None
        cases=[]
        consumed_waiting=set()
        records=db.execute("""SELECT c.id,c.state,c.detail,c.version,r.result AS recheck
            FROM cases c LEFT JOIN case_rechecks r ON r.rowid=(
                SELECT rowid FROM case_rechecks WHERE case_id=c.id ORDER BY rowid DESC LIMIT 1
            ) WHERE c.run_id=? ORDER BY c.rowid""",(run,))
        for record in records:
            detail=json.loads(record["detail"])
            check=json.loads(record["recheck"]) if record["recheck"] else None
            outcome=check["outcome"] if check else None
            if detail.get("wait_until"):
                if not check or (outcome!="MATCHED" and
                                 datetime.fromisoformat(check["as_of"])<datetime.fromisoformat(detail["wait_until"])):
                    continue
                consumed_waiting.add(detail["reference"])
            bucket=record["state"]
            if bucket not in {"RESOLVED","FALSE_POSITIVE","CONFIRMED","INVESTIGATING"}:
                if outcome=="MATCHED":
                    bucket="PENDING_REVIEW"
                elif outcome in {"MISSING","UNKNOWN"}:
                    bucket="WAITING_FOR_DATA"
                elif outcome=="INVESTIGATE" and bucket=="WAITING_FOR_DATA":
                    bucket="NEW"
            if bucket=="CONFIRMED":
                bucket="PENDING_REVIEW"
            elif bucket in {"RESOLVED","FALSE_POSITIVE"}:
                needs_review=(check and outcome!="MATCHED" and check.get("case_version",record["version"])==record["version"])
                bucket="PENDING_REVIEW" if needs_review else "DONE"
            cases.append({key:detail[key] for key in ("type","reference","currency","channel","expected","actual")} |
                         {"id":record["id"],"bucket":bucket,"missing":check["missing"] if check else detail.get("missing",[]),
                          "needs_timing":detail.get("needs_timing",False),"recheck_label":check["label"] if check else None})
        fields={key:result[key] for key in ("as_of","workday","source_status","waiting_details")}
        fields["waiting_details"]=[item for item in fields["waiting_details"] if item["reference"] not in consumed_waiting]
        # Historical workday snapshots with bare IDs remain readable.
        try:
            files=resolve_files(db,result["input_files"])
        except ValueError:
            files=[]
        return {"run":run,**fields,"input_files":files,"cases":cases}
