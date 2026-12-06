"""Strong rule-only comparator. Predict a coarse explanation from the reconciliation ticket."""
import json
from pathlib import Path
from time import perf_counter

OUT=Path(__file__).parent/"results"


def predict(detail):
    if detail["type"]=="BANK_MISSING" and detail["sufficient"]:
        return "deposit_absent"
    if detail["type"]=="FEE_MISMATCH" and detail["rule"] and detail["sufficient"]:
        return "fee_off_schedule"
    return "review"


if __name__=="__main__":
    from internal.payrecon.fixtures import AS_OF,sample
    from internal.payrecon.domain import parse
    from internal.payrecon.reconcile import reconcile
    files,truth,_,scope=sample(18203,34)
    rows=[r for source,b in files.items() for r in parse(source,b)[1]]
    cases={c["reference"]:c for c in reconcile(rows,AS_OF,scope)["cases"]}
    results=[]
    for task in json.loads((OUT/"baseline-input.json").read_text(encoding="utf8")):
        case=cases[task["question"]["reference"]]
        start=perf_counter()
        prediction=predict(case)
        results.append(dict(case=case["reference"],prediction=prediction,correct=prediction==task["gold"],seconds=perf_counter()-start,
                            model_tokens=0,model_calls=0,source_tools=0))
    (OUT/"rule.json").write_text(json.dumps(results,indent=2),encoding="utf8")
