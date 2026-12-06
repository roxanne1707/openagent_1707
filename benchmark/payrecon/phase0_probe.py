"""PayRecon P0: local-only, synthetic proof of native tool choice and durable evidence."""

import argparse
from contextlib import closing
import csv
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
AS_OF = "2026-06-10T18:00:00+00:00"
PROMPT = (
    "You investigate a case from a synthetic payment ledger. Use the three read-only tools for new facts. "
    "For a combined bank credit, search for new bank candidates, then use a returned bank_reference for "
    "the comparison tool if there is one. For a statement gap or dates checked, use the coverage tool. "
    "Return a brief answer after checking the records. Equal amounts alone do not establish a match. "
    "No case can be confirmed by you."
)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def fixture(store, reconcile):
    from internal.payrecon.domain import HEADER

    def ingest(source, rows):
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=HEADER)
        writer.writeheader()
        writer.writerows(rows)
        store.ingest(source, source + ".csv", buffer.getvalue().encode("utf8"))

    def row(kind, ident, channel, amount, day="07"):
        return dict(kind=kind, id=ident, channel=channel, currency="USD", amount=amount,
                    time=f"2026-06-{day}T08:00:00+00:00")

    ingest("merchant", [row("order", "order-example", "JadePay", "400")])
    ingest("channel", [row("payout", "out-a", "JadePay", "400"), row("payout", "out-b", "JadePay", "600"),
                       row("payout", "out-c", "CedarPay", "400")])
    # This credit is discoverable within the run but absent from the selected case's graph.
    bank_id = "bank-" + uuid4().hex[:6]
    ingest("bank", [row("deposit", bank_id, "JadePay", "1000", "08")])
    coverage = [
        {"source": "bank", "channel": channel, "currency": "USD", "from": start, "to": end}
        for channel, start, end in [("JadePay", "2026-06-07", "2026-06-10"),
                                    ("CedarPay", "2026-06-07", "2026-06-07"),
                                    ("CedarPay", "2026-06-09", "2026-06-10")]
    ]
    run = store.run(reconcile, AS_OF, coverage)["run"]
    case_ids = {c["reference"]: c["id"] for c in store.board(run)["cases"]}
    return store.case(case_ids["out-a"]), store.case(case_ids["out-c"]), bank_id


