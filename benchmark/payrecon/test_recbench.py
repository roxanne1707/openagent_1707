from recbench import adapt


def test_bank_assignment_requires_unique_account_currency_and_reference():
    payout=dict(entity_id="M1",processor="demo",payout_ref="PAY-A",payout_id="P1",amount_minor="123",
                sales_date="2025-01-01",settle_currency="USD")
    bank=dict(stmt_line_id="S1",currency="USD",amount_minor="123",value_date="2025-01-02",
              bank_account="OPS-DEMO-USD",direction="credit",reference="DEMO PAYOUT PAY-A")
    tables=dict(ledger=[],settlement_lines=[],payouts=[payout],bank_statements=[bank,dict(bank,stmt_line_id="S2",reference="PAY")])
    tenants,excluded=adapt(tables)
    assert tenants["M1"]["bank"][0]["amount"]=="1.23"
    assert tenants["M1"]["bank"][0]["payout"]=="P1" and excluded["bank_unassigned"]==1
    tables["payouts"].append(dict(payout,entity_id="M2",payout_id="P2"))
    tenants,excluded=adapt(tables)
    assert excluded["bank_unassigned"]==2 and all("bank" not in sources for sources in tenants.values())
