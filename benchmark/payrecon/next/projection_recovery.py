"""Verify projection boundaries with an isolated PostgreSQL cluster and synthetic cases."""

from contextlib import closing
import hashlib
import json
from shutil import copytree
import sqlite3
from time import perf_counter
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage
import psycopg2
import requests
from sqlalchemy.exc import OperationalError

from internal.payrecon.followup import process_turn, project_message
from internal.payrecon.store import Store
from internal.payrecon.web import owner_active
from live_smoke import authenticate


class ProjectionInterrupted(BaseException):
    """Simulate loss of the acknowledgement after a successful PostgreSQL commit."""


class ControlledModel:
    def __init__(self):
        self.calls = 0

    def bind(self, **_):
        return self

    def invoke(self, _):
        self.calls += 1
        tool = "check_statement_coverage" if self.calls == 1 else "stop"
        return AIMessage(
            content=json.dumps({"tool": tool, "bank_reference": ""}),
            usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        )


def message_rows(dsn, turn_id):
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as db, db.cursor() as cursor:
        cursor.execute(
            """SELECT m.answer, m.created_by, m.conversation_id, m.total_token_count
               FROM message m JOIN conversation c ON m.conversation_id=c.id
               WHERE m.id=%s AND m.invoke_from='payrecon' AND c.created_by=m.created_by""",
            (turn_id,),
        )
        return [(answer, UUID(str(owner)).hex, UUID(str(thread)).hex, tokens)
                for answer, owner, thread, tokens in cursor.fetchall()]


def journal(store, turn_id):
    with store.connect() as db:
        row = db.execute("""SELECT t.*, c.conversation_id FROM case_turns t
                            JOIN case_conversations c ON t.case_id=c.case_id WHERE t.id=?""", (turn_id,)).fetchone()
    return dict(row)


def verify_projection_recovery(api, out, accounts, dsn, stop_pg, start_pg, restart_worker, await_turn):
    from app.http.app import app

    pending = []
    for failpoint, account in accounts.items():
        with requests.Session() as client:
            client.trust_env = False
            authenticate(client, api, account["login"])
            seed = client.post(api + "/payrecon/demo?workflow=2", json={}, timeout=15).json()["data"]
            batch = client.post(api + "/payrecon/runs", json={
                key: seed[key] for key in ("as_of", "files", "workday")
            }, timeout=15).json()["data"]["run"]
            case = client.get(api + "/payrecon/workday", timeout=15).json()["data"]["cases"][0]["id"]
            endpoint = "/payrecon/cases/" + case
            receipt = client.post(api + endpoint + "/conversation/turns", json={
                "query": "请核实这笔款的账单覆盖和缺少的证据。",
                "snapshot": batch, "request_id": str(uuid4()),
            }, timeout=15).json()["data"]
        owner, turn_id = account["owner"], receipt["turn_id"]
        store = Store(out / "ledger", owner)
        fixture = ControlledModel()
        captured_faults = []

        def projector(turn, account_id, result):
            if failpoint == "before_commit":
                stop_pg()
                try:
                    project_message(turn, account_id, result)
                except OperationalError:
                    captured_faults.append("OperationalError")
                    raise
                finally:
                    start_pg()
            else:
                project_message(turn, account_id, result)
                raise ProjectionInterrupted()

        with app.app_context():
            try:
                process_turn(store, owner, case, turn_id, model_loader=lambda: fixture, projector=projector,
                             authorized=lambda uid: owner_active(uid, store, turn_id))
            except ProjectionInterrupted:
                captured_faults.append("simulated_ack_loss")
        saved = journal(store, turn_id)
        messages = len(message_rows(dsn, turn_id))
        assert saved["state"] == "SYNC_PENDING" and saved["attempts"] == 1 and fixture.calls == 2
        if failpoint == "before_commit":
            assert captured_faults == ["OperationalError"] and messages == 0
            assert saved["issue"] == "message_sync_pending"
        else:
            assert captured_faults == ["simulated_ack_loss"] and messages == 1 and saved["lease"]
            # Advance only this synthetic job instead of waiting a full lease interval.
            with store.connect() as db:
                db.execute("UPDATE case_turns SET lease_until=0 WHERE id=?", (turn_id,))
        with requests.Session() as client:
            client.trust_env = False
            authenticate(client, api, account["login"])
            pending_view = client.get(api + endpoint + "/conversation", timeout=15).json()["data"]
            preview = next(item for item in pending_view["turns"] if item["id"] == turn_id)
            assert preview["state"] == "SYNC_PENDING" and preview["result"] is None
            assert preview["steps"][0]["tool"] == "check_statement_coverage"
        pending.append((failpoint, account, endpoint, store, saved, captured_faults[0], messages))

    restart_worker()
    evidence = {}
    for failpoint, account, endpoint, store, saved, fault, original_messages in pending:
        with requests.Session() as client:
            client.trust_env = False
            authenticate(client, api, account["login"])
            turn = await_turn(client, endpoint, saved["id"])
        after = journal(store, saved["id"])
        rows = message_rows(dsn, saved["id"])
        original_result = json.loads(saved["result"])
        assert turn["state"] == "COMPLETE" and after["attempts"] == saved["attempts"]
        assert after["result"] == saved["result"]
        assert rows == [(original_result["answer"], UUID(account["owner"]).hex, saved["conversation_id"], 30)]
        evidence[failpoint] = {"fault": fault, "previous_state": "SYNC_PENDING", "previous_messages": original_messages,
                               "execution_attempts": after["attempts"], "model_calls": original_result["model_calls"],
                               "lease_advanced_in_test": failpoint == "after_commit", "projected_messages": len(rows),
                               "state": turn["state"], "same_journal_result": True}
    return {"status": "PASS", "model": "controlled fixture", "recovery": "existing Celery delivery", "cases": evidence}


def verify_cold_restore(out, dsn, smoke, owner, sqlite_backup, stop_pg, start_pg):
    """Copy a cleanly stopped synthetic cluster and start a second copy on loopback."""
    started = perf_counter()
    turn_id = smoke["turn_id"]
    original = message_rows(dsn, turn_id)
    assert len(original) == 1 and original[0][1] == UUID(owner).hex
    stop_pg()
    source, backup, restored = (out / name for name in ("pgdata", "postgres-physical-backup", "postgres-restored"))
    assert not (source / "postmaster.pid").exists()
    copytree(source, backup)
    restore_started = perf_counter()
    copytree(backup, restored)
    start_pg(restored)
    assert message_rows(dsn, turn_id) == original
    local = (out / "sqlite-restored" / "ledger.sqlite3").resolve(strict=True)
    with local.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == sqlite_backup["sha256"]
    with closing(sqlite3.connect(local.as_uri() + "?mode=ro", uri=True)) as ledger:
        turn = ledger.execute("""SELECT t.state, c.conversation_id, t.result FROM case_turns t
                                 JOIN case_conversations c ON t.case_id=c.case_id WHERE t.id=?""", (turn_id,)).fetchone()
    assert turn[0] == "COMPLETE" and turn[1] == original[0][2]
    assert json.loads(turn[2])["answer"] == original[0][0]
    return {"status": "PASS", "method": "quiesced same-version physical cluster copy",
            "restored_message_count": len(original), "sqlite_sha_matches": True, "journal_and_projection_match": True,
            "restore_seconds": round(perf_counter() - restore_started, 3),
            "backup_and_restore_seconds": round(perf_counter() - started, 3)}
