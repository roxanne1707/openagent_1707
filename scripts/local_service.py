"""Run a project-private PostgreSQL or Redis in the foreground on Windows."""
import argparse
import shutil
import subprocess
from tempfile import NamedTemporaryFile
from pathlib import Path
from dotenv import dotenv_values

root = Path(__file__).resolve().parents[1]
work = root / "api" / "tmp" / "native"
config = dotenv_values(root / "api" / ".env")

def start_postgres():
    binaries = work / "postgres" / "bin"
    data = work / "pgdata"
    if not (data / "PG_VERSION").exists():
        with NamedTemporaryFile(dir=work, delete_on_close=False) as password_file:
            password_file.write((config["POSTGRES_PASSWORD"] + "\n").encode("ascii"))
            password_file.close()
            subprocess.run([binaries / "initdb.exe", "-D", data, "-U", "postgres",
                            "-A", "scram-sha-256", "--encoding=UTF8", "--locale=C",
                            "--pwfile", password_file.name], check=True)
    subprocess.run([binaries / "pg_ctl.exe", "start", "-w", "-D", data, "-l", work / "postgres.log",
                    "-o", "-h 127.0.0.1 -p 5432"], check=True)

def start_redis():
    data = work / "redis"
    data.mkdir(parents=True, exist_ok=True)
    exe = Path(shutil.which("redis-server.exe")).resolve(strict=True)
    settings = data / "redis.conf"
    settings.write_text("bind 127.0.0.1\nprotected-mode yes\nport 6379\nrequirepass "
                        + config["REDIS_PASSWORD"] + "\n", encoding="ascii")
    subprocess.run([exe, "redis.conf"], cwd=data, check=True)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("service", choices=["postgres", "redis"])
    action = parser.parse_args().service
    {"postgres": start_postgres, "redis": start_redis}[action]()

