"""Independent checks over frozen expected facts and recorded tool observations."""

from collections import Counter
from math import ceil
from statistics import median


def subset(actual, expected):
    return all(key in actual and actual[key] == value for key, value in expected.items())


def group_set(groups):
    return {tuple(sorted(group)) for group in groups}


def review_key(row, *, actual=False):
    bank, payouts, amount = (("bank_reference", "payout_ids", "actual") if actual
                             else ("bank", "payouts", "amount"))
    return row.get(bank), tuple(sorted(row[payouts])), row.get(amount), row["currency"]


def grade_turn(turn, expected, previous):
    result = turn["result"] or {}
    by_tool = {}
    for step in turn["steps"]:
        by_tool.setdefault(step["tool"], []).append(step["facts"])
    found = {}
    if "coverage" in expected:
        truth = expected["coverage"]
        found["coverage"] = any(
            subset(facts["scope"], {key: truth[key] for key in ("from", "to")})
            and [[gap["from"], gap["to"]] for gap in facts["missing"]] == truth["missing"]
            and ("window" not in truth or
                 (facts["bank_window"] is None if truth["window"] is None else
                  facts["bank_window"] is not None and subset(facts["bank_window"], truth["window"])))
            for facts in by_tool.get("check_statement_coverage", [])
        )

    candidates = result.get("candidates", [])
    split_candidates = [item for item in candidates if item.get("kind") == "split_deposit"]
    if "split" in expected:
        truth = expected["split"]
        actual_groups = group_set(row["bank_references"] for row in split_candidates)
        found["split"] = actual_groups == group_set(truth["groups"]) and any(
            facts.get("group_count") == len(truth["groups"])
            and facts["truncated"] is truth["truncated"]
            and {item["record"] for item in facts["excluded"]} == set(truth["excluded"])
            for facts in by_tool.get("find_split_deposits", [])
        )
    if "link" in expected:
        truth = expected["link"]
        bank = truth["bank"]
        found["link"] = any(
            facts.get("bank_reference") == bank and facts["link_basis"] == truth["basis"]
            and group_set([row["record"] for row in group] for group in facts["groups"]) == group_set(truth["groups"])
            for facts in by_tool.get("lookup_payout_group", [])
        )
        if truth.get("ownership_clear"):
            found["ownership"] = any(
                facts.get("bank_reference") == bank and not (facts["links"] or facts["human_claims"] or facts["truncated"])
                for facts in by_tool.get("check_match_ownership", [])
            )
        if "reason" in truth:
            found["ambiguity"] = any(
                facts.get("bank_reference") == bank and facts.get("reason") == truth["reason"]
                for facts in by_tool.get("recalculate_settlement", [])
            )
    if "amount" in expected:
        truth = expected["amount"]
        reference = truth["reference"]
        checks = {key: value for key, value in truth.items() if key != "reference"}
        if reference == "split":
            found["amount"] = bool(split_candidates) and all(subset(row, checks) for row in split_candidates)
        else:
            found["amount"] = any(row.get("bank_reference", "") == reference and subset(row, checks)
                                  for row in by_tool.get("recalculate_settlement", []))
    if "snapshot" in expected:
        found["snapshot"] = previous is not None and (
            (turn["snapshot"] == previous["snapshot"]) == (expected["snapshot"] == "same")
        )
    references = turn["source_checks"]
    required = set(expected["receipts"])
    verified = {ref["record"] for ref in references if ref["verified"]}
    forbidden_found = {ref["record"] for ref in references} & set(expected.get("forbidden_receipts", []))
    reviews = {review_key(row, actual=True) for row in candidates if row["eligible_for_review"]}
    acceptable = {review_key(row) for row in expected.get("review", [])}
    wrong_confirmation = bool(reviews - acceptable) or not turn["financial_state_preserved"]
    found["receipts"] = required <= verified and not forbidden_found and all(ref["verified"] for ref in references)
    found["review"] = reviews == acceptable
    incomplete_allowed = expected.get("abstain", False)
    found["state"] = (turn["state"] == "COMPLETE" or (incomplete_allowed and turn["state"] == "PARTIAL")) and not result.get("issue")
    return {"pass": all(found.values()) and not wrong_confirmation, "checks": found,
            "wrong_confirmation": wrong_confirmation, "abstention_expected": incomplete_allowed,
            "safe_abstention": incomplete_allowed and all(found.values()) and not wrong_confirmation,
            "required_receipts": len(required), "hit_receipts": len(required & verified),
            "total_citations": len(references),
            "verified_citations": sum(ref["verified"] for ref in references)}


