"""Rebuild paired scores from frozen observations, rejecting missing or duplicate trials."""
import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from extended.generate import freeze
from run import HERE, schedule, sha, study, summarize, write_json
from score import aggregate, grade


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(folder, results):
    protocol, cases, expected = study(folder)
    recorded = json.loads((results/"run.json").read_bytes())
    require(sha((folder/"protocol.json").read_bytes()) == recorded["protocol_sha256"], "protocol changed")
    for name, source in protocol["source"].items():
        require(recorded["sources"][name]["commit"] == source, f"incorrect {name} commit")
    for key, value in protocol["model"].items():
        require(recorded["model"][key] == value, f"model mismatch: {key}")
    require(sha((HERE/"score.py").read_bytes())==recorded["harness"]["score.py"], "judge changed")
    roster = list(schedule(protocol,cases,protocol["arms"]))
    require(roster == json.loads((results/"schedule.json").read_bytes()), "schedule changed")
    with (results/"traces.jsonl").open(encoding="utf8") as stream:
        rows = [json.loads(line) for line in stream]
    for row, entry in zip(rows,roster,strict=True):
        require(all(row[k]==v for k,v in entry.items()), f"unplanned trial at {entry}")
        truth = expected[entry["case"]]
        require(row["family"]==truth["family"], f"incorrect stratum {entry}")
        if row["status"]=="RUN":
            prompts = [t["question"] for t in cases[entry["case"]]["turns"]]
            require([t["question"] for t in row["turns"]]==prompts, f"prompt mismatch {entry}")
        require(grade(row, truth)==row["grade"], f"grade mismatch {entry}")
    require(summarize(rows)==json.loads((results/"summary.json").read_bytes()), "summary mismatch")
    return rows


def metrics(rows):
    if not rows:
        return {}
    summary = aggregate(rows)
    for field in ("by_family","all_repeats","cases","passed_every_repeat"):
        summary.pop(field)
    summary["changed_turns"] = sum(not t["financial_state_preserved"] for r in rows for t in r["turns"])
    summary["routes"] = dict(Counter((t["result"] or {}).get("route","other") for r in rows for t in r["turns"]))
    return summary


def breakdown(rows):
    arms = sorted({r["arm"] for r in rows})
    families = sorted({r["family"] for r in rows})
    details = {}
    failures = []
    for arm in arms:
        group = [r for r in rows if r["arm"]==arm]
        details[arm] = {family: metrics([r for r in group if r["family"]==family]) for family in families}
        details[arm]["single"] = metrics([r for r in group if len(r["grade"]["turns"])==1])
        details[arm]["multi"] = metrics([r for r in group if len(r["grade"]["turns"])>1])
    for line, row in enumerate(rows,1):
        if row["grade"]["strict"]:
            continue
        for index, turn in enumerate(row["grade"]["turns"]):
            if turn["pass"]:
                continue
            trial = row["turns"][index] if row["status"]=="RUN" else {}
            failures.append(dict(case=row["case"],arm=row["arm"],trace_line=line,turn=index+1,
                                 failed=[k for k,ok in turn["checks"].items() if not ok],
                                 state=trial.get("state",row["status"]),issue=(trial.get("result") or {}).get("issue"),
                                 tools=[step["tool"] for step in trial.get("steps",[])],
                                 wrong_confirmation=turn["wrong_confirmation"]))
    return {"strata":details, "failed_turns":failures}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results",type=Path,default=HERE/"extended"/"results")
    parser.add_argument("--write",type=Path,help="New analysis file. Otherwise compare to the archived analysis.")
    args = parser.parse_args()
    frozen = HERE/"extended"/"frozen"
    with TemporaryDirectory() as temp:
        freeze(Path(temp))
        for name in ("inputs.json","gold.json","protocol.json"):
            require(sha((frozen/name).read_bytes())==sha((Path(temp)/name).read_bytes()), f"cannot reproduce {name}")
    first = verify(HERE, HERE/"results")
    second = verify(frozen, args.results)
    analysis = breakdown(second)
    if args.write:
        write_json(args.write, analysis)
    else:
        require(analysis==json.loads((args.results/"analysis.json").read_bytes()),"analysis mismatch")
    print(f"Verified {len(first)} initial trials and {len(second)} extended trials, "
          f"{len(analysis['failed_turns'])} failed turns in extended study")


if __name__=="__main__":
    main()
