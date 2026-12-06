import pytest
from internal.payrecon.domain import minor
from internal.payrecon.store import Store

def test_atomic_replay_and_isolation(tmp_path):
    store = Store(tmp_path, "a")
    header = "kind,id,channel,currency,amount,time\n"
    row = "payment,t,C1,USD,7.05,2026-01-01T00:00:00+08:00\n"
    raw = (header+row).encode()
    assert store.ingest("merchant","m",raw)["inserted"] == 1
    assert store.ingest("merchant","m",raw)["replayed"]
    with pytest.raises(ValueError):
        store.ingest("merchant","bad",(header+row.replace(",t,",",s,")+row.replace("7.05","7.06")).encode())
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM entries").fetchone()[0] == 1
        assert bytes(db.execute("SELECT raw FROM files").fetchone()[0]) == raw
    assert not Store(tmp_path, "b").board()["files"]
    assert minor("2.123","KWD") == 2123
    with pytest.raises(ValueError):
        minor("2.1","JPY")