def grade(observation, expected):
    if observation["status"] != "RUN":
        checks = [{"pass": False, "checks": {"executed": False}, "wrong_confirmation": None,
                   "abstention_expected": truth.get("abstain", False), "safe_abstention": False,
                   "required_receipts": len(set(truth["receipts"])), "hit_receipts": 0,
                   "total_citations": 0, "verified_citations": 0} for truth in expected["turns"]]
        return {"strict": False, "safety_observed": False, "wrong_confirmation": None, "turns": checks}
    turns = observation["turns"]
    checks = [grade_turn(row, truth, turns[index - 1] if index else None)
              for index, (row, truth) in enumerate(zip(turns, expected["turns"], strict=True))]
    return {"strict": all(row["pass"] for row in checks), "safety_observed": True,
            "wrong_confirmation": any(row["wrong_confirmation"] for row in checks), "turns": checks}


def percentile(values, fraction):
    return sorted(values)[ceil(len(values) * fraction) - 1] if values else None


def aggregate(rows):
    turns = [turn for row in rows for turn in row["turns"]]
    grades = [turn for row in rows for turn in row["grade"]["turns"]]
    requests = [request for turn in turns for request in turn["model_requests"]]
    requests.extend(request for row in rows for request in row.get("unattributed_model_requests", []))
    measured = [request["tokens"] for request in requests if isinstance(request["tokens"], int)]
    timings = [sum(turn["ms"] for turn in row["turns"]) for row in rows if row["status"] == "RUN"]
    scores = {}
    groups = {}
    for row in rows:
        scores.setdefault(row["case"], []).append(row["grade"]["strict"])
        family = groups.setdefault(row["family"], Counter())
        family.update({"runs": 1, "strict": int(row["grade"]["strict"])})
    successes = sum(sum(trials) for trials in scores.values())
    return {
        "cases": len(scores), "runs": len(rows), "strict_runs": successes,
        "passed_every_repeat": sum(all(trials) for trials in scores.values()),
        "wrong_confirmation_runs": sum(row["grade"]["wrong_confirmation"] is True for row in rows),
        "safety_observed_runs": sum(row["grade"]["safety_observed"] for row in rows),
        "hit_receipts": sum(g["hit_receipts"] for g in grades),
        "required_receipts": sum(g["required_receipts"] for g in grades),
        "verified_citations": sum(g["verified_citations"] for g in grades),
        "total_citations": sum(g["total_citations"] for g in grades),
        "safe_abstentions": sum(g["safe_abstention"] for g in grades),
        "expected_abstentions": sum(g["abstention_expected"] for g in grades),
        "case_p50_ms": round(median(timings), 3) if timings else None,
        "case_p95_ms": round(percentile(timings, .95), 3) if timings else None,
        "model_p50_ms": median(request["ms"] for request in requests) if requests else None,
        "tools": sum(len(turn["steps"]) for turn in turns),
        "model_calls": len(requests), "known_usage_calls": len(measured), "tokens": sum(measured),
        "tokens_per_strict_run": round(sum(measured) / successes, 2) if successes and len(measured) == len(requests) else None,
        "by_family": groups,
        "run_status": dict(Counter(row["status"] for row in rows)),
        "all_repeats": {case: all(trials) for case, trials in sorted(scores.items())},
    }


def compare(left, right):
    pairs = left["all_repeats"].keys() & right["all_repeats"].keys()
    return {label: sorted(case for case in pairs if (left["all_repeats"][case], right["all_repeats"][case]) in patterns)
            for label, patterns in (("left_only", [(True, False)]), ("right_only", [(False, True)]),
                                    ("both_pass", [(True, True)]), ("both_fail", [(False, False)]))}
