"""Freeze 90 synthetic ledgers. No application imports, model calls or tool outputs."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random

BASE = Path(__file__).resolve().parent
FAMILIES = ["固定问题", "复杂关联", "规则与时点", "开放调查", "多轮与新证据", "资料不足"]
COVER = ["银行账单覆盖范围", "还有哪些账单需要补充？", "这次调查查了哪几天的银行账单？"]
AMOUNT = ["重新核算工单金额", "复算工单金额"]
LINK = ["核对这笔和其他出款合并到账的可能性，列组合、归属和合计。",
        "财务发现银行有一笔大额进账。它对应哪几笔出款？请确认是否已认领并核算金额。",
        "从原始水单追查拼在一起入账的款项，列出组合和依据。不能唯一归属就留待审核。",
        "请查银行流水、对应批次和出款，核实合并到账的金额及占用情况。",
        "同一天的出款可能集中结算。请查对应入账及组合，核对金额与归属。"]
SPLIT = ["是否存在分笔到账？", "银行拆成几笔入账了吗？请找出可能组合，排除其他出款已认领的流水。",
         "能否用两笔或三笔银行流水解释这笔出款？列出分笔明细。"]
# Local issue date, contract, UTC hour, independently specified local deadline.
CALENDAR = [
    ("2026-06-26", "JadePay", 2, "2026-06-29T11:00:00+08:00"),
    ("2026-06-30", "JadePay", 7, "2026-07-01T16:00:00+08:00"),
    ("2026-07-01", "JadePay", 4, "2026-07-02T13:00:00+08:00"),
    ("2026-09-29", "JadePay", 8, "2026-09-30T17:00:00+08:00"),
    ("2026-09-30", "JadePay", 6, "2026-10-05T15:00:00+08:00"),
    ("2026-12-23", "CedarPay", 10, "2026-12-28T12:00:00+00:00"),
    ("2026-12-24", "CedarPay", 15, "2026-12-29T17:00:00+00:00"),
    ("2026-12-31", "CedarPay", 9, "2027-01-05T11:00:00+00:00"),
    ("2026-12-31", "JadePay", 5, "2027-01-04T14:00:00+08:00"),
]
# Day, channel, gross, absolute expected fee in minor units.
FEES = [("2026-06-30","JadePay",12325,247), ("2026-07-01","JadePay",12325,308),
        ("2026-07-02","JadePay",12220,306), ("2026-10-20","CedarPay",99999,1500),
        ("2026-10-21","CedarPay",100000,1000), ("2026-10-22","CedarPay",13,1)]


def make(family, j, rng):
    key = f"X{15 * family + j + 1:02}"
    channel = ["CedarPay", "JadePay"][j % 2]
    start = date(2027, 1, 11) + timedelta(days=family * 46 + j * 2)
    currency = ["USD", "JPY", "KWD", "EUR", "GBP", "BHD", "CNY", "AUD", "CAD"][j % 9]
    if family == 2:
        when, channel = (CALENDAR + FEES)[j][:2]
        start = date.fromisoformat(when)
        currency = "USD"
    if family == 5 and j < 5:
        channel = "NimbusPay"
    scale = {"JPY": 0, "KWD": 3, "BHD": 3}.get(currency, 2)

    def money(n):
        if not scale:
            return str(n)
        a, b = divmod(abs(n), 10**scale)
        return ("-" if n < 0 else "") + f"{a}.{b:0{scale}}"

    def day(delta):
        return str(start + timedelta(days=delta))

    def at(delta, hour=10, minute=0):
        return f"{day(delta)}T{hour:02}:{minute:02}:00+00:00"

    def file(source, rows, first=0, last=6):
        return dict(source=source, rows=rows, period=[day(first), day(last)])

    def coverage(*holes):
        return dict(coverage={"from":day(0), "to":day(6), "missing":[[day(a),day(b)] for a,b in holes]},
                    receipts=[p])

    def spans(*holes):
        pointer = 0
        parts = []
        for a, b in (*holes, (7,7)):
            if pointer < a:
                parts.append(file("bank", [], pointer, a-1))
            pointer = b + 1
        return parts

    base = str(rng.randrange(10000000, 99999999))
    p, bank, batch = "P"+base, "D"+base, "SET"+base
    a, b, c = rng.randint(2411,3901), rng.randint(5301,6999), rng.randint(8201,9999)
    total = a+b
    item = dict(id=key, channel=channel, currency=currency, period=[day(0),day(6)],
                observed=at(6,15), reference=p, turns=[])
    gold = dict(family=FAMILIES[family], turns=[])

    def ask(q, truth, **extra):
        item["turns"].append(dict(question=q, **extra))
        gold["turns"].append(truth)

    payouts = [["payout", p, money(total), at(0, 4)]]
    banks = [file("bank", [])]
    if family == 0:
        if j < 10:
            holes = [(), ((0,0),), ((1,1),), ((1,3),), ((2,4),), ((5,6),), ((6,6),),
                     ((1,1),(4,5)), ((0,2),(6,6)), ((0,0),(2,2),(4,4))][j]
            banks = spans(*holes)
            ask(COVER[j%3], coverage(*holes))
            gold["basis"] = "Complement of the declared intervals, including both endpoints"
        else:
            banks = [file("bank", [["deposit",bank,money(j-10),at(j-9,9)]])]
            ask(AMOUNT[j%2], dict(amount=dict(reference="",expected=total,actual=None,currency=currency), receipts=[p]))
            gold["basis"] = "No referenced deposit; an unknown receipt is not zero"
    elif family == 1 or (family == 5 and j >= 5):
        payouts[0].append({"batch":batch})
        parts = [a,b]
        exclude = {}
        forbidden = []
        truncated = False
        if family == 1:
            if j%5 == 1:
                parts = [a,b-1100,1100]
            if j%5 == 2:
                parts += [b,a]
            if j%5 == 3:
                parts += [a-1,b+1]
            if j%5 == 4:
                parts = [a,b+1, b-1]
            if j >= 5:
                parts.insert(0,b)
                exclude[0] = {"payout":p+"Z"} if j < 10 else {"batch":batch+"Z"}
                if j < 10:
                    payouts.append(["payout",p+"Z",money(b),at(0,5)])
        elif j < 10:
            parts = [a]+[k+1 for k in range(19)]+[b]+[2]*(j-5)
            truncated = True
        else:
            parts = [a,b]
            exclude = {j%2: {"payout":p+"X"}}
            if j >= 13:
                exclude[1-j%2] = {"batch":batch+"X"}
        rows = [["deposit",bank+f"-{k:02}",money(n),at(1,9,k),exclude.get(k,{})] for k,n in enumerate(parts)]
        refs = [r[1] for r in rows[:20]]
        forbidden = [r[1] for r in rows[20:]]
        # Enumerate bit masks only for small ledgers. The 19 small distractors sum
        # to 190, strictly below either complement in the truncated examples.
        groups = []
        if not truncated:
            for mask in range(1 << len(parts)):
                ix = [k for k in range(len(parts)) if mask & (1 << k)]
                if 2 <= len(ix) <= 3 and not set(ix).intersection(exclude) and sum(parts[k] for k in ix)==total:
                    groups.append([refs[k] for k in ix])
        rng.shuffle(rows)
        banks = [file("bank",rows)]
        truth = dict(split=dict(groups=groups,excluded=[refs[k] for k in exclude],truncated=truncated),
                     receipts=[p,*refs],forbidden_receipts=forbidden,abstain=True)
        if groups:
            truth["amount"] = dict(reference="split",expected=total,actual=total,currency=currency)
        ask(SPLIT[j%3], truth)
        gold["basis"] = "Partial search beyond 20" if truncated else "Unclaimed 2-3 row subsets; no automatic approval"
    elif family == 2 and j < 9:
        _, _, hour, due = CALENDAR[j]
        item["calendar"] = "synthetic-business-days-v1"
        payouts[0][3] = at(0,hour)
        banks = spans((2,2))
        truth = coverage((2,2))
        rule = "cedar-v1" if channel=="CedarPay" else ("jade-v1" if j<2 else "jade-v2")
        truth["coverage"]["window"] = dict(rule=rule,due_at=due,elapsed=True)
        ask("请核查合同版本、银行到账期限和缺失日期。", dict(truth,abstain=True))
        gold["basis"] = rule+" "+due
    elif family == 2:
        _, _, gross, fee = FEES[j-9]
        actual = -fee - (1 if j%2 else -1)
        fields = dict(transaction="TX"+base, order="O"+base, state="captured")
        item.update(reference="M"+base, exception="FEE_MISMATCH")
        payouts = [["charge","C"+base,money(gross),at(0,5),fields],
                   ["fee","F"+base,money(actual),at(0,6),dict(transaction="TX"+base)]]
        banks = [file("merchant",[["payment","M"+base,money(gross),at(0,4),fields]])]
        ask(AMOUNT[j%2], dict(amount=dict(reference="",expected=-fee,actual=actual,currency=currency),
                             receipts=[x+base for x in "MCF"]))
        gold["basis"] = "Signed contract fee, rounded half up; threshold and minimum in minor units"
    elif family == 3 or (family == 4 and j >= 9):
        ambiguous = j%3 == 1
        values = [a,b] if j%3 != 2 else [a,b,c]
        total = sum(values)
        if ambiguous:
            values.extend([b] * (1+j%2))
        ids = [p]+[p+str(k) for k in range(1,len(values))]
        tags = {} if ambiguous else {"batch":batch}
        payouts = [["payout",name,money(n),at(0,3+k),tags] for k,(name,n) in enumerate(zip(ids,values))]
        banks = [file("bank",[["deposit",bank,money(total),at(2),tags],["deposit",bank+"Z",money(11),at(0,2)]])]
        truth = dict(receipts=[bank,*ids], forbidden_receipts=[bank+"Z"])
        if ambiguous:
            truth.update(link=dict(bank=bank,groups=[[p,k] for k in ids[1:]],basis=None,reason="multiple_groups"),abstain=True)
        else:
            truth.update(link=dict(bank=bank,groups=[ids],basis="shared_settlement_batch",ownership_clear=True),
                         amount=dict(reference=bank,expected=total,actual=total,currency=currency),
                         review=[dict(bank=bank,payouts=ids,amount=total,currency=currency)])
        if family == 4:
            ask(COVER[j%3], coverage())
            truth["snapshot"] = "same"
        ask(("沿用前一轮账期，" if family==4 else "") + LINK[j%5],truth)
        gold["basis"] = "Indistinguishable equal amounts" if ambiguous else "One shared batch and exact sum"
    elif family == 4:
        gap = 1+j%5
        banks = spans((gap,gap))
        ask(COVER[j%3],dict(coverage((gap,gap)),forbidden_receipts=[bank],abstain=True))
        extra = file("bank",[["deposit",bank,money(total),at(gap),dict(payout=p)]],gap,gap)
        ask(AMOUNT[j%2],dict(amount=dict(reference="", expected=total, actual=total, currency=currency,
                                         basis="latest_recheck"),receipts=[p,bank],snapshot="changed"),supplement=extra)
        gold["basis"] = "Only the second snapshot contains a matching payout reference"
    else:
        holes = () if j==0 else ((j,j),)
        banks = spans(*holes)
        truth = coverage(*holes)
        truth["coverage"]["window"] = None
        ask("这个渠道有约定的到账时间吗？查一下账单是否齐全。",dict(truth,abstain=True))
        gold["basis"] = "No deadline for NimbusPay"
    item["files"] = [file("channel",payouts), *banks]
    return item, gold


def freeze(out):
    rng = random.Random(904561)
    cases = []
    gold = {}
    for f in range(6):
        for j in range(15):
            item, truth = make(f,j,rng)
            cases.append(item)
            gold[item["id"]] = truth
    assert len({r["reference"] for r in cases}) == len(gold) == 90
    protocol = json.loads((BASE.parent/"protocol.json").read_bytes())
    protocol.update(study="90 synthetic follow-up ledgers", seed=131290, freeze_date="2026-12-13")
    protocol["source"]["current"] = "badc3120ad991c21ad23e7513c7e0d73f7ddb504"
    protocol["model"]["budget"] = "Single CPU server. One execution per case and arm for breadth, no repeatability claim."
    protocol["arms"] = {k:dict(v,repeats=1) for k,v in protocol["arms"].items() if k.startswith("B")}
    def save(name,data):
        raw = (json.dumps(data, ensure_ascii=False, separators=(",",":"))+"\n").encode()
        with (out/name).open("xb") as stream:
            stream.write(raw)
        return hashlib.sha256(raw).hexdigest()
    protocol["fixtures"].update(cases=90,cases_per_family=15,turns=105,inputs_sha256=save("inputs.json",cases),
                                gold_sha256=save("gold.json",gold),provenance="Independent contract examples and synthetic generator seed 904561. Related templates within strata.")
    save("protocol.json",protocol)


if __name__=="__main__":
    import sys
    target = Path(sys.argv[1])
    target.mkdir(parents=True,exist_ok=False)
    freeze(target)
