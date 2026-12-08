from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from threading import Barrier
from uuid import uuid4

from jsonschema import Draft202012Validator
import pytest

from internal.payrecon import dispatch, followup, followup_state, followup_tools, web
from internal.payrecon.domain import parse
from internal.payrecon.fixtures import sample_calendar_workday, sample_followup
from internal.payrecon.followup_tools import FollowupTools
from internal.payrecon.knowledge import approved_lookup, documents
from internal.payrecon.reconcile import RULES, rule_for
from internal.payrecon.settlement_calendar import PROFILE, snapshot_profile, settlement_due
from internal.payrecon.store import Store
from internal.payrecon.workday import bank_deadline, recheck_due, run_workday
from test_followup import ScriptedModel, case_paths, local_app, switch_owner


def test_import_contract_and_request_replay(tmp_path):
    store=Store(tmp_path,"merchant-a")
    raw=(b"kind,id,channel,currency,amount,time,payout\n\n"
         b'deposit,X,JadePay,USD,40,2026-06-01T15:00:00+08:00,"=sample"\n')
    span={"channel":"JadePay","currency":"USD","from":"2026-06-01","to":"2026-06-01"}
    saved=store.ingest("bank","source.csv",raw,coverage=[span],actor="merchant-a",request_key="a")
    assert store.ingest("bank","source.csv",raw,coverage=[span],request_key="a")["replayed"]
    report=store.import_quality("bank",saved["file"])
    assert report["rows"]==1 and report["uploader"]=="merchant-a"
    assert report["minor_totals_by_currency_and_kind"]=={"USD":{"deposit":4000}}
    assert parse("bank",raw)[1][0].row==3
    with pytest.raises(ValueError,match="请求编号"):
        store.ingest("bank","source.csv",raw.replace(b",40,",b",41,"),coverage=[span],request_key="a")
    with pytest.raises(ValueError,match="第 3 行"):
        store.ingest("bank","bad.csv",raw.replace(b'"=sample"',b'"=sample'))
    with pytest.raises(ValueError,match="声明"):
        store.ingest("bank","wrong-currency.csv",raw,coverage=[{**span,"currency":"JPY"}])
    with pytest.raises(KeyError):
        Store(tmp_path,"merchant-b").import_quality("bank",saved["file"])
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM files").fetchone()[0]==1


@pytest.mark.parametrize(("raw","error"),[
    (b"40.001","精度"),
    (b"1.000000000000000000000000000000000001","精度"),
    (b"1e-99999","精度"),
    (b"NaN","范围"),
    (b"Infinity","范围"),
])
def test_import_rejects_uncertain_amounts(raw,error):
    data=(b"kind,id,channel,currency,amount,time\ndeposit,X,JadePay,USD,"
          +raw+b",2026-06-01T15:00:00+08:00\n")
    with pytest.raises(ValueError,match=error):
        parse("bank",data)


def test_calendar_holiday_cutoff_and_versions():
    _,_,sources,_=sample_calendar_workday()
    payout=parse("channel",sources[1][2])[1][0]
    cedar=snapshot_profile("CedarPay",PROFILE,RULES)
    assert bank_deadline(payout,rule_for(payout),cedar).isoformat()=="2026-11-10T12:00:00+00:00"
    assert bank_deadline(payout,rule_for(payout)).isoformat()=="2026-11-08T10:00:00+00:00"
    raw=b"kind,id,channel,currency,amount,time\npayment,J,JadePay,USD,100,2026-09-30T20:00:00+08:00\n"
    payment=parse("merchant",raw)[1][0]
    jade=snapshot_profile("JadePay",PROFILE,RULES)
    rule=rule_for(payment,jade["rules"])
    assert rule["version"]=="jade-v2" and rule["rate"]=="0.025"
    assert settlement_due(payment,rule,jade).isoformat()=="2026-10-06T17:00:00+08:00"
    old=parse("merchant",raw.replace(b"2026-09-30",b"2026-06-30"))[1][0]
    assert rule_for(old,jade["rules"])["version"]=="jade-v1"


