import pytest
from internal.core.research.extractive import sentences, make_draft

def test_sentence_selection_has_exact_reference_or_abstains():
    rows = sentences({"E1":{"text":"One fact. Another fact."},"E2":{"text":"两个版本。另一条记录。"}})
    assert make_draft([1,1],rows)["claims"] == [{"text":"Another fact.","support":[{"id":"E1","quote":"Another fact."}]}]
    assert make_draft([],rows)["claims"][0]["support"] == []
    with pytest.raises(ValueError):
        make_draft([-1],rows)