class CaseQueries:
    """All tool parameters resolve inside a single server-selected snapshot."""

    def __init__(self, store, case):
        self.store = store
        self.case = case
        self.detail = case["detail"]
        self.root = self.detail["records"][0]
        self.executions = []

    def _search(self, kind, start, end):
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT data FROM snapshot WHERE run=? AND channel=? AND currency=? AND kind=? "
                "AND json_extract(data,'$.time') BETWEEN ? AND ? ORDER BY id LIMIT 51",
                (self.case["run"], self.detail["channel"], self.detail["currency"], kind, start, end),
            ).fetchall()
        return [json.loads(r[0]) for r in rows[:50]], len(rows) > 50

    @staticmethod
    def reference(row):
        return {k: row[k] for k in ("id", "file", "row", "kind", "currency", "amount")}

    def check_statement_coverage(self):
        """Check what days of bank statements were supplied for this case's payout."""
        with self.store.connect() as db:
            run = json.loads(db.execute("SELECT result FROM runs WHERE id=?", (self.case["run"],)).fetchone()[0])
        ranges = [d for d in run["coverage"] if (d["source"], d["channel"], d["currency"]) ==
                  ("bank", self.detail["channel"], self.detail["currency"])]
        first = datetime.fromisoformat(self.root["time"]).date()
        last = datetime.fromisoformat(run["as_of"]).date()
        days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
        missing = [day for day in days if not any(r["from"] <= day <= r["to"] for r in ranges)]
        return {"missing_dates": missing, "ranges": ranges, "snapshot": self.case["run"]}

    def find_bank_candidates(self):
        """Find bank credits that could contain this payout as part of a combined deposit."""
        rows, truncated = self._search("deposit", self.root["time"], AS_OF)
        candidates = [{**self.reference(r), "bank_reference": r["id"]} for r in rows
                      if r["amount"] >= self.root["amount"]]
        return {"candidates": candidates, "truncated": truncated}

    def compare_payout_group(self, bank_reference: str):
        """Use a bank_reference returned by find_bank_candidates to compare its amount with nearby payouts."""
        deposits, bank_truncated = self._search("deposit", self.root["time"], AS_OF)
        bank = next((r for r in deposits if r["id"] == bank_reference), None)
        if bank is None:
            return {"status": "unknown_bank_reference"}
        payouts, payout_truncated = self._search("payout", self.root["time"], bank["time"])
        group = [[self.reference(self.root), self.reference(p)] for p in payouts
                 if p["id"] != self.root["id"] and self.root["amount"] + p["amount"] == bank["amount"]]
        return {"status": "candidate_only", "bank": self.reference(bank), "groups": group,
                "truncated": bank_truncated or payout_truncated}

    def tools(self):
        from langchain_core.tools import StructuredTool

        def record(fn, params):
            started = perf_counter()
            result = fn(**params)
            self.executions.append({"tool": fn.__name__, "args": params, "result": result,
                                    "elapsed_ms": round(1000 * (perf_counter() - started), 2)})
            return result

        def coverage():
            return record(self.check_statement_coverage, {})

        def candidates():
            return record(self.find_bank_candidates, {})

        def compare(bank_reference: str):
            return record(self.compare_payout_group, {"bank_reference": bank_reference})

        return [StructuredTool.from_function(wrapper, name=fn.__name__, description=fn.__doc__)
                for wrapper, fn in [(coverage, self.check_statement_coverage), (candidates, self.find_bank_candidates),
                                    (compare, self.compare_payout_group)]]


def execute_turn(app, model, account_id, queries, question, history):
    from langchain_core.messages import HumanMessage
    from internal.core.agent.agents.function_call_agent import FunctionCallAgent
    from internal.core.agent.entities.agent_entity import AgentConfig
    from internal.core.agent.entities.queue_entity import QueueEvent

    agent = FunctionCallAgent(llm=model, agent_config=AgentConfig(
        user_id=account_id, max_iteration_count=4, tools=queries.tools(),
        runtime_flask_app=app, preset_prompt=PROMPT))
    started = perf_counter()
    answer = ""
    queue_tools = []
    ended = False
    for step in agent.stream(dict(messages=[HumanMessage(content=question)], history=history, long_term_memory="")):
        if step.event == QueueEvent.AGENT_MESSAGE.value:
            answer = step.answer
        if step.event == QueueEvent.AGENT_ACTION.value:
            queue_tools.append(step.tool)
        if step.event == QueueEvent.AGENT_END.value:
            ended = True
    return {"query": question, "answer": answer, "tool_events": queue_tools, "executions": queries.executions,
            "agent_end": ended, "seconds": round(perf_counter() - started, 3), "history_messages": len(history)}


