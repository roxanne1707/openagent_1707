"""The PayRecon journal and its retryable OpenAgent message projection."""
import json
from time import time
from uuid import uuid4

from .store import now

ACTIVE = ("QUEUED", "RUNNING", "SYNC_PENDING")
MAX_ATTEMPTS = 3
LEASE_SECONDS = 300
MAX_ACTIVE_TURNS = 8


def _latest_snapshot(db, case_id):
    row=db.execute("SELECT run_id FROM cases WHERE id=?",(case_id,)).fetchone()
    if row is None:
        raise KeyError(case_id)
    latest=db.execute("SELECT run_id FROM case_rechecks WHERE case_id=? ORDER BY rowid DESC LIMIT 1",(case_id,)).fetchone()
    return latest["run_id"] if latest else row["run_id"]


def _thread(db, case_id):
    bound=db.execute("SELECT conversation_id FROM case_conversations WHERE case_id=?",(case_id,)).fetchone()
    return bound["conversation_id"] if bound else None


def _expire(db, case_id):
    db.execute("""UPDATE case_turns SET state='FAILED',issue='lease_exhausted',lease=NULL,lease_until=NULL
                  WHERE case_id=? AND state='RUNNING' AND attempts>=? AND lease_until<=?""",
               (case_id,MAX_ATTEMPTS,time()))


def _pending(db, case_id, excluding=None):
    return db.execute("""SELECT 1 FROM case_turns WHERE case_id=? AND state IN ('QUEUED','RUNNING','SYNC_PENDING')
                         AND (? IS NULL OR id<>?) LIMIT 1""",(case_id,excluding,excluding)).fetchone()


def submit(store, case_id, request_id, question, snapshot=None, *, session_id=None):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        latest=_latest_snapshot(db,case_id)
        old=db.execute("SELECT id,question,snapshot,state FROM case_turns WHERE case_id=? AND request_id=?",
                       (case_id,request_id)).fetchone()
        if old:
            if old["question"]!=question or (snapshot and old["snapshot"]!=snapshot):
                raise ValueError("此请求编号已对应另一条追问")
            return old["id"],old["state"] in ACTIVE
        if snapshot and snapshot!=latest:
            raise ValueError("对账快照已更新，请刷新工单后再追问")
        _expire(db,case_id)
        if _pending(db,case_id):
            raise ValueError("此工单已有追问在处理")
        active=db.execute("""SELECT count(*) FROM case_turns
                            WHERE state IN ('QUEUED','RUNNING','SYNC_PENDING')""").fetchone()[0]
        if active>=MAX_ACTIVE_TURNS:
            raise ValueError("此账号的调查队列已满，请等待已有任务")
        db.execute("INSERT OR IGNORE INTO case_conversations VALUES(?,?)",(case_id,uuid4().hex))
        turn_id=uuid4().hex
        db.execute("""INSERT INTO case_turns(id,case_id,request_id,snapshot,question,state,created_at)
                      VALUES(?,?,?,?,?,'QUEUED',?)""",(turn_id,case_id,request_id,latest,question,now()))
        db.execute("INSERT INTO case_turn_dispatch(turn_id) VALUES(?)",(turn_id,))
        if session_id:
            db.execute("INSERT INTO case_turn_auth VALUES(?,?)",(turn_id,session_id))
        return turn_id,True


def prepare_retry(store, case_id, turn_id):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _expire(db,case_id)
        row=db.execute("SELECT * FROM case_turns WHERE id=? AND case_id=?",(turn_id,case_id)).fetchone()
        if row is None:
            raise KeyError(turn_id)
        if row["state"] in {"COMPLETE","PARTIAL"}:
            return False
        if row["snapshot"]!=_latest_snapshot(db,case_id):
            raise ValueError("快照已更新，请在最新工单重新提问")
        if row["lease_until"] and row["lease_until"]>time():
            return False
        if row["state"]!="SYNC_PENDING" and row["attempts"]>=MAX_ATTEMPTS:
            raise ValueError("本轮重试次数已用完，可以重新提问")
        if _pending(db,case_id,turn_id):
            raise ValueError("请等当前追问处理结束")
        if row["state"]=="FAILED":
            db.execute("UPDATE case_turns SET state='QUEUED',issue=NULL WHERE id=?",(turn_id,))
        db.execute("""INSERT INTO case_turn_dispatch(turn_id) VALUES(?)
                      ON CONFLICT(turn_id) DO UPDATE SET attempts=0,next_attempt=0,token=NULL,last_error=NULL""",
                   (turn_id,))
        return True


