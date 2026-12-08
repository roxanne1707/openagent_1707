import json
import logging
import os
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Literal
from uuid import UUID

from celery import shared_task
from flask import Blueprint, g, request
from flask_login import current_user, login_required
from pydantic import BaseModel, Field, ValidationError

from internal.extension.weaviate_extension import weaviate
from pkg.response import success_json, validate_error_json
from .domain import HEADER, KINDS, csv_records
from .fixtures import AS_OF, sample, sample_calendar_workday, sample_workday, sample_followup, sample_split_deposits
from . import dispatch, followup_state
from .followup import process_turn
from .investigate import LocalAdvisor, investigate
from .knowledge import approved_lookup, lookup
from .reconcile import reconcile
from .store import Store, now
from .workday import read_workday, recheck_due, run_workday

bp=Blueprint("payrecon",__name__,url_prefix="/payrecon")
ROOT=Path(os.environ.get("PAYRECON_STORAGE_ROOT") or Path(__file__).resolve().parents[2]/"storage"/"payrecon")
LOG=logging.getLogger(__name__)


class Scope(BaseModel):
    source: str
    channel: str
    currency: str
    from_: str = Field(alias="from")
    to: str


class WorkdayScope(BaseModel):
    channel: str = Field(min_length=1,max_length=100)
    currency: str
    from_: str = Field(alias="from")
    to: str
    calendar_profile: str | None = Field(default=None,max_length=80)


class RecheckRequest(BaseModel):
    files: list[str] = Field(min_length=1,max_length=200)
    as_of: str | None = None


class FollowupRequest(BaseModel):
    request_id: UUID
    query: str = Field(min_length=1,max_length=600)
    snapshot: str | None = Field(default=None,max_length=32)


class CandidateReview(BaseModel):
    version: int = Field(strict=True,ge=0)
    decision: Literal["ACCEPT","REJECT"]
    note: str = Field(min_length=1,max_length=1500)


class RunRequest(BaseModel):
    as_of: str
    files: list[str] | None = Field(default=None,max_length=200)
    workday: WorkdayScope | None = None
    coverage: list[Scope] = Field(default_factory=list,max_length=300)


def mine():
    return Store(ROOT,str(current_user.id))


@bp.errorhandler(ValueError)
def invalid(error):
    return validate_error_json({"payrecon":[str(error)[:300]]})


@bp.errorhandler(KeyError)
def absent(_):
    return {"code":"not_found","message":"记录不存在","data":{}},404


@bp.get("/board")
@login_required
def board():
    return success_json(mine().board(request.args.get("run"),int(request.args.get("page","0"))))


@bp.post("/demo")
@login_required
def demo():
    store=mine()
    source_fixture={"1":sample_workday,"2":sample_followup,"3":sample_split_deposits,
                    "4":sample_calendar_workday}.get(request.args.get("workflow"))
    if source_fixture:
        scope, cutoff, sources, supplement=source_fixture()
        hashes=[]
        for source,name,raw,start,end in sources:
            saved=store.ingest(source,name,raw,coverage=[{**scope,"from":start,"to":end}])
            hashes.append(f"{source}:{saved['file']}")
        return success_json({"as_of":cutoff,"files":hashes,"workday":scope,"supplement":supplement.decode("utf8")})
    files,_,_,coverage=sample(seed=20261204)
    hashes=[store.ingest(source,"synthetic-"+source+".csv",raw)["file"] for source,raw in files.items()]
    return success_json({"as_of":AS_OF,"coverage":coverage,"files":hashes})


def upload_payload():
    if not request.content_length or request.content_length>25_000_000:
        raise ValueError("文件须小于 24 MB")
    f=request.files.get("file")
    if not f:
        raise ValueError("请选择 CSV 文件")
    raw=f.read(24_000_001)
    if not raw or len(raw)>24_000_000:
        raise ValueError("文件须小于 24 MB")
    source=request.form.get("source")
    if source not in KINDS:
        raise ValueError("请选择账单来源")
    name=str(f.filename).replace(chr(92),"/").rsplit("/",1)[-1][:200]
    return source,name,raw


