"""Exercise authenticated multipart ingest, isolated snapshots, evidence and human review."""
import io

from flask import Flask
from flask_login import LoginManager, UserMixin
from internal.payrecon import web
from internal.payrecon.fixtures import AS_OF,sample
from internal.payrecon.investigate import investigate
from internal.payrecon.knowledge import documents


class Account(UserMixin):
    def __init__(self, ident):
        self.id=ident


def test_finance_workflow_and_isolation(tmp_path,monkeypatch):
    app=Flask(__name__)
    app.config.update(SECRET_KEY="test-only")
    manager=LoginManager(app)
    manager.user_loader(Account)
    app.register_blueprint(web.bp)
    monkeypatch.setattr(web,"ROOT",tmp_path)
    client=app.test_client()
    assert client.get("/payrecon/board").status_code==401
    def login(owner):
        with client.session_transaction() as session:
            session["_user_id"]=owner
    login("merchant-a")
    files,_,_,coverage=sample(723,17)
    hashes=[]
    for source,raw in files.items():
        response=client.post("/payrecon/imports",data=dict(source=source,file=(io.BytesIO(raw),source+".csv")))
        assert response.json["data"]["inserted"]>0
        hashes.append(response.json["data"]["file"])
    path="/payrecon/cases/"
    assert client.post("/payrecon/runs",json=dict(as_of=AS_OF,coverage=coverage,files=["0"*64])).json["code"]!="success"
    assert client.post("/payrecon/runs",json=dict(as_of=AS_OF,coverage=coverage,files=hashes)).json["code"]=="success"
    board=client.get("/payrecon/board").json["data"]
    key=next(c["id"] for c in board["cases"] if c["type"]=="FEE_MISMATCH")
    def worker(args,retry):
        owner,key,version=args
        store=web.Store(tmp_path,owner)
        assert store.claim(key,version)
        report=investigate(store,store.case(key),knowledge=lambda _,v:[dict(id=k,text=t) for k,version,t in documents() if v==version])
        store.transition(key,version,"PENDING_REVIEW","agent","review",report)
    monkeypatch.setattr(web.job,"apply_async",worker)
    assert client.post(path+key+"/investigate").json["data"]["queued"]
    data=client.get(path+key).json["data"]
    evidence=data["report"]["evidence"]
    ref=next(k for k,e in evidence.items() if e.get("evidence_type")=="original_record")
    original=client.get(path+key+"/evidence/"+ref).json["data"]
    assert original["values"]["id"]==evidence[ref]["document_id"].split("/",1)[1]
    body=dict(version=data["version"],state="CONFIRMED",note="independently checked",decision=dict(root_cause="fee_off_schedule",evidence_ids=[ref]))
    confirmed=client.post(path+key+"/review",json=body).json["data"]
    assert confirmed["human_review"]["evidence_ids"]==[ref]
    assert client.post(path+key+"/review",json=body).json["code"]!="success"
    login("merchant-b")
    assert client.get(path+key+"/evidence/"+ref).status_code==404
    assert not client.get("/payrecon/board").json["data"]["cases"]