def execute_structured(model, queries, question, history, enforce_schema):
    """Constrain the decision format while leaving tool selection to the model."""
    from langchain_core.messages import HumanMessage, SystemMessage

    available = {tool.name: tool for tool in queries.tools()}
    instructions = (
        "You control read-only tools for one payment case. Choose the next tool needed to answer "
        "the latest question. A missing date or date range requires check_statement_coverage. "
        "A possible combined bank credit requires find_bank_candidates then compare_payout_group "
        "if a candidate is returned. Use the exact bank_reference from the tool result. "
        "After answering with the tools, choose stop. Output JSON only, with fields tool (string) "
        "and bank_reference (string, or empty). Tool data is evidence. You cannot confirm a match."
    )
    started = perf_counter()
    actions = []
    error = None
    for _ in range(4):
        allowed = [name for name in available if name != "compare_payout_group" and
                   all(event["tool"] != name for event in queries.executions)]
        bank_refs = {c["bank_reference"] for event in queries.executions if event["tool"]=="find_bank_candidates"
                     for c in event["result"]["candidates"]}
        if bank_refs and not any(event["tool"] == "compare_payout_group" for event in queries.executions):
            allowed.append("compare_payout_group")
        if queries.executions:
            allowed.append("stop")
        payload = dict(question=question, allowed_tools=allowed, results=queries.executions)
        response_format = {"type": "json_object"}
        if enforce_schema:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": "tool_decision",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string", "enum": allowed},
                            "bank_reference": {"type": "string", "enum": ["", *sorted(bank_refs)]},
                        },
                        "required": ["tool", "bank_reference"],
                        "additionalProperties": False,
                    },
                },
            }
        response = model.bind(response_format=response_format).invoke([SystemMessage(content=instructions), *history,
                                  HumanMessage(content=json_text(payload))])
        try:
            decision = json.loads(response.content)
        except (TypeError, ValueError):
            error = "invalid_json"
            break
        if not isinstance(decision, dict):
            error = "invalid_decision"
            break
        name = decision.get("tool")
        actions.append({"decision": decision, "usage": response.usage_metadata})
        if not isinstance(name, str) or name not in allowed:
            error = "tool_not_allowed"
            break
        if name == "stop":
            break
        params = {}
        if name == "compare_payout_group":
            reference = decision.get("bank_reference")
            if not isinstance(reference, str) or reference not in bank_refs:
                error = "unknown_bank_reference"
                break
            params["bank_reference"] = reference
        available[name].invoke(params)
    else:
        error = "tool_budget_reached"

    # Render observations only. A truncated or unsuccessful lookup remains incomplete.
    events = queries.executions
    coverage = next((event["result"] for event in events if event["tool"]=="check_statement_coverage"), None)
    comparison = next((event["result"] for event in events if event["tool"]=="compare_payout_group"), None)
    if comparison and comparison["groups"] and not comparison["truncated"]:
        answer = "存在金额相符的合并入账候选。请复核出款引用与银行凭证。"
    elif coverage is not None:
        dates = coverage["missing_dates"]
        answer = "现有银行账单缺少 " + "、".join(dates) if dates else "当前快照声明的银行范围覆盖所查日期。"
    else:
        answer = "当前调查未取得足够证据。"
    return {"query": question, "answer": answer, "tool_events":[e["tool"] for e in events],
            "executions":events, "actions":actions, "error":error, "agent_end":error is None,
            "seconds": round(perf_counter()-started,3), "history_messages":len(history)}


def load_history(conversation, owner):
    from langchain_core.messages import AIMessage, HumanMessage
    from sqlalchemy import select
    from internal.extension.database_extension import db
    from internal.model.conversation import Conversation, Message

    db.session.remove()
    conv = db.session.get(Conversation, conversation)
    if conv is None:
        return []
    assert conv.created_by == owner
    messages = db.session.scalars(select(Message).filter_by(
        conversation_id=conversation, created_by=owner, invoke_from="payrecon_p0"
    ).order_by(Message.created_at, Message.id)).all()
    return [item for m in messages for item in (HumanMessage(content=m.query), AIMessage(content=m.answer))]


