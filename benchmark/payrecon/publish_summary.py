"""Publish only aggregate, synthetic benchmark results to the demonstration UI."""
import json
from pathlib import Path
from statistics import mean

base=Path(__file__).resolve().parent
out=base/"results"
rows=json.loads((out/"agent.json").read_text(encoding="utf8"))
if len(rows)!=48:
    raise ValueError("Expected a complete 3 case x 2 repeat x 8 configuration experiment")
business=json.loads((out/"business.json").read_text(encoding="utf8"))
arms=[]
for arm in dict.fromkeys(r["arm"] for r in rows):
    group=[r for r in rows if r["arm"]==arm]
    arms.append(dict(arm=arm,correct=sum(r["top1"] for r in group),runs=len(group),
                     tokens=round(mean(r["model_tokens"] for r in group),1),
                     seconds=round(mean(r["seconds"] for r in group),2)))
target=base.parents[1]/"ui/src/views/pages/payrecon-benchmark.json"
target.write_text(json.dumps(dict(seed=business[-1]["seed"],payments=business[-1]["payments"],
                                 macro_f1=round(business[-1]["macro_f1"],4),arms=arms),indent=2)+"\n",encoding="utf8")