@bp.post("/imports/preview")
@login_required
def preview():
    _,_,raw=upload_payload()
    columns,records=csv_records(raw)
    samples=list(islice(records,4))
    return success_json({"columns":columns,"samples":[[v[:120] for v in row] for _,row in samples],
                         "sample_rows":[line for line,_ in samples],"bytes":len(raw),"fields":HEADER})


@bp.post("/imports")
@login_required
def upload():
    source,name,raw=upload_payload()
    mapping=json.loads(request.form.get("mapping","{}"))
    if not isinstance(mapping,dict) or not all(isinstance(v,str) for v in mapping.values()):
        raise ValueError("映射格式应为标准字段到文件列名的对象")
    coverage=request.form.get("coverage")
    declared=[WorkdayScope.model_validate_json(coverage).model_dump(by_alias=True,exclude_none=True)] if coverage is not None else []
    request_key=request.headers.get("Idempotency-Key")
    if request_key is not None:
        request_key=UUID(request_key).hex
    store=mine()
    saved=store.ingest(source,name,raw,mapping,coverage=declared,actor=str(current_user.id),request_key=request_key)
    if declared:
        saved["file_id"]=f"{source}:{saved['file']}"
    return success_json(saved)


@bp.get("/imports/<source>/<digest>/quality")
@login_required
def import_quality(source,digest):
    return success_json(mine().import_quality(source,digest))


@bp.post("/runs")
@login_required
def run():
    body=RunRequest.model_validate(request.get_json())
    if body.workday:
        result=run_workday(mine(),body.as_of,body.workday.model_dump(by_alias=True,exclude_none=True),body.files)
    else:
        result=mine().run(reconcile,body.as_of,[s.model_dump(by_alias=True) for s in body.coverage],body.files)
    return success_json({k:v for k,v in result.items() if k!="matches"})


@bp.get("/workday")
@login_required
def workday():
    return success_json(read_workday(mine(),request.args.get("run")))


@bp.post("/cases/<key>/recheck")
@login_required
def recheck(key):
    body=RecheckRequest.model_validate(request.get_json())
    return success_json(run_workday(mine(),body.as_of,{},body.files,key,str(current_user.id)))


@shared_task(name="payrecon.followup",acks_late=True,reject_on_worker_lost=True,ignore_result=True)
def followup_job(owner,key,turn_id):
    store=Store(ROOT,owner)
    process_turn(store,owner,key,turn_id,authorized=lambda uid: owner_active(uid,store,turn_id))


def owner_active(owner,store=None,turn_id=None):
    from internal.extension.database_extension import db
    from internal.model.account import Account, AccountSession

    account_id=UUID(owner)
    try:
        if db.session.get(Account,account_id) is None:
            return False
        if store is None:
            return True
        with store.connect() as local:
            bound=local.execute("SELECT session_id FROM case_turn_auth WHERE turn_id=?",(turn_id,)).fetchone()
        if not bound:
            return True
        session=db.session.get(AccountSession,UUID(bound[0]))
        return bool(session and session.account_id==account_id and session.is_active)
    finally:
        db.session.remove()


def publish_followup(owner,key,turn_id):
    followup_job.apply_async(args=[owner,key,turn_id],retry=False)


def enqueue_followup(store,owner,key,turn_id):
    return dispatch.deliver(store,key,turn_id,lambda case,turn: publish_followup(owner,case,turn))


def sweep(store,owner):
    receipts=dispatch.recover(store,lambda case,turn: publish_followup(owner,case,turn))
    checks=recheck_due(store)
    return {"dispatch":receipts,"rechecked":len(checks)}


