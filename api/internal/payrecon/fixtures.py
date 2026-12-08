"""Seeded synthetic merchant. Gold labels are emitted separately from source CSVs."""
import csv
import io
import random
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from .domain import HEADER

SCENARIOS = ["normal","split","adjustment","fee","refund","duplicate","partial","amount","bank","reference","payout","delay","cross_day","missing","ambiguous","fx","compound"]
AS_OF = "2026-06-10T18:00:00+00:00"


def sample(seed=47, count=39):
    rng = random.Random(seed)
    files = {k:io.StringIO(newline="") for k in ("merchant","channel","bank")}
    writers = {k:csv.DictWriter(v, fieldnames=HEADER) for k,v in files.items()}
    for w in writers.values():
        w.writeheader()
    labels, pairs = [], []
    for i in range(count):
        scenario = SCENARIOS[i%len(SCENARIOS)]
        ch = ["JadePay","CedarPay"][i%2]
        base = f"{rng.getrandbits(56):014x}"
        order, txn, batch, payout = [k+base for k in ("O","T","B","P")]
        date = "2026-06-10T17:45:00+00:00" if scenario=="cross_day" else "2026-06-01T08:00:00+00:00"
        amount = rng.randrange(2000,95000)
        def emit(source,kind,key,n,**extra):
            fields = dict(kind=kind,id=key,channel=ch,currency="USD",amount=format(Decimal(n)/100,".2f"),time=date,**extra)
            writers[source].writerow(fields)
        def expect(ref,category,expected,actual):
            labels.append(dict(reference=ref,type=category,expected=expected,actual=actual))
        emit("merchant","order",order,amount,order=order)
        emit("merchant","payment",txn,amount,order=order,transaction=txn,state="captured")
        if scenario=="missing":
            expect(txn,"MISSING_TRANSACTION",amount,None)
            continue
        if scenario=="cross_day":
            continue
        captured = amount
        if scenario=="amount":
            captured += 17
            expect(txn,"AMOUNT_MISMATCH",amount,captured)
        if scenario=="partial":
            captured = amount//2
            expect(txn,"PARTIAL_CAPTURE",amount,captured)
        if scenario=="duplicate":
            captured *= 2
            expect(txn,"DUPLICATE_TRANSACTION",amount,captured)
        parts = [captured]
        if scenario in {"split","duplicate"}:
            parts = [captured//2,captured-captured//2]
        if scenario=="fx":
            converted=2*amount
            expect("L"+base+"-0","FX_MISMATCH",converted,converted+9)
        for j,value in enumerate(parts):
            key=f"L{base}-{j}"
            emit("channel","charge",key,value,order=order,transaction=txn,batch=batch,state="partial_capture" if scenario=="partial" else "captured",
                 **(dict(settle_currency="EUR",fx_rate="2",settled_gross=format(Decimal(converted+9)/100,".2f")) if scenario=="fx" else {}))
            pairs.append((txn,key))
        if scenario=="fx":
            # FX fixture's payout is in settlement currency; amount is independently derived.
            for kind,key,ref in [("batch",batch,dict(payout=payout)),("payout",payout,dict(batch=batch)),("deposit","D"+base,dict(payout=payout))]:
                writers["bank" if kind=="deposit" else "channel"].writerow(dict(kind=kind,id=key,channel=ch,currency="EUR",time=date,amount=format(Decimal(converted+9)/100,".2f"),**ref))
            continue
        # Independent fixture oracle; production fee_minor is never called.
        fee = -int((Decimal(captured)*Decimal("0.02" if ch=="JadePay" else "0.01" if captured>=100000 else "0.015")).quantize(Decimal(1),rounding=ROUND_HALF_UP))
        paidfee = fee - (3 if scenario in {"fee","compound"} else 0)
        if scenario in {"fee","compound"}:
            expect(txn,"FEE_MISMATCH",fee,paidfee)
        emit("channel","fee","F"+base,paidfee,transaction=txn,batch=batch)
        if scenario=="refund":
            emit("merchant","refund","R"+base,-500,transaction=txn)
            expect(txn,"REFUND_MISMATCH",-500,0)
        adj = 37 if scenario=="adjustment" else 0
        if adj:
            emit("channel","adjustment","A"+base,adj,batch=batch)
        total = captured+paidfee+adj
        emit("channel","batch",batch,total,payout=payout)
        if scenario=="delay":
            expect(batch,"SETTLEMENT_DELAY",total,None)
            continue
        paid = total + int(scenario=="payout")*11
        if scenario=="payout":
            expect(payout,"PAYOUT_MISMATCH",total,paid)
        emit("channel","payout",payout,paid,batch=batch)
        if scenario in {"bank","compound"}:
            expect(payout,"BANK_MISSING",paid,None)
        else:
            ref=payout
            if scenario=="ambiguous":
                ref=ref[-5:]
                emit("bank","deposit","X"+base,paid,payout=ref+"X")
                expect(payout,"AMBIGUOUS_MATCH",paid,None)
            if scenario=="reference":
                ref=ref[-6:]
                expect(payout,"UNMATCHED_REFERENCE",paid,None)
            emit("bank","deposit","D"+base,paid,payout=ref)
    coverage=[dict(source=s,channel=c,currency="USD",**{"from":"2026-06-01","to":"2026-06-10"})
              for s in writers for c in ("JadePay","CedarPay")]
    return {k:v.getvalue().encode() for k,v in files.items()}, labels, pairs, coverage

def sample_workday():
    """A stable demo with a gap, an overdue payout and a payout inside its bank window."""
    scope={"channel":"JadePay","currency":"USD","from":"2026-06-07","to":"2026-06-09"}
    def rows(items):
        buf=io.StringIO(newline="")
        writer=csv.DictWriter(buf,fieldnames=HEADER)
        writer.writeheader()
        for item in items:
            writer.writerow({"channel":"JadePay","currency":"USD",**item})
        return buf.getvalue().encode("utf8")

    # Prefixes differ from the original synthetic benchmark records.
    sources=[
        ("merchant","workday-merchant.csv",rows([
            dict(kind="order",id="PR-WD-ORDER",amount="400",time="2026-06-07T08:00:00+08:00"),
        ]),"2026-06-07","2026-06-09"),
        ("channel","workday-channel.csv",rows([
            dict(kind="payout",id="PR-WD-LATE",amount="400",time="2026-06-07T09:00:00+08:00"),
            dict(kind="payout",id="PR-WD-WAIT",amount="600",time="2026-06-09T19:00:00+08:00"),
            dict(kind="payout",id="PR-WD-REVIEW",amount="900",time="2026-06-09T07:00:00+08:00"),
        ]),"2026-06-07","2026-06-10"),
        ("bank","workday-bank-0607.csv",rows([]),"2026-06-07","2026-06-07"),
        ("bank","workday-bank-0609.csv",rows([
            dict(kind="deposit",id="PR-WD-OTHER",amount="125",time="2026-06-09T15:00:00+08:00"),
        ]),"2026-06-09","2026-06-10"),
    ]
    supplement=rows([
        dict(kind="deposit",id="PR-WD-FOUND",amount="400",time="2026-06-08T08:55:00+08:00",payout="PR-WD-LATE"),
    ])
    return scope,"2026-06-10T04:00:00+00:00",sources,supplement

def sample_followup():
    """Two payout rows share the bank's batch identifier. Their individual amounts do not match the credit."""
    scope={"channel":"JadePay","currency":"USD","from":"2026-06-07","to":"2026-06-09"}

    def rows(items):
        buf=io.StringIO(newline="")
        writer=csv.DictWriter(buf,fieldnames=HEADER)
        writer.writeheader()
        for kind,key,amount,stamp in items:
            writer.writerow({"kind":kind,"id":key,"amount":amount,"time":stamp,"channel":"JadePay",
                             "currency":"USD","batch":"PR-P2-0610"})
        return buf.getvalue().encode("utf8")

    sources=[
        ("merchant","followup-merchant.csv",rows([
            ("order","PR-P2-ORDER","400","2026-06-07T08:30:00+08:00"),
        ]),"2026-06-07","2026-06-10"),
        ("channel","followup-payout.csv",rows([
            ("payout","PR-P2-PAYOUT-A","400","2026-06-07T09:00:00+08:00"),
            ("payout","PR-P2-PAYOUT-B","600","2026-06-07T09:15:00+08:00"),
        ]),"2026-06-07","2026-06-10"),
        ("bank","followup-bank.csv",rows([
            ("deposit","PR-P2-BANK-7K3","1000","2026-06-08T14:00:00+08:00"),
        ]),"2026-06-07","2026-06-10"),
    ]
    return scope,"2026-06-10T04:00:00+00:00",sources,b""


def sample_split_deposits():
    """Three synthetic workday cases in non-overlapping bank search windows."""
    first,last = "2026-06-02","2026-06-26"
    scope = {"channel":"JadePay","currency":"USD","from":first,"to":last}
    rows = {"merchant":[],"channel":[],"bank":[]}
    for label,payout_day,deposit_day in (("UNIQUE",first,"2026-06-03"),
                                         ("AMBIGUOUS","2026-06-12","2026-06-13"),
                                         ("OWNERSHIP","2026-06-22","2026-06-23")):
        payout = "PR-SPLIT-"+label
        rows["merchant"].append(dict(kind="order",id=payout+"-ORDER",amount="1000",time=payout_day+"T08:00:00+08:00"))
        rows["channel"].append(dict(kind="payout",id=payout,amount="1000",time=payout_day+"T09:00:00+08:00"))
        rows["bank"].extend([
            dict(kind="deposit",id=payout+"-600",amount="600",time=deposit_day+"T09:00:00+08:00"),
            dict(kind="deposit",id=payout+"-400",amount="400",time=deposit_day+"T09:30:00+08:00"),
        ])

    rows["bank"].append(dict(kind="deposit",id="PR-SPLIT-AMBIGUOUS-ALT",amount="400",time="2026-06-13T10:00:00+08:00"))
    rows["channel"].append(dict(kind="payout",id="PR-SPLIT-OTHER",amount="400",time="2026-06-22T09:15:00+08:00"))
    rows["bank"].append(dict(kind="deposit",id="PR-SPLIT-OWNERSHIP-USED",amount="400",time="2026-06-23T10:00:00+08:00",
                            payout="PR-SPLIT-OTHER"))

    sources = []
    for source,records in rows.items():
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer,fieldnames=HEADER)
        writer.writeheader()
        writer.writerows({"channel":scope["channel"],"currency":scope["currency"],**row} for row in records)
        sources.append((source,"split-"+source+".csv",buffer.getvalue().encode("utf8"),first,last))
    return scope,"2026-06-26T04:00:00+00:00",sources,b""


def sample_calendar_workday():
    from .settlement_calendar import PROFILE

    scope = {"channel":"CedarPay","currency":"USD","from":"2026-11-06","to":"2026-11-10",
             "calendar_profile":PROFILE}

    def rows(*items):
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer,fieldnames=HEADER)
        writer.writeheader()
        writer.writerows({"channel":"CedarPay","currency":"USD",**row} for row in items)
        return buffer.getvalue().encode("utf8")

    friday = "2026-11-06T10:00:00+00:00"
    sources = [
        ("merchant","calendar-merchant.csv",rows(dict(kind="order",id="PR-CAL-ORDER",amount="400",time=friday)),
         "2026-11-06","2026-11-10"),
        ("channel","calendar-channel.csv",rows(dict(kind="payout",id="PR-CAL-PAYOUT",amount="400",time=friday)),
         "2026-11-06","2026-11-10"),
        ("bank","calendar-bank-1106-1109.csv",rows(),"2026-11-06","2026-11-09"),
    ]
    supplemental = rows(dict(kind="deposit",id="PR-CAL-BANK",amount="400",
                             time="2026-11-10T11:45:00+00:00",payout="PR-CAL-PAYOUT"))
    return scope,"2026-11-09T13:00:00+00:00",sources,supplemental
