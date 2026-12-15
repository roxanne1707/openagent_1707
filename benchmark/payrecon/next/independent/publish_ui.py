"""Publish compact observed values only. The SPA never bundles ledgers or traces."""
import argparse
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
TARGET = BASE.parents[3]/"ui/src/views/pages/payrecon-independent.json"
LABEL = {"B0":"旧版动态","B1":"基础查账","B2":"固定查账","B3":"全动态","B4":"混合路由"}


def snapshot():
    results = BASE/"extended/results"
    measured = json.loads((results/"summary.json").read_bytes())["results"]
    safety = json.loads((results/"safety.json").read_bytes())
    fields = ("cases","passed_every_repeat","wrong_confirmation_runs","hit_receipts","required_receipts",
              "case_p50_ms","case_p95_ms","tokens","model_calls","by_family")
    rows = [dict(id=k,label=label,**{f:measured[k][f] for f in fields}) for k,label in LABEL.items()]
    focused = BASE/"challenge/results"
    comparison = json.loads((focused/"summary.json").read_bytes())["results"]
    repeats = json.loads((focused/"x75.json").read_bytes())
    targeted = [dict(label=LABEL[k],**{f:comparison[k][f] for f in fields}) for k in ("B2","B4")]
    return dict(arms=rows,targeted=targeted,regression=dict(cases=len(repeats),passed=sum(
                r["grade"]["strict"] for r in repeats)),safety=dict(passed=safety["passed"],cases=safety["cases"]),
                source=json.loads((results/"run.json").read_bytes())["sources"]["current"]["commit"][:7])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    data=snapshot()
    if parser.parse_args().check:
        if data != json.loads(TARGET.read_bytes()):
            raise SystemExit("Regenerate the PayRecon report with publish_ui.py")
    else:
        TARGET.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf8",newline="\n")