def claim(store, case_id, turn_id):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _expire(db,case_id)
        row=db.execute("SELECT * FROM case_turns WHERE id=? AND case_id=?",(turn_id,case_id)).fetchone()
        if row is None or row["state"] not in ACTIVE or (row["lease_until"] and row["lease_until"]>time()):
            return None
        if row["snapshot"]!=_latest_snapshot(db,case_id):
            db.execute("""UPDATE case_turns SET state='FAILED',issue='snapshot_changed',
                          lease=NULL,lease_until=NULL WHERE id=?""",(turn_id,))
            return None
        token=uuid4().hex
        projecting=row["state"]=="SYNC_PENDING"
        state="SYNC_PENDING" if projecting else "RUNNING"
        attempts=row["attempts"]+(not projecting)
        db.execute("""UPDATE case_turns SET state=?,attempts=?,lease=?,lease_until=?,issue=NULL
                      WHERE id=?""",(state,attempts,token,time()+LEASE_SECONDS,turn_id))
        return {**dict(row),"state":state,"attempts":attempts,"lease":token,
                "conversation_id":_thread(db,case_id)}


def _owns(db, turn, status):
    return (db.execute("""SELECT 1 FROM case_turns WHERE id=? AND lease=? AND state=?
                         AND lease_until>?""",(turn["id"],turn["lease"],status,time())).fetchone()
            and turn["snapshot"]==_latest_snapshot(db,turn["case_id"]))


def current_lease(store, turn, status):
    with store.connect() as db:
        return bool(_owns(db,turn,status))


def invalidate(store, turn, issue):
    with store.connect() as db:
        db.execute("""UPDATE case_turns SET state='FAILED',issue=?,lease=NULL,lease_until=NULL
                      WHERE id=? AND lease=?""",(issue,turn["id"],turn["lease"]))


def reserve_decision(store, turn, number, reserve, budget):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _owns(db,turn,"RUNNING"):
            raise RuntimeError("stale investigation lease")
        used=db.execute("""SELECT coalesce(sum(coalesce(actual_tokens,reserved_tokens)),0)
                           FROM case_turn_decisions WHERE turn_id=?""",(turn["id"],)).fetchone()[0]
        if used+reserve>budget:
            return False
        db.execute("INSERT INTO case_turn_decisions VALUES(?,?,?,?,NULL)",
                   (turn["id"],turn["attempts"],number,reserve))
        return True


def note_decision_usage(store, turn, number, tokens):
    if type(tokens) is not int or tokens<0:
        return
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _owns(db,turn,"RUNNING"):
            raise RuntimeError("stale investigation lease")
        db.execute("""UPDATE case_turn_decisions SET actual_tokens=?
                      WHERE turn_id=? AND attempt=? AND decision=?""",
                   (tokens,turn["id"],turn["attempts"],number))


def record_step(store, turn, number, event):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _owns(db,turn,"RUNNING"):
            raise RuntimeError("stale investigation lease")
        db.execute("INSERT INTO case_turn_steps VALUES(?,?,?,?)",
                   (turn["id"],turn["attempts"],number,json.dumps(event,ensure_ascii=False)))


def save_for_projection(store, turn, result):
    # The durable result and source rows always predate a visible OpenAgent answer.
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _owns(db,turn,"RUNNING"):
            return False
        cursor=db.execute("""UPDATE case_turns SET state='SYNC_PENDING',result=?
                             WHERE id=? AND lease=? AND state='RUNNING'""",
                          (json.dumps(result,ensure_ascii=False),turn["id"],turn["lease"]))
        return cursor.rowcount==1


def mark_execution_failed(store, turn, issue):
    with store.connect() as db:
        db.execute("""UPDATE case_turns SET state='FAILED',issue=?,lease=NULL,lease_until=NULL
                      WHERE id=? AND lease=? AND state='RUNNING'""",(issue,turn["id"],turn["lease"]))


def mark_projected(store, turn, result, issue=None):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _owns(db,turn,"SYNC_PENDING"):
            return
        state="SYNC_PENDING" if issue else ("PARTIAL" if result.get("incomplete") else "COMPLETE")
        updated=db.execute("""UPDATE case_turns SET state=?,issue=?,lease=NULL,lease_until=NULL
                              WHERE id=? AND lease=? AND state='SYNC_PENDING'""",
                           (state,issue,turn["id"],turn["lease"]))
        if updated.rowcount and not issue:
            db.execute("""INSERT INTO audit(case_id,stamp,actor,state,note)
                          SELECT id,?,'agent',state,? FROM cases WHERE id=?""",
                       (now(),f"完成会话追问 · 批次 {turn['snapshot'][:8]} · 本轮 {result['tool_count']} 次工具查询",turn["case_id"]))


