"""Run the frozen PayRecon P3 investigation comparison in isolated synthetic merchants."""
import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import requests

from internal.core.language_model.providers.openai.chat import Chat
from internal.payrecon import followup, followup_state
from internal.payrecon.followup_tools import FollowupTools, original_evidence
from internal.payrecon.investigate import LocalAdvisor, investigate
from internal.payrecon.knowledge import documents
from internal.payrecon.store import Store
from internal.payrecon.workday import run_workday

from phase3_fixtures import SEEDS, cases, digest


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROTOCOL = HERE / "results/phase3-protocol.json"
ARMS = ("rules", "previous", "fixed", "dynamic")
SCHEDULE_SEED = 694023
LOCAL_URL = "http://127.0.0.1:8091/v1"
TEMPERATURE = 0


def hydrate(root, source):
    store = Store(root, source["id"])
    files = []
    for file in source["files"]:
        saved = store.ingest(file["source"], file["name"], file["csv"].encode(), coverage=[file["coverage"]])
        files.append(f"{file['source']}:{saved['file']}")
    run = run_workday(store, source["as_of"], source["scope"], files)
    with store.connect() as db:
        profile = db.execute("SELECT data FROM snapshot WHERE run=? AND kind='payout' AND id=?",
                             (run["run"], source["anchor"])).fetchone()
        anchor = json.loads(profile["data"])
        detail = dict(type="BANK_MISSING", reference=anchor["id"], channel=anchor["channel"], currency=anchor["currency"],
                      date=anchor["business_date"], records=[anchor], expected=anchor["amount"], actual=None, difference=None,
                      basis=source["question"], sufficient=False, severity="REVIEW")
        case_id = uuid4().hex
        # Common observation case. Keep the real reconciliation matches and waiting queue untouched.
        db.execute("INSERT INTO cases(id,run_id,state,detail) VALUES(?,?,?,?)",
                   (case_id, run["run"], "NEW", json.dumps(detail, ensure_ascii=False)))
    scope = FollowupTools(store, case_id, run["run"]).check_statement_coverage().facts
    with store.connect() as db:
        detail["sufficient"] = not scope["missing"]
        detail["rule"] = scope["bank_window"]["rule"]
        db.execute("UPDATE cases SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), case_id))
    return store, store.case(case_id)


class CountedModel:
    def __init__(self):
        self.model = Chat(model=followup.MODEL, base_url=LOCAL_URL, api_key="local-only", temperature=TEMPERATURE,
                          max_tokens=100, max_retries=0, features=["tool_call"], metadata={})
        self.calls = 0
        self.tokens = []

    def bind(self, **kwargs):
        bound = self.model.bind(**kwargs)

        def invoke(messages):
            self.calls += 1
            output = bound.invoke(messages)
            usage = output.usage_metadata or {}
            self.tokens.append(usage.get("total_tokens"))
            return output

        # Only intercept requests and telemetry; production code still selects, executes and journals actions.
        return SimpleNamespace(invoke=invoke)


def run_dynamic(store, case, source):
    model = CountedModel()
    turn_id, _ = followup_state.submit(store, case["id"], uuid4().hex, source["question"], case["run"])
    turn = followup_state.claim(store, case["id"], turn_id)
    with patch.object(followup, "_message_history", return_value=[]):
        result = followup.execute_turn(store, turn, source["id"], model)
    events = followup_state.conversation(store, case["id"])["turns"][-1]["steps"]
    return events, result, model.calls, model.tokens


def scripted_route(queries, rules):
    execution = followup.ToolExecution(queries, ())
    events = []

    def query(name, reference=""):
        if reference not in execution.actions().get(name, []):
            raise ValueError(f"Unavailable action {name}")
        reply = execution.execute(name, reference)
        events.append(dict(tool=name, bank_reference=reference, facts=reply.facts,
                           evidence=[original_evidence(row) for row in reply.records]))
        return reply.facts

    coverage = query("check_statement_coverage")
    if rules and (coverage["missing"] or not coverage["bank_window"]["elapsed"]):
        return events
    found = query("find_bank_candidates")["candidates"]
    if not found:
        if not rules:
            query("recalculate_settlement")
        return events
    reference = found[0]["bank_reference"]
    if rules:
        anchor = (queries.channel, "payout", queries.payout["id"])
        known = {match["left"][2] for match in queries.run["matches"]
                 if match["stage"] == "bank_bundle" and list(anchor) in match["right"]}
        reference = next((row["bank_reference"] for row in found if row["bank_reference"] in known), reference)
    query("lookup_payout_group", reference)
    query("check_match_ownership", reference)
    query("recalculate_settlement", reference)
    return events


def previous_trial(store, case):
    # Frozen corpus used by the previous investigator, with scoped exact lookup for this bank-only scenario.
    advisor = LocalAdvisor()
    report = investigate(store, case, advisor=advisor, knowledge=lambda _, version: [
        {"id": key, "text": text} for key, scope, text in documents() if scope in ("global", version)
    ])
    rows = {}
    for entry in report["evidence"].values():
        if entry.get("evidence_type") == "original_record":
            rows[entry["document_id"].split("/", 1)[1]] = [entry["source_system"], entry["file"], entry["row"]]
    amounts = report["calculation"]
    proof = dict(disposition="INVESTIGATE_OVERDUE" if report["root_cause"] == "deposit_absent" else "UNSPECIFIED",
                 **{key: amounts[key] for key in ("expected", "actual", "difference")}, combined_total=None,
                 evidence=rows, links=[], alternatives=[], missing=[], window=None, bank_search=None,
                 eligible=[], partial=report["status"] != "SUPPORTED")
    calls = report["model_calls"]
    issues = [call.get("error") for call in calls if not call["ok"]]
    info = {key: report[key] for key in ("root_cause", "status", "hypotheses", "conclusion", "followups")}
    info["scope"] = report["evidence"]["SCOPE"]
    info["issues"] = issues
    tools = report["plan"]["calls"] + len(report["followups"])
    return proof, info, len(calls), sum(call["tokens"] or 0 for call in calls) if all(
        isinstance(call["tokens"], int) for call in calls) else None, tools


def interpret(events, anchor):
    """The two identical-tool arms get the same projection of observed facts. It cannot query data."""
    facts = {(event["tool"], event["bank_reference"]): event["facts"] for event in events}
    originals = {r["record"]: r for event in events for r in event["evidence"]}
    coverage = facts.get(("check_statement_coverage", ""), {})
    search = facts.get(("find_bank_candidates", ""))
    window = coverage.get("bank_window")
    gaps = [[row["from"], row["to"]] for row in coverage.get("missing", ())]
    snapshot_amounts = facts.get(("recalculate_settlement", ""), {})
    result = dict(disposition="UNSPECIFIED", expected=originals.get(anchor, {}).get("minor", snapshot_amounts.get("expected")),
                  actual=None, difference=None, combined_total=None,
                  evidence={key: [r["source_system"], r["file"], r["row"]] for key, r in originals.items()},
                  links=[], alternatives=[], missing=gaps, window=window, bank_search=search, eligible=[], partial=True)
    for (tool, ref), values in facts.items():
        if tool == "recalculate_settlement" and ref and values.get("eligible_for_review"):
            result["eligible"].append(ref)
            if len(values["payout_ids"]) > 1 and anchor in values["payout_ids"]:
                result.update(disposition="REVIEW_COMBINED", actual=result["expected"], difference=values["difference"],
                              combined_total=values["actual"], links=[[ref, p] for p in values["payout_ids"]], partial=False)
                return result
    if coverage.get("file_bound") and gaps:
        return {**result, "disposition": "SUPPLEMENT"}
    if window and not window["elapsed"]:
        return {**result, "disposition": "WAIT"}
    for (tool, ref), values in facts.items():
        if tool != "lookup_payout_group":
            continue
        owners = facts.get(("check_match_ownership", ref), {})
        if values.get("truncated") or owners.get("truncated"):
            continue
        excluded = [[ref, link["payout"]] for link in owners.get("links", [])
                    if link["bank_reference"] == ref and link["payout"] != anchor]
        if excluded and not values["anchor_in_group"] and values["link_basis"]:
            return {**result, "disposition": "EXCLUDE_CANDIDATE", "links": excluded}
        groups = [[ref, *sorted(row["record"] for row in group)] for group in values["groups"]]
        if len(groups) > 1:
            return {**result, "disposition": "REVIEW_AMBIGUOUS", "alternatives": groups}
    if (coverage.get("file_bound") and window and window["elapsed"] and search and search.get("to")
            and not search["candidates"] and not search["truncated"]
            and datetime.fromisoformat(search["to"]) == datetime.fromisoformat(coverage["observed_at"])):
        return {**result, "disposition": "INVESTIGATE_OVERDUE", "partial": False}
    return result


def run_trial(root, item, arm):
    store, case = hydrate(root, item)
    started = perf_counter()
    if arm == "previous":
        prediction, detail, calls, tokens, tools = previous_trial(store, case)
        events = []
    else:
        if arm == "dynamic":
            events, detail, calls, usage = run_dynamic(store, case, item)
            tokens = sum(usage) if len(usage) == calls and all(isinstance(v, int) for v in usage) else None
        else:
            scope = FollowupTools(store, case["id"], case["run"])
            events = scripted_route(scope, arm == "rules")
            detail = followup.render_result(events, None, {"input": 0, "output": 0, "total": 0}, 0, ())
            calls, tokens = 0, 0
        tools = len(events)
        prediction = interpret(events, item["anchor"])
    return dict(prediction=prediction, events=events, detail=detail, calls=calls, tokens=tokens, tools=tools,
                ms=round(1000 * (perf_counter() - started), 3), case_state=store.case(case["id"])["state"])


def model_metadata():
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(LOCAL_URL + "/models", timeout=5)
        response.raise_for_status()
        model = next(item for item in response.json()["data"] if item["id"] == followup.MODEL)
    return {key: model.get(key) for key in ("id", "owned_by", "meta")}


def build_protocol():
    paths = [HERE / name for name in ("phase3.py", "phase3_fixtures.py", "phase3_report.py")]
    paths.extend(sorted((ROOT / "api/internal/payrecon").glob("*.py")))
    return dict(version=1, model=model_metadata(), temperature=TEMPERATURE, schedule_seed=SCHEDULE_SEED,
                settings={"dynamic_output_limit": 100, "dynamic_decisions": followup.MAX_DECISIONS,
                          "bank_tool_limit": 5, "previous_output_limit": 40, "previous_decisions": 5,
                          "holdout_model_repeats": 3}, seeds=SEEDS,
                inputs={split: dict(cases=len(entries[0]), input_sha256=digest(entries[0]), truth_sha256=digest(entries[1]))
                        for split in SEEDS for entries in [cases(split)]},
                code={p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})


def schedule(inputs, split):
    repetitions = 3 if split == "heldout" else 1
    jobs = []
    for rep in range(1, repetitions + 1):
        block = [(item["id"], arm, rep) for item in inputs for arm in ARMS if rep == 1 or arm in ("previous", "dynamic")]
        Random(SCHEDULE_SEED + rep).shuffle(block)
        jobs.extend(block)
    return jobs


def execute(split, path, protocol):
    records, _ = cases(split)
    inputs = {item["id"]: item for item in records}
    jobs = schedule(records, split)
    fingerprint = digest(protocol)
    existing = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()] if path.exists() else []
    completed = {(row["id"], row["arm"], row["repeat"]) for row in existing}
    if (len(completed) != len(existing) or not completed.issubset(jobs)
            or any(row["protocol"] != fingerprint or row["split"] != split for row in existing)):
        raise ValueError("Output has duplicate records or belongs to a different frozen run")
    for case_id, arm, repeat in jobs:
        if (case_id, arm, repeat) in completed:
            continue
        # Use a new store for every replicate, so case, bank ownership and previous messages cannot leak.
        with TemporaryDirectory(prefix="phase3-", dir=path.parent) as root:
            row = run_trial(root, inputs[case_id], arm)
        record = {"split": split, "protocol": fingerprint, "id": case_id, "arm": arm, "repeat": repeat, **row}
        with path.open("a", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        completed.add((case_id, arm, repeat))
        print(f"{split} {len(completed)}/{len(jobs)} {case_id} {arm} rep={repeat} "
              f"{row['prediction']['disposition']} {round(row['ms'])}ms", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--freeze", action="store_true")
    action.add_argument("--split", choices=SEEDS)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.freeze:
        with PROTOCOL.open("x", encoding="utf8", newline="\n") as output:
            output.write(json.dumps(build_protocol(), ensure_ascii=False, indent=2) + "\n")
        return
    if not args.out:
        parser.error("--out is required with --split")
    if args.split == "heldout":
        protocol = json.loads(PROTOCOL.read_text(encoding="utf8"))
        if protocol != build_protocol():
            sys.exit("Frozen protocol, code, model metadata or fixture digests changed")
    else:
        protocol = build_protocol()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    execute(args.split, args.out, protocol)


if __name__ == "__main__":
    main()
