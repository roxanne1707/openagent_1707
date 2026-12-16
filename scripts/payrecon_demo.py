"""One foreground Windows demo, pinned to this checkout. No Docker or remote APIs."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api"
STATE = API / "tmp/payrecon-demo"
ASSETS = Path(os.environ.get("PAYRECON_ASSETS") or API / "tmp/native").resolve()
if not ASSETS.exists() and not os.environ.get("PAYRECON_ASSETS"):
    ASSETS = ROOT.parent / "openagent-main/api/tmp/native"
PG = ASSETS / "postgres/bin"
CACHE = Path(os.environ.get("TIKTOKEN_CACHE_DIR") or API / "tmp/payrecon-readiness/tokenizers").resolve()
PORTS = dict(postgres=15442, redis=16383, model=18091, api=5001, ui=3000)
URL = "http://127.0.0.1:3000/payrecon"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STOP = STATE / "stop.request"
HTTP = build_opener(ProxyHandler({}))


def reachable(port):
    try:
        with socket.create_connection(("127.0.0.1",port),timeout=.5):
            return True
    except OSError:
        return False


def checked_assets():
    missing = [str(p) for p in (PG/"postgres.exe", PG/"initdb.exe", PG/"pg_ctl.exe",
               ASSETS/"llama/llama-server.exe",ASSETS/"qwen.gguf", ASSETS/"dense",
               ROOT/"ui/node_modules/vite/bin/vite.js", CACHE/"9b5ad71b2ce5302211f9c61530b329a4922fc6a4")
               if not p.exists()]
    missing.extend(name for name in ("redis-server.exe","node.exe") if not shutil.which(name))
    if missing:
        raise RuntimeError("Missing local resources: " + ", ".join(missing))


def settings():
    path = STATE/"private.json"
    if not path.exists():
        if (STATE/"pgdata/PG_VERSION").exists():
            raise RuntimeError("Restore the existing private.json before opening this cluster")
        with path.open("x",encoding="utf8") as stream:
            json.dump({k:secrets.token_hex(32) for k in ("pg","redis","jwt")},stream)
    return json.loads(path.read_bytes())


def configure(cfg):
    sys.path.insert(0,str(API))
    os.environ.update(PYTHONPATH=str(API),PYTHONUTF8="1",PYTHONUNBUFFERED="1",FLASK_DEBUG="0",
        SQLALCHEMY_DATABASE_URI=f"postgresql://postgres:{cfg['pg']}@127.0.0.1:15442/postgres",
        REDIS_HOST="127.0.0.1",REDIS_PORT="16383",REDIS_PASSWORD=cfg["redis"],JWT_SECRET_KEY=cfg["jwt"],
        WTF_CSRF_ENABLED="0",OPENAGENT_MINILM_DIR=str(ASSETS/"dense"),TIKTOKEN_CACHE_DIR=str(CACHE),
        OPENAGENT_LOCAL_ASSISTANT="true",OPENAGENT_LOCAL_MODEL_PORT=str(PORTS["model"]),
        PAYRECON_LOCAL_MODEL_PORT=str(PORTS["model"]),PAYRECON_STORAGE_ROOT=str(STATE/"ledger"),
        OPENAI_BASE_URL="http://127.0.0.1:9/v1",WEAVIATE_HTTP_HOST="127.0.0.1",WEAVIATE_HTTP_PORT="18080",
        WEAVIATE_GRPC_PORT="15051",WEAVIATE_TIMEOUT_INIT="1",VITE_API_PREFIX="http://127.0.0.1:5001",
        CORS_ALLOW_ORIGINS="http://127.0.0.1:3000",SKILL_CATALOG_SYNC_ENABLED="0",
        LANGCHAIN_TRACING_V2="false",LANGSMITH_TRACING="false",PAYRECON_ENABLE_SWEEPER="0",
        NO_PROXY="127.0.0.1,localhost")


def seed():
    from app.http.app import app, injector
    from internal.service import AccountService
    with app.app_context():
        service = injector.get(AccountService)
        for role in ("demo","qa","review"):
            path = STATE/f"{role}.json"
            if not path.exists():
                with path.open("x",encoding="utf8") as stream:
                    json.dump(dict(email=f"payrecon-{role}@example.com",password=secrets.token_urlsafe(24)),stream)
            login = json.loads(path.read_bytes())
            if not service.get_account_by_email(login["email"]):
                account = service.create_account(email=login["email"],name=f"PayRecon {role}")
                service.update_password(login["password"],account)


def health():
    for path, expected in (("5001/healthz","llmops-api"),(f"{PORTS['model']}/health","ok"),("3000/payrecon","app")):
        with HTTP.open("http://127.0.0.1:"+path,timeout=5) as response:
            if expected not in response.read().decode():
                raise RuntimeError(f"Unexpected service on {path}")


def serve():
    import psycopg2
    import msvcrt
    from contextlib import closing
    STATE.mkdir(parents=True,exist_ok=True)
    lock = (STATE/"demo.lock").open("a+b")
    msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    occupied = [name for name,port in PORTS.items() if reachable(port)]
    if occupied:
        raise RuntimeError(f"Ports already in use: {occupied}. Run payrecon.cmd --check first.")
    STOP.unlink(missing_ok=True)
    cfg = settings()
    configure(cfg)
    children = {}
    def launch(name, argv, cwd=STATE, wait=False):
        with (STATE/f"{name}.log").open("wb") as log:
            args = [str(x) for x in argv]
            options = dict(cwd=cwd,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,creationflags=FLAGS)
            if wait:
                if subprocess.run(args,timeout=150,**options).returncode:
                    raise RuntimeError(f"{name} failed, see {log.name}")
            else:
                children[name] = subprocess.Popen(args,**options)

    def alive():
        for name, child in children.items():
            if child.poll() is not None:
                raise RuntimeError(f"{name} exited ({child.returncode}). Check {STATE / (name+'.log')}")

    def ready(name):
        end = monotonic()+100
        while not reachable(PORTS[name]):
            alive()
            if monotonic()>end:
                raise RuntimeError(name+" startup timed out")
            sleep(.5)
        print(name,"listening on",PORTS[name],flush=True)

    cluster = STATE/"pgdata"
    ctl = [PG/"pg_ctl.exe","-D",cluster,"-w"]
    started = False
    try:
        if not (cluster/"PG_VERSION").exists():
            password = STATE/"pg-init.txt"
            password.write_text(cfg["pg"]+"\n",encoding="ascii")
            try:
                launch("init",[PG/"initdb.exe","-D",cluster,"-U","postgres","-A","scram-sha-256",
                               "--pwfile="+str(password),"--encoding=UTF8","--locale=C"],wait=True)
            finally:
                password.unlink(missing_ok=True)
        launch("pg-start",[*ctl,"start","-l",STATE/"postgres.log","-o","-h 127.0.0.1 -p 15442"],wait=True)
        started=True
        ready("postgres")
        with closing(psycopg2.connect(os.environ["SQLALCHEMY_DATABASE_URI"])) as db, db, db.cursor() as cursor:
            cursor.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')
        (STATE/"redis.conf").write_text("bind 127.0.0.1\nprotected-mode yes\nport 16383\nsave \"\"\nrequirepass "
                                        +cfg["redis"]+"\n",encoding="ascii")
        # WinGet's link is outside the directory containing the Redis runtime DLLs.
        launch("redis",[Path(shutil.which("redis-server.exe")).resolve(strict=True),"redis.conf"])
        launch("model",[ASSETS/"llama/llama-server.exe","-m",ASSETS/"qwen.gguf","--alias","qwen-local","--host",
                        "127.0.0.1","--port",PORTS["model"],"-c",8192,"-np",1,"-t",4,"--jinja","--no-webui","--no-slots"])
        ready("redis")
        flask = [sys.executable,"-m","flask","--app","app.http.app:app"]
        launch("migrate",[*flask,"db","upgrade"],API,True)
        launch("seed",[sys.executable,Path(__file__).resolve(),"--seed"],API,True)
        launch("api",[*flask,"run","--host","127.0.0.1","--port",5001,"--no-reload"],API)
        launch("worker",[sys.executable,"-m","celery","-A","app.http.app:celery","worker","--pool=solo",
                         "--concurrency=1","--loglevel=WARNING","--queues=celery"],API)
        launch("ui",[shutil.which("node.exe"),"node_modules/vite/bin/vite.js","--host","127.0.0.1",
                     "--port",3000,"--strictPort"],ROOT/"ui")
        for name in ("api","model","ui"):
            ready(name)
        health()
        launch("ping",[sys.executable,Path(__file__).resolve(),"--ping"],API,True)
        print(f"Ready: {URL}\nLocal password login: {STATE/'demo.json'}\nCtrl+C or payrecon.cmd --stop to stop.",flush=True)
        while not STOP.exists():
            alive()
            sleep(1)
    finally:
        for child in reversed(list(children.values())):
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=15)
        if started:
            launch("pg-stop",[*ctl,"stop","-m","fast"],wait=True)
        lock.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    for name in ("check","stop","seed","ping"):
        mode.add_argument("--"+name,action="store_true",help=argparse.SUPPRESS if name in ("seed","ping") else None)
    args=parser.parse_args()
    if args.stop:
        if STATE.exists():
            STOP.touch()
            print("Shutdown requested. Only this checkout's demo supervisor reads the request.")
        return
    if args.seed or args.ping:
        if os.environ.get("PAYRECON_STORAGE_ROOT")!=str(STATE/"ledger"):
            raise RuntimeError("Only the local launcher may invoke this operation")
        if args.seed:
            seed()
        else:
            from app.http.app import celery
            for _ in range(6):
                if celery.control.ping(timeout=2):
                    return
            raise RuntimeError("Celery is not responding")
        return
    print("PayRecon checkout:",ROOT,flush=True)
    if args.check:
        status={name:reachable(port) for name,port in PORTS.items()}
        print("Local listeners:",status,flush=True)
        if not all(status.values()) or not (STATE/"private.json").exists():
            raise SystemExit(1)
        configure(settings())
        health()
        subprocess.run([sys.executable,Path(__file__).resolve(),"--ping"],cwd=API,check=True,timeout=45)
        print("Health checks passed:",URL)
        return
    checked_assets()
    serve()


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped")
