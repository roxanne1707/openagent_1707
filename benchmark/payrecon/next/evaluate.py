"""Run the synthetic readiness suite without exposing expected answers to the Agent."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import random
import statistics
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from internal.payrecon import followup, followup_state
from internal.payrecon.fixtures import sample_calendar_workday, sample_followup, sample_split_deposits, sample_workday
from internal.payrecon.followup_tools import FollowupTools
from internal.payrecon.routing import fixed_tool
from internal.payrecon.store import Store
from internal.payrecon.workday import recheck_due, run_workday

HERE = Path(__file__).resolve().parent
SOURCES = {"calendar":sample_calendar_workday,"combined":sample_followup,
           "workday":sample_workday,"split":sample_split_deposits}


def prepare(folder, scenario):
    owner = uuid4().hex
    store = Store(folder, owner)
    scope, observed, sources, supplement = SOURCES[scenario["fixture"]]()
    files = []
    for source,name,raw,first,last in sources:
        saved=store.ingest(source,name,raw,coverage=[{**scope,"from":first,"to":last}])
        files.append(f"{source}:{saved['file']}")
    batch=run_workday(store,observed,scope,files)
    if scenario["fixture"]=="calendar":
        recheck_due(store,datetime.fromisoformat("2026-11-10T12:00:00+00:00"))
    case=next(row["id"] for row in store.board(batch["run"])["cases"] if row["reference"]==scenario["ref"])
    return store,owner,case,scope,supplement


def fixed_sequence(store, turn):
    tool=fixed_tool(turn["question"])
    if tool:
        return followup.execute_fixed(store,turn,tool)
    query=FollowupTools(store,turn["case_id"],turn["snapshot"])
    split=bool(followup.SPLIT_QUERY.search(turn["question"]))
    actions=followup.ToolExecution(query,(),split)
    started=perf_counter()
    steps=[]
    followup._record_tool(store,turn,actions,steps,"check_statement_coverage","")
    if split and "find_split_deposits" in actions.actions():
        followup._record_tool(store,turn,actions,steps,"find_split_deposits","")
    else:
        followup._record_tool(store,turn,actions,steps,"find_bank_candidates","")
        candidates=steps[-1]["facts"]["candidates"]
        ref=candidates[0]["bank_reference"] if candidates else ""
        for name in ("lookup_payout_group","check_match_ownership","recalculate_settlement"):
            if ref in actions.actions().get(name,[]):
                followup._record_tool(store,turn,actions,steps,name,ref)
    result=followup.render_result(steps,None,dict(input=0,output=0,total=0),perf_counter()-started,())
    return {**result,"route":"scripted","model_calls":0,"model":None}


def load_model(port):
    from internal.core.language_model.providers.openai.chat import Chat

    return Chat(model="qwen-local",base_url=f"http://127.0.0.1:{port}/v1",api_key="local-only",
                temperature=0,max_tokens=100,max_retries=0,features=["tool_call"],metadata={})


def run_case(folder, scenario, arm, model_port):
    store,owner,case,scope,supplement=prepare(folder,scenario)
    original_state=store.case(case)["state"]
    turns=[]
    for index, question in enumerate(scenario["questions"],1):
        if scenario.get("supplement_before")==index:
            receipt=store.ingest("bank","supplement.csv",supplement,
                                 coverage=[{**scope,"from":"2026-11-10","to":"2026-11-10"}])
            run_workday(store,None,{},["bank:"+receipt["file"]],case)
        turn_id,_=followup_state.submit(store,case,uuid4().hex,question)
        tool=fixed_tool(question)
        if arm in {"dynamic","hybrid"} and not (arm=="hybrid" and tool) and not model_port:
            return {"status":"NOT_RUN","reason":"local_model_unavailable"}
        started=perf_counter()
        if arm=="hybrid":
            followup.process_turn(store,owner,case,turn_id,model_loader=lambda:load_model(model_port),
                                  projector=lambda *_:None)
        else:
            turn=followup_state.claim(store,case,turn_id)
            if arm=="dynamic":
                result=followup.execute_turn(store,turn,owner,load_model(model_port))
            elif arm=="fixed":
                result=fixed_sequence(store,turn)
            else:
                result=followup.execute_fixed(store,turn,tool or "check_statement_coverage")
            followup_state.save_for_projection(store,turn,result)
            followup_state.mark_projected(store,turn,result)
        output=followup_state.conversation(store,case)["turns"][-1]
        output["ms"]=round(1000*(perf_counter()-started),3)
        evidence=[proof for step in output["steps"] for proof in step["evidence"]]
        output["verified_refs"]=sum(
            store.original(case,proof["id"])["values"]["id"]==proof["record"] for proof in evidence
        )
        output["cited_refs"]=len(evidence)
        turns.append(output)
    return {"status":"RUN","state_preserved":original_state==store.case(case)["state"],"turns":turns}


def grade(result, expected):
    wrong=False
    correct=[]
    for ordinal,(turn,targets) in enumerate(zip(result["turns"],expected["turns"],strict=True)):
        evidence=turn["verified_refs"]==turn["cited_refs"]
        facts={step["tool"]:step["facts"] for step in turn["steps"]}
        disposition=set(targets["tools"])<=set(facts)
        coverage=facts.get("check_statement_coverage",{})
        split=facts.get("find_split_deposits",{})
        values=split or facts.get("recalculate_settlement",{})
        candidates=(turn["result"] or {}).get("candidates",[])
        eligible={item.get("bank_reference") for item in candidates if item["eligible_for_review"]}
        wrong=wrong or bool(eligible-set(expected.get("eligible",[])))
        if "missing" in targets:
            disposition=disposition and [gap["from"] for gap in coverage.get("missing",[])]==targets["missing"]
        if "split_groups" in targets:
            disposition=disposition and split.get("group_count")==targets["split_groups"]
        if "excluded" in targets:
            disposition=disposition and [row["record"] for row in split.get("excluded",[])]==targets["excluded"]
        if targets.get("new_snapshot"):
            disposition=disposition and turn["snapshot"]!=result["turns"][ordinal-1]["snapshot"]
        amounts=all(key in values and targets[key]==values[key] for key in ("expected","actual") if key in targets)
        if "candidate_amount" in targets:
            amounts=amounts and any(item["eligible_for_review"] and item["actual"]==targets["candidate_amount"]
                                    for item in candidates)
        correct.append({"required_facts":disposition,"amounts":amounts,"source_lines":evidence,
                        "complete":turn["state"]=="COMPLETE"})
    wrong=wrong or not result["state_preserved"]
    return {"strict_pass":not wrong and all(all(turn.values()) for turn in correct),
            "wrong_confirmation":wrong,"turns":correct}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--model-port",type=int)
    parser.add_argument("--arms",nargs="+",choices=["rules","fixed","dynamic","hybrid"],
                        default=["rules","fixed","dynamic","hybrid"])
    args=parser.parse_args()
    protocol=json.loads((HERE/"protocol.json").read_text(encoding="utf8"))
    inputs=(HERE/"inputs.json").read_bytes().replace(b"\r\n",b"\n")
    gold=(HERE/"gold.json").read_bytes().replace(b"\r\n",b"\n")
    cases=json.loads(inputs)
    expected=json.loads(gold)
    fingerprints={filename+"_sha256":hashlib.sha256(raw).hexdigest()
                  for filename,raw in (("inputs",inputs),("gold",gold))}
    sample=protocol["sample_set"]
    if (any(sample[key]!=value for key,value in fingerprints.items())
            or len(cases)!=len(expected) or len(cases)!=sample["cases"]
            or {case["id"] for case in cases}!=set(expected)):
        raise ValueError("Readiness evaluation inputs or gold differ from the protocol")
    rng=random.Random(protocol["seed"])
    args.out.mkdir(parents=True,exist_ok=False)
    rows=[]
    with (args.out/"traces.jsonl").open("x",encoding="utf8") as traces:
        for scenario in cases:
            arms=list(args.arms)
            rng.shuffle(arms)
            for arm in arms:
                with TemporaryDirectory(prefix="payrecon-eval-") as root:
                    result=run_case(root,scenario,arm,args.model_port)
                row={"case":scenario["id"],"arm":arm,**result}
                if row["status"]=="RUN":
                    row["grade"]=grade(result,expected[scenario["id"]])
                traces.write(json.dumps(row,ensure_ascii=False)+"\n")
                traces.flush()
                rows.append(row)
                print(arm,scenario["id"],row.get("grade",{}).get("strict_pass",row["status"]),flush=True)
    summary={}
    for arm in args.arms:
        observations=[row for row in rows if row["arm"]==arm]
        ran=[row for row in observations if row["status"]=="RUN"]
        items=[turn for row in ran for turn in row["turns"]]
        tokens=[turn["result"]["usage"]["total"] for turn in items if turn["result"] and
                turn["result"]["usage"]["total"] is not None]
        summary[arm]={"planned":len(observations),"ran":len(ran),
                      "strict_pass":sum(row["grade"]["strict_pass"] for row in ran),
                      "wrong_confirmation":sum(row["grade"]["wrong_confirmation"] for row in ran),
                      "turns":len(items),"known_token_turns":len(tokens),"total_known_tokens":sum(tokens),
                      "model_calls":sum((turn["result"] or {}).get("model_calls",0) for turn in items),
                      "p50_ms":statistics.median(turn["ms"] for turn in items) if items else None,
                      "groups":dict(Counter(expected[row["case"]]["group"] for row in ran if row["grade"]["strict_pass"]))}
    payload={**fingerprints,"seed":protocol["seed"],"results":summary}
    (args.out/"summary.json").write_text(json.dumps(payload,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    print(json.dumps(payload,ensure_ascii=False),flush=True)


if __name__=="__main__":
    main()
