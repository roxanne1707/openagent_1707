"""Exercise upgrade, rollback boundaries and recovery on generated PayRecon ledgers."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from shutil import copy2
import subprocess
import sys

from internal.payrecon.fixtures import sample_calendar_workday
from internal.payrecon.store import Store
from internal.payrecon.workday import read_workday, recheck_due, run_workday

OWNER = "synthetic-legacy-owner"
BACKUP = Path(__file__).resolve().parents[3] / "scripts" / "payrecon_backup.py"

BUILD = """
from pathlib import Path
import json,sys
from internal.payrecon.fixtures import sample_workday
from internal.payrecon.store import Store
from internal.payrecon.workday import run_workday
root=Path(sys.argv[1])
store=Store(root,sys.argv[2])
scope,observed,sources,supplement=sample_workday()
files=[]
for source,name,raw,first,last in sources:
    receipt=store.ingest(source,name,raw,coverage=[dict(scope,**{'from':first,'to':last})])
    files.append(source+':'+receipt['file'])
batch=run_workday(store,observed,scope,files)
case=next(row["id"] for row in store.board(batch["run"])["cases"] if row["reference"]=="PR-WD-LATE")
receipt=store.ingest("bank","supplement.csv",supplement,coverage=[dict(scope,**{'from':'2026-06-08','to':'2026-06-08'})])
checked=run_workday(store,None,{},["bank:"+receipt["file"]],case)
proof=next(row["id"] for row in checked["recheck"]["evidence"] if row["kind"]=="deposit")
store.review_recheck(case,store.case(case)["version"],checked["run"],"RESOLVED","finance","matched original sources")
print(json.dumps({"case":case,"proof":proof,"run":checked["run"],"original":store.original(case,proof)}))
"""

VERIFY = """
import json,sys
from internal.payrecon.store import Store
store=Store(sys.argv[1],sys.argv[2])
case=sys.argv[3]
assert store.case(case)["state"]=="RESOLVED"
print(json.dumps(store.original(case,sys.argv[4])))
"""

LEGACY_REVIEW = """
import json
import sys
import sqlite3
from internal.payrecon.store import Store
from internal.payrecon.workday import read_workday

root, owner, case_id, run_id, proof_id = sys.argv[1:]
store = Store(root, owner)
case = store.case(case_id)
try:
    store.review_recheck(case_id, case['version'], case['recheck']['run'], 'RESOLVED', 'finance', 'rollback drill')
except sqlite3.OperationalError as exc:
    if "no such function: payrecon_writer_v2" not in str(exc):
        raise
else:
    raise AssertionError("Incompatible legacy writer committed a review")
