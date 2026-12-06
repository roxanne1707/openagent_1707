from internal.payrecon.fixtures import AS_OF,sample
from internal.payrecon.domain import parse
from internal.payrecon.reconcile import reconcile

def test_fixture_amounts_and_links():
    files, labels, links, coverage = sample()
    rows = [row for source,data in files.items() for row in parse(source,data)[1]]
    result = reconcile(rows, AS_OF, coverage)
    fields = ["reference","type","expected","actual"]
    def canonical(cases):
        return {tuple(c[k] for k in fields) for c in cases}
    assert canonical(result["cases"]) == canonical(labels)
    assert len(result["waiting"]) == 2
    assert {(m["left"][2], r[2]) for m in result["matches"] if m["stage"]=="payment" for r in m["right"]} == set(links)
    partial = reconcile(rows,AS_OF,[])
    assert not any(c["sufficient"] for c in partial["cases"] if c["type"]=="BANK_MISSING")
