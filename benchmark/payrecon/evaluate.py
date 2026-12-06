"""Run declared synthetic controls. Gold never enters a Store or tool query."""
import argparse
import json
import statistics
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from internal.payrecon.domain import parse
from internal.payrecon.fixtures import AS_OF,sample
from internal.payrecon.investigate import investigate,LocalAdvisor
from internal.payrecon.reconcile import reconcile
from internal.payrecon.store import Store

OUT=Path(__file__).resolve().parent/"results"
ROOTS={"FEE_MISMATCH":"fee_off_schedule","REFUND_MISMATCH":"refund_not_settled","PARTIAL_CAPTURE":"capture_short",
       "AMOUNT_MISMATCH":"capture_variance","BANK_MISSING":"deposit_absent","PAYOUT_MISMATCH":"payout_off_batch",
       "SETTLEMENT_DELAY":"payout_not_issued","MISSING_TRANSACTION":"settlement_absent","FX_MISMATCH":"fx_rounding_variance"}
SEED=18203


def ratio(a,b):
    return a/b if b else None


def score(n,seed,dump=False):
    files,truth,pairs,scope=sample(seed,n)
    start=perf_counter()
    rows=[r for s,data in files.items() for r in parse(s,data)[1]]
    parsed=perf_counter()
    result=reconcile(rows,AS_OF,scope)
    elapsed=perf_counter()-parsed
    actual={(c["reference"],c["type"]):(c["expected"],c["actual"]) for c in result["cases"]}
    gold={(c["reference"],c["type"]):(c["expected"],c["actual"]) for c in truth}
    hit=actual.keys() & gold.keys()
    links={(m["left"][2],r[2]) for m in result["matches"] if m["stage"]=="payment" for r in m["right"]}
    true_links=set(pairs)
    good=len(links & true_links)
    classes=sorted({k[1] for k in gold.keys()|actual.keys()})
    f1={k:2*sum(t==k for _,t in hit)/(sum(t==k for _,t in actual)+sum(t==k for _,t in gold)) for k in classes}
    # Unit is an original synthetic payment; the related payout/batch has the same suffix.
    tx_ids={r.id for r in rows if r.kind=="payment"}
    def payment_suffixes(reference_types):
        return {key[1:].split("-")[0] for key,_ in reference_types}
    gold_tx=payment_suffixes(gold)
    predicted=payment_suffixes(actual)
    if dump:
        for s,b in files.items():
            (OUT/(s+".csv")).write_bytes(b)
        (OUT/"oracle.json").write_text(json.dumps(dict(seed=seed,labels=truth,expected_links=pairs,scope=scope),indent=2),encoding="utf8")
    return dict(seed=seed,payments=n,records=len(rows),gold_cases=len(gold),predicted_cases=len(actual),
                import_seconds=parsed-start,engine_seconds=elapsed,pairs_predicted=len(links),pairs_expected=len(true_links),
                pair_precision=ratio(good,len(links)),pair_recall=ratio(good,len(true_links)),
                exception_recall=ratio(len(hit),len(gold)),amount_exact=ratio(sum(actual[k]==gold[k] for k in hit),len(gold)),
                macro_f1=statistics.mean(f1.values()),per_class_f1=f1,
                false_positive_payments=len(predicted-gold_tx),normal_payments=len(tx_ids)-len(gold_tx),
                model_calls=0,model_tokens=0)


