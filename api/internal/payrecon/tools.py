"""Tenant-bound finite tools over a reconciliation snapshot."""
import json
from collections import deque

from .store import now

GROUPS = {"ledger":{"order","payment","event"}, "refunds":{"refund","refund_line","chargeback","chargeback_line"},
          "settlement":{"charge","fee","adjustment","batch"}, "bank":{"payout","deposit"}}


class CaseTools:
    def __init__(self, store, case):
        self.case = case
        self.store = store
        detail = case["detail"]
        self.scope = (case["run"],detail["channel"])
        self.rows = {}
        self.edges = []
        self.truncated = False
        queue = deque()
        for row in detail["records"]:
            node = row["kind"]+"/"+row["id"]
            self.rows[node] = row
            queue.append(node)
        seen = set()
        with store.connect() as db:
            while queue and len(self.rows)<=200:
                key=queue.popleft()
                if key in seen:
                    continue
                seen.add(key)
                edges=db.execute("SELECT src,dst,basis FROM edges WHERE run=? AND channel=? AND (src=? OR dst=?) LIMIT 202",
                                 (*self.scope,key,key))
                for src,dst,basis in edges:
                    edge=(src,dst,basis)
                    if edge not in self.edges:
                        self.edges.append(edge)
                    other=src if key==dst else dst
                    if other in self.rows:
                        continue
                    kind,ident=other.split("/",1)
                    hit=db.execute("SELECT data FROM snapshot WHERE run=? AND channel=? AND kind=? AND id=?",
                                   (*self.scope,kind,ident)).fetchone()
                    if hit:
                        self.rows[other]=json.loads(hit[0])
                        queue.append(other)
                    if len(self.rows)>200:
                        self.truncated=True
                        break

    def query(self, name):
        if name not in GROUPS:
            raise ValueError("未知调查工具")
        return [r for r in self.rows.values() if r["kind"] in GROUPS[name]]

    def history(self):
        d=self.case["detail"]
        with self.store.connect() as db:
            return [dict(r) for r in db.execute("SELECT case_id,conclusion,version,recorded FROM memories WHERE channel=? AND currency=? AND category=? AND version=? AND expires>? AND case_id<>? ORDER BY recorded DESC LIMIT 3",
                                                 (d["channel"],d["currency"],d["type"],d.get("rule") or "",now(),self.case["id"]))]

    def amounts(self):
        d=self.case["detail"]
        return dict(expected=d["expected"],actual=d["actual"],difference=d["difference"],currency=d["currency"],
                    unit="minor",operation="actual - expected",basis=d["basis"],
                    inputs=[dict(kind=r["kind"],id=r["id"],minor=r["amount"],file=r["file"],row=r["row"]) for r in d["records"]])