print(json.dumps({
    'blocked': True,
    'state': store.case(case_id)['state'],
    'original': store.original(case_id, proof_id),
    'waiting': len(read_workday(store, run_id)['waiting_details']),
}))
"""


def legacy(root, code, *args):
    return json.loads(subprocess.check_output([sys.executable,"-B","-c",code,*map(str,args)],cwd=root,
                      env={**os.environ,"PYTHONPATH":str(root/"api")},encoding="utf8",timeout=35))


def backup(operation, source, destination):
    return json.loads(subprocess.check_output(
        [sys.executable, "-B", str(BACKUP), operation, str(source), str(destination)],
        encoding="utf8", timeout=35,
    ))


def open_backup_copy(directory, source):
    directory.mkdir(exist_ok=False)
    copy2(source, Store.account_path(directory, OWNER))
    return Store(directory, OWNER)


def match_claims(store, case_id):
    with store.connect() as db:
        return [tuple(row) for row in db.execute(
            """SELECT channel,currency,record_key,group_key FROM case_match_claims
               WHERE case_id=? ORDER BY record_key""", (case_id,),
        )]


def exercise_calendar_rollback(store, legacy_root, out, historical):
    scope, observed, sources, supplement = sample_calendar_workday()
    files = []
    for source, name, raw, first, last in sources:
        imported = store.ingest(source, name, raw, coverage=[{**scope, "from": first, "to": last}])
        files.append(f"{source}:{imported['file']}")
    original_run = run_workday(store, observed, scope, files)["run"]
    waiting = read_workday(store, original_run)["waiting_details"]
    assert len(waiting) == 1
    due, = recheck_due(store, datetime.fromisoformat(waiting[0]["due_at"]))
    assert due["recheck"]["outcome"] == "MISSING"
    case_id = due["case_id"]

    day = "2026-11-10"
    imported = store.ingest("bank", "calendar-supplement.csv", supplement,
                            coverage=[{**scope, "from": day, "to": day}])
    matched = run_workday(store, None, {}, [f"bank:{imported['file']}"], case_id)
    assert matched["recheck"]["outcome"] == "MATCHED"
    reference = next(item["id"] for item in matched["recheck"]["evidence"] if item["kind"] == "deposit")
    proof = store.original(case_id, reference)

    before_review = out / "before-review"
    backup("backup", store.path, before_review)
    old_copy = open_backup_copy(out / "old-app-copy", before_review / "ledger.sqlite3")
    old_result = legacy(legacy_root, LEGACY_REVIEW, old_copy.path.parent, OWNER, case_id, original_run, reference)
    assert old_result["blocked"] and old_result["original"] == proof
    assert old_copy.case(case_id) == store.case(case_id)
    assert read_workday(old_copy, original_run) == read_workday(store, original_run)
    old_claims = match_claims(old_copy, case_id)
    assert old_claims == match_claims(store, case_id) == []
    # Continue on the very same copy that rejected the old writer.
    store = old_copy

    store.review_recheck(case_id, store.case(case_id)["version"], matched["run"],
                         "RESOLVED", "finance", "reviewed the original bank and payout receipts")
    state = store.case(case_id)
    assert state["state"] == "RESOLVED"
    board = read_workday(store, original_run)
    assert not board["waiting_details"]
    claims = match_claims(store, case_id)
    assert [row[2] for row in claims] == ["deposit/PR-CAL-BANK", "payout/PR-CAL-PAYOUT"]
    assert legacy(legacy_root, VERIFY, store.path.parent, OWNER, historical["case"], historical["proof"]) == historical["original"]

    after_review = out / "after-review"
    backup("backup", store.path, after_review)
    restore = backup("restore", after_review, out / "restored")
    restored = open_backup_copy(out / "restored-app-copy", out / "restored" / "ledger.sqlite3")
    assert restored.case(case_id) == state
    assert restored.original(case_id, reference) == proof
    assert read_workday(restored, original_run) == board
    assert match_claims(restored, case_id) == claims
    assert restored.original(historical["case"], historical["proof"]) == historical["original"]

    return {
        "legacy_reader_preserves_receipt": old_result["original"] == proof,
        "legacy_writer_blocked": old_result["blocked"],
        "state_after_rejected_write": old_result["state"],
        "claims_after_rejected_write": len(old_claims),
        "current_claims_after_close": len(claims),
        "legacy_waiting_after_rejected_write": old_result["waiting"],
        "current_waiting_after_close": len(board["waiting_details"]),
        "restored_state_audit_claims_and_receipts": "PASS",
        "restored_ledger": restore["verified"],
        "sqlite_restore_seconds": restore["restore_seconds"],
        "calendar_receipt_sha256": proof["sha256"],
        "calendar_receipt_csv_row": proof["row"],
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    original=args.legacy.resolve(strict=True)
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    before=legacy(original,BUILD,out,OWNER)
    store=Store(out,OWNER)
    assert store.case(before["case"])["state"]=="RESOLVED"
    assert store.original(before["case"],before["proof"])==before["original"]
    assert legacy(original,VERIFY,out,OWNER,before["case"],before["proof"])==before["original"]
    result={"schema_expansion":"PASS","old_reader":"PASS","case":before["case"],"run":before["run"],
            "file_sha256":before["original"]["sha256"],"csv_row":before["original"]["row"],
            "calendar_rollback":exercise_calendar_rollback(store,original,out,before)}
    (out/"schema-smoke.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    print(json.dumps(result))


if __name__=="__main__":
    main()
