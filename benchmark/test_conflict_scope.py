from internal.core.research.evidence import registry, verify

def test_different_products_are_not_a_verified_numeric_contradiction():
    rows = registry([dict(dataset_id="kb", document_id=k, segment_id=k, text=v) for k,v in
                     [("a","Core retains data for 7 days."),("b","Plus retains data for 30 days.")]])
    claim = verify(rows["E1"]["text"], [{"id":"E1","quote":rows["E1"]["text"]}],
                   [{"id":"E2","quote":rows["E2"]["text"]}], rows, unresolved=True)
    assert claim["status"] == "INSUFFICIENT"
    assert not claim["counter"]

