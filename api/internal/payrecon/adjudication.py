"""Recompute hypotheses from retrieved business evidence, independently of model votes."""
from decimal import Decimal, ROUND_HALF_UP
from .domain import Entry, SCALES, fee_minor
from .reconcile import rule_for

LABELS={
 "fee_off_schedule":"渠道实记手续费偏离当期费率表",
 "refund_not_settled":"退款在商户和渠道记录中未对齐",
 "capture_short":"部分捕获金额低于商户支付金额",
 "capture_variance":"渠道捕获金额与商户支付金额不一致",
 "deposit_short":"渠道已出款但银行记录金额不一致",
 "payout_off_batch":"渠道实际出款偏离关联批次合计",
 "deposit_absent":"已覆盖银行账期内未见对应入账",
 "payout_not_issued":"已过合成渠道结算截止时间，未见批次出款",
 "settlement_absent":"已覆盖渠道文件中未见匹配分录",
 "ledger_absent":"已覆盖商户记录中未见对应支付",
 "fx_rounding_variance":"实记换汇金额与原币金额乘分录汇率不一致",
 "batch_variance":"签名分录汇总与批次实记金额不一致",
 "review":"归属、覆盖或证据尚待确认",
}


def assess(detail,observations,complete, rule_docs, *, versions=None):
    root=detail["records"][0]
    group={}
    for records in observations.values():
        for r in records:
            group[(r["kind"],r["id"])]=r
    rows=list(group.values())
    def select(*kinds):
        return [r for r in rows if r["kind"] in kinds and r["currency"]==root["currency"]]
    def total(rs):
        return sum(r["amount"] for r in rs)
    rules=rule_for(Entry(**root),versions)
    supported=detail["sufficient"] and complete
    hypotheses=[]
    def check(label,expected,actual,records,why,eligible=True):
        exact=(expected,actual)==(detail["expected"],detail["actual"])
        state="CONTRADICTED" if expected==actual else "UNVERIFIED"
        if expected!=actual and exact and eligible and supported:
            state="SUPPORTED"
        hypotheses.append(dict(label=label,status=state,basis=why,expected=expected,actual=actual,
                               entities=[r["kind"]+"/"+r["id"] for r in records]))
    if root["kind"]=="payment":
        # A batch can contain other merchants' transactions. Only use amounts for this payment.
        related=lambda kinds:[r for r in select(*kinds) if r["transaction"]==root["transaction"] and r["transaction"]]
        charges=related(["charge"])
        if not charges and root["order"]:
            charges=[r for r in select("charge") if r["order"]==root["order"] and not r["transaction"]]
        fees=related(["fee"])
        gross=total(charges)
        if charges and rules:
            check("fee_off_schedule",fee_minor(gross,rules),total(fees),charges+fees,
                  rules["version"],any(x["id"]==rules["version"] for x in rule_docs))
        if charges:
            partial=any(c["state"]=="partial_capture" for c in charges)
            check("capture_short" if partial else "capture_variance",root["amount"],gross,[root,*charges],
                  "商户金额与关联捕获分录")
        elif detail["type"]=="MISSING_TRANSACTION":
            check("settlement_absent",root["amount"],None,[root],"精确标识和覆盖范围复核")
        for left,right in [("refund","refund_line"),("chargeback","chargeback_line")]:
            a,b=related([left]),related([right])
            if a or b:
                check("refund_not_settled",total(a),total(b),a+b,"同笔交易的扣款合计")
    elif root["kind"]=="payout":
        banks=[b for b in select("deposit") if b["payout"]==root["id"]]
        batches=[b for b in select("batch") if b["payout"]==root["id"] or b["id"]==root["batch"]]
        if batches:
            check("payout_off_batch",total(batches),root["amount"],[root,*batches],"关联批次复算")
        if banks:
            check("deposit_short",root["amount"],total(banks),[root,*banks],"银行参考号精确匹配")
        else:
            check("deposit_absent",root["amount"],None,[root,*batches],"复核出款、上游结算与银行覆盖",bool(batches))
    elif root["kind"]=="batch":
        if detail["type"]=="SETTLEMENT_DELAY":
            check("payout_not_issued",root["amount"],None,[root],"规则截止时间与覆盖范围",bool(rules))
        else:
            lines=[r for r in rows if r["batch"]==root["id"] and r["kind"] in {"charge","fee","refund_line","adjustment","chargeback_line"}]
            gross=sum(r["settled_gross"] if r.get("settled_gross") is not None else r["amount"] for r in lines)
            check("batch_variance",gross,root["amount"],[root,*lines],"按签名分录复算")
    elif root["kind"]=="charge" and root.get("fx_rate"):
        amount=Decimal(root["amount"]).scaleb(-SCALES[root["currency"]])*Decimal(root["fx_rate"])
        expected=int(amount.scaleb(SCALES[root["settle_currency"]]).quantize(Decimal(1),rounding=ROUND_HALF_UP))
        check("fx_rounding_variance",expected,root["settled_gross"],[root],"原币最小单位 → 主单位 × 汇率 → 结算币种最小单位")
    elif root["kind"]=="charge":
        check("ledger_absent",None,root["amount"],[root],"商户已声明覆盖区间")
    winners=[h for h in hypotheses if h["status"]=="SUPPORTED"]
    label=winners[0]["label"] if len(winners)==1 else "review"
    return label,hypotheses
