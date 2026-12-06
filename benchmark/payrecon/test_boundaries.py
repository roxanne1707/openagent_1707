import csv
import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from internal.payrecon.domain import HEADER,parse
from internal.payrecon.fixtures import AS_OF,sample
from internal.payrecon.reconcile import reconcile,rule_for
from internal.payrecon.store import Store


def entries(source,rows):
    buf=io.StringIO()
    w=csv.DictWriter(buf,fieldnames=HEADER)
    w.writeheader()
    for item in rows:
        w.writerow(dict(channel="JadePay",currency="USD",time="2026-06-01T15:00:00+00:00",**item))
    return parse(source,buf.getvalue().encode())[1]


def test_explicit_bank_bundle_and_duplicate_membership():
    payouts=entries("channel",[dict(kind="payout",id="p1",amount="1"),dict(kind="payout",id="p2",amount="3")])
    bank=entries("bank",[dict(kind="deposit",id="b",amount="4",payout='["p1","p2"]')])
    result=reconcile(payouts+bank,AS_OF,[])
    assert not result["cases"]
    assert result["matches"][0]["stage"]=="bank_bundle"
    assert len(result["matches"][0]["right"])==2
    result=reconcile(payouts+bank+[replace(bank[0],id="b2")],AS_OF,[])
    assert {c["type"] for c in result["cases"]}=={"AMBIGUOUS_MATCH"}
    assert not result["matches"]


def test_no_double_spend_of_linked_bank_candidate():
    payouts=entries("channel",[dict(kind="payout",id=key,amount="2") for key in ["p1","p2"]])
    bank=entries("bank",[dict(kind="deposit",id="b",amount="2",payout="p2")])
    result=reconcile(payouts+bank,AS_OF,[])
    missing,=result["cases"]
    assert (missing["type"],missing["sufficient"])==("BANK_MISSING",False)


def test_claim_delivery_idempotence_and_historical_rule(tmp_path):
    store=Store(tmp_path,"customer")
    files,_,_,coverage=sample(42,17)
    for source,data in files.items():
        store.ingest(source,source,data)
    run=store.run(reconcile,AS_OF,coverage)["run"]
    key=store.board(run)["cases"][0]["id"]
    store.transition(key,0,"INVESTIGATING","tester","领取")
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(lambda _:store.claim(key,1),range(4)))==1
    row=entries("merchant",[dict(kind="payment",id="p",amount="1")])[0]
    assert rule_for(replace(row,time="2026-06-30T15:59:59+00:00"))["version"]=="jade-v1"
    assert rule_for(replace(row,time="2026-06-30T16:00:00+00:00"))["version"]=="jade-v2"
