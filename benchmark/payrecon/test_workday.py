"""Workday checks through the authenticated HTTP endpoints."""
import io

from flask import Flask
from flask_login import LoginManager

from internal.payrecon import web
from test_api import Account


def test_workday_coverage_wait_recheck_and_human_confirmation(tmp_path, monkeypatch):
    app=Flask(__name__)
    app.config.update(SECRET_KEY="test-only",TESTING=True)
    login=LoginManager(app)
    login.user_loader(Account)
    app.register_blueprint(web.bp)
    monkeypatch.setattr(web,"ROOT",tmp_path)
    client=app.test_client()

    def switch_owner(ident):
        with client.session_transaction() as session:
            session["_user_id"]=ident

    assert client.get("/payrecon/workday").status_code==401
    switch_owner("owner")
    demo=client.post("/payrecon/demo?workflow=1").json["data"]
    params={k:demo[k] for k in ("as_of","files","workday")}
    started=client.post("/payrecon/runs",json=params).json["data"]
    assert client.post("/payrecon/runs",json=params).json["data"]["run"]==started["run"]
    view=client.get("/payrecon/workday").json["data"]
    assert [row["reference"] for row in view["waiting_details"]]==["PR-WD-WAIT"]
    cases={row["reference"]:row for row in view["cases"]}
    original=cases["PR-WD-LATE"]
    assert original["bucket"]=="WAITING_FOR_DATA"
    assert cases["PR-WD-REVIEW"]["bucket"]=="NEW"
    assert [r["from"] for r in original["missing"]]==["2026-06-08"]
    key=f"/payrecon/cases/{original['id']}"
    old=client.get(key).json["data"]
    assert client.post(key+"/investigate").json["code"]!="success"
    sample=demo["supplement"].encode()
    def upload_data(data, **fields):
        return dict(file=(io.BytesIO(data),"missing.csv"),source="bank",**fields)

    preview=client.post("/payrecon/imports/preview",data=upload_data(sample)).json["data"]
    assert "payout" in preview["columns"] and preview["samples"][0][1]=="PR-WD-FOUND"
    coverage='{"channel":"JadePay","currency":"USD","from":"2026-06-08","to":"2026-06-08"}'
    wrong_range=coverage.replace("2026-06-08","2026-06-09")
    assert client.post("/payrecon/imports",data=upload_data(sample,coverage=wrong_range)).json["code"]!="success"
    uploaded=client.post("/payrecon/imports",data=upload_data(sample,coverage=coverage)).json["data"]
    assert client.post("/payrecon/imports",data=upload_data(sample,coverage=coverage)).json["data"]["replayed"]
    supplement={"files":[uploaded["file"]]}
    result=client.post(key+"/recheck",json=supplement).json["data"]
    assert result["case_id"]==original["id"] and result["run"]!=started["run"]
    replay=client.post(key+"/recheck",json=supplement).json["data"]
    assert replay["run"]==result["run"] and replay["replayed"]
    updated=client.get(key).json["data"]
    assert updated["run"]==old["run"] and updated["detail"]==old["detail"]
    assert updated["version"]==old["version"]+1 and updated["state"]!="RESOLVED"
    assert updated["recheck"]["outcome"]=="MATCHED"
    evidence_id=updated["recheck"]["evidence"][0]["id"]
    evidence=client.get(key+"/evidence/"+evidence_id).json["data"]
    assert evidence["values"]["id"]=="PR-WD-FOUND"
    body={"state":"RESOLVED","version":updated["version"],"recheck_run":result["run"],"note":"已复核补到的银行账单"}
    assert client.post(key+"/review",json={**body,"version":old["version"]}).json["code"]!="success"
    assert client.post(key+"/review",json=body).json["data"]["state"]=="RESOLVED"

    filled=client.post("/payrecon/runs",json={**params,"files":[*params["files"],uploaded["file"]]}).json["data"]
    complete=client.get("/payrecon/workday",query_string={"run":filled["run"]}).json["data"]
    assert all(not row["missing"] for row in complete["source_status"])
    assert "PR-WD-LATE" not in [row["reference"] for row in complete["cases"]]
    assert "PR-WD-WAIT" in [row["reference"] for row in complete["waiting_details"]]

    # A newer conflicting exact-reference credit must not silently supersede the human closure.
    extra=sample.replace(b"PR-WD-FOUND",b"PR-WD-CONFLICT").replace(b"400",b"100")
    conflict_file=client.post("/payrecon/imports",data=upload_data(extra,coverage=coverage)).json["data"]["file"]
    conflict=client.post(key+"/recheck",json={"files":[conflict_file]}).json["data"]
    assert conflict["recheck"]["outcome"]=="INVESTIGATE"
    closed=client.get(key).json["data"]
    assert closed["state"]=="RESOLVED"
    preview=client.get("/payrecon/workday",query_string={"run":started["run"]}).json["data"]
    assert next(row for row in preview["cases"] if row["id"]==original["id"])["bucket"]=="PENDING_REVIEW"
    reopen={"state":"NEW","version":closed["version"],"recheck_run":conflict["run"],"note":"复核追加的同参考号入账"}
    assert client.post(key+"/review",json=reopen).json["data"]["state"]=="NEW"
    assert client.get(key+"/evidence/"+evidence_id).json["data"]["values"]["id"]=="PR-WD-FOUND"

    switch_owner("other")
    assert client.get(key+"/evidence/"+evidence_id).status_code==404
    assert client.post(key+"/recheck",json=supplement).json["code"]!="success"


