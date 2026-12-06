"""Adapt complete records from bounded RecBench CSV byte prefixes. CC BY 4.0, End Close."""
import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from internal.payrecon.domain import HEADER, SCALES, parse
from internal.payrecon.reconcile import reconcile

REV = "8cf65de21434a480cb3a499e3c39246c9e8b744a"
BASE = "https://huggingface.co/datasets/end-close/recbench/resolve/" + REV + "/small/csv/"
TABLES = ("ledger", "settlement_lines", "payouts", "bank_statements", "truth_ledger_processor", "truth_line_payout", "truth_payout_bank", "labels_ledger")
ROOT = Path(__file__).resolve().parents[2]


def amount(n, currency):
    return format(Decimal(n).scaleb(-SCALES[currency]), "f")


def adapt(raw):
    buffers = defaultdict(lambda: defaultdict(list))
    omitted = Counter()
    def put(tenant, source, kind, key, channel, curr, n, stamp, **kwargs):
        buffers[tenant][source].append(dict(kind=kind,id=key,channel=channel,currency=curr,amount=amount(n,curr),time=stamp,**kwargs))
    for r in raw["ledger"]:
        kind = {"charge":"payment","refund":"refund"}.get(r["type"])
        if not kind:
            omitted["ledger:"+r["type"]] += 1
            continue
        n = int(r["amount_minor"])
        put(r["entity_id"],"merchant",kind,r["txn_id"],r["processor"],r["currency"],-abs(n) if kind=="refund" else n,r["created_at"],
            transaction=r["processor_ref"],order=r["order_id"],state=r["status"])
    for r in raw["settlement_lines"]:
        if r["line_type"]!="capture":
            omitted["line:"+r["line_type"]]+=1
            continue
        base=(r["entity_id"],"channel")
        curr,target=r["gross_currency"],r["settle_currency"]
        attrs=dict(order=r["merchant_ref"],transaction=r["processor_txn_ref"],batch=r["payout_id"])
        stamp=r["sales_date"]+"T00:00:00+00:00"
        extra={}
        if curr!=target:
            if not r["fx_rate"]:
                omitted["fx_without_rate"]+=1
                continue
            extra=dict(settle_currency=target,fx_rate=r["fx_rate"],settled_gross=amount(int(r["net_amount_minor"])+int(r["fee_amount_minor"]),target))
        put(*base,"charge",r["line_id"],r["processor"],curr,r["gross_amount_minor"],stamp,**attrs,**extra)
        put(*base,"fee","fee-"+r["line_id"],r["processor"],target,-int(r["fee_amount_minor"]),stamp,**attrs)
    refs=defaultdict(list)
    for r in raw["payouts"]:
        refs[r["payout_ref"]].append(r)
        put(r["entity_id"],"channel","payout",r["payout_id"],r["processor"],r["settle_currency"],r["amount_minor"],r["sales_date"]+"T00:00:00+00:00",batch=r["payout_id"])
    for r in raw["bank_statements"]:
        tokens=re.findall(r"[\w-]+",r["reference"])
        candidates=[p for token in set(tokens) for p in refs.get(token,[]) if r["currency"]==p["settle_currency"] and r["bank_account"]=="OPS-"+p["processor"].upper()+"-"+r["currency"]]
        if len(candidates)!=1 or r["direction"]!="credit":
            omitted["bank_unassigned"]+=1
            continue
        p=candidates[0]
        put(p["entity_id"],"bank","deposit",r["stmt_line_id"],p["processor"],r["currency"],r["amount_minor"],r["value_date"]+"T00:00:00+00:00",payout=p["payout_id"])
    return buffers,omitted


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--fetch",action="store_true")
    args=parser.parse_args()
    folder=ROOT/"api/tmp/recbench"
    folder.mkdir(parents=True,exist_ok=True)
    raw,hashes={},{}
    for t in TABLES:
        path=folder/(t+".csv")
        if args.fetch:
            import requests
            with requests.get(BASE+path.name,headers={"Range":"bytes=0-16383"},stream=True,timeout=30) as response:
                response.raise_for_status()
                data=response.raw.read(16384)
            path.write_bytes(data)
        data=path.read_bytes()
        hashes[t]=hashlib.sha256(data).hexdigest()
        raw[t]=list(csv.DictReader(io.StringIO(data[:data.rfind(b"\n")+1].decode("utf-8"))))
    tenants,omitted=adapt(raw)
    predicted=defaultdict(set)
    eligible=defaultdict(set)
    for sources in tenants.values():
        records=[]
        for source,items in sources.items():
            buf=io.StringIO()
            writer=csv.DictWriter(buf,fieldnames=HEADER)
            writer.writeheader()
            writer.writerows(items)
            records.extend(parse(source,buf.getvalue().encode())[1])
        by=defaultdict(set)
        for r in records:
            by[r.kind].add(r.id)
        result=reconcile(records,"2027-01-01T00:00:00+00:00",[])
        for m in result["matches"]:
            predicted[m["stage"]].update((m["left"][2],v[2]) for v in m["right"])
        for r in records:
            if r.kind=="charge" and r.batch in by["payout"]:
                predicted["line"].add((r.id,r.batch))
        for stage,table,k1,k2,a,b in [("payment","truth_ledger_processor","txn_id","line_id","payment","charge"),
            ("line","truth_line_payout","line_id","payout_id","charge","payout"),("bank","truth_payout_bank","payout_id","stmt_line_id","payout","deposit")]:
            eligible[stage].update((r[k1],r[k2]) for r in raw[table] if r[k1] in by[a] and r[k2] in by[b])
    metrics={}
    for stage,gold in eligible.items():
        pred=predicted[stage]
        metrics[stage]=dict(observed_gold=len(gold),recovered=len(gold&pred),predicted=len(pred),outside_observed_gold=len(pred-gold))
    output=dict(revision=REV,bytes_per_table=16384,sha256=hashes,complete_rows={k:len(v) for k,v in raw.items()},merchants=len(tenants),excluded=dict(omitted),intersection=metrics)
    (ROOT/"benchmark/payrecon/results/recbench.json").write_text(json.dumps(output,indent=2),encoding="utf8")
    print(metrics)


if __name__=="__main__":
    main()