@shared_task(name="payrecon.sweep",ignore_result=True)
def sweep_job():
    from internal.extension.database_extension import db
    from internal.model.account import Account
    from sqlalchemy import select

    owners=[str(owner) for owner in db.session.scalars(select(Account.id).order_by(Account.id))]
    db.session.remove()
    for owner in owners:
        if Store.account_path(ROOT,owner).is_file():
            try:
                sweep(Store(ROOT,owner),owner)
            except Exception as exc:
                LOG.warning("payrecon_sweep_failed error_class=%s",type(exc).__name__)


@bp.post("/operations/sweep")
@login_required
def sweep_own_account():
    return success_json(sweep(mine(),str(current_user.id)))


@bp.get("/operations")
@login_required
def operations():
    with mine().connect() as db:
        counts=dict(db.execute("SELECT state,count(*) FROM case_turns GROUP BY state").fetchall())
        delayed=db.execute("""SELECT min(created_at) FROM case_turns
                             WHERE state IN ('QUEUED','RUNNING','SYNC_PENDING')""").fetchone()[0]
        blocked=db.execute("""SELECT count(*) FROM case_turn_dispatch
                             WHERE last_error IS NOT NULL AND turn_id IN
                             (SELECT id FROM case_turns WHERE state IN ('QUEUED','RUNNING','SYNC_PENDING'))""").fetchone()[0]
        due=db.execute("""SELECT count(*) FROM case_recheck_schedule
                         WHERE completed_run IS NULL AND due<=?""",(datetime.now(timezone.utc).timestamp(),)).fetchone()[0]
    age=(datetime.now(timezone.utc)-datetime.fromisoformat(delayed)).total_seconds() if delayed else 0
    return success_json({"turn_states":counts,"due_rechecks":due,"dispatch_errors":blocked,
                         "oldest_active_seconds":round(max(0,age),1),"attention_required":bool(blocked or age>300)})


@bp.get("/cases/<key>/conversation")
@login_required
def get_conversation(key):
    return success_json(followup_state.conversation(mine(),key,request.args.get("before")))


@bp.post("/cases/<key>/conversation/turns")
@login_required
def ask_case(key):
    data=FollowupRequest.model_validate(request.get_json())
    question=data.query.strip()
    if not question:
        raise ValueError("请输入追问内容")
    store=mine()
    sid=getattr(getattr(g,"current_account_session",None),"id",None)
    turn_id,pending=followup_state.submit(store,key,data.request_id.hex,question,data.snapshot,
                                        session_id=str(sid) if sid else None)
    delivered=enqueue_followup(store,str(current_user.id),key,turn_id) if pending else False
    return success_json({"turn_id":turn_id,"delivery_pending":pending and not delivered})


@bp.post("/cases/<key>/conversation/turns/<turn_id>/retry")
@login_required
def retry_followup(key,turn_id):
    store=mine()
    pending=followup_state.prepare_retry(store,key,turn_id)
    delivered=enqueue_followup(store,str(current_user.id),key,turn_id) if pending else False
    return success_json({"turn_id":turn_id,"delivery_pending":pending and not delivered})


@bp.post("/cases/<key>/conversation/candidates/<turn_id>/<int:candidate>/review")
@login_required
def review_followup(key,turn_id,candidate):
    data=CandidateReview.model_validate(request.get_json())
    note=data.note.strip()
    if not note:
        raise ValueError("请填写人工审核依据")
    store=mine()
    followup_state.review_candidate(store,key,turn_id,candidate,data.version,data.decision,note,str(current_user.id))
    return success_json(store.case(key))


@bp.get("/cases/<key>")
@login_required
def detail(key):
    return success_json(mine().case(key))


@bp.get("/cases/<key>/evidence/<evidence_id>")
@login_required
def original(key,evidence_id):
    return success_json(mine().original(key,evidence_id))


