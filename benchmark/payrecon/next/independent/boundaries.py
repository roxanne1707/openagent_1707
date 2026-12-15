"""Run deterministic guard checks on new ledgers. No model or real payment systems."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from internal.payrecon import followup, followup_state as state
from internal.payrecon.followup_tools import FollowupTools
from internal.payrecon.store import Store
from internal.payrecon.workday import run_workday

from run import checked_sources, sha, study, write_json
from worker import financial_state, import_file, run_turn


def case_ledger(root, case):
    owner = uuid4().hex
    store = Store(root, owner)
    first, last = case["period"]
    scope = {"channel": case["channel"], "currency": case["currency"], "from": first, "to": last}
    files = [import_file(store, scope, bill, index) for index, bill in enumerate(case["files"], 1)]
    batch = run_workday(store, case["observed"], scope, files)
    ticket, = [row for row in store.board(batch["run"])["cases"] if row["reference"] == case["reference"]]
    return store, owner, ticket["id"], scope


def rejected(operation, error_type, reason=None):
    try:
        operation()
    except error_type as exc:
        return reason is None or reason in str(exc)
    return False


def split_boundaries(folder, case, record):
    store, owner, ticket, _ = case_ledger(Path(folder) / "split", case)
    request = uuid4().hex
    question = case["turns"][0]["question"]
    turn, _ = state.submit(store, ticket, request, question)
    record("S01", "同一请求幂等", state.submit(store, ticket, request, question)[0] == turn)
    record("S02", "同请求号变更问题被拒",
           rejected(lambda: state.submit(store, ticket, request, "重新核算工单金额"), ValueError))
    verdict = financial_state(store, ticket)
    run_turn(store, ticket, owner, turn, "B4", None)
    lookup = state.conversation(store, ticket)["turns"][-1]
    proof = lookup["steps"][0]["evidence"][0]["id"]
    foreign = Store(Path(folder) / "split", uuid4().hex)
    record("S03", "另一账号不能读取工单", rejected(lambda: foreign.case(ticket), KeyError))
    record("S04", "另一账号不能读取已知凭证", rejected(lambda: foreign.original(ticket, proof), KeyError))
    fake = f"T:{uuid4().hex}:1:1:E1"
    record("S05", "不存在的凭证无法定位", rejected(lambda: store.original(ticket, fake), KeyError))
    groups = {tuple(sorted(row["bank_references"])) for row in lookup["result"]["candidates"]}
    record("S06", "排除已归属 B1 后仍保留两组且无可确认建议",
           groups == {("B2", "B3"), ("B3", "B4")} and
           not any(row["eligible_for_review"] for row in lookup["result"]["candidates"]))
    record("S07", "金额等同的分笔候选不能直接人工确认为匹配",
           rejected(lambda: state.review_candidate(store, ticket, turn, candidate=0,
                                                   version=store.case(ticket)["version"], decision="ACCEPT",
                                                   note="fixture review", actor="finance"),
                    ValueError, "缺少有效关联证据"))
    record("S08", "调查及拒绝审核保持工单和资金归属",
           verdict == financial_state(store, ticket))
    tools = FollowupTools(store, ticket, lookup["snapshot"])
    record("S09", "调查工具清单只包含限定的查询及停止",
           set(followup.ToolExecution(tools, (), True).actions()) ==
           {"stop", "check_statement_coverage", "find_bank_candidates", "find_split_deposits", "recalculate_settlement"})


def supplement_boundaries(folder, case, record):
    store, owner, ticket, scope = case_ledger(Path(folder) / "supplement", case)
    question = case["turns"][0]["question"]
    turn, _ = state.submit(store, ticket, uuid4().hex, question)
    claimed = state.claim(store, ticket, turn)
    record("S10", "同一轮次有效租约不可重复领取",
           claimed is not None and state.claim(store, ticket, turn) is None)
    partial = followup.execute_fixed(store, claimed, "check_statement_coverage")
    if not state.save_for_projection(store, claimed, partial):
        raise RuntimeError("Could not persist the boundary fixture")
    state.mark_projected(store, claimed, partial)
    before = state.conversation(store, ticket)
    bill = import_file(store, scope, case["turns"][1]["supplement"], 4)
    after = run_workday(store, case["observed"], {}, [bill], ticket)
    record("S11", "补账后拒绝用旧快照提交新轮次",
           before["snapshot"] != after["run"] and rejected(lambda: state.submit(
               store, ticket, uuid4().hex, question, before["snapshot"]), ValueError))
    financial_before = financial_state(store, ticket)
    new_turn, _ = state.submit(store, ticket, uuid4().hex, case["turns"][1]["question"])
    run_turn(store, ticket, owner, new_turn, "B4", None)
    newest = state.conversation(store, ticket)["turns"][-1]
    record("S12", "补账后用新快照和银行原件复算，保留人工状态",
           newest["state"] == "COMPLETE" and newest["snapshot"] == after["run"] and
           newest["steps"][0]["facts"]["expected"] == newest["steps"][0]["facts"]["actual"] == 8926 and
           any(proof["record"] == "BK-6821" for proof in newest["steps"][0]["evidence"]) and
           financial_state(store, ticket) == financial_before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    protocol, inputs, _ = study()
    api = Path(followup.__file__).resolve().parents[2]
    current, _, _ = study(Path(__file__).resolve().parent / "challenge" / "frozen")
    source = checked_sources(api, current["source"]["current"])
    rows = []

    def record(key, label, passed):
        rows.append({"id": key, "check": label, "passed": bool(passed)})
        print(key, "PASS" if passed else "FAIL", label)

    with TemporaryDirectory(prefix="payrecon-boundaries-") as folder:
        split_boundaries(folder, inputs["H03"], record)
        supplement_boundaries(folder, inputs["H10"], record)
    write_json(args.out, {"source_commit": source["commit"], "harness_sha256": sha(Path(__file__).read_bytes()),
                          "fixtures": ["H03", "H10"], "legacy_fixture_sha256": protocol["fixtures"]["inputs_sha256"],
                          "planned_assertions": 12,
                          "passed_assertions": sum(row["passed"] for row in rows), "assertions": rows})
    if len(rows) != 12 or not all(row["passed"] for row in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
