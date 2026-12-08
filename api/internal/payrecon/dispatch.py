"""Persisted follow-up delivery with bounded retries. The worker owns execution state."""

import hashlib
from time import time
from uuid import uuid4

MAX_SENDS = 8


def deliver(store, case_id, turn_id, publish):
    token = uuid4().hex
    stamp = time()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        turn = db.execute("""SELECT state,lease_until FROM case_turns
                             WHERE id=? AND case_id=?""", (turn_id, case_id)).fetchone()
        if (not turn or turn["state"] not in {"QUEUED","RUNNING","SYNC_PENDING"}
                or (turn["lease_until"] or 0)>stamp):
            return True
        db.execute("INSERT OR IGNORE INTO case_turn_dispatch(turn_id) VALUES(?)", (turn_id,))
        attempt, scheduled, last_error = db.execute(
            "SELECT attempts,next_attempt,last_error FROM case_turn_dispatch WHERE turn_id=?",
            (turn_id,),
        ).fetchone()
        if attempt>=MAX_SENDS:
            db.execute("""UPDATE case_turns SET issue='dispatch_retry_exhausted'
                          WHERE id=?""", (turn_id,))
            db.execute("UPDATE case_turn_dispatch SET attempts=? WHERE turn_id=?",
                       (MAX_SENDS+1,turn_id))
            return False
        if scheduled>stamp:
            return last_error is None
        attempt+=1
        db.execute("""UPDATE case_turn_dispatch SET attempts=?,token=?,next_attempt=?
                      WHERE turn_id=?""", (attempt, token, stamp+30, turn_id))
    error = None
    try:
        publish(case_id, turn_id)
    except Exception as exc:
        error = type(exc).__name__
    jitter = hashlib.sha256(turn_id.encode()).digest()[0] % 5
    delay = min(300, 2**attempt)+jitter if error else 60
    with store.connect() as db:
        db.execute("""UPDATE case_turn_dispatch SET token=NULL,next_attempt=?,last_error=?
                      WHERE turn_id=? AND token=?""", (time()+delay, error, turn_id, token))
    return error is None


def recover(store, publish, *, limit=20):
    stamp = time()
    with store.connect() as db:
        db.execute("""UPDATE case_turns SET state='FAILED',issue='lease_exhausted',
                      lease=NULL,lease_until=NULL
                      WHERE state='RUNNING' AND lease_until<=? AND attempts>=3""", (stamp,))
        due = db.execute("""
            SELECT t.case_id,t.id FROM case_turns t LEFT JOIN case_turn_dispatch d ON d.turn_id=t.id
            WHERE t.state IN ('QUEUED','RUNNING','SYNC_PENDING') AND coalesce(t.lease_until,0)<=?
              AND coalesce(d.next_attempt,0)<=? AND coalesce(d.attempts,0)<=?
            ORDER BY coalesce(d.attempts,0),t.created_at,t.id LIMIT ?""",
            (stamp,stamp,MAX_SENDS,limit),
        ).fetchall()
    results = [deliver(store, case_id, turn_id, publish) for case_id,turn_id in due]
    return {"inspected":len(due), "delivered_or_active":sum(results)}