def _decode_steps(db, turn_id, attempt):
    return [json.loads(r["event"]) for r in db.execute(
        """SELECT event FROM case_turn_steps WHERE turn_id=? AND attempt=? ORDER BY step_no""",(turn_id,attempt))]


def conversation(store, case_id, before=None):
    with store.connect() as db:
        snapshot=_latest_snapshot(db,case_id)
        order=None
        if before:
            cursor=db.execute("SELECT rowid FROM case_turns WHERE id=? AND case_id=?",(before,case_id)).fetchone()
            if cursor is None:
                raise KeyError(before)
            order=cursor[0]
        records=db.execute("""SELECT * FROM case_turns WHERE case_id=? AND (? IS NULL OR rowid<?)
                             ORDER BY rowid DESC LIMIT 16""",(case_id,order,order)).fetchall()
        items=[]
        for row in reversed(records[:15]):
            state=row["state"]
            expired=state=="RUNNING" and row["attempts"]>=MAX_ATTEMPTS and row["lease_until"]<=time()
            if expired:
                state="FAILED"
            result=json.loads(row["result"]) if state in {"COMPLETE","PARTIAL"} else None
            steps=_decode_steps(db,row["id"],row["attempts"])
            reviews={str(r["candidate"]):dict(r) for r in db.execute(
                "SELECT candidate,decision,note,stamp FROM case_match_reviews WHERE turn_id=?",(row["id"],))}
            items.append({key:row[key] for key in ("id","question","state","attempts","snapshot","issue","created_at")} |
                         {"state":state,"result":result,"steps":steps,"reviews":reviews,
                          "can_retry":state in ACTIVE+("FAILED",) and (not row["lease_until"] or row["lease_until"]<=time())
                                      and (state=="SYNC_PENDING" or row["attempts"]<MAX_ATTEMPTS)})
        return {"conversation_id":_thread(db,case_id),"snapshot":snapshot,"turns":items,
                "before":items[0]["id"] if len(records)>15 else None}


def prior_references(store, turn):
    # Allow historical references only after a successful turn on this immutable snapshot.
    with store.connect() as db:
        rows=db.execute("""SELECT id,attempts FROM case_turns WHERE case_id=? AND snapshot=?
                           AND state IN ('COMPLETE','PARTIAL') AND id<>? ORDER BY rowid DESC LIMIT 2""",
                        (turn["case_id"],turn["snapshot"],turn["id"]))
        return sorted({candidate["bank_reference"] for row in rows
                       for event in _decode_steps(db,row["id"],row["attempts"])
                       if event["tool"]=="find_bank_candidates" for candidate in event["facts"]["candidates"]})


def turn_evidence(store, case_id, evidence_id):
    parts=evidence_id.split(":")
    if len(parts)!=5 or not parts[2].isdigit() or not parts[3].isdigit():
        raise KeyError(evidence_id)
    _,turn,attempt,step,_=parts
    with store.connect() as db:
        row=db.execute("""SELECT s.event FROM case_turn_steps s JOIN case_turns t ON t.id=s.turn_id
                          WHERE t.case_id=? AND t.id=? AND s.attempt=? AND s.step_no=?""",
                       (case_id,turn,int(attempt),int(step))).fetchone()
    if not row:
        raise KeyError(evidence_id)
    return next((record for record in json.loads(row["event"])["evidence"] if record["id"]==evidence_id),{})


