from internal.core.research.engine import research
from internal.core.research.memory import Memory

def test_readonly_pipeline_joins_a_dependency_and_reuses_memory(tmp_path):
    memory = Memory(tmp_path / "test.db", "owner", "app", True)
    memory.preference("concise")
    events = []
    def ask(role, schema, data):
        events.append((role, data))
        if role == "planner":
            return {"tasks": [{"id": "a", "query": "budget"}, {"id": "b", "query": "policy", "needs": ["a"]}]}
        if role == "researcher":
            return {"query": data["query"]}
        if role == "critic":
            return {"findings": []}
        return {"claims": [{"text": "Budget is 40.", "support": [{"id": "E1", "quote": "Budget is 40."}]}]}
    def search(q):
        return [dict(dataset_id="k", document_id=q, segment_id=q, text="Budget is 40.")]
    result = research("compare budget documents", ask, search, memory)
    assert result["status"] == "supported"
    assert result["claims"][0]["id"] == "C1"
    assert len(result["evidence"]) == 2
    assert any(role == "researcher" and item["prior_evidence"] for role, item in events)
    assert any(role == "analyst" and item["memory"][0]["value"] == "concise" for role, item in events)
    assert any(row["value"] == "verified" for row in memory.recall("budget", 200))
    baseline = research("budget", ask, search, memory, single=True)
    assert baseline["status"] == "supported"

def test_fake_id_and_no_results_never_become_supported(tmp_path):
    memory = Memory(tmp_path / "test.db", "owner", "app", False)
    def ask(*_):
        return {"query": "no records"}
    result = research("empty", ask, lambda _: [], memory)
    assert result["execution"]["status"] == "incomplete"
    assert result["claims"][0]["status"] == "INSUFFICIENT"

