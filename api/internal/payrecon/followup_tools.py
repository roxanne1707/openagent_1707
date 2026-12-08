"""Read-only tools over one PayRecon case and one immutable batch snapshot."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import combinations
import json
from zoneinfo import ZoneInfo

from .domain import Entry, KINDS
from .reconcile import rule_for
from .tools import CaseTools
from .workday import bank_deadline, gaps, merge_coverage

BANK_LIMIT = 12
PAYOUT_LIMIT = 16
SPLIT_BANK_LIMIT = 20
SPLIT_MAX_ENTRIES = 3
SPLIT_GROUP_LIMIT = 6
TOOL_TITLES = {
    "check_statement_coverage": "核对银行账单覆盖",
    "find_bank_candidates": "查找银行入账候选",
    "find_split_deposits": "核查分笔到账",
    "lookup_payout_group": "查询相关出款",
    "check_match_ownership": "核对凭证归属",
    "recalculate_settlement": "复算出款与入账",
}


@dataclass
class ToolResult:
    facts: dict
    records: list[dict] = field(default_factory=list)


def record_view(row):
    return {"record":row["id"],"kind":row["kind"],"currency":row["currency"],"minor":row["amount"],
            "time":row["original_time"],"batch":row["batch"],"reference":row["payout"]}


class FollowupTools:
    def __init__(self, store, case_id, snapshot):
        self.store = store
        case = store.case(case_id)
        with store.connect() as db:
            recheck = db.execute("SELECT result FROM case_rechecks WHERE case_id=? AND run_id=?",
                                 (case_id,snapshot)).fetchone()
            if snapshot != case["run"] and not recheck:
                raise KeyError(snapshot)
            run = db.execute("SELECT result FROM runs WHERE id=?",(snapshot,)).fetchone()
        self.run = json.loads(run["result"])
        self.detail = case["detail"]
        self.rechecked_amounts = None
        if recheck:
            check = json.loads(recheck["result"])
            found = next((item for item in check["findings"] if item["type"]==self.detail["type"]), None)
            if found or check["findings"]:
                self.detail = found or check["findings"][0]
            elif check["outcome"]=="MATCHED":
                expected=self.detail.get("expected")
                matched=check.get("matched_amount")
                source_rows=[{**row,"id":row["record"]} for row in check["evidence"]]
                self.rechecked_amounts=ToolResult(
                    {"expected":expected,"actual":matched,
                     "difference":matched-expected if expected is not None and matched is not None else None,
                     "currency":self.detail["currency"],"basis":"latest_recheck"},source_rows[:PAYOUT_LIMIT])
        self.snapshot = snapshot
        self.channel = self.detail["channel"]
        self.currency = self.detail["currency"]
        self.observed = datetime.fromisoformat(self.run["as_of"])
        self.root = self.detail["records"][0]
        self.payout = self.root if self.root["kind"]=="payout" else None
        if self.payout is None:
            context = {**case,"run":snapshot,"detail":self.detail}
            related = [row for row in CaseTools(store,context).query("bank")
                       if row["kind"]=="payout" and row["currency"]==self.currency]
            if len(related)==1:
                self.payout=related[0]
        self.cutoff = self.observed
        if self.payout:
            self.start = datetime.fromisoformat(self.payout["time"])
            self.cutoff = min(self.observed,self.start+timedelta(days=7))

    def _select(self, kind, condition, params, order, order_params, limit):
        # Conditions and order expressions are only provided by the typed methods below.
        with self.store.connect() as db:
            rows = db.execute(f"""SELECT data FROM snapshot
                WHERE run=? AND channel=? AND currency=? AND kind=? AND ({condition})
                ORDER BY {order} LIMIT ?""",
                (self.snapshot,self.channel,self.currency,kind,*params,*order_params,limit+1)).fetchall()
        return [json.loads(r[0]) for r in rows[:limit]], len(rows)>limit

    def check_statement_coverage(self):
        anchor=self.payout or self.root
        entry=Entry(**anchor)
        calendar=self.run.get("calendar")
        rule=rule_for(entry,calendar["rules"] if calendar else None)
        due=bank_deadline(entry,rule,calendar)
        until=self.observed.astimezone(ZoneInfo(rule["tz"])).date() if rule else self.observed.date()
        scope={"source":"bank","channel":self.channel,"currency":self.currency,
               "from":anchor["business_date"],"to":max(anchor["business_date"],until.isoformat())}
        declared=[span for span in self.run.get("coverage",[]) if all(
            span[key]==scope[key] for key in ("source","channel","currency"))]
        return ToolResult({"scope":scope,"covered":declared,"missing":gaps(scope,list(merge_coverage(declared))),
                           "file_bound":bool(self.run.get("workday")),"observed_at":self.run["as_of"],
                            "bank_window":{"due_at":due.isoformat(),"rule":rule["version"],
                                           **({"calendar":calendar["id"]} if calendar else {}),
                                          "elapsed":self.observed>=due} if due else None},[anchor])

    def find_bank_candidates(self):
        if not self.payout:
            return ToolResult({"candidates":[],"reason":"payout_not_unique","truncated":False})
        anchor=self.payout
        rows,truncated=self._select(
            "deposit","json_extract(data,'$.time') BETWEEN ? AND ? AND "
            "(json_extract(data,'$.amount')>=? OR json_extract(data,'$.payout')=? OR (json_extract(data,'$.batch')=? AND ?<>''))",
            (self.start.isoformat(),self.cutoff.isoformat(),max(1,anchor["amount"]),anchor["id"],anchor["batch"],anchor["batch"]),
            "(json_extract(data,'$.payout')=?) DESC, (json_extract(data,'$.batch')=? AND ?<>'') DESC, id",
            (anchor["id"],anchor["batch"],anchor["batch"]),BANK_LIMIT,
        )
        candidates=[{"bank_reference":row["id"],"minor":row["amount"],"currency":row["currency"],
                     "date":row["business_date"],"batch":row["batch"]} for row in rows]
        return ToolResult({"candidates":candidates,"truncated":truncated,"from":self.start.isoformat(),
                           "to":self.cutoff.isoformat()}, rows)

    def find_split_deposits(self):
        """Find amount-only combinations from unallocated deposits on the case snapshot."""
        anchor = self.payout
        if not anchor or anchor["amount"] <= 0:
            return ToolResult({"reason":"payout_not_unique","groups":[],"excluded":[],"truncated":False})
        facts = {"payout":anchor["id"],"expected":anchor["amount"],"currency":self.currency,
                 "from":self.start.isoformat(),"to":self.cutoff.isoformat(),"max_entries":SPLIT_MAX_ENTRIES,
                 "groups":[],"group_count":0,"excluded":[],"truncated":False}
        if self.rechecked_amounts is not None:
            return ToolResult({**facts,"reason":"payout_already_linked"},[anchor])
        rows,truncated = self._select(
            "deposit","json_extract(data,'$.time') BETWEEN ? AND ? AND json_extract(data,'$.amount') BETWEEN 1 AND ?",
            (facts["from"],facts["to"],anchor["amount"]-1),
            "json_extract(data,'$.time'), id",(),SPLIT_BANK_LIMIT,
        )
        payout_key = "payout/" + anchor["id"]
        ownership = self._match_ownership([payout_key,*["deposit/"+row["id"] for row in rows]])
        if payout_key in ownership["human_claims"] or any(link["payout"]==anchor["id"] for link in ownership["links"]):
            return ToolResult({**facts,"reason":"payout_already_linked"},[anchor])
        if ownership["truncated"]:
            return ToolResult({**facts,"reason":"ownership_limit","truncated":True},[anchor,*rows])

        linked = {}
        for link in ownership["links"]:
            linked.setdefault(link["bank_reference"],set()).add(link["payout"])
        available = []
        excluded = []
        for row in rows:
            ref = row["id"]
            claim = ownership["human_claims"].get("deposit/"+ref)
            if claim:
                excluded.append({"record":ref,"basis":"human_match","payout_ids":claim[1]})
            elif ref in linked:
                excluded.append({"record":ref,"basis":"snapshot_match","payout_ids":sorted(linked[ref])})
            elif row["payout"] and row["payout"] != anchor["id"]:
                excluded.append({"record":ref,"basis":"different_payout_reference","payout_ids":[],"reference":row["payout"]})
            elif row["batch"] and anchor["batch"] and row["batch"] != anchor["batch"]:
                excluded.append({"record":ref,"basis":"different_batch","payout_ids":[],"reference":row["batch"]})
            else:
                available.append(row)

        groups = []
        for size in range(2,SPLIT_MAX_ENTRIES+1):
            for group in combinations(available,size):
                total = sum(row["amount"] for row in group)
                if total == anchor["amount"]:
                    groups.append({"bank_references":[row["id"] for row in group],"total":total})
        return ToolResult({**facts,"groups":groups[:SPLIT_GROUP_LIMIT],"group_count":len(groups),
                           "excluded":excluded,"truncated":truncated},[anchor,*rows])

    def _bank(self, reference):
        if not self.payout:
            raise ValueError("工单没有唯一可用的出款")
        rows,_=self._select("deposit","id=? AND json_extract(data,'$.time') BETWEEN ? AND ?",
                            (reference,self.start.isoformat(),self.cutoff.isoformat()),"id",(),1)
        if not rows:
            raise ValueError("入账编号不属于本工单的查找窗口")
        return rows[0]

    def lookup_payout_group(self, bank_reference):
        bank=self._bank(bank_reference)
        anchor=self.payout
        explicit=[]
        citation=None
        reference=bank["payout"]
        if reference.startswith("["):
            raw=json.loads(reference)
            if not isinstance(raw,list) or len(raw)>PAYOUT_LIMIT or not all(isinstance(key,str) for key in raw):
                return ToolResult({"bank_reference":bank["id"],"groups":[],"link_basis":None,
                                   "anchor_in_group":False,"truncated":True},[bank])
            explicit=list(dict.fromkeys(raw))
            citation="bank_payout_reference"
        elif reference:
            explicit=[reference]
            citation="bank_payout_reference"

        predicate="json_extract(data,'$.time')<=? AND json_extract(data,'$.amount')>0"
        params=[bank["time"]]
        if explicit:
            predicate+=" AND id IN ("+",".join("?" for _ in explicit)+")"
            params.extend(explicit)
        elif bank["batch"] and bank["batch"]==anchor["batch"]:
            predicate+=" AND json_extract(data,'$.batch')=?"
            params.append(bank["batch"])
            citation="shared_settlement_batch"
        else:
            predicate+=" AND json_extract(data,'$.time') BETWEEN ? AND ?"
            params.extend(((self.start-timedelta(days=2)).isoformat(),bank["time"]))
        rows,truncated=self._select("payout",predicate,params,"id",(),PAYOUT_LIMIT)

        included=any(row["id"]==anchor["id"] for row in rows)
        if citation:
            refs={row["id"] for row in rows}
            complete=not truncated and included and (not explicit or refs==set(explicit))
            groups=[rows] if complete else []
            if citation=="shared_settlement_batch":
                others,_=self._select("deposit","json_extract(data,'$.batch')=? AND id<>?",
                                     (bank["batch"],bank["id"]),"id",(),1)
                if others:
                    citation=None
        elif bank["amount"]==anchor["amount"] and included:
            groups=[[anchor]]
        elif included:
            groups=[[anchor,row] for row in rows if row["id"]!=anchor["id"] and
                    row["amount"]+anchor["amount"]==bank["amount"]]
        else:
            groups=[]
        return ToolResult({"bank_reference":bank["id"],"groups":[[record_view(row) for row in group] for group in groups],
                           "link_basis":citation,"anchor_in_group":included,"truncated":truncated},[bank,*rows])

    def check_match_ownership(self, bank_reference, payouts):
        bank=self._bank(bank_reference)
        payout_ids=set(payouts)
        nodes=["deposit/"+bank["id"],*sorted("payout/"+item for item in payout_ids)]
        return ToolResult({"bank_reference":bank["id"],**self._match_ownership(nodes)},[bank])

    def _match_ownership(self, nodes):
        placeholders=",".join("?" for _ in nodes)
        with self.store.connect() as db:
            db.execute("BEGIN")
            rows=db.execute(f"""SELECT src,dst,basis FROM edges WHERE run=? AND channel=? AND currency=?
               AND (src IN ({placeholders}) OR dst IN ({placeholders}))
               AND ((src LIKE 'deposit/%' AND dst LIKE 'payout/%') OR
                    (src LIKE 'payout/%' AND dst LIKE 'deposit/%'))
               ORDER BY src,dst LIMIT 129""",(self.snapshot,self.channel,self.currency,*nodes,*nodes)).fetchall()
            claims=db.execute(f"""SELECT record_key,group_key FROM case_match_claims
               WHERE channel=? AND currency=? AND record_key IN ({placeholders})""",
               (self.channel,self.currency,*nodes)).fetchall()

        links=[]
        for src,dst,basis in rows[:128]:
            credit,payout=(src,dst) if src.startswith("deposit/") else (dst,src)
            links.append({"bank_reference":credit.split("/",1)[1],"payout":payout.split("/",1)[1],"basis":basis})
        claimed={key:json.loads(group) for key,group in claims}
        return {"links":links,"human_claims":claimed,"truncated":len(rows)>128}

    def recalculate_settlement(self, bank_reference, group, ownership, search_truncated=False):
        if not bank_reference:
            if self.rechecked_amounts is not None:
                return self.rechecked_amounts
            return ToolResult({"expected":self.detail.get("expected"),"actual":self.detail.get("actual"),
                               "difference":self.detail.get("difference"),"currency":self.currency,
                               "basis":"case_snapshot"},self.detail["records"][:PAYOUT_LIMIT])
        bank=self._bank(bank_reference)
        if self.rechecked_amounts is not None:
            return ToolResult({"bank_reference":bank_reference,"reason":"already_matched",
                               "currency":self.currency},[bank])
        rows=group["groups"]
        if len(rows)!=1:
            return ToolResult({"bank_reference":bank_reference,"reason":"multiple_groups" if rows else "no_group",
                               "amount_on_bank":bank["amount"],"currency":self.currency},[bank])
        members=rows[0]
        payout_ids=sorted(row["record"] for row in members)
        amounts=(sum(row["minor"] for row in members),bank["amount"])
        conflict=any((link["bank_reference"]==bank_reference and link["payout"] not in payout_ids) or
                     (link["payout"] in payout_ids and link["bank_reference"]!=bank_reference)
                     for link in ownership["links"])
        signature=[bank_reference,payout_ids]
        conflict=conflict or any(item!=signature for item in ownership["human_claims"].values())
        truncated=search_truncated or group["truncated"] or ownership["truncated"]
        verified=bool(group["link_basis"] and not truncated and not conflict and amounts[0]==amounts[1])
        return ToolResult({"bank_reference":bank_reference,"payout_ids":payout_ids,"expected":amounts[0],
                           "actual":amounts[1],"difference":amounts[1]-amounts[0],"currency":self.currency,
                           "link_basis":group["link_basis"],"ownership_conflict":conflict,"truncated":truncated,
                           "eligible_for_review":verified},[bank])


def original_evidence(row):
    source=next(source for source,kinds in KINDS.items() if row["kind"] in kinds)
    return {**record_view(row),"file":row["file"],"row":row["row"],"source_system":source,
            "evidence_type":"original_record"}
