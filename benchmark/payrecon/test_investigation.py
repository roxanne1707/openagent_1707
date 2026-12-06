import pytest
from internal.payrecon.fixtures import AS_OF,sample
from internal.payrecon.store import Store
from internal.payrecon.reconcile import reconcile
from internal.payrecon.investigate import investigate

def test_scoped_investigation_and_human_review(tmp_path):
    store=Store(tmp_path,"a")
    files,_,_,coverage=sample()
    for name,data in files.items():
        store.ingest(name,name+".csv",data)
    store.run(reconcile,AS_OF,coverage)
    case=store.case(next(c["id"] for c in store.board()["cases"] if c["type"]=="BANK_MISSING"))
    report=investigate(store,case)
    assert report["edges"] and report["followups"] and report["evidence"]
    assert report["calculation"]["actual"] is None
    assert all(e["file"] and e["row"]>=2 for e in report["evidence"].values() if e.get("evidence_type")=="original_record")
    assert report["evidence"]["SCOPE"]["ranges"] and report["lifecycle"]
    store.transition(case["id"],0,"INVESTIGATING","agent","start")
    store.transition(case["id"],1,"PENDING_REVIEW","agent","done",report)
    store.transition(case["id"],2,"CONFIRMED","human","checked bank file")
    with pytest.raises(ValueError):
        store.transition(case["id"],2,"FALSE_POSITIVE","human","stale")
    assert len(store.case(case["id"])["audit"])==4
    with pytest.raises(KeyError):
        Store(tmp_path,"b").case(case["id"])