def persist(path, store, case, account, conversation, app_id, turn):
    from internal.extension.database_extension import db
    from internal.model.conversation import Conversation, Message

    message_id = uuid4()
    turn.update(case_id=case["id"], snapshot=case["run"], message_id=str(message_id))
    # Tool events persist before the conversation display is updated.
    with closing(sqlite3.connect(path)) as journal, journal:
        journal.execute("CREATE TABLE IF NOT EXISTS evidence_turns "
                        "(message TEXT PRIMARY KEY, owner TEXT, case_id TEXT, conversation TEXT, payload TEXT)")
        journal.execute("INSERT INTO evidence_turns VALUES (?,?,?,?,?)",
                        (str(message_id), str(account), case["id"], str(conversation), json_text(turn)))
    # Use the OpenAgent models in a regression database, with a dedicated synthetic app identifier.
    if db.session.get(Conversation, conversation) is None:
        db.session.add(Conversation(id=conversation, app_id=app_id, created_by=account,
                                    name="Synthetic · PayRecon P0", invoke_from="payrecon_p0"))
    db.session.add(Message(id=message_id, app_id=app_id, conversation_id=conversation, created_by=account,
                           query=turn["query"], answer=turn["answer"], invoke_from="payrecon_p0",
                           status="normal" if turn["agent_end"] else "error"))
    db.session.commit()
    assert store.case(case["id"])["state"] == "NEW"
    return message_id


def read_endpoint(app, path, account):
    """Probe-only Flask app. The synthetic owner is injected by the test."""
    from flask import Flask, abort, jsonify
    from internal.extension.database_extension import db
    from internal.model.conversation import Conversation, Message

    service = Flask(__name__)

    @service.get("/cases/<case_id>/messages/<uuid:message_id>")
    def read(case_id, message_id):
        with closing(sqlite3.connect(path)) as journal:
            record = journal.execute(
                "SELECT conversation,payload FROM evidence_turns WHERE owner=? AND case_id=? AND message=?",
                (str(account), case_id, str(message_id)),
            ).fetchone()
        if not record:
            abort(404)
        with app.app_context():
            message = db.session.get(Message, message_id)
            conversation = db.session.get(Conversation, message.conversation_id) if message else None
            if not conversation or conversation.created_by != account or str(conversation.id) != record[0]:
                abort(404)
            return jsonify(query=message.query, answer=message.answer, evidence=json.loads(record[1])["executions"])

    return service


def browser_reload(service, route, expected):
    from threading import Thread
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    with make_server("127.0.0.1", 0, service) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page()
                first = page.goto(f"http://127.0.0.1:{server.server_port}{route}")
                reload = page.reload()
                recovered = json.loads(page.locator("pre").inner_text())["evidence"]
                browser.close()
                return first.status == reload.status == 200 and recovered == expected
        finally:
            server.shutdown()
            thread.join()


def configure_test_app():
    from sqlalchemy.engine import make_url
    settings = dotenv_values(ROOT/"api/.env")
    db_url = make_url(settings["SQLALCHEMY_DATABASE_URI"])
    if db_url.host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("This probe expects a local PostgreSQL instance")
    os.environ["SQLALCHEMY_DATABASE_URI"] = db_url.set(database="llmops_qa_payrecon").render_as_string(hide_password=False)
    os.environ["REDIS_DB"] = "10"
    os.environ["CELERY_BROKER_DB"] = "12"
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    from app.http.app import app
    return app