def test_workday_coverage_union_does_not_fill_a_gap():
    from internal.payrecon.workday import gaps,merge_coverage
    span={"source":"bank","currency":"USD","channel":"JadePay","from":"2026-06-07","to":"2026-06-10"}
    cover=[
        {**span,"to":"2026-06-07"},
        {**span,"from":"2026-06-09","to":"2026-06-09"},
        {**span,"from":"2026-06-10"},
    ]
    merged=list(merge_coverage(reversed(cover)))
    assert len(merged)==2 and merged[1]["to"]=="2026-06-10"
    assert gaps(span,merged)==[{**span,"from":"2026-06-08","to":"2026-06-08"}]
    assert not gaps(span,list(merge_coverage([*cover,{**span,"from":"2026-06-08","to":"2026-06-08"}])))

def test_replaced_report_keeps_its_original_evidence(tmp_path):
    from internal.payrecon.fixtures import sample_workday
    from internal.payrecon.store import Store
    from internal.payrecon.workday import run_workday

    store=Store(tmp_path,"archive-owner")
    scope, observed, files, _=sample_workday()
    refs=[store.ingest(source,name,raw,coverage=[{**scope,"from":start,"to":end}])["file"]
          for source,name,raw,start,end in files]
    run=run_workday(store,observed,scope,refs)["run"]
    case=next(c for c in store.board(run)["cases"] if c["reference"]=="PR-WD-REVIEW")
    key=case["id"]
    row=store.case(key)["detail"]["records"][0]
    source={"evidence_type":"original_record","source_system":"channel","document_id":"payout/"+row["id"],
            "file":row["file"],"row":row["row"]}
    store.transition(key,0,"INVESTIGATING","human","提交初次调查")
    store.transition(key,1,"PENDING_REVIEW","agent","完成",report={"run":run,"evidence":{"E1":source}})
    store.transition(key,2,"INVESTIGATING","human","再次调查")
    store.transition(key,3,"PENDING_REVIEW","agent","完成复查",report={"run":run,"evidence":{}})
    archived=store.case(key)["report_history"][0]["evidence"][0]["id"]
    assert store.original(key,archived)["values"]["id"]=="PR-WD-REVIEW"

def test_selected_empty_statement_does_not_claim_another_source(tmp_path):
    from internal.payrecon.domain import HEADER
    from internal.payrecon.store import Store
    from internal.payrecon.workday import read_workday, run_workday
    import pytest

    store=Store(tmp_path,"tenant")
    scope={"channel":"JadePay","currency":"USD","from":"2026-06-08","to":"2026-06-08"}
    contents=(",".join(HEADER)+"\n").encode()
    bank=store.ingest("bank","bank.csv",contents,coverage=[scope])
    merchant=store.ingest("merchant","merchant.csv",contents,coverage=[scope])
    assert bank["file"]==merchant["file"]
    observed="2026-06-09T00:00:00+00:00"
    with pytest.raises(ValueError,match="多个来源"):
        run_workday(store,observed,scope,[bank["file"]])
    selected=run_workday(store,observed,scope,["bank:"+bank["file"]])
    status={item["source"]:item for item in read_workday(store,selected["run"])["source_status"]}
    assert not status["bank"]["missing"]
    assert status["merchant"]["missing"]
