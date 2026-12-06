from internal.core.research.evidence import registry, verify


def test_fabricated_quotes_and_ids_rejected():
    reg = registry([dict(segment_id="s",document_id="d",dataset_id="k",text="Budget is 40.")])
    for key, quote in [("fake","Budget is 40."),("E1","Budget is 90.")]:
        claim = verify("Budget is 90.", [dict(id=key, quote=quote)], [], reg)
        assert claim["status"] == "INSUFFICIENT"


def test_two_sided_evidence():
    reg = registry([dict(segment_id="a",document_id="d",dataset_id="k",text="Limit is 40."),
                    dict(segment_id="b",document_id="e",dataset_id="k",text="Limit is 50.")])
    claim = verify("Limit is 40.", [dict(id="E1",quote="Limit is 40.")],
                   [dict(id="E2",quote="Limit is 50.")], reg)
    assert claim["status"] == "CONTRADICTED"

