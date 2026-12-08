"""Bring up an isolated Windows acceptance stack using installed local test assets."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import socket
import subprocess
import sys
from time import perf_counter, sleep, time
from uuid import uuid4
import xml.etree.ElementTree as ET

import psycopg2
import requests

from live_smoke import authenticate, check

REPO = Path(__file__).resolve().parents[3]
API_PORT, UI_PORT, PG_PORT, REDIS_PORT, MODEL_PORT = 15001, 15173, 15442, 16383, 18091
API = f"http://127.0.0.1:{API_PORT}"
UI = f"http://127.0.0.1:{UI_PORT}"


def wait_port(port, seconds=35):
    end=perf_counter()+seconds
    while perf_counter()<end:
        try:
            with socket.create_connection(("127.0.0.1",port),timeout=.5):
                return
        except OSError:
            sleep(.25)
    raise RuntimeError(f"Isolated dependency did not start on port {port}")


def command(args, cwd, log):
    with log.open("wb") as output:
        subprocess.run([str(item) for item in args],cwd=cwd,check=True,timeout=150,
                       stdout=output,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)


def ensure_ports_free():
    for port in (API_PORT,UI_PORT,PG_PORT,REDIS_PORT):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1",port))


def seed_accounts():
    from app.http.app import app, injector
    from internal.service import AccountService

    accounts={}
    with app.app_context():
        service=injector.get(AccountService)
        for role in ("finance","review","recovery","browser","load","before_commit","after_commit"):
            email=f"payrecon-{role}@example.com"
            password=secrets.token_urlsafe(24)
            account=service.create_account(email=email,name=f"PayRecon {role}")
            service.update_password(password,account)
            accounts[role]={"login":{"email":email,"password":password},"owner":str(account.id)}
    return accounts


def await_turn(client, path, turn_id):
    started=perf_counter()
    while perf_counter()-started<55:
        response=client.get(API+path+"/conversation",timeout=8).json()
        if response.get("code")!="success":
            raise RuntimeError("Conversation lookup failed")
        turn=next(t for t in response["data"]["turns"] if t["id"]==turn_id)
        if turn["state"] in {"COMPLETE","PARTIAL","FAILED"}:
            return turn
        sleep(.3)
    raise TimeoutError("Isolated Celery turn did not finish")


def broker_recovery(start, redis_args, processes, out, account, dsn, *, beat=False):
    with requests.Session() as client:
        client.trust_env=False
        authenticate(client,API,account)
        demo=client.post(API+"/payrecon/demo?workflow=2",json={},timeout=15).json()["data"]
        batch=client.post(API+"/payrecon/runs",json={k:demo[k] for k in ("as_of","files","workday")},timeout=15).json()["data"]
        workday=client.get(API+"/payrecon/workday?run="+batch["run"],timeout=15).json()["data"]
        case=workday["cases"][0]["id"]
        endpoint="/payrecon/cases/"+case
        processes["redis"].terminate()
        processes["redis"].wait(timeout=10)
        started=perf_counter()
        data={"query":"复算工单金额","request_id":str(uuid4()),"snapshot":batch["run"]}
        response=client.post(API+endpoint+"/conversation/turns",json=data,timeout=20).json()
        assert response["code"]=="success" and response["data"]["delivery_pending"]
        turn_id=response["data"]["turn_id"]
        operations=client.get(API+"/payrecon/operations",timeout=10).json()["data"]
        assert operations["attention_required"] and operations["dispatch_errors"]>=1
        processes["redis"]=start("redis-restarted",redis_args,out)
        wait_port(REDIS_PORT)
        if beat:
            os.environ["PAYRECON_ENABLE_SWEEPER"]="1"
            scheduler=start("beat",[sys.executable,"-m","celery","-A","app.http.app:celery","beat",
                                     "--loglevel=INFO","--schedule",out/"beat-schedule","--pidfile",out/"beat.pid"],
                            REPO/"api")
            processes["beat"]=scheduler
            try:
                turn=await_turn(client,endpoint,turn_id)
            finally:
                scheduler.terminate()
                scheduler.wait(timeout=10)
                os.environ.pop("PAYRECON_ENABLE_SWEEPER",None)
        else:
            for _ in range(30):
                client.post(API+"/payrecon/operations/sweep",json={},timeout=10)
                receipt=client.get(API+endpoint+"/conversation",timeout=10).json()["data"]["turns"][0]
                if receipt["state"] in {"COMPLETE","PARTIAL","FAILED"}:
                    break
                sleep(.6)
            turn=await_turn(client,endpoint,turn_id)
        assert turn["state"]=="COMPLETE" and turn["attempts"]==1 and turn["result"]["model_calls"]==0
        with closing(psycopg2.connect(dsn)) as db, db.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM message WHERE id=%s AND invoke_from='payrecon'",(turn_id,))
            count=cursor.fetchone()[0]
        assert count==1
        return {"delivery_pending":True,"alert":True,"execution_attempts":turn["attempts"],
                "projected_messages":count,"seconds":round(perf_counter()-started,3),"case_id":case,
                "trigger":"celery_beat" if beat else "account_sweep"}


def browser_qa(start, processes, out, account, packages, chrome):
    sys.path.insert(0,str(packages))
    from playwright.sync_api import sync_playwright

    processes["ui"]=start("ui",[shutil.which("node"),"node_modules/vite/bin/vite.js",
                                 "--host","127.0.0.1","--port",UI_PORT,"--strictPort"],REPO/"ui")
    wait_port(UI_PORT)
    with requests.Session() as client:
        client.trust_env=False
        authenticate(client,API,account)
        credential={"access_token":client.headers["Authorization"].split(" ",1)[1],"expire_at":int(time())+600}
    with sync_playwright() as pw:
        with closing(pw.chromium.launch(executable_path=str(chrome),headless=True)) as browser:
            context=browser.new_context(viewport={"width":1440,"height":900})
            context.add_init_script("localStorage.setItem('credential',"+json.dumps(json.dumps(credential))+")")
            context.route("**/*",lambda route: route.continue_() if route.request.url.startswith((UI,API)) else route.abort())
            page=context.new_page()
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(UI+"/payrecon",wait_until="domcontentloaded",timeout=45000)
            page.get_by_text("资金对账工作台",exact=True).wait_for(timeout=30000)
            page.get_by_role("button",name="演示数据").click()
            page.get_by_text("试用工作日到账复查",exact=True).click()
            page.get_by_text("已载入工作日结算示例。",exact=False).wait_for()
            page.screenshot(path=str(out/"calendar-waiting.png"),full_page=False)
            page.get_by_role("button",name="执行到期复查").click()
            page.get_by_text("已复查 1 条到期出款。",exact=False).wait_for()
            page.screenshot(path=str(out/"calendar-followup.png"),full_page=False)
            page.set_viewport_size({"width":390,"height":844})
            page.get_by_text("资金对账工作台",exact=True).wait_for(timeout=5000)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(out/"calendar-mobile.png"),full_page=False)
            assert not errors, errors
            return {"viewports":[[1440,900],[390,844]],"title":page.title(),"url":page.url,"app_errors":errors,
                    "snapshots":["calendar-waiting.png","calendar-followup.png","calendar-mobile.png"]}


def backup(out, postgres, env, smoke, owner, *, logical=True):
    account_hash=hashlib.sha256(owner.encode()).hexdigest()
    source=out/"ledger"/(account_hash+".sqlite3")
    tool=REPO/"scripts/payrecon_backup.py"
    command([sys.executable,tool,"backup",source,out/"sqlite-backup"],REPO,out/"sqlite-backup.log")
    command([sys.executable,tool,"restore",out/"sqlite-backup",out/"sqlite-restored"],REPO,out/"sqlite-restore.log")
    read=lambda name:json.loads((out/name).read_text(encoding="utf8"))
    result={"sqlite_backup":read("sqlite-backup/manifest.json"),"sqlite_restore":read("sqlite-restore.log")}
    if not logical:
        return result
    if not all((postgres/name).is_file() for name in ("pg_dump.exe","pg_restore.exe")):
        return {**result,"postgres_backup":{"status":"NOT_RUN","reason":"pg_dump and pg_restore are not installed"}}
    db_backup=out/"postgres.dump"
    os.environ["PGPASSWORD"]=env["password"]
    args=["-h","127.0.0.1","-p",PG_PORT,"-U","postgres"]
    started=perf_counter()
    command([postgres/"pg_dump.exe",*args,"-Fc","-f",db_backup,"postgres"],out,out/"pg-backup.log")
    with closing(psycopg2.connect(env["dsn"])) as connection:
        connection.autocommit=True
        with connection.cursor() as cursor:
            cursor.execute("CREATE DATABASE payrecon_restore")
    command([postgres/"pg_restore.exe",*args,"-d","payrecon_restore","--exit-on-error",db_backup],
            out,out/"pg-restore.log")
    restored=env["dsn"].rsplit("/",1)[0]+"/payrecon_restore"
    with closing(psycopg2.connect(restored)) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM message WHERE id=%s AND created_by=%s",(smoke["turn_id"],owner))
        assert cursor.fetchone()[0]==1
    os.environ.pop("PGPASSWORD",None)
    return {**result,"postgres_backup":{"status":"PASS","restored_message_count":1,
                                       "seconds":round(perf_counter()-started,3)}}


def backend_regression(out):
    xml=out/"backend-regression.xml"
    with (out/"backend-regression.log").open("wb") as log:
        try:
            result=subprocess.run(
                [sys.executable,"-m","pytest","-p","no:cacheprovider","-o","addopts=","-m","not integration","-q","api/test",
                 "--tb=short",f"--junitxml={xml}"],
                cwd=REPO,stdout=log,stderr=subprocess.STDOUT,timeout=180,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            return {"status":"NOT_RUN","reason":"full suite exceeded 180-second isolated run limit"}
    return backend_regression_summary(xml, result.returncode)


def backend_regression_summary(xml, returncode):
    if not xml.is_file():
        return {"status":"FAIL","exit_code":returncode,"junit":False}
    suite=ET.parse(xml).find("testsuite")
    counts={name:int(suite.attrib[name]) for name in ("tests","errors","failures","skipped")}
    failure_ids=[
        f"{case.attrib['classname']}::{case.attrib['name']}" for case in suite.iter("testcase")
        if case.find("failure") is not None or case.find("error") is not None
    ]
    return {"status":"PASS" if returncode==0 else "FAIL",**counts,"failure_ids":failure_ids,
            "marker":"not integration"}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets",type=Path,required=True)
    parser.add_argument("--redis-exe",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--playwright-packages",type=Path)
    parser.add_argument("--chrome",type=Path)
    parser.add_argument("--backend-suite",action="store_true")
    parser.add_argument("--backend-only",action="store_true")
    parser.add_argument("--verify-beat",action="store_true")
    parser.add_argument("--verify-worker-loss",action="store_true")
    parser.add_argument("--verify-load",action="store_true")
    parser.add_argument("--verify-postgres-recovery",action="store_true")
    args=parser.parse_args()
    if os.name!="nt" or bool(args.playwright_packages)!=bool(args.chrome):
        parser.error("Use Windows and provide both browser paths together")
    ensure_ports_free()
    out,assets=args.out.resolve(),args.assets.resolve(strict=True)
    out.mkdir(parents=True,exist_ok=False)
    postgres=assets/"postgres/bin"
    processes={}
    active_cluster=None
    password,redis_password=secrets.token_hex(24),secrets.token_hex(24)
    dsn=f"postgresql://postgres:{password}@127.0.0.1:{PG_PORT}/postgres"
    os.environ.update(SQLALCHEMY_DATABASE_URI=dsn,REDIS_HOST="127.0.0.1",REDIS_PORT=str(REDIS_PORT),
                      REDIS_PASSWORD=redis_password,JWT_SECRET_KEY=secrets.token_urlsafe(48),WTF_CSRF_ENABLED="0",
                      OPENAGENT_MINILM_DIR=str(assets/"dense"),OPENAI_BASE_URL="http://127.0.0.1:9/v1",
                      PAYRECON_LOCAL_MODEL_PORT=str(MODEL_PORT),PAYRECON_STORAGE_ROOT=str(out/"ledger"),
                      WEAVIATE_HTTP_HOST="127.0.0.1",WEAVIATE_HTTP_PORT="18080",WEAVIATE_GRPC_PORT="15051",
                      WEAVIATE_TIMEOUT_INIT="1",CORS_ALLOW_ORIGINS=UI,VITE_API_PREFIX=API,
                      SKILL_CATALOG_SYNC_ENABLED="0",LANGCHAIN_TRACING_V2="false",LANGSMITH_TRACING="false")
    (out/"pg-pass.txt").write_text(password+"\n",encoding="ascii")
    (out/"redis.conf").write_text(f'bind 127.0.0.1\nprotected-mode yes\nport {REDIS_PORT}\nsave ""\n'
                                 f'appendonly no\nrequirepass {redis_password}\n',encoding="ascii")

    def start(name,argv,cwd):
        with (out/(name+".log")).open("wb") as log:
            return subprocess.Popen([str(item) for item in argv],cwd=cwd,stdin=subprocess.DEVNULL,stdout=log,
                                    stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)

    report={"platform":platform.platform(),"cpu_count":os.cpu_count(),"scope":"isolated loopback synthetic"}

    def record(name,result):
        report[name]=result
        (out/"acceptance.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")

    def start_pg(data=None):
        nonlocal active_cluster
        data=out/"pgdata" if data is None else data
        assert active_cluster is None and out in data.resolve(strict=True).parents
        command([postgres/"pg_ctl.exe","start","-w","-D",data,"-l",out/f"{data.name}-server.log",
                 "-o",f"-h 127.0.0.1 -p {PG_PORT}"],out,out/"pg-start.log")
        active_cluster=data

    def stop_pg():
        nonlocal active_cluster
        assert active_cluster is not None
        command([postgres/"pg_ctl.exe","stop","-D",active_cluster,"-m","fast","-w"],out,out/"pg-stop.log")
        active_cluster=None

    def stop_process(name):
        process=processes[name]
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=20)

    try:
        command([postgres/"initdb.exe","-D",out/"pgdata","-U","postgres","-A","scram-sha-256",
                 "--pwfile="+str(out/"pg-pass.txt"),"--encoding=UTF8","--locale=C"],out,out/"pg-init.log")
        start_pg()
        redis_args=[args.redis_exe.resolve(strict=True),"redis.conf"]
        processes["redis"]=start("redis",redis_args,out)
        wait_port(PG_PORT)
        wait_port(REDIS_PORT)
        with closing(psycopg2.connect(dsn)) as db, db:
            with db.cursor() as cursor:
                cursor.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')
        command([sys.executable,"-m","flask","--app","app.http.app:app","db","upgrade"],REPO/"api",out/"db-migrate.log")
        if args.backend_only:
            record("backend",backend_regression(out))
            print("Full backend regression status "+report["backend"]["status"],flush=True)
            return
        accounts=seed_accounts()
        processes["api"]=start("api",[sys.executable,"-m","flask","--app","app.http.app:app","run","--host",
                                     "127.0.0.1","--port",API_PORT,"--no-reload"],REPO/"api")
        worker_command=[sys.executable,"-m","celery","-A","app.http.app:celery","worker","--pool=solo",
                        "--concurrency=1","--loglevel=INFO","--queues=celery"]
        processes["worker"]=start("worker",worker_command,REPO/"api")

        def restart_worker():
            processes["worker"]=start("worker-restarted",worker_command,REPO/"api")

        wait_port(API_PORT)
        record("api",check(API,accounts["finance"]["login"],accounts["review"]["login"]))
        print("Authenticated file import, due recheck, Celery turn, PostgreSQL projection and human close passed.",flush=True)
        record("recovery",broker_recovery(start,redis_args,processes,out,accounts["recovery"]["login"],dsn,
                                          beat=args.verify_beat))
        print("Actual Redis outage and journal recovery passed.",flush=True)
        if args.verify_worker_loss:
            from worker_loss import check_worker_loss

            record("worker_loss",check_worker_loss(API,MODEL_PORT,out,accounts["recovery"],dsn,
                                                   lambda: stop_process("worker"),restart_worker,await_turn))
            print("Real worker termination, lease takeover and stale-step fencing passed.",flush=True)
        if args.verify_postgres_recovery:
            from projection_recovery import verify_cold_restore, verify_projection_recovery

            stop_process("worker")
            record("postgres_projection",verify_projection_recovery(
                API,out,{key:accounts[key] for key in ("before_commit","after_commit")},dsn,
                stop_pg,start_pg,restart_worker,await_turn,
            ))
            print("PostgreSQL outage and post-commit acknowledgement replay passed.",flush=True)
        if args.verify_load:
            from persisted_load import measure

            record("load",measure(API,accounts["load"]["login"]))
            print("Authenticated persisted import and reconciliation load samples passed.",flush=True)
        if args.chrome:
            record("browser",browser_qa(start,processes,out,accounts["browser"]["login"],
                                       args.playwright_packages.resolve(strict=True),args.chrome.resolve(strict=True)))
            print("Desktop workbench browser interaction passed.",flush=True)
        if args.backend_suite:
            record("backend",backend_regression(out))
            print("Full backend regression status "+report["backend"]["status"],flush=True)
        if args.verify_postgres_recovery:
            stop_process("worker")
            stop_process("api")
        owner=accounts["finance"]["owner"]
        copies=backup(out,postgres,{"password":password,"dsn":dsn},report["api"],owner,
                      logical=not args.verify_postgres_recovery)
        if args.verify_postgres_recovery:
            copies["postgres_backup"]=verify_cold_restore(out,dsn,report["api"],owner,copies["sqlite_backup"],stop_pg,start_pg)
        record("backup",copies)
        print("SQLite backup restored. PostgreSQL backup status "+copies["postgres_backup"]["status"],flush=True)
    finally:
        for name in reversed(tuple(processes)):
            stop_process(name)
        if active_cluster is not None:
            stop_pg()


if __name__=="__main__":
    main()
