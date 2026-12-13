"""Downgrade safety for existing and newly opened ledger connections."""

from contextlib import closing
import sqlite3

import pytest

from internal.payrecon.store import SCHEMA, Store


def test_upgrade_fences_previously_prepared_writes(tmp_path):
    path = Store.account_path(tmp_path, "owner")
    with closing(sqlite3.connect(path)) as old:
        old.executescript(SCHEMA)
        sql = "INSERT INTO runs(id) VALUES (?)"
        old.execute(sql, ("past",))
        old.commit()
        upgraded = Store(tmp_path, "owner")
        assert old.execute("SELECT id FROM runs").fetchone()[0] == "past"
        with pytest.raises(sqlite3.OperationalError, match="payrecon_writer_v2"), old:
            old.execute(sql, ("late",))
        with upgraded.connect() as db:
            assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
            db.execute(sql, ("current",))


def test_protection_covers_all_tables_and_recovers_missing_trigger(tmp_path):
    store = Store(tmp_path, "owner")
    with store.connect() as db:
        db.execute("DROP TRIGGER pr_v2_cases_UPDATE")
    Store(tmp_path, "owner")
    with closing(sqlite3.connect(store.path)) as old:
        tables = {row[0] for row in old.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        names = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        assert all(f"pr_v2_{table}_{op}" in names for table in tables for op in ("INSERT","UPDATE","DELETE"))
        for sql in ("UPDATE cases SET state='RESOLVED'", "DELETE FROM case_match_claims",
                    "INSERT INTO runs(id) VALUES ('bad')"):
            with pytest.raises(sqlite3.OperationalError, match="payrecon_writer_v2"), old:
                old.execute(sql)
        old.create_function("payrecon_writer_v2", 0, lambda: 0)
        with pytest.raises(sqlite3.IntegrityError, match="incompatible"), old:
            old.execute("INSERT INTO runs(id) VALUES ('bad')")