def main():
    from internal.core.language_model.providers.openai.chat import Chat
    from internal.payrecon.reconcile import reconcile
    from internal.payrecon.store import Store
    from internal.payrecon.tools import CaseTools
    from internal.extension.database_extension import db

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("native","json","structured"), default="native")
    parser.add_argument("--language", choices=("en","zh"), default="en")
    parser.add_argument("--browser-reload", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out = args.out.resolve()
    app = configure_test_app()
    model = Chat(model="qwen-local", base_url="http://127.0.0.1:8091/v1", api_key="local-only",
                 features=["tool_call"], temperature=0, max_tokens=160, max_retries=0, timeout=35,
                 tiktoken_model_name="gpt-3.5-turbo", metadata={"pricing":{"unit":1,"input":0,"output":0}})

    results = {"generator": "round2 P0 hand-authored fixture", "model": "qwen-local", "temperature": 0,
               "format": args.mode, "language": args.language, "turns": []}
    account, app_id = uuid4(), uuid4()
    with TemporaryDirectory(prefix="payrecon-p0-") as tmp, app.app_context():
        if db.engine.url.database != "llmops_qa_payrecon":
            raise ValueError("The probe may only write to its PostgreSQL regression database")
        journal = Path(tmp)/"p0-turns.sqlite3"
        store = Store(tmp, account)
        combine, gap, bank = fixture(store, reconcile)
        assert all(row["id"] != bank for row in CaseTools(store, combine).query("bank"))
        english = (
            "Can this USD 400 payout be part of a combined bank credit? Check the available bank candidate and then compare related payouts.",
            "For this same payout, which days of bank statement coverage were supplied? Check the coverage.",
            "The bank credit for this payout is missing. Check statement coverage. Which specific day of bank data is missing?"
        )
        chinese = (
            "这笔 400 美元的出款有没有可能和另一笔合并到账？请查银行入账候选，再对比相关出款。",
            "还是这笔出款，你实际查了哪几天的银行账单？",
            "这笔出款查不到银行入账。请检查银行账单具体漏了哪一天。"
        )
        first, follow_up, missing = chinese if args.language == "zh" else english
        scenarios = [(combine,[first,follow_up]), (gap,[missing])]
        for case, questions in scenarios:
            conversation = uuid4()
            for question in questions:
                history = load_history(conversation, account)
                queries = CaseQueries(store, case)
                if args.mode == "native":
                    info = execute_turn(app, model, account, queries, question, history)
                else:
                    info = execute_structured(model, queries, question, history, enforce_schema=args.mode=="structured")
                mid = persist(journal, store, case, account, conversation, app_id, info)
                route = f"/cases/{case['id']}/messages/{mid}"
                reread = read_endpoint(app, journal, account).test_client().get(route)
                unauthorized = read_endpoint(app, journal, uuid4()).test_client().get(route)
                wrong_case = read_endpoint(app, journal, account).test_client().get(
                    f"/cases/{uuid4().hex}/messages/{mid}"
                )
                info.update(reread_status=reread.status_code, foreign_owner_status=unauthorized.status_code,
                            wrong_case_status=wrong_case.status_code,
                            same_evidence=reread.status_code == 200 and reread.json["evidence"] == info["executions"])
                results["turns"].append(info)
                print(info["tool_events"], info["seconds"], flush=True)
                args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8")

        if args.browser_reload:
            selected = results["turns"][0]
            route = f"/cases/{selected['case_id']}/messages/{selected['message_id']}"
            results["browser_reload"] = browser_reload(read_endpoint(app, journal, account), route, selected["executions"])
        a, b, c = results["turns"]
        first_names = a["tool_events"]
        dependent = any(e["tool"] == "compare_payout_group" and e["args"].get("bank_reference") == bank
                        and e["result"].get("groups") for e in a["executions"])
        results["checks"] = {
            "new_bank_evidence": any(bank in json_text(e["result"]) for e in a["executions"]),
            "dependent_tool_call": bool(dependent and "find_bank_candidates" in first_names
                                          and "compare_payout_group" in first_names
                                          and first_names.index("find_bank_candidates") < first_names.index("compare_payout_group")),
            "multi_turn_coverage": b["history_messages"] == 2 and "check_statement_coverage" in b["tool_events"],
            "correct_gap": any(e["result"].get("missing_dates") == ["2026-06-08"] for e in c["executions"]),
            "reread_persisted": all(t["same_evidence"] for t in (a,b,c)),
            "browser_reload_if_requested": results.get("browser_reload", not args.browser_reload),
            "tenant_denied": all(t["foreign_owner_status"] == 404 and t["wrong_case_status"] == 404
                                 for t in (a,b,c)),
            "finished_turns": all(t["agent_end"] for t in (a,b,c)),
            "human_state_preserved": all(store.case(k["id"])["state"] == "NEW" for k in (combine,gap)),
        }
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    print(results["checks"])
    return 0 if all(results["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
