"""Independent oracle for the offline evidence adjudicator; never supplied to investigation."""
import csv
import hashlib
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from internal.payrecon.fixtures import sample, AS_OF
from internal.payrecon.investigate import investigate
from internal.payrecon.knowledge import documents
from internal.payrecon.reconcile import reconcile
from internal.payrecon.store import Store
from evaluate import ROOTS, SEED, OUT


def main():
    files,gold,_,scope=sample(SEED,170)
    originals={}
    for raw in files.values():
        name=hashlib.sha256(raw).hexdigest()
        for line,row in enumerate(csv.DictReader(io.StringIO(raw.decode())),2):
            originals[name,line]=row
    with TemporaryDirectory() as tmp:
        store=Store(tmp,"offline")
        for source,raw in files.items():
            store.ingest(source,source,raw)
        store.run(reconcile,AS_OF,scope)
        expected={(g["reference"],g["type"]):g for g in gold}
        cases=[store.case(c["id"]) for c in store.board()["cases"]]
        def measure(case):
            detail=case["detail"]
            truth=expected.get((detail["reference"],detail["type"]))
            report=investigate(store,case,knowledge=lambda _,v:[dict(id=k,text=t) for k,version,t in documents() if v==version])
            cited=[(h,e) for h in report["hypotheses"] if h["status"]=="SUPPORTED" for e in h["evidence_ids"]]
            resolved=0
            semantic=0
            for hypothesis,ref in cited:
                item=report["evidence"][ref]
                if "file" in item:
                    row=originals.get((item["file"],item["row"]),{})
                    resolved+=int(row.get("kind","")+"/"+row.get("id","")==item["document_id"])
                    # Case IDs encode the independent synthetic family; a neighbour with
                    # identical currency and amount cannot justify an unrelated case.
                    family=detail["reference"][1:].split("-")[0]
                    semantic+=int(family in row.get("id",""))
                elif ref=="SCOPE":
                    resolved+=int(bool(item["ranges"]))
                    semantic+=int(any(x["channel"]==detail["channel"] and x["currency"]==detail["currency"] for x in item["ranges"]))
                elif ref.startswith("RULE/"):
                    resolved+=int(bool(item["text"]))
                    semantic+=int(item["document_id"]==detail["rule"])
            root=ROOTS.get(truth["type"],"review") if truth else None
            return dict(case=detail["reference"],category=detail["type"],gold=root,prediction=report["root_cause"],
                        exact=report["root_cause"]==root,cited=len(cited),resolved=resolved,in_scope=semantic,
                        amount_exact=bool(truth and (truth["expected"],truth["actual"])==(report["calculation"]["expected"],report["calculation"]["actual"])),
                        abstained=report["root_cause"]=="review",replanned=len(report["followups"]))
        start=perf_counter()
        results=list(map(measure,cases))
        elapsed=perf_counter()-start
        with ThreadPoolExecutor(4) as pool:
            start=perf_counter()
            parallel=list(pool.map(measure,cases))
            duration=perf_counter()-start
        assert parallel==results
    (OUT/"offline-cases.json").write_text(json.dumps(dict(cases=results,workers_1_seconds=elapsed,workers_4_seconds=duration),indent=2),encoding="utf8")


if __name__=="__main__":
    main()
