import json
from pathlib import Path

import pytest

from internal.core.research.completeness import requirements, validate
from internal.core.research.evidence import registry, verify

QUESTION = "Compare the audit retention periods of Aster Core and Aster Plus."
CORE = "Aster Core retains audit logs for 7 days."
PLUS = "Aster Plus retains audit logs for 30 days."


def passage(text):
    return dict(text=text, dataset_id="fixture", document_id=text, segment_id=text)


@pytest.mark.parametrize("texts,initial,expected,searches", [
    ([CORE, PLUS], [CORE, PLUS], ["covered", "covered"], 0),
    ([CORE, PLUS], [PLUS], ["covered", "covered"], 0),
    ([PLUS], [PLUS], ["missing", "covered"], 1),
    ([CORE, CORE.replace("7", "90"), PLUS], [CORE, PLUS], ["conflict", "covered"], 0),
    ([], [], ["missing", "missing"], 2),
])
def test_comparison(texts, initial, expected, searches):
    evidence = registry(map(passage, texts))
    claims = [verify(text, [dict(id=key, quote=text)], [], evidence)
              for text in initial for key, row in evidence.items() if row["text"] == text]
    queries = []
    def search(q):
        queries.append(q)
        return []
    result = validate(QUESTION, claims, evidence, search)
    assert [i["status"] for i in result["items"]] == expected
    assert len(queries) == searches
    if searches == 1:
        assert queries == ["Aster Core audit retention"]
    if "conflict" in expected:
        assert not any(c["text"] == CORE and c["status"] == "SUPPORTED" for c in claims)


def test_replay_real_omission():
    records = json.loads((Path(__file__).parent / "results/local-research-advanced.json").read_text(encoding="utf8"))
    for record in records:
        claims = record["claims"]
        assert not any(c["text"] == CORE for c in claims)
        audit = validate(QUESTION, claims, record["evidence"], lambda _: pytest.fail("unexpected search"))
        restored = next(c for c in claims if c["text"] == CORE)
        assert restored["status"] == "SUPPORTED" and audit["extra_model_tokens"] == 0
        ref = restored["support"][0]
        assert ref["quote"] in record["evidence"][ref["id"]]["text"]


def test_budget_and_search_merge():
    evidence = registry([passage(PLUS)])
    claims = []
    result = validate(QUESTION, claims, evidence, lambda _: [passage(CORE)])
    assert result["extra_search_calls"] == 1 and evidence["E1"]["text"] == PLUS
    assert all(i["status"] == "covered" for i in result["items"])
    limited = validate(QUESTION, [], {}, lambda _: pytest.fail("budget"), token_budget=0)
    assert limited["rounds"] == limited["text_tokens"] == 0


def test_chinese_question_and_search_failure():
    question = "比较Aster Core与Aster Plus的审计日志保留期限"
    assert requirements(question) == [("Aster Core", "audit retention"), ("Aster Plus", "audit retention")]
    def unavailable(_):
        raise TimeoutError
    audit = validate(question, [], {}, unavailable)
    assert all("search_failed:TimeoutError" in item["trace"] for item in audit["items"])
    assert audit["extra_search_calls"] == 2 and audit["rounds"] == 1


def test_conflict_invalidates_paraphrase_with_disputed_citation():
    sources = registry(map(passage, [CORE, CORE.replace("7", "90"), PLUS]))
    claims = [verify("Seven days for the basic tier.", [dict(id="E1", quote=CORE)], [], sources)]
    result = validate(QUESTION, claims, sources, lambda _: [])
    assert result["items"][0]["status"] == "conflict"
    assert all(c["text"] != "Seven days for the basic tier." for c in claims)
