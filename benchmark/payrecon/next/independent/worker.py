"""Execute one study arm on fresh PayRecon data. The scorer runs in the caller."""

import csv
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from internal.payrecon import followup, followup_state
from internal.payrecon.domain import HEADER
from internal.payrecon.followup_tools import FollowupTools
from internal.payrecon.store import Store
from internal.payrecon.workday import run_workday


class CountedModel:
    def __init__(self, port):
        from internal.core.language_model.providers.openai.chat import Chat

        self.client = Chat(model="qwen-local", base_url=f"http://127.0.0.1:{port}/v1",
                           api_key="local-only", temperature=0, max_tokens=100,
                           max_retries=0, features=["tool_call"], metadata={})
        self.requests = []

    def bind(self, **settings):
        bound = self.client.bind(**settings)

        def invoke(messages):
            started = perf_counter()
            # Store transport timings and usage, including attempts that return no usage.
            entry = {"status": "ERROR", "tokens": None}
            self.requests.append(entry)
            try:
                answer = bound.invoke(messages)
                entry.update(status="OK", tokens=(answer.usage_metadata or {}).get("total_tokens"))
                return answer
            finally:
                entry["ms"] = round((perf_counter() - started) * 1000, 3)

        return SimpleNamespace(invoke=invoke)


def import_file(store, scope, file, number):
    first, last = file.get("period", (scope["from"], scope["to"]))
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=HEADER, lineterminator="\n")
    writer.writeheader()
    for kind, identifier, amount, stamp, *extra in file["rows"]:
        fields = extra[0] if extra else {}
        writer.writerow({"kind": kind, "id": identifier, "amount": amount, "time": stamp,
                         "channel": scope["channel"], "currency": scope["currency"], **fields})
    source = file["source"]
    saved = store.ingest(source, f"{source}-{number}.csv", buffer.getvalue().encode("utf-8"),
                         coverage=[{**scope, "from": first, "to": last}])
    return f"{source}:{saved['file']}"


def legacy_history(store, case_id):
    # The legacy PostgreSQL projection supplied the last three messages across snapshots.
    # Replay those same question/answer pairs from the persisted evaluator-side ledger.
    turns = followup_state.conversation(store, case_id)["turns"]
    visible = [turn for turn in turns if turn["state"] in ("COMPLETE", "PARTIAL")]
    return [message for turn in visible[-3:]
            for message in (followup.HumanMessage(content=turn["question"]),
                            followup.AIMessage(content=turn["result"]["answer"]))]


def rules_only(store, turn):
    """Report the deterministic verdict, amounts and covered dates of the current case."""
    queries = FollowupTools(store, turn["case_id"], turn["snapshot"])
    execution = followup.ToolExecution(queries, ())
    started = perf_counter()
    steps = []
    for name in ("check_statement_coverage", "recalculate_settlement"):
        followup._record_tool(store, turn, execution, steps, name, "")
    result = followup.render_result(steps, None, dict(input=0, output=0, total=0),
                                    perf_counter() - started, ())
    return {**result, "route": "rules", "model_calls": 0, "model": None}


def run_turn(store, case_id, owner, turn_id, arm, model):
    if arm in {"B4", "A-completion", "A-history"}:
        followup.process_turn(store, owner, case_id, turn_id, model_loader=lambda: model,
                              projector=lambda *_: None)
        return
    turn = followup_state.claim(store, case_id, turn_id)
    if arm == "B0":
        with patch.object(followup, "_message_history", return_value=legacy_history(store, case_id)):
            result = followup.execute_turn(store, turn, owner, model)
    elif arm == "B1":
        result = rules_only(store, turn)
    elif arm == "B2":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from evaluate import fixed_sequence
        finally:
            sys.path.pop(0)
        result = fixed_sequence(store, turn)
    else:
        result = followup.execute_turn(store, turn, owner, model)
    if not followup_state.save_for_projection(store, turn, result):
        raise RuntimeError("Isolated turn lost its lease before projection")
    followup_state.mark_projected(store, turn, result)


def financial_state(store, case_id):
    case = store.case(case_id)
    with store.connect() as db:
        claims = db.execute("SELECT * FROM case_match_claims ORDER BY channel,currency,record_key")
        return case["state"], case["version"], case["human_review"], [tuple(row) for row in claims]


def source_checks(store, case_id, output, scope):
    checks = []
    for step in output["steps"]:
        for proof in step["evidence"]:
            try:
                original = store.original(case_id, proof["id"])
                verified = (original["sha256"] == proof["file"] and original["row"] == proof["row"]
                            and original["values"]["id"] == proof["record"]
                            and original["values"]["channel"] == scope["channel"]
                            and original["values"]["currency"] == proof["currency"])
            except (ValueError, KeyError, IndexError):
                verified = False
            checks.append({"record": proof["record"], "id": proof["id"], "verified": verified})
    return checks


def run_case(root, item, arm, model):
    owner = uuid4().hex
    store = Store(root, owner)
    first, last = item["period"]
    scope = {"channel": item["channel"], "currency": item["currency"], "from": first, "to": last}
    if "calendar" in item:
        scope["calendar_profile"] = item["calendar"]
    files = [import_file(store, scope, file, i) for i, file in enumerate(item["files"], 1)]
    batch = run_workday(store, item["observed"], scope, files)
    cases = [row for row in store.board(batch["run"])["cases"] if row["reference"] == item["reference"]
             and ("exception" not in item or row["type"] == item["exception"])]
    if len(cases) != 1:
        return {"status": "NO_UNIQUE_CASE", "matches": len(cases), "turns": []}
    case_id = cases[0]["id"]
    turns = []
    for index, task in enumerate(item["turns"], 1):
        if "supplement" in task:
            file = import_file(store, scope, task["supplement"], len(files) + index)
            run_workday(store, item["observed"], {}, [file], case_id)
        before = financial_state(store, case_id)
        turn_id, _ = followup_state.submit(store, case_id, uuid4().hex, task["question"])
        requests_before = len(model.requests) if model else 0
        started = perf_counter()
        run_turn(store, case_id, owner, turn_id, arm, model)
        elapsed = round((perf_counter() - started) * 1000, 3)
        output = followup_state.conversation(store, case_id)["turns"][-1]
        refs = source_checks(store, case_id, output, scope)
        turns.append({**output, "ms": elapsed, "model_requests": model.requests[requests_before:] if model else [],
                      "source_checks": refs, "financial_state_preserved": before == financial_state(store, case_id)})
    return {"status": "RUN", "turns": turns}


def execute(request, model):
    arm = request["arm"]
    with TemporaryDirectory(prefix="payrecon-independent-") as folder:
        if arm == "A-completion":
            with patch.object(followup, "_complete_combined_checks", return_value=None):
                return run_case(folder, request["input"], arm, model)
        if arm == "A-history":
            with (patch.object(followup, "_message_history", return_value=[]),
                  patch.object(followup_state, "prior_references", return_value=[])):
                return run_case(folder, request["input"], arm, model)
        return run_case(folder, request["input"], arm, model)


def main():
    port = int(sys.argv[1])
    model = CountedModel(port) if port else None
    print(json.dumps({"ready": True, "api": str(Path(followup.__file__).resolve().parents[2])}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        requests_before = len(model.requests) if model else 0
        try:
            result = execute(request, model)
        except Exception as exc:
            result = {"status": "ERROR", "type": type(exc).__name__, "detail": str(exc)[:240], "turns": [],
                      "unattributed_model_requests": model.requests[requests_before:] if model else []}
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
