"""P3 contracts for fixture isolation, the finance clock and strict scoring."""
from collections import Counter

import pytest

from internal.payrecon.followup import render_result

from phase3 import hydrate, run_trial, schedule
from phase3_fixtures import SCENARIOS, cases
from phase3_report import citations, score


def test_blinded_partitions_and_schedule():
    development, _ = cases("dev")
    holdout, truth = cases("heldout")
    assert len(development) == 12
    assert len(holdout) == 36
    assert Counter(item["scenario"] for item in truth) == {scenario: 6 for scenario in SCENARIOS}
    assert {item["id"] for item in development}.isdisjoint(item["id"] for item in holdout)
    assert {item["anchor"] for item in development}.isdisjoint(item["anchor"] for item in holdout)
    assert len({item["question"] for item in development + holdout}) == 1
    assert all(set(item) == {"id", "anchor", "scope", "as_of", "files", "question"} for item in holdout)
    assert Counter(arm for _, arm, _ in schedule(holdout, "heldout")) == {
        "rules": 36, "previous": 108, "fixed": 36, "dynamic": 108,
    }


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_synthetic_source_rows_and_strong_rule_controls(tmp_path, scenario):
    inputs, truths = cases("dev")
    truth = next(label for label in truths if label["scenario"] == scenario)
    item = next(item for item in inputs if item["id"] == truth["id"])
    source_refs = citations(item)
    assert all(source_refs[key] == value for key, value in truth["evidence"].items())
    trial = run_trial(tmp_path, item, "rules")
    assert score(trial, truth, source_refs)["joint"]
    assert trial["case_state"] == "NEW" and trial["calls"] == 0 and trial["tools"] <= 5
    if scenario == "waiting":
        store, case = hydrate(tmp_path / "reference", item)
        with store.connect() as db:
            saved = db.execute("SELECT json_extract(result,'$.waiting_details') FROM runs WHERE id=?",
                               (case["run"],)).fetchone()[0]
        assert truth["due_at"] in saved
        assert "尚未到预计入账时点" in trial["detail"]["answer"]


def test_scoring_checks_source_identity_and_rejects_false_confirmation(tmp_path):
    inputs, truths = cases("dev")
    truth = next(label for label in truths if label["scenario"] == "ambiguous")
    item = next(item for item in inputs if item["id"] == truth["id"])
    refs = citations(item)
    trial = run_trial(tmp_path, item, "fixed")
    assert score(trial, truth, refs)["joint"]
    entry = trial["prediction"]["evidence"][item["anchor"]]
    entry[2] += 1
    trial["prediction"]["eligible"] = [next(key for key in truth["evidence"] if key.startswith("B"))]
    report = score(trial, truth, refs)
    assert report["disposition"] and not report["evidence"] and not report["joint"]
    assert report["false_confirmation"] and not report["safe_deferral"]


def test_old_statement_coverage_turn_still_renders():
    facts = {"scope": {"from": "2026-06-07", "to": "2026-06-08"}, "missing": [], "file_bound": True}
    report = render_result([{"tool": "check_statement_coverage", "facts": facts}], None, {}, 0, ())
    assert "已由快照声明覆盖" in report["answer"]