def test_due_pipeline_retains_identity_and_requires_human(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    config,initial,_=case_paths(client,4)
    assert not initial["cases"] and len(initial["waiting_details"])==1
    due=initial["waiting_details"][0]["due_at"]
    assert due=="2026-11-10T12:00:00+00:00"
    store=Store(tmp_path,owner)
    assert not recheck_due(store,datetime.fromisoformat("2026-11-10T11:59:59+00:00"))
    with store.connect() as db:
        original=db.execute("SELECT id FROM cases WHERE run_id=?",(initial["run"],)).fetchone()[0]
    results=recheck_due(store,datetime.fromisoformat(due))
    assert len(results)==1 and results[0]["case_id"]==original
    assert results[0]["recheck"]["outcome"]=="MISSING"
    assert not recheck_due(store,datetime.fromisoformat(due))
    queue=client.get("/payrecon/workday").json["data"]
    assert not queue["waiting_details"] and queue["cases"][0]["id"]==original
    assert queue["cases"][0]["missing"][0]["from"]=="2026-11-10"
    bank=client.post("/payrecon/imports",data={
        "source":"bank","file":(BytesIO(config["supplement"].encode()),"bank.csv"),
        "coverage":'{"channel":"CedarPay","currency":"USD","from":"2026-11-10","to":"2026-11-10"}',
    }).json["data"]
    path="/payrecon/cases/"+original
    current=client.post(path+"/recheck",json={"files":[bank["file_id"]]}).json["data"]
    assert current["recheck"]["outcome"]=="MATCHED"
    tools=FollowupTools(store,original,current["run"])
    execution=followup.ToolExecution(tools,["PR-CAL-BANK"],True,True)
    assert set(execution.actions())=={"stop","check_statement_coverage","recalculate_settlement"}
    assert tools.recalculate_settlement("PR-CAL-BANK",None,None).facts["reason"]=="already_matched"
    assert client.get(path).json["data"]["state"]=="WAITING_FOR_DATA"
    proof=next(e for e in current["recheck"]["evidence"] if e["kind"]=="deposit")
    assert client.get(path+"/evidence/"+proof["id"]).json["data"]["values"]["id"]=="PR-CAL-BANK"
    record=client.get(path).json["data"]
    request={"state":"RESOLVED","version":record["version"],"recheck_run":current["run"],"note":"核对银行与出款原件"}
    assert client.post(path+"/review",json=request).json["data"]["state"]=="RESOLVED"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM case_match_claims").fetchone()[0]==2
    switch_owner(client,uuid4().hex)
    assert client.get(path+"/evidence/"+proof["id"]).status_code==404


def test_concurrent_claims_do_not_reuse_a_bank_record(tmp_path, monkeypatch):
    client = local_app(tmp_path, monkeypatch)
    owner = uuid4().hex
    switch_owner(client, owner)
    scope, result, _ = case_paths(client, 3)
    cases = [case for case in result["cases"] if case["reference"] in {"PR-SPLIT-UNIQUE", "PR-SPLIT-AMBIGUOUS"}]
    assert len(cases) == 2
    store = Store(tmp_path, owner)
    start = Barrier(2, timeout=5)
    bank = "PR-SPLIT-UNIQUE-400"

    def claim(case):
        candidate = {"currency": "USD", "bank_reference": bank, "payout_ids": [case["reference"]]}
        start.wait()
        try:
            with store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                followup_state._claim_match(db, case["id"], scope["workday"]["channel"], candidate)
        except ValueError as exc:
            assert "已有不同的人工归属" in str(exc)
            return None
        return case

    with ThreadPoolExecutor(max_workers=2) as threads:
        winners = [case for case in threads.map(claim, cases) if case]
    assert len(winners) == 1
    winner = winners[0]
    with store.connect() as db:
        rows = db.execute("SELECT record_key,case_id FROM case_match_claims ORDER BY record_key").fetchall()
        assert [tuple(row) for row in rows] == [(f"deposit/{bank}", winner["id"]),
                                               (f"payout/{winner['reference']}", winner["id"])]


def test_hybrid_fixed_and_model_failure_are_distinct(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,run,(path,*_)=case_paths(client)
    store=Store(tmp_path,owner)
    case=path.rsplit("/",1)[1]
    def unexpected():
        raise AssertionError("A fixed question must not load a model")
    turn,_=followup_state.submit(store,case,uuid4().hex,"还有哪些账单需要补充？",run["run"])
    followup.process_turn(store,owner,case,turn,model_loader=unexpected,projector=lambda *_:None)
    first=followup_state.conversation(store,case)["turns"][0]
    assert first["result"]["route"]=="fixed" and first["result"]["model_calls"]==0
    assert first["steps"][0]["tool"]=="check_statement_coverage"
    def unavailable():
        raise ConnectionError("offline")
    second,_=followup_state.submit(store,case,uuid4().hex,"哪些入账可能合并且占用？",run["run"])
    followup.process_turn(store,owner,case,second,model_loader=unavailable,projector=lambda *_:None)
    latest=followup_state.conversation(store,case)["turns"][-1]
    assert latest["state"]=="PARTIAL" and latest["result"]["route"]=="fallback"
    assert store.case(case)["state"]=="NEW"


@pytest.mark.parametrize("variant", ["linked", "amount_only", "multiple", "truncated", "budget", "search_only", "invalid_pair"])
def test_combined_checks_after_model_stops(tmp_path, monkeypatch, variant):
    owner = uuid4().hex
    store = Store(tmp_path, owner)
    scope, cutoff, sources, _ = sample_followup()
    files = []
    for source, name, raw, first, last in sources:
        if source == "bank" and variant == "amount_only":
            raw = raw.replace(b"PR-P2-0610", b"")
        if source == "bank" and variant in {"multiple", "truncated"}:
            raw += raw.splitlines(keepends=True)[1].replace(b"PR-P2-BANK-7K3", b"PR-P2-BANK-SECOND")
        saved = store.ingest(source, name, raw, coverage=[{**scope, "from": first, "to": last}])
        files.append(f"{source}:{saved['file']}")
    if variant == "truncated":
        monkeypatch.setattr(followup_tools, "BANK_LIMIT", 1)
    if variant == "budget":
        monkeypatch.setattr(followup, "MAX_TOOLS", 3)

    batch = run_workday(store, cutoff, scope, files)
    case = next(row["id"] for row in store.board(batch["run"])["cases"] if row["reference"] == "PR-P2-PAYOUT-A")
    initial_state = store.case(case)["state"]
    question = "请查银行入账候选" if variant == "search_only" else "这笔出款是否与另一笔一起入账？查一下资金归属。"
    turn_id, _ = followup_state.submit(store, case, uuid4().hex, question, batch["run"])
    bank_reference = "PR-P2-BANK-7K3"
    second_action = ("check_statement_coverage", bank_reference) if variant == "invalid_pair" else ("stop", "")
    model = ScriptedModel([("find_bank_candidates", ""), second_action])
    followup.process_turn(store, owner, case, turn_id, model_loader=lambda: model, projector=lambda *_: None)

    turn = followup_state.conversation(store, case)["turns"][-1]
    assert turn["result"]["model_calls"] == 2 and store.case(case)["state"] == initial_state
    assert turn["steps"][0]["tool"] == "find_bank_candidates" and "trigger" not in turn["steps"][0]
    if variant in {"linked", "invalid_pair"}:
        schema = Draft202012Validator(model.schemas[1])
        assert schema.is_valid({"tool": "check_statement_coverage", "bank_reference": ""})
        assert schema.is_valid({"tool": "lookup_payout_group", "bank_reference": bank_reference})
        assert not schema.is_valid({"tool": "check_statement_coverage", "bank_reference": bank_reference})
    if variant in {"linked", "amount_only"}:
        assert turn["state"] == "COMPLETE"
        assert [step["tool"] for step in turn["steps"][1:]] == [
            "lookup_payout_group", "check_match_ownership", "recalculate_settlement",
        ]
        assert all(step["trigger"] == "answer_completion" for step in turn["steps"][1:])
        candidate, = turn["result"]["candidates"]
        assert candidate["eligible_for_review"] is (variant == "linked")
        assert candidate["expected"] == candidate["actual"] == 100_000
        bank_proof = turn["steps"][-1]["evidence"][0]
        assert store.original(case, bank_proof["id"])["values"]["id"] == candidate["bank_reference"]
    else:
        assert turn["state"] == "PARTIAL" and not turn["result"]["candidates"] and len(turn["steps"]) == 1
        if variant == "budget":
            assert turn["result"]["issue"] == "tool_budget_reached"
        if variant == "invalid_pair":
            assert turn["result"]["issue"] == "invalid_tool_decision"


def test_dispatch_recovers_and_stale_lease_cannot_publish(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,run,(path,*_)=case_paths(client)
    store=Store(tmp_path,owner)
    case=path.rsplit("/",1)[1]
    start=1_000_000
    monkeypatch.setattr(dispatch,"time",lambda: start)
    monkeypatch.setattr(followup_state,"time",lambda: start)
    turn,_=followup_state.submit(store,case,uuid4().hex,"重新核算工单金额",run["run"])
    def offline(*_):
        raise ConnectionError("test broker")
    assert not dispatch.deliver(store,case,turn,offline)
    assert dispatch.recover(store,offline)["inspected"]==0
    start+=15
    assert dispatch.recover(store,lambda *_:None)["delivered_or_active"]==1
    stale=followup_state.claim(store,case,turn)
    assert stale and followup_state.reserve_decision(store,stale,1,4096,20000)
    start+=301
    present=followup_state.claim(store,case,turn)
    assert present and stale["lease"]!=present["lease"] and present["attempts"]==2
    with pytest.raises(RuntimeError,match="stale"):
        followup_state.record_step(store,stale,1,{})
    assert not followup_state.save_for_projection(store,stale,{})
    assert not followup_state.reserve_decision(store,present,1,4096,4096)


def test_knowledge_fallback_rejects_wrong_version_and_altered_text():
    source={key:text for key,_,text in documents()}
    result=approved_lookup("手续费","jade-v2",lambda *_:[
        {"id":"jade-v1","text":source["jade-v1"]},
        {"id":"jade-v2","text":"altered evidence"},
    ])
    assert "jade-v1" not in {item["id"] for item in result}
    assert next(item["text"] for item in result if item["id"]=="jade-v2")==source["jade-v2"]
    assert {item["source"] for item in result}=={"structured_rule_fallback"}


def test_rejected_action_preserves_case_and_logs_no_fiction(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,run,(path,*_)=case_paths(client)
    case=path.rsplit("/",1)[1]
    store=Store(tmp_path,owner)
    turn,_=followup_state.submit(store,case,uuid4().hex,"请帮我查这笔出款",run["run"])
    model=ScriptedModel([("find_bank_candidates","foreign-reference")])
    followup.process_turn(store,owner,case,turn,model_loader=lambda:model,projector=lambda *_:None)
    result=followup_state.conversation(store,case)["turns"][0]
    assert result["state"]=="PARTIAL" and result["result"]["issue"]=="invalid_tool_decision"
    assert result["steps"]==[] and store.case(case)["state"]=="NEW"
