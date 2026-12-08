"""Deterministic reconciliation over immutable imports, at a specified observation time."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from .domain import SCALES, fee_minor
from .settlement_calendar import settlement_due

# Synthetic merchant agreements, deliberately versioned. Never real processor terms.
RULES = [
    dict(channel="JadePay", since="2020-01-01", until="2026-07-01", version="jade-v1", rate="0.020",
         days=1, cutoff=20, tz="Asia/Shanghai", end="17:00"),
    dict(channel="JadePay", since="2026-07-01", until="2100-01-01", version="jade-v2", rate="0.025",
         days=1, cutoff=20, tz="Asia/Shanghai", end="17:00"),
    dict(channel="CedarPay", since="2020-01-01", until="2100-01-01", version="cedar-v1", rate="0.015",
         minimum=1, tiers=[(100000,"0.010")], days=2, cutoff=18, tz="UTC", end="18:00"),
]


def rule_for(entry, versions=None):
    for rule in RULES if versions is None else versions:
        if rule["channel"] != entry.channel:
            continue
        local = datetime.fromisoformat(entry.time).astimezone(ZoneInfo(rule["tz"]))
        if rule["since"] <= local.date().isoformat() < rule["until"]:
            return rule
    return None


def deadline(entry, rule):
    zone = ZoneInfo(rule["tz"])
    local = datetime.fromisoformat(entry.time).astimezone(zone)
    due = local.date() + timedelta(days=rule["days"] + int(local.hour >= rule["cutoff"]))
    return datetime.combine(due,time.fromisoformat(rule["end"]),zone)


def reconcile(entries, as_of, coverage, *, include_waiting_details=False, calendar=None):
    stamp = datetime.fromisoformat(as_of)
    if stamp.utcoffset() is None:
        raise ValueError("观察时间必须含时区")
    coverage = coverage or []
    for scope in coverage:
        start, end = date.fromisoformat(scope["from"]), date.fromisoformat(scope["to"])
        if start > end or scope["source"] not in {"bank","channel","merchant"}:
            raise ValueError("无效覆盖范围")
    def covered(row, source, last):
        return any(c["source"] == source and c["channel"] == row.channel and c["currency"] == row.currency
                   and c["from"] <= row.business_date and c["to"] >= last.isoformat() for c in coverage)

    rows = [r for r in entries if datetime.fromisoformat(r.time) <= stamp]
    by = defaultdict(list)
    for r in rows:
        by[r.channel,r.currency,r.kind,"amount",r.amount].append(r)
        for field in ("transaction","batch","payout","order","id"):
            value = getattr(r,field)
            if value:
                curr = r.settle_currency if field=="batch" and r.settle_currency else r.currency
                by[r.channel,curr,r.kind,field,value].append(r)
    def get(row, kinds, field, value):
        return [e for kind in kinds for e in by[row.channel,row.currency,kind,field,value]]
    def add(row, category, records, expected, actual, basis, certain=True, rule=None):
        cases.append(dict(type=category,channel=row.channel,currency=row.currency,reference=row.id,
                          date=row.business_date,expected=expected,actual=actual,
                          difference=None if actual is None or expected is None else actual-expected,
                          basis=basis, sufficient=certain,rule=rule["version"] if rule else None,
                          records=[r.dict() for r in dict.fromkeys([row,*records])]))
    cases, matches, waiting = [], [], []
    waiting_details = []
    def active_rule(row):
        return rule_for(row,calendar["rules"] if calendar else None)

    def settlement_deadline(row, rule):
        if not rule:
            return None
        return settlement_due(row,rule,calendar) if calendar else deadline(row,rule)

    def defer(row, due):
        waiting.append(row.id)
        if include_waiting_details:
            waiting_details.append(dict(reference=row.id,channel=row.channel,currency=row.currency,
                                         date=row.business_date,kind=row.kind,due_at=due.isoformat()))
    def link(stage, left, rights, basis):
        matches.append(dict(stage=stage,left=[left.channel,left.kind,left.id],
                            right=[[r.channel,r.kind,r.id] for r in rights],basis=basis))
    # Resolve only bank-declared bundles. Non-unique membership is a review case.
    import json
    bundles = defaultdict(list)
    for deposit in (r for r in rows if r.kind=="deposit" and r.payout.startswith("[")):
        try:
            refs=json.loads(deposit.payout)
        except ValueError as exc:
            raise ValueError("银行合并出款引用必须为 JSON 字符串数组") from exc
        if not isinstance(refs,list) or not 2<=len(refs)<=100 or not all(isinstance(x,str) and x for x in refs) or len(set(refs))!=len(refs):
            raise ValueError("合并出款引用无效")
        targets=[r for ref in refs for r in get(deposit,["payout"],"id",ref)]
        for ref in refs:
            bundles[deposit.channel,deposit.currency,ref].append((deposit,targets,len(refs)))
    assigned = set()
    for c in (r for r in rows if r.fx_rate):
        exact = Decimal(c.amount).scaleb(-SCALES[c.currency])*Decimal(c.fx_rate)
        expected = int(exact.scaleb(SCALES[c.settle_currency]).quantize(Decimal(1),rounding=ROUND_HALF_UP))
        if expected != c.settled_gross:
            add(c,"FX_MISMATCH",[],expected,c.settled_gross,"原币金额 × 分录汇率，按目标币种半入舍入")
            cases[-1]["currency"]=c.settle_currency
    for p in (e for e in rows if e.kind=="payment"):
        rule = active_rule(p)
        charges = get(p,["charge"],"transaction",p.transaction)
        basis = "channel_transaction_id"
        peers = get(p,["payment"],"transaction",p.transaction)
        if not charges and p.order:
            charges = [c for c in get(p,["charge"],"order",p.order) if not c.transaction or not p.transaction]
            basis = "merchant_order_id"
            peers = get(p,["payment"],"order",p.order)
        if len(peers)>1 and charges:
            add(p,"AMBIGUOUS_MATCH",charges,None,None,"同一关联键对应多个支付",False)
            continue
        if not charges:
            # Only records with matching amount are weak candidates. Never auto-link.
            candidates = by.get((p.channel,p.currency,"charge","amount",p.amount),[])
            candidates = [c for c in candidates if not (c.transaction and get(c,["payment"],"transaction",c.transaction)) and abs((datetime.fromisoformat(c.time)-datetime.fromisoformat(p.time)).total_seconds()) <= 86400]
            if candidates:
                add(p,"AMBIGUOUS_MATCH" if len(candidates)>1 else "UNMATCHED_REFERENCE",candidates,p.amount,None,"金额与时间仅构成候选",False)
            elif (due:=settlement_deadline(p,rule)) and stamp < due:
                defer(p,due)
            else:
                add(p,"MISSING_TRANSACTION",[],p.amount,None,"渠道范围内未找到支付对应分录",
                    covered(p,"channel",stamp.date()) and (not calendar or due is not None),rule)
            continue
        link("payment",p,charges,basis)
        assigned.update(charges)
        captured = sum(r.amount for r in charges)
        if captured != p.amount:
            category = "AMOUNT_MISMATCH"
            if len(charges)>1 and all(c.amount==p.amount for c in charges):
                category = "DUPLICATE_TRANSACTION"
            elif 0 < captured < p.amount and any(c.state=="partial_capture" for c in charges):
                category = "PARTIAL_CAPTURE"
            add(p,category,charges,p.amount,captured,basis,category!="DUPLICATE_TRANSACTION",rule)
        refunds = get(p,["refund","chargeback"],"transaction",p.transaction)
        deductions = get(p,["refund_line","chargeback_line"],"transaction",p.transaction)
        for a,b in [("refund","refund_line"),("chargeback","chargeback_line")]:
            left = [r for r in refunds if r.kind==a]
            right = [r for r in deductions if r.kind==b]
            value, observed = sum(r.amount for r in left), sum(r.amount for r in right)
            if value != observed:
                add(p,"REFUND_MISMATCH",left+right,value,observed,a, bool(left and right) or covered(p,"channel",stamp.date()) and covered(p,"merchant",stamp.date()),rule)
        fees = get(p,["fee"],"transaction",p.transaction)
        if rule and not any(c.fx_rate for c in charges):
            expected = fee_minor(captured,rule)
            actual = sum(f.amount for f in fees)
            if expected != actual:
                add(p,"FEE_MISMATCH",charges+fees,expected,actual,"按规则版本核对手续费",bool(fees) or covered(p,"channel",stamp.date()),rule)
    for c in (r for r in rows if r.kind=="charge" and r not in assigned):
        if not get(c,["payment"],"transaction",c.transaction) and not get(c,["payment"],"order",c.order):
            add(c,"MISSING_TRANSACTION",[],None,c.amount,"商户侧尚未匹配",covered(c,"merchant",stamp.date()))
    for batch in (r for r in rows if r.kind=="batch"):
        lines = get(batch,["charge","fee","refund_line","chargeback_line","adjustment"],"batch",batch.id)
        value = sum(r.settled_gross if r.settled_gross is not None else r.amount for r in lines)
        link("batch",batch,lines,"settlement_batch_id")
        if value != batch.amount:
            add(batch,"AMOUNT_MISMATCH",lines,value,batch.amount,"有符号结算分录汇总",covered(batch,"channel",stamp.date()))
        payouts = get(batch,["payout"],"id",batch.payout) if batch.payout else get(batch,["payout"],"batch",batch.id)
        if not payouts:
            rule=active_rule(batch)
            due=settlement_deadline(batch,rule)
            if due and stamp < due:
                defer(batch,due)
            else:
                add(batch,"SETTLEMENT_DELAY",lines,batch.amount,None,"结算批次尚未关联出款",bool(due) and covered(batch,"channel",stamp.date()),rule)
    for p in (r for r in rows if r.kind=="payout"):
        batches = get(p,["batch"],"payout",p.id) or get(p,["batch"],"id",p.batch)
        if batches:
            link("payout",p,batches,"payout_id / batch_id")
            value = sum(b.amount for b in batches)
            if value != p.amount:
                add(p,"PAYOUT_MISMATCH",batches,value,p.amount,"批次合计与出款金额")
        banks = get(p,["deposit"],"payout",p.id)
        combined=bundles.get((p.channel,p.currency,p.id),[])
        if combined:
            d,targets,count=combined[0]
            unique=not banks and len(combined)==1 and len(targets)==count and all(
                len(bundles[t.channel,t.currency,t.id])==1 and not get(t,["deposit"],"payout",t.id) for t in targets)
            if not unique:
                add(p,"AMBIGUOUS_MATCH",[item[0] for item in combined]+banks,None,None,"合并引用不完整或重复",False)
            elif p.id==min(t.id for t in targets):
                link("bank_bundle",d,targets,"bank_declared_payout_ids")
                expected=sum(t.amount for t in targets)
                if expected!=d.amount:
                    add(d,"PAYOUT_MISMATCH",targets,expected,d.amount,"多笔渠道出款与银行合并入账")
            continue
        if banks:
            link("bank",p,banks,"payout_reference")
            actual = sum(r.amount for r in banks)
            if actual != p.amount:
                add(p,"PAYOUT_MISMATCH",banks,p.amount,actual,"出款与银行入账")
        else:
            candidates = [r for r in by.get((p.channel,p.currency,"deposit","amount",p.amount),[])
                          if not r.payout.startswith("[") and not get(r,["payout"],"id",r.payout)
                          and abs((datetime.fromisoformat(r.time)-datetime.fromisoformat(p.time)).total_seconds())<=3*86400]
            if candidates:
                add(p,"AMBIGUOUS_MATCH" if len(candidates)>1 else "UNMATCHED_REFERENCE",candidates,p.amount,None,"银行参考号不足",False)
            else:
                add(p,"BANK_MISSING",[],p.amount,None,"银行声明覆盖区间内无精确记录",covered(p,"bank",stamp.date()))
    return dict(as_of=as_of,coverage=coverage,records=len(rows),payments=sum(r.kind=="payment" for r in rows),
                matches=matches,waiting=waiting,cases=cases,
                **({'waiting_details':waiting_details} if include_waiting_details else {}))
