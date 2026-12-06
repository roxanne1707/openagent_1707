import pytest
from internal.core.research.planning import Plan, Task, run_plan


def test_cycle_rejected():
    with pytest.raises(ValueError):
        Plan(tasks=[Task(id="a", query="a", needs=["b"]), Task(id="b", query="b", needs=["a"])])


def test_repair_preserves_success():
    calls = []
    def execute(task, parents):
        calls.append(task.query)
        return [] if task.query == "bad" else [task.query]
    plan = Plan(tasks=[Task(id="a", query="ok"), Task(id="b", query="bad", needs=["a"])])
    state = run_plan(plan, execute, lambda task, reason: "new keywords")
    assert state["status"] == "completed"
    assert calls == ["ok", "bad", "new keywords"]
    assert state["replans"] == 1


def test_empty_results_cannot_spin():
    state = run_plan(Plan(tasks=[Task(id="a", query="empty")]), lambda *_: [], lambda *_: "empty")
    assert state["status"] == "incomplete"
    assert state["calls"] == 1

