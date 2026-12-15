"""Run or verify the targeted study. Reuse the independent evaluator without regrading prior cohorts."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

from audit import require, verify
from challenge.generate import freeze
from run import (HERE, REPO, Worker, checked_sources, grade, model_server, schedule, sha,
                 study, summarize, write_json)

BASE = HERE/"challenge"
FROZEN = BASE/"frozen"


def run(args):
    protocol, cases, expected = study(FROZEN)
    _, prior, truth = study(HERE/"extended/frozen")
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    api=(REPO/"api").resolve()
    source=checked_sources(api,protocol["source"]["current"])
    roster=list(schedule(protocol,cases,protocol["arms"]))
    write_json(out/"schedule.json",roster)
    rows=[]
    model=protocol["model"]
    with model_server(args.llama_server.resolve(),args.weights.resolve(),model,out) as (port, config), \
            (out/"worker.log").open("x",encoding="utf8") as log:
        write_json(out/"run.json",dict(started_utc=datetime.now(timezone.utc).isoformat(),
                    python=platform.python_version(), protocol_sha256=sha((FROZEN/"protocol.json").read_bytes()),
                    sources={"current":source},model={**model,**config},
                    harness={name:sha((HERE/name).read_bytes()) for name in (
                        "run.py","challenge_study.py","score.py","worker.py","../evaluate.py")}))
        worker=Worker(api,port,log)
        try:
            with (out/"traces.jsonl").open("x",encoding="utf8",newline="\n") as trace:
                for entry in roster:
                    key=entry["case"]
                    observation=worker.execute({"arm":entry["arm"],"input":cases[key]})
                    row={**entry,"family":expected[key]["family"],**observation,"grade":grade(observation,expected[key])}
                    rows.append(row)
                    print(key,entry["arm"],row["status"],row["grade"]["strict"],flush=True)
                    trace.write(json.dumps(row,ensure_ascii=False)+"\n")
                    trace.flush()
            write_json(out/"summary.json",summarize(rows))
            regression=[]
            for _ in range(protocol["regression"]["repeats"]):
                sample=worker.execute({"arm":"B4","input":prior["X75"]})
                regression.append({**sample,"grade":grade(sample,truth["X75"])})
            write_json(out/"x75.json",regression)
        finally:
            worker.close()


def check(results):
    with TemporaryDirectory() as temp:
        fresh=Path(temp)/"frozen"
        freeze(fresh)
        for name in ("protocol.json","inputs.json","gold.json"):
            require(sha((FROZEN/name).read_bytes())==sha((fresh/name).read_bytes()),name)
    rows=verify(FROZEN,results)
    _, prior, truth = study(HERE/"extended/frozen")
    regression=json.loads((results/"x75.json").read_bytes())
    require(len(regression)==2,"X75 trial count")
    for sample in regression:
        require([t["question"] for t in sample["turns"]]==[q["question"] for q in prior["X75"]["turns"]],"X75 input")
        require(grade(sample,truth["X75"])==sample["grade"],"X75 grading")
    print("Paired trials:",len(rows),"X75 passed:",sum(r["grade"]["strict"] for r in regression))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path)
    parser.add_argument("--llama-server",type=Path)
    parser.add_argument("--weights",type=Path)
    args=parser.parse_args()
    if args.out:
        if not args.llama_server or not args.weights:
            parser.error("Live comparison requires local llama-server and weights")
        run(args)
    check(args.out or BASE/"results")
