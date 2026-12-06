"""Consent-scoped research memory. Only finite vocabulary is persisted."""
from contextlib import closing
import sqlite3
import time

TOPICS = {"budget": ("budget", "费用", "预算", "成本", "cost"), "release": ("release", "发布", "版本"),
          "timing": ("timing", "延迟", "时间", "latency"), "quality": ("quality", "质量", "准确率")}


def topic_of(query):
    return next((key for key, words in TOPICS.items() if any(w in query.casefold() for w in words)), None)


class Memory:
    def __init__(self, path, account, app, enabled):
        self.path, self.scope, self.enabled = path, (str(account), str(app)), enabled

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS research_memory (
            account TEXT, app TEXT, slot TEXT, kind TEXT, value TEXT, updated REAL,
            PRIMARY KEY(account, app, slot))""")
        return db

    def _store(self, slot, kind, value):
        if self.enabled:
            with closing(self.connect()) as db, db:
                db.execute("INSERT INTO research_memory VALUES(?,?,?,?,?,?) ON CONFLICT(account,app,slot) "
                           "DO UPDATE SET value=excluded.value,updated=excluded.updated",
                           (*self.scope, slot, kind, value, time.time()))

    def preference(self, value):
        if value not in {"concise", "detailed", "table"}:
            raise ValueError("Unsupported format")
        self._store("format", "semantic", value)

    def episode(self, topic, outcome):
        if topic in TOPICS and outcome in {"verified", "needs_more_sources"}:
            self._store(topic, "episodic", outcome)

    def delete(self, slot):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM research_memory WHERE account=? AND app=? AND slot=?", (*self.scope, slot))

    def items(self):
        if not self.enabled:
            return []
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("SELECT slot,kind,value,updated FROM research_memory "
                        "WHERE account=? AND app=? ORDER BY updated DESC", self.scope)]

    def recall(self, query, budget=96):
        topic = topic_of(query)
        ranked = [r for r in self.items() if r["slot"] in {"format", topic}]
        ranked.sort(key=lambda r: (r["kind"]=="semantic", r["updated"]), reverse=True)
        selected = []
        for r in ranked:
            note = {k:r[k] for k in ("slot", "value")}
            size = len(str(note).encode())
            if size <= budget:  # byte bound is conservative for byte-level tokenizers
                budget -= size
                selected.append(note)
        return selected

