import json, sys, time
import requests
from pathlib import Path
root=Path(__file__).resolve().parents[1]
demo=json.loads((root/"api/tmp/pro-demo.json").read_text(encoding="utf-8"))
s=requests.Session()
base="http://127.0.0.1:5001"
auth=s.post(base+"/auth/password-login",json={k:demo[k] for k in ("email","password")}).json()
s.headers["Authorization"]="Bearer "+auth["data"]["access_token"]
path=base+"/apps/"+demo["app_id"]
def ask(question, single):
    start=time.perf_counter()
    reply=s.post(path+"/research",json={"query":question,"single":single}, timeout=600).json()
    assert reply["code"]=="success", reply["message"]
    data=reply["data"]
    return {"query":question,"single":single,"seconds":round(time.perf_counter()-start,2), **data}
cases=["Compare the audit retention periods of Aster Core and Aster Plus. Cite the exact sentences.",
       "Compare the build concurrency limits for Aster Core and Aster Plus. Cite the exact sentences.",
       "What does the Aster Core handbook say about the price per workspace?"]
target=root/"benchmark/results/local-research-final.json"
records=json.loads(target.read_text(encoding="utf-8")) if target.exists() else []
for q in cases:
    for single in (True,False):
        if any(r["query"]==q and r["single"]==single for r in records): continue
        result=ask(q,single)
        records.append(result)
        target.write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding="utf-8")
        print(single,result["status"],len(result["evidence"]),[(x["role"],x["ok"],x["tokens"]) for x in result["model_calls"]],flush=True)

