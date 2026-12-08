"""Contract tests for scoped turns, recovered projection and human-only match review."""
import json
from uuid import uuid4

from flask import Flask
from flask_login import LoginManager
from langchain_core.messages import AIMessage
import pytest

from internal.payrecon import followup, followup_state, followup_tools, web
from internal.payrecon.fixtures import sample_followup, sample_workday
from internal.payrecon.followup_tools import FollowupTools
from internal.payrecon.store import Store
from internal.payrecon.workday import run_workday
from test_api import Account


class ScriptedModel:
    def __init__(self, actions):
        self.actions=iter(actions)
        self.tool_options=[]
        self.schemas=[]

    def bind(self, *, response_format, **_):
        schema = response_format["json_schema"]["schema"]
        self.schemas.append(schema)
        self.tool_options.append([branch["properties"]["tool"]["const"] for branch in schema["anyOf"]])
        return self

    def invoke(self, _):
        name,ref=next(self.actions)
        return AIMessage(content=json.dumps({"tool":name,"bank_reference":ref}),usage_metadata={
            "input_tokens":15,"output_tokens":5,"total_tokens":20,
        })


def local_app(tmp_path, monkeypatch):
    app=Flask(__name__)
    app.config.update(SECRET_KEY="test-only",TESTING=True)
    login=LoginManager(app)
    login.user_loader(Account)
    app.register_blueprint(web.bp)
    monkeypatch.setattr(web,"ROOT",tmp_path)
    client=app.test_client()
    return client


def switch_owner(client, owner):
    with client.session_transaction() as session:
        session["_user_id"]=owner


def case_paths(client, workflow=2):
    seed=client.post(f"/payrecon/demo?workflow={workflow}").json["data"]
    client.post("/payrecon/runs",json={key:seed[key] for key in ("as_of","files","workday")})
    data=client.get("/payrecon/workday").json["data"]
    prefix="/payrecon/cases/"
    return seed,data,[prefix+row["id"] for row in data["cases"]]


