"""Upgrade a generated, resolved legacy workday and check old-reader compatibility."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from internal.payrecon.store import Store

OWNER = "synthetic-legacy-owner"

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


def legacy(root, code, *args):
    return json.loads(subprocess.check_output([sys.executable,"-B","-c",code,*map(str,args)],cwd=root,
                      env={**os.environ,"PYTHONPATH":str(root/"api")},encoding="utf8",timeout=35))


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
            "file_sha256":before["original"]["sha256"],"csv_row":before["original"]["row"]}
    (out/"schema-smoke.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    print(json.dumps(result))


if __name__=="__main__":
    main()