def review_candidate(store, case_id, turn_id, candidate, version, decision, note, actor):
    """Record a human match review without changing imported amounts or engine relationships."""
    if decision not in {"ACCEPT","REJECT"}:
        raise ValueError("无效的候选审核动作")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        latest=_latest_snapshot(db,case_id)
        case=db.execute("SELECT state,version,detail FROM cases WHERE id=?",(case_id,)).fetchone()
        row=db.execute("SELECT * FROM case_turns WHERE id=? AND case_id=?",(turn_id,case_id)).fetchone()
        if row is None or row["state"] not in {"COMPLETE","PARTIAL"}:
            raise KeyError(turn_id)
        previous=db.execute("SELECT decision,note FROM case_match_reviews WHERE turn_id=? AND candidate=?",
                            (turn_id,candidate)).fetchone()
        if previous:
            if previous["decision"]==decision and previous["note"]==note:
                return
            raise ValueError("本条候选已有人工审核记录")
        if latest!=row["snapshot"] or case["version"]!=version or case["state"] in {"INVESTIGATING","RESOLVED","FALSE_POSITIVE","CONFIRMED"}:
            raise ValueError("工单状态或快照已更新，请刷新后重新审核")
        choices=json.loads(row["result"])["candidates"]
        if candidate<0 or candidate>=len(choices):
            raise KeyError(candidate)
        selected=choices[candidate]
        if decision=="ACCEPT":
            if selected.get("kind")=="split_deposit" or not selected["eligible_for_review"]:
                raise ValueError("缺少有效关联证据，不能确认此金额候选")
            scope=json.loads(case["detail"])
            _claim_match(db,case_id,scope["channel"],selected)
        db.execute("INSERT INTO case_match_reviews VALUES(?,?,?,?,?,?)",(turn_id,candidate,actor,decision,note,now()))
        state="CONFIRMED" if decision=="ACCEPT" else case["state"]
        verb="确认" if decision=="ACCEPT" else "排除"
        references="、".join(selected["bank_references"]) if selected.get("kind")=="split_deposit" else selected["bank_reference"]
        db.execute("UPDATE cases SET state=?,version=version+1 WHERE id=?",(state,case_id))
        db.execute("INSERT INTO audit(case_id,stamp,actor,state,note) VALUES(?,?,?,?,?)",
                   (case_id,now(),actor,state,f"人工{verb}追问候选 · 凭证 {references} · {note}"))


def _claim_match(db, case_id, channel, result):
    """All cases referring to the same group share the immutable financial association."""
    banks=result.get("bank_references") or [result["bank_reference"]]
    group=json.dumps([banks[0] if len(banks)==1 else banks,result["payout_ids"]],ensure_ascii=False)
    currency=result["currency"]
    prior=db.execute("SELECT group_key FROM case_match_acceptances WHERE case_id=?",(case_id,)).fetchone()
    if prior and prior[0]!=group:
        raise ValueError("本工单已有其他人工归属，请按最新快照重开后复核")
    for record in [*("deposit/"+name for name in banks),*("payout/"+name for name in result["payout_ids"])]:
        existing=db.execute("""SELECT group_key,case_id FROM case_match_claims WHERE channel=? AND currency=? AND record_key=?""",
                            (channel,currency,record)).fetchone()
        if existing and existing["group_key"]!=group:
            raise ValueError("该账款凭证已有不同的人工归属，请核对对应工单")
        db.execute("INSERT OR IGNORE INTO case_match_claims VALUES(?,?,?,?,?)",
                   (channel,currency,record,group,case_id))
        if existing:
            db.execute("""INSERT OR IGNORE INTO case_match_acceptances
                          SELECT id,?,?,? FROM cases WHERE id=? AND state IN ('CONFIRMED','RESOLVED')""",
                       (channel,currency,group,existing["case_id"]))
    db.execute("INSERT OR IGNORE INTO case_match_acceptances VALUES(?,?,?,?)",(case_id,channel,currency,group))


def release_case_match(db, case_id):
    groups=db.execute("""SELECT channel,currency,group_key FROM case_match_acceptances WHERE case_id=?
                         UNION SELECT channel,currency,group_key FROM case_match_claims WHERE case_id=?""",
                      (case_id,case_id)).fetchall()
    db.execute("DELETE FROM case_match_acceptances WHERE case_id=?",(case_id,))
    for row in groups:
        db.execute("""DELETE FROM case_match_claims WHERE channel=? AND currency=? AND group_key=?
                      AND NOT EXISTS(SELECT 1 FROM case_match_acceptances WHERE channel=? AND currency=? AND group_key=?)""",
                   (*row,*row))


def has_current_match_review(db, case_id, snapshot):
    return db.execute("""SELECT 1 FROM case_match_reviews r JOIN case_turns t ON t.id=r.turn_id
                         WHERE t.case_id=? AND t.snapshot=? AND r.decision='ACCEPT'
                         AND (EXISTS(SELECT 1 FROM case_match_acceptances a WHERE a.case_id=t.case_id)
                          OR EXISTS(SELECT 1 FROM case_match_claims c WHERE c.case_id=t.case_id)) LIMIT 1""",
                      (case_id,snapshot)).fetchone() is not None