def experiment(store,case,gold,arms,repeats,knowledge):
    rows=[]
    for rep in range(repeats):
        for arm in arms:
            start=perf_counter()
            advisor=LocalAdvisor()
            report=investigate(store,case,advisor=advisor,
                knowledge=knowledge if arm not in {"single","multi","no_rag"} else None,
                dynamic=arm not in {"single","multi","domain_single","domain_multi","no_replan"},
                multi=arm not in {"single","domain_single","no_multi"},memory=arm not in {"single","multi","domain_single","domain_multi","no_memory"},
                evidence_gate=arm not in {"single","multi","domain_single","domain_multi","no_evidence"})
            candidates=[report["root_cause"]]+[h["label"] for h in report["hypotheses"] if h["status"]!="CONTRADICTED"]
            ranked=list(dict.fromkeys(candidates))[:3]
            cited=[e for h in report["hypotheses"] if h["status"]=="SUPPORTED" for e in h["evidence_ids"]]
            required={"BANK_MISSING":{"bank","settlement","calculate_difference"},
                      "FEE_MISMATCH":{"ledger","settlement","calculate_difference"},
                      "UNMATCHED_REFERENCE":{"bank","calculate_difference"}}[case["detail"]["type"]]
            executed={x["query"] for x in report["plan"]["history"] if x["status"]=="completed"}
            if report["followups"]:
                executed.add("settlement")
            calls=advisor.calls
            rows.append(dict(arm=arm,repeat=rep,case=case["detail"]["reference"],gold=gold,
                prediction=report["root_cause"],top1=report["root_cause"]==gold,top3=gold in ranked,ranked=ranked,
                required_tasks=sorted(required),observed_tasks=sorted(executed),complete_tasks=required<=executed,
                calls=len(calls),model_tokens=sum(c["tokens"] for c in calls) if all(c["tokens"] is not None for c in calls) else None,
                seconds=perf_counter()-start,continuations=len(report["followups"]),retries=report["plan"]["replans"],
                completed=report["plan"]["status"]=="completed",tool_calls=report["plan"]["calls"]+len(report["followups"]),
                knowledge_ids=[d["id"] for d in report["knowledge"]],memories=len(report["memory"]),model_trace=calls,
                anchored=all(e in report["evidence"] for e in cited) if cited else None,citations=cited))

    return rows


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true")
    args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    metrics=[score(170,SEED,True),score(10000,62851)]
    (OUT/"business.json").write_text(json.dumps(metrics,indent=2),encoding="utf8")
    print("business",[(x["payments"],x["macro_f1"]) for x in metrics],flush=True)
    if not args.live:
        return
    from app.http.app import app
    from internal.extension.weaviate_extension import weaviate
    from internal.payrecon.knowledge import lookup
    with app.app_context(), TemporaryDirectory() as tmp:
        store=Store(tmp,"evaluation")
        training,_,_,coverage=sample(47,34)
        for source,b in training.items():
            store.ingest(source,"dev.csv",b)
        store.run(reconcile,AS_OF,coverage)
        for category in ("BANK_MISSING","FEE_MISMATCH"):
            for merchant_channel in ("CedarPay","JadePay"):
                candidates=[x for x in store.board()["cases"] if x["type"]==category and x["channel"]==merchant_channel]
                if candidates:
                    key=candidates[0]["id"]
                    store.transition(key,0,"INVESTIGATING","fixture","development only")
                    store.transition(key,1,"PENDING_REVIEW","fixture","synthetic reviewed example")
                    store.transition(key,2,"CONFIRMED","fixture","Verify effective schedule and payout reference with current records.")
        files,truth,_,coverage=sample(SEED,34)
        for s,b in files.items():
            store.ingest(s,"holdout.csv",b)
        store.run(reconcile,AS_OF,coverage)
        outputs=[]
        baseline=[]
        for category in ("BANK_MISSING","FEE_MISMATCH","UNMATCHED_REFERENCE"):
            oracle=next(x for x in truth if x["type"]==category)
            case=store.case(next(c["id"] for c in store.board()["cases"] if c["reference"]==oracle["reference"] and c["type"]==category))
            from internal.payrecon.tools import GROUPS,CaseTools
            from internal.payrecon.adjudication import LABELS
            tools=CaseTools(store,case)
            baseline.append(dict(question=dict(reference=oracle["reference"],type=category,basis=case["detail"]["basis"],
                instruction="Choose exactly one root cause label. Query source records when needed.",allowed=list(LABELS)),
                observations={g:tools.query(g) for g in GROUPS},gold=ROOTS.get(category,"review")))
            (OUT/"baseline-input.json").write_text(json.dumps(baseline,ensure_ascii=False,indent=2),encoding="utf8")
            rows=experiment(store,case,ROOTS.get(category,"review"),
                 ["domain_single","domain_multi","full","no_replan","no_rag","no_multi","no_evidence","no_memory"],
                 2,lambda q,v:lookup(weaviate.client,q,v))
            outputs.extend(rows)
            (OUT/"agent.json").write_text(json.dumps(outputs,indent=2,ensure_ascii=False),encoding="utf8")
            print("finished",category,flush=True)


if __name__=="__main__":
    main()

