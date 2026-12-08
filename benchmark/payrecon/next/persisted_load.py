"""Measure an authenticated synthetic HTTP import and persisted reconciliation."""

from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

import requests

from internal.payrecon.fixtures import AS_OF, sample
from live_smoke import authenticate


def measure(api, account):
    results=[]
    with requests.Session() as client:
        client.trust_env=False
        authenticate(client,api,account)
        base=api+"/payrecon"

        def data(response):
            payload=response.json()
            if not response.ok or payload["code"]!="success":
                raise RuntimeError(f"Load sample returned HTTP {response.status_code} and {payload['code']}")
            return payload["data"]

        for payments,seed in ((1000,7915),(10000,62851)):
            files,gold,_,coverage=sample(seed,payments)
            receipts=[]
            clock=perf_counter()
            for source,raw in files.items():
                receipts.append(data(client.post(base+"/imports",data={"source":source},
                                                 files={"file":(source+".csv",raw,"text/csv")},timeout=90)))
            import_s=perf_counter()-clock
            clock=perf_counter()
            run=data(client.post(base+"/runs",json={"as_of":AS_OF,"coverage":coverage,
                                                   "files":[file["file"] for file in receipts]},timeout=90))
            recon_s=perf_counter()-clock
            assert run["payments"]==payments
            assert run["records"]==sum(file["inserted"] for file in receipts)
            board=data(client.get(base+"/board",params={"run":run["run"]},timeout=15))
            case=board["cases"][0]["id"]
            result={"payments":payments,"records":run["records"],"case_count":run["case_count"],
                    "gold_cases":len({(row["reference"],row["type"]) for row in gold}),
                    "bytes":sum(map(len,files.values())),"http_import_seconds":round(import_s,4),
                    "http_reconcile_seconds":round(recon_s,4)}
            for workers in (1,4):
                paths=[f"/cases/{case}","/operations",f"/board?run={run['run']}"]*6

                def fetch(path):
                    with requests.Session() as worker:
                        worker.trust_env=False
                        worker.headers.update(client.headers)
                        started=perf_counter()
                        data(worker.get(base+path,timeout=12))
                        return 1000*(perf_counter()-started)

                with ThreadPoolExecutor(max_workers=workers) as pool:
                    times=sorted(pool.map(fetch,paths))
                result[f"mixed_read_workers_{workers}"]={"requests":len(times),"failures":0,
                                                        "p95_ms":round(times[-1],3)}
            results.append(result)
    return {"repeats_per_size":1,"import_scope":"HTTP, CSV parse, validation and SQLite durable writes",
            "reconcile_scope":"HTTP, engine, snapshots and cases committed before response",
            "capacity_claim":False,"runs":results}
