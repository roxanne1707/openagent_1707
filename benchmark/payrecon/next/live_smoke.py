"""Run the finance handoff against a dedicated, already-started OpenAgent instance."""

import argparse
import json
from pathlib import Path
from time import perf_counter, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import requests


def authenticate(client, origin, account):
    if not account["email"].endswith(("@example.test","@example.com")):
        raise ValueError("The harness accepts only generated example-domain users")
    response=client.post(origin+"/auth/password-login",json=account,timeout=15)
    login=response.json()
    if login.get("code")!="success" or not login["data"].get("access_token"):
        raise ValueError(f"Synthetic account authentication did not succeed ({response.status_code}, {login.get('code')})")
    client.headers["Authorization"]="Bearer "+login["data"]["access_token"]


def check(origin, account, other, *, ca_bundle=None):
    parsed=urlsplit(origin)
    http_loopback=parsed.scheme=="http" and not parsed.path and ca_bundle is None
    https_proxy=parsed.scheme=="https" and parsed.path=="/api" and ca_bundle is not None
    if parsed.hostname!="127.0.0.1" or not (http_loopback or https_proxy):
        raise ValueError("Use the dedicated loopback test origin")
    timing={}
    prefix=origin+"/payrecon"
    with requests.Session() as client, requests.Session() as separate:
        client.trust_env=separate.trust_env=False
        if ca_bundle is not None:
            client.verify=separate.verify=str(ca_bundle)
        authenticate(client,origin,account)
        authenticate(separate,origin,other)

        def request(name, method, path, **kw):
            mark=perf_counter()
            response=client.request(method,prefix+path,timeout=20,**kw)
            timing[name]=round(1000*(perf_counter()-mark),3)
            payload=response.json()
            assert response.ok and payload["code"]=="success",(name,response.status_code,payload.get("code"))
            return payload["data"]

        demo=request("demo","POST","/demo?workflow=4",json={})
        batch=request("reconcile","POST","/runs",json={key:demo[key] for key in ("as_of","files","workday")})
        workday=request("waiting","GET","/workday?run="+batch["run"])
        expected_due="2026-11-10T12:00:00+00:00"
        assert len(workday["waiting_details"])==1 and workday["waiting_details"][0]["due_at"]==expected_due
        request("sweep","POST","/operations/sweep",json={})
        workday=request("missing","GET","/workday?run="+batch["run"])
        case=next(row for row in workday["cases"] if row["reference"]=="PR-CAL-PAYOUT")
        assert case["bucket"]=="WAITING_FOR_DATA" and case["missing"][0]["from"]=="2026-11-10"
        path="/cases/"+case["id"]
        refused=separate.get(prefix+path,timeout=10).status_code
        assert refused==404
        coverage={"channel":"CedarPay","currency":"USD","from":"2026-11-10","to":"2026-11-10"}
        imported=request("import","POST","/imports",data={"source":"bank","coverage":json.dumps(coverage)},
                         files={"file":("readiness-synthetic.csv",demo["supplement"].encode(),"text/csv")})
        result=request("recheck","POST",path+"/recheck",json={"files":[imported["file_id"]]})
        assert result["case_id"]==case["id"] and result["recheck"]["outcome"]=="MATCHED"
        pending=client.post(prefix+path+"/conversation/turns",
                            json={"query":"复算工单金额","request_id":str(uuid4()),"snapshot":result["run"]},timeout=15).json()
        assert pending["code"]=="success"
        started=perf_counter()
        while perf_counter()-started<45:
            conversation=request("conversation","GET",path+"/conversation")
            turn=next(row for row in conversation["turns"] if row["id"]==pending["data"]["turn_id"])
            if turn["state"] in {"COMPLETE","PARTIAL","FAILED"}:
                break
            sleep(.25)
        assert turn["state"]=="COMPLETE" and turn["result"]["model_calls"]==0
        detail=request("detail","GET",path)
        assert detail["state"]=="WAITING_FOR_DATA"
        evidence=next(row for row in result["recheck"]["evidence"] if row["kind"]=="deposit")
        checked=request("evidence","GET",path+"/evidence/"+evidence["id"])
        assert checked["values"]["id"]=="PR-CAL-BANK" and checked["sha256"]==imported["file"]
        denied=separate.get(prefix+path+"/evidence/"+evidence["id"],timeout=10).status_code
        assert denied==404
        review={"state":"RESOLVED","recheck_run":result["run"],"version":detail["version"],"note":"synthetic evidence verified"}
        closed=request("human_close","POST",path+"/review",json=review)
        assert closed["state"]=="RESOLVED"
        return {"waiting_until":expected_due,"case_id":case["id"],"original_run":batch["run"],
                "recheck":result["run"],"turn_id":pending["data"]["turn_id"],
                "amount_minor":result["recheck"]["matched_amount"],"model_calls":turn["result"]["model_calls"],
                "evidence_id":evidence["id"],"evidence_sha256":checked["sha256"],"evidence_row":checked["row"],
                "cross_account_http":[refused,denied],"final_state":closed["state"],
                "route_ms":timing}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin",required=True)
    parser.add_argument("--accounts",required=True,type=Path)
    parser.add_argument("--out",required=True,type=Path)
    args=parser.parse_args()
    accounts=json.loads(args.accounts.read_text(encoding="utf8"))
    result=check(args.origin,*accounts)
    with args.out.open("x",encoding="utf8") as output:
        json.dump(result,output,indent=2)
    print(json.dumps(result))


if __name__=="__main__":
    main()
