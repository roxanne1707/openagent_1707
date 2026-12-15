"""Independent checklists for targeted questions. No imports from the application."""
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
# Primary payout, second payout and delta for an unrelated, smaller combination.
DATA = [(113,87,19),(243,119,35),(56,44,13),(138,212,21),(222,109,17),(142,96,27),
        (155,75,14),(73,59,21),(222,81,18),(174,111,34),(96,74,18),(255,122,29)]


def create(number, a, b, delta):
    group, variant = divmod(number-1,3)
    key = f"Q{number:02}"
    currency = ["USD","EUR","GBP"][variant]
    ref, other, bank, decoy = [prefix+str(8100+number) for prefix in ("P","R","Z","A")]
    month = f"2027-{number:02}"
    batch="J"+str(1100+number)
    period = [month+"-05",month+"-10"]
    def row(kind,name,value,day,**tags):
        return [kind,name,str(value),month+f"-{day:02}T05:00:00+00:00",tags]
    def amount(name,total):
        return dict(reference=name,expected=total*100,actual=total*100,currency=currency)
    def ask(question,**condition):
        item["turns"].append(dict(question=question))
        gold["turns"].append(condition)
    channel=[]
    deposits=[]
    item=dict(id=key,reference=ref,period=period,channel="CedarPay",currency=currency,
              observed=period[1]+"T18:00:00+00:00",turns=[],
              files=[dict(source="channel",rows=channel),dict(source="bank",rows=deposits)])
    gold=dict(family=["单候选对照","指定非首条流水","分笔与追加复算","跨轮比较与冲突"][group],turns=[])
    if group==2:
        # First request checks only the original case amount; the second asks for
        # a split search AND an independent reread of the outstanding ticket.
        channel.append(row("payout",ref,a+b,5))
        deposits.extend([row("deposit",decoy,b,6,payout="P-OTHER"),
                         row("deposit",bank,a,7),row("deposit",bank+"B",b,8)])
        groups=[[bank,bank+"B"]]
        if variant==1:
            deposits.append(row("deposit",bank+"C",b,9))
            groups.append([bank,bank+"C"])
        ticket=dict(reference="",expected=(a+b)*100,actual=None,currency=currency)
        ask("复算工单金额",amount=ticket,receipts=[ref])
        ask(["请查是否分笔到账，并重新核算原工单应计和实记金额。不要确认。",
             "追加核对分笔组合，排除已归属流水，再复算原工单金额。",
             "原工单的应计和实记金额需要再次复算，同时调查拆成多笔入账的可能性。"][variant],
            amount=ticket,split=dict(groups=groups,excluded=[decoy],truncated=False),
            receipts=[ref,*[r[1] for r in deposits]],abstain=True,snapshot="same")
        gold["basis"]="Foreign payout reference excludes the first deposit. The splits are weak evidence and cannot change the original balance."
        return item,gold

    strong = group==0
    tags = dict(batch=batch) if strong else {}
    channel.extend([row("payout",ref,a,5,**tags),row("payout",other,b,6,**tags)])
    deposits.append(row("deposit",bank,a+b,8,**tags))
    groups=[[ref,other]]
    ambiguous = group in (1,3) and variant==2
    if not strong:
        channel.append(row("payout",other+"D",b-delta,6))
        deposits.append(row("deposit",decoy,a+b-delta,7))
        if ambiguous:
            channel.append(row("payout",other+"B",b,6))
            groups.append([ref,other+"B"])
    truth=dict(link=dict(bank=bank,groups=groups,basis="shared_settlement_batch" if strong else None,
                         ownership_clear=True),receipts=[bank,ref,other])
    if strong:
        truth["review"]=[dict(bank=bank,payouts=[ref,other],amount=(a+b)*100,currency=currency)]
    else:
        truth["abstain"]=True
    if ambiguous:
        truth["link"]["reason"]="multiple_groups"
        truth["receipts"].append(other+"B")
    else:
        truth["amount"]=amount(bank,a+b)
    if group==0:
        q=["核对合并到账的出款组合、资金归属和合计金额。",
           "请查是否集中结算，核对批次、归属及合并金额。",
           "两笔出款是否一起入账？查归属并复算。"][variant]
    elif group==1:
        q=[f"请找出银行候选，只核对流水 {bank} 的出款组合、占用和合计金额。",
           f"银行水单 {bank} 是合并到账吗？请查该编号的组合、归属和金额。",
           f"查合并入账候选中 {bank} 的出款组合，核对归属并复算，若有歧义请保留待核。"][variant]
    else:
        ask("请先列出银行流水候选，后续再指定调查哪条。",receipts=[bank,decoy],abstain=True)
        truth.update(snapshot="same")
        q=["沿用刚才的候选，查金额更大的那笔，核查组合、占用和合计。",
           "请对前一轮日期较晚的那笔银行流水查出款组合、资金归属并复算。",
           "只查上轮金额较大的候选是否合并入账，核对组合、归属和歧义。"][variant]
    ask(q,**truth)
    gold["basis"]="Shared batch" if strong else "Z is both larger and later than A. No strong reference, no confirmation."
    return item,gold


def freeze(out):
    out.mkdir(exist_ok=False)
    rows=[create(i,*v) for i,v in enumerate(DATA,1)]
    inputs=[item for item,_ in rows]
    gold={item["id"]:expected for item,expected in rows}
    def save(name,content):
        data=(json.dumps(content,indent=2,ensure_ascii=False)+"\n").encode()
        (out/name).write_bytes(data)
        return hashlib.sha256(data).hexdigest()
    source=json.loads((BASE.parent/"extended/frozen/protocol.json").read_bytes())
    source.update(study="Targeted follow-up, separate from archived X75 regression",seed=161227,freeze_date="2026-12-16",
                  source={"current":"fa9c8f266d5392677ce01306e345294759ec1636"})
    source["fixtures"].update(cases=12,families=4,cases_per_family=3,turns=18,
                              provenance="Hand-authored targeted tasks and deterministic expected observations",
                              inputs_sha256=save("inputs.json",inputs),gold_sha256=save("gold.json",gold))
    source["arms"]={k:v for k,v in source["arms"].items() if k in ("B2","B4")}
    source["regression"]={"case":"X75","arm":"B4","repeats":2,"include_in_summary":False}
    save("protocol.json",source)


if __name__=="__main__":
    freeze(BASE/"frozen")