def test_execution_evidence_recovery_and_human_accept(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,data,(first,second)=case_paths(client)
    queued=[]
    monkeypatch.setattr(web.followup_job,"apply_async",lambda args,**_:queued.append(args))
    monkeypatch.setattr(followup,"_message_history",lambda *_:[])
    request={"request_id":str(uuid4()),"query":"可以合并到账吗","snapshot":data["run"]}
    submitted=client.post(first+"/conversation/turns",json=request).json["data"]["turn_id"]
    assert client.post(first+"/conversation/turns",json=request).json["data"]["turn_id"]==submitted
    reused={**request,"query":"换个问题"}
    assert client.post(first+"/conversation/turns",json=reused).json["code"]!="success"
    assert len({tuple(args) for args in queued})==1

    bank="PR-P2-BANK-7K3"
    actions=[("find_bank_candidates",""),("lookup_payout_group",bank),("check_match_ownership",bank),
             ("recalculate_settlement",bank),("stop","")]
    def projection_unavailable(*_):
        raise OSError("test database disconnected")

    store=Store(tmp_path,owner)
    model=ScriptedModel(actions)
    followup.process_turn(store,*queued[0],model_loader=lambda:model,projector=projection_unavailable)
    assert all("find_split_deposits" not in options for options in model.tool_options)
    raw=client.get(first+"/conversation").json["data"]["turns"][0]
    assert raw["state"]=="SYNC_PENDING" and not raw["result"] and raw["can_retry"]
    assert len(raw["steps"])==4
    proof=raw["steps"][0]["evidence"][0]["id"]
    assert client.get(first+"/evidence/"+proof).json["data"]["values"]["id"]==bank
    assert client.get(second+"/evidence/"+proof).status_code==404

    client.post(first+"/conversation/turns/"+submitted+"/retry",json={})
    persisted=[]
    def unexpected_model():
        pytest.fail("retrying projection must not run the model again")
    followup.process_turn(store,*queued[-1],model_loader=unexpected_model,projector=lambda *args:persisted.append(args))
    followup.process_turn(store,*queued[-1],model_loader=unexpected_model,projector=lambda *args:persisted.append(args))
    result=client.get(first+"/conversation").json["data"]["turns"][0]
    assert result["state"]=="COMPLETE" and result["attempts"]==1 and len(persisted)==1
    assert result["result"]["candidates"][0]["expected"]==100_000
    assert result["result"]["candidates"][0]["eligible_for_review"]
    detail=client.get(first).json["data"]
    assert detail["state"]=="NEW"
    review=first+"/conversation/candidates/"+submitted+"/0/review"
    confirmation={"version":detail["version"],"decision":"ACCEPT","note":"已核对批次及双方金额"}
    assert client.post(review,json={**confirmation,"version":detail["version"]+1}).json["code"]!="success"
    accepted=client.post(review,json=confirmation).json["data"]
    assert accepted["state"]=="CONFIRMED" and accepted["followup_confirmed"]
    assert client.post(review,json=confirmation).json["data"]["version"]==accepted["version"]
    closed=client.post(first+"/review",json={"version":accepted["version"],"state":"RESOLVED","note":"确认关闭"})
    assert closed.json["data"]["state"]=="RESOLVED"

    # A ticket for the other payout may confirm the same group without allocating the funds twice.
    second_id=client.post(second+"/conversation/turns",json={**request,"request_id":str(uuid4())}).json["data"]["turn_id"]
    followup.process_turn(store,*queued[-1],model_loader=lambda:ScriptedModel(actions),projector=lambda *_:None)
    result=client.get(second+"/conversation").json["data"]["turns"][0]
    assert result["result"]["candidates"][0]["eligible_for_review"]
    other=client.get(second).json["data"]
    accepted_other=client.post(second+"/conversation/candidates/"+second_id+"/0/review",
                               json={**confirmation,"version":other["version"]}).json["data"]
    assert accepted_other["state"]=="CONFIRMED"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM case_match_claims").fetchone()[0]==3
        assert db.execute("SELECT count(*) FROM case_match_acceptances").fetchone()[0]==2

    switch_owner(client,uuid4().hex)
    assert client.get(first+"/conversation").status_code==404
    assert client.get(first+"/evidence/"+proof).status_code==404
    assert client.post(review,json=confirmation).status_code==404


def test_calculation_requires_a_business_link_and_a_current_snapshot(tmp_path):
    store=Store(tmp_path,uuid4().hex)
    scope,cutoff,sources,_=sample_followup()
    files=[]
    for kind,name,raw,start,end in sources:
        if kind=="bank":
            raw=raw.replace(b"PR-P2-0610",b"")
        saved=store.ingest(kind,name,raw,coverage=[{**scope,"from":start,"to":end}])
        files.append(kind+":"+saved["file"])
    batch=run_workday(store,cutoff,scope,files)
    case=next(row["id"] for row in store.board(batch["run"])["cases"] if row["reference"]=="PR-P2-PAYOUT-A")
    tools=FollowupTools(store,case,batch["run"])
    bank=tools.find_bank_candidates().facts["candidates"][0]["bank_reference"]
    group=tools.lookup_payout_group(bank).facts
    owners=tools.check_match_ownership(bank,["PR-P2-PAYOUT-A","PR-P2-PAYOUT-B"]).facts
    calculation=tools.recalculate_settlement(bank,group,owners).facts
    assert calculation["difference"]==0 and not calculation["eligible_for_review"]

    with pytest.raises(ValueError,match="快照已更新"):
        followup_state.submit(store,case,uuid4().hex,"追问","foreign-run")
    with pytest.raises(ValueError,match="不属于"):
        tools.lookup_payout_group("foreign-bank")

def test_asking_amount_after_supplement_uses_new_snapshot(tmp_path):
    store=Store(tmp_path,uuid4().hex)
    scope,cutoff,sources,supplement=sample_workday()
    files=[]
    for source,name,raw,start,end in sources:
        saved=store.ingest(source,name,raw,coverage=[{**scope,"from":start,"to":end}])
        files.append(source+":"+saved["file"])
    batch=run_workday(store,cutoff,scope,files)
    case=next(row for row in store.board(batch["run"])["cases"] if row["reference"]=="PR-WD-LATE")
    bank=store.ingest("bank","missing.csv",supplement,coverage=[{**scope,"from":"2026-06-08","to":"2026-06-08"}])
    new=run_workday(store,None,{},["bank:"+bank["file"]],case["id"])
    old_tools=FollowupTools(store,case["id"],batch["run"])
    new_tools=FollowupTools(store,case["id"],new["run"])
    assert old_tools.recalculate_settlement("",None,None).facts["actual"] is None
    verified=new_tools.recalculate_settlement("",None,None)
    assert verified.facts["basis"]=="latest_recheck" and verified.facts["actual"]==40_000
    assert any(row["id"]=="PR-WD-FOUND" for row in verified.records)


@pytest.mark.parametrize(("variant","groups","excluded"),[
    ("UNIQUE",[("600","400")],[]),
    ("AMBIGUOUS",[("600","400"),("600","ALT")],[]),
    ("OWNERSHIP",[("600","400")],["USED"]),
])
def test_split_deposits_in_case_turn(tmp_path,monkeypatch,variant,groups,excluded):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,batch,_=case_paths(client,3)
    payout="PR-SPLIT-"+variant
    case=next(item for item in batch["cases"] if item["reference"]==payout)
    path="/payrecon/cases/"+case["id"]
    queued=[]
    monkeypatch.setattr(web.followup_job,"apply_async",lambda args,**_:queued.append(args))
    monkeypatch.setattr(followup,"_message_history",lambda *_:[])
    request={"request_id":str(uuid4()),"query":"这笔出款是否分笔到账？","snapshot":batch["run"]}
    turn_id=client.post(path+"/conversation/turns",json=request).json["data"]["turn_id"]
    store=Store(tmp_path,owner)
    queries=FollowupTools(store,case["id"],batch["run"])
    assert queries.find_bank_candidates().facts["candidates"]==[]
    model=ScriptedModel([("find_split_deposits",""),("stop","")])
    followup.process_turn(store,*queued[0],model_loader=lambda:model,projector=lambda *_:None)
    assert "find_split_deposits" in model.tool_options[0] and "find_split_deposits" not in model.tool_options[1]

    turn=client.get(path+"/conversation").json["data"]["turns"][0]
    assert turn["state"]=="COMPLETE"
    step,=turn["steps"]
    assert step["tool"]=="find_split_deposits" and step["facts"]["group_count"]==len(groups)
    candidates=turn["result"]["candidates"]
    assert [c["bank_references"] for c in candidates]==[[payout+"-"+suffix for suffix in group] for group in groups]
    assert all(c["kind"]=="split_deposit" and c["actual"]==c["expected"]==100_000
               and c["difference"]==0 and not c["eligible_for_review"] for c in candidates)
    assert [r["record"] for r in step["facts"]["excluded"]]==[payout+"-"+suffix for suffix in excluded]
    if excluded:
        assert step["facts"]["excluded"][0]["payout_ids"]==["PR-SPLIT-OTHER"]
        assert step["facts"]["excluded"][0]["basis"]=="snapshot_match"
    if len(groups)>1:
        assert "归属不唯一" in turn["result"]["answer"]
    for evidence in step["evidence"]:
        original=client.get(path+"/evidence/"+evidence["id"]).json["data"]
        assert original["row"]==evidence["row"] and original["values"]["id"]==evidence["record"]

    detail=client.get(path).json["data"]
    review=path+"/conversation/candidates/"+turn_id+"/0/review"
    assert client.post(review,json={"version":detail["version"],"decision":"ACCEPT","note":"仅金额一致"}).json["code"]!="success"
    rejected=client.post(review,json={"version":detail["version"],"decision":"REJECT","note":"凭证归属未证实"}).json["data"]
    assert rejected["state"]=="NEW" and rejected["version"]==detail["version"]+1
    assert client.get(path+"/conversation").json["data"]["turns"][0]["reviews"]["0"]["decision"]=="REJECT"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM case_match_claims").fetchone()[0]==0
        audit=db.execute("SELECT note FROM audit WHERE case_id=? ORDER BY seq DESC LIMIT 1",(case["id"],)).fetchone()[0]
        assert payout+"-600" in audit and payout+"-400" in audit


def test_split_deposits_exclude_an_existing_human_claim(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,batch,_=case_paths(client,3)
    read={case["reference"]:case["id"] for case in batch["cases"]}
    store=Store(tmp_path,owner)
    with store.connect() as db:
        followup_state._claim_match(db,read["PR-SPLIT-OWNERSHIP"],"JadePay",{
            "bank_reference":"PR-SPLIT-AMBIGUOUS-ALT","payout_ids":["PR-SPLIT-OWNERSHIP"],"currency":"USD",
        })
    tool=FollowupTools(store,read["PR-SPLIT-AMBIGUOUS"],batch["run"])
    result=tool.find_split_deposits().facts
    assert result["group_count"]==1
    assert result["groups"][0]["bank_references"]==["PR-SPLIT-AMBIGUOUS-600","PR-SPLIT-AMBIGUOUS-400"]
    assert result["excluded"]==[{"record":"PR-SPLIT-AMBIGUOUS-ALT","basis":"human_match",
                                  "payout_ids":["PR-SPLIT-OWNERSHIP"]}]


def test_split_scan_limit_surfaces_incomplete_search(tmp_path,monkeypatch):
    client=local_app(tmp_path,monkeypatch)
    owner=uuid4().hex
    switch_owner(client,owner)
    _,batch,_=case_paths(client,3)
    anchor=next(row["id"] for row in batch["cases"] if row["reference"]=="PR-SPLIT-AMBIGUOUS")
    tool=FollowupTools(Store(tmp_path,owner),anchor,batch["run"])
    monkeypatch.setattr(followup_tools,"SPLIT_BANK_LIMIT",2)
    facts=tool.find_split_deposits().facts
    outcome=followup.render_result([{"tool":"find_split_deposits","facts":facts}],None,{},0,[])
    assert len(outcome["candidates"])==1 and outcome["incomplete"]
    assert "已查范围内有 1 组" in outcome["answer"] and "查询达到上限" in outcome["answer"]
    assert not outcome["candidates"][0]["eligible_for_review"]