@shared_task(bind=True,name="payrecon.investigate",acks_late=True,max_retries=1)
def job(self,owner,key,version):
    if not owner_active(owner):
        return
    store=Store(ROOT,owner)
    case=store.case(key)
    if not store.claim(key,version):
        return
    try:
        if case.get("recheck") and case["recheck"]["outcome"] == "INVESTIGATE":
            check=case["recheck"]
            finding=next((f for f in check["findings"] if f["type"]==case["detail"]["type"]), check["findings"][0])
            case={**case,"run":check["run"],"detail":finding}
        report=investigate(store,case,advisor=LocalAdvisor(),
                           knowledge=lambda q,v:approved_lookup(q,v,lambda text,version:lookup(weaviate.client,text,version)))
        if not owner_active(owner):
            return
        state="PENDING_REVIEW" if report["status"]=="SUPPORTED" else "WAITING_FOR_DATA"
        store.transition(key,version,state,"agent",report["conclusion"],report)
    except Exception as exc:
        from weaviate.exceptions import WeaviateConnectionError
        if isinstance(exc,(TimeoutError,ConnectionError,WeaviateConnectionError)) and self.request.retries<1:
            with store.connect() as db:
                db.execute("DELETE FROM investigation_claims WHERE case_id=? AND version=?",(key,version))
            raise self.retry(exc=exc,countdown=3)
        store.transition(key,version,"WAITING_FOR_DATA","worker","调查失败："+type(exc).__name__)
        raise


@bp.post("/cases/<key>/investigate")
@login_required
def start(key):
    store=mine()
    case=store.case(key)
    check=case.get("recheck")
    if case["state"]!="INVESTIGATING" and (
        (check and check["outcome"]!="INVESTIGATE")
        or (not check and (case["detail"].get("missing") or case["detail"].get("needs_timing")
                          or case["detail"].get("wait_until")))
    ):
        raise ValueError("请先核对账单缺口或复查结果")
    version=case["version"]
    if case["state"]=="INVESTIGATING":
        last=datetime.fromisoformat(case["audit"][-1]["stamp"])
        if datetime.now(timezone.utc)-last < timedelta(minutes=6):
            return success_json({"queued":True})
        store.transition(key,version,"WAITING_FOR_DATA","worker","调查租约过期，可重新领取")
        version+=1
    store.transition(key,version,"INVESTIGATING",str(current_user.id),"提交调查")
    try:
        job.apply_async(args=[str(current_user.id),key,version+1],retry=False)
    except Exception:
        store.transition(key,version+1,"WAITING_FOR_DATA","worker","队列不可用")
        raise ValueError("队列不可用，可重试")
    return success_json({"queued":True})


@bp.post("/cases/<key>/review")
@login_required
def review(key):
    body=request.get_json() or {}
    if not isinstance(body,dict) or type(body.get("version")) is not int:
        raise ValueError("复核请求需要整数版本号")
    state=body.get("state")
    states={"CONFIRMED","FALSE_POSITIVE","RESOLVED","NEW"} if "recheck_run" in body else {"CONFIRMED","FALSE_POSITIVE","RESOLVED"}
    if not isinstance(state,str) or state not in states:
        raise ValueError("复核状态无效")
    note=body.get("note")
    if not isinstance(note,str) or not 1<=len(note.strip())<=1500:
        raise ValueError("请填写复核依据（最多 1500 字）")
    if "recheck_run" in body:
        if state not in {"NEW","RESOLVED"} or not isinstance(body["recheck_run"],str):
            raise ValueError("复查确认请求无效")
        store=mine()
        store.review_recheck(key,body["version"],body["recheck_run"],state,str(current_user.id),note.strip())
        return success_json(store.case(key))
    decision=body.get("decision")
    if decision is not None and not isinstance(decision,dict):
        raise ValueError("人工裁决格式错误")
    mine().transition(key,body["version"],body["state"],str(current_user.id),note.strip(),review=decision)
    return success_json(mine().case(key))


@bp.delete("/memories/<key>")
@login_required
def forget(key):
    with mine().connect() as db:
        db.execute("DELETE FROM memories WHERE case_id=?",(key,))
    return success_json({"deleted":True})
