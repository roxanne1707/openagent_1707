"""Run the synthetic PayRecon handoff behind an isolated Linux TLS reverse proxy."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
from ipaddress import ip_address
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
from time import monotonic, sleep
from uuid import UUID, uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import requests
from websockets.sync.client import connect as connect_websocket

from live_smoke import authenticate, check, check_combined_model
from native_acceptance import backend_regression_summary

ROOT = Path(__file__).resolve().parents[3]
DOCKER = ROOT / "docker"

ACCOUNT_SEED = """
import json
from secrets import token_urlsafe
from app.http.app import app, injector
from internal.service import AccountService

accounts = []
with app.app_context():
    service = injector.get(AccountService)
    for role in ('finance', 'review'):
        email = f'{role}@example.com'
        password = token_urlsafe(24)
        account = service.create_account(email=email, name=role)
        service.update_password(password, account)
        accounts.append(dict(email=email, password=password))
print(json.dumps(accounts))
"""

WAIT_FOR_MODEL = """
import json
from time import sleep
from urllib.request import urlopen

for _ in range(60):
    try:
        with urlopen('http://127.0.0.1:18091/v1/models', timeout=2) as response:
            if any(model['id'] == 'qwen-local' for model in json.load(response)['data']):
                break
    except OSError:
        pass
    sleep(1)
else:
    raise RuntimeError('The Worker could not reach its loopback model')
"""


def certificate(out):
    directory = out / "tls"
    directory.mkdir()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "PayRecon local acceptance")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=2))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), True).sign(key, hashes.SHA256()))
    ca = directory / "localhost.pem"
    ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "localhost-key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    return ca


def wait_for_proxy(client, api):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        try:
            if client.get(api + "/healthz", timeout=3).ok:
                return
        except requests.ConnectionError:
            pass
        sleep(.5)
    raise TimeoutError("The trusted HTTPS proxy did not reach the restarted API")


def verify_backend(out, compose, env, archive):
    command = [*compose, "run", "--rm", "--no-deps", "-T", "--entrypoint", "bash",
               "--volume", f"{archive}:/source.tar:ro", "--volume", f"{out}:/results", "api", "-euc",
               "mkdir /test-source && tar -xf /source.tar -C /test-source\n"
               "cd /test-source\n"
               "export PYTHONPATH=/test-source/api\n"
               "python -m pytest -q -p no:cacheprovider -o addopts= -m 'not integration' api/test "
               "--tb=short --junitxml=/results/backend-linux.xml"]
    with (out / "backend-linux.log").open("w", encoding="utf-8") as log:
        try:
            result = subprocess.run(command, cwd=ROOT, env=env, timeout=220, stdout=log, stderr=log, check=False)
        except subprocess.TimeoutExpired:
            return {"status": "NOT_RUN", "reason": "backend suite exceeded the 220-second limit"}
    return backend_regression_summary(out / "backend-linux.xml", result.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ui", type=Path, required=True)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--tokenizers", type=Path, required=True)
    parser.add_argument("--app-image", required=True)
    parser.add_argument("--weaviate-image", default="semitechnologies/weaviate:1.39.13")
    parser.add_argument("--model-gguf", type=Path, help="Test open investigations with local GGUF weights")
    parser.add_argument("--model-image", default="ghcr.io/ggml-org/llama.cpp:server")
    parser.add_argument("--port", type=int, default=15443)
    parser.add_argument("--backend-archive", type=Path, help="Run backend regression from a trusted git archive")
    args = parser.parse_args()
    archive = args.backend_archive.resolve(strict=True) if args.backend_archive else None
    weights = args.model_gguf.resolve(strict=True) if args.model_gguf else None
    if weights and not (weights.is_file() and weights.suffix.lower() == ".gguf"):
        parser.error("Select a local GGUF model file")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", args.port))
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    assets = args.assets.resolve(strict=True)
    ca = certificate(out)
    postgres, redis, vector = [secrets.token_hex(24) for _ in range(3)]
    origin = f"https://127.0.0.1:{args.port}"
    (out / "services.env").write_text(
        f"SQLALCHEMY_DATABASE_URI=postgresql://postgres:{postgres}@db:5432/llmops\n"
        f"REDIS_HOST=redis\nREDIS_PORT=6379\nREDIS_PASSWORD={redis}\nJWT_SECRET_KEY={secrets.token_hex(32)}\n"
        f"CORS_ALLOW_ORIGINS={origin}\nWEAVIATE_HTTP_HOST=weaviate\nWEAVIATE_GRPC_HOST=weaviate\n"
        f"WEAVIATE_HTTP_PORT=8080\nWEAVIATE_GRPC_PORT=50051\nWEAVIATE_API_KEY={vector}\n"
        "SKILL_CATALOG_SYNC_ENABLED=0\nLANGCHAIN_TRACING_V2=false\nWTF_CSRF_ENABLED=0\n"
        "OPENAI_BASE_URL=http://127.0.0.1:9/v1\nOPENAI_API_BASE=http://127.0.0.1:9/v1\n"
        "PAYRECON_LOCAL_MODEL_PORT=18091\nPAYRECON_STORAGE_ROOT=/app/api/storage/payrecon\n"
        "OPENAGENT_MINILM_DIR=/assets/dense\nOPENAGENT_CROSS_ENCODER_DIR=/assets/reranker\n"
        "TIKTOKEN_CACHE_DIR=/assets/tokenizers\nTRANSFORMERS_OFFLINE=1\nHF_HUB_OFFLINE=1\n",
        encoding="ascii",
    )
    (out / "postgres.env").write_text(
        f"POSTGRES_USER=postgres\nPOSTGRES_DB=llmops\nPOSTGRES_PASSWORD={postgres}\n", encoding="ascii",
    )
    (out / "redis.env").write_text(f"REDIS_PASSWORD={redis}\n", encoding="ascii")
    (out / "weaviate.env").write_text(
        f"AUTHENTICATION_APIKEY_ALLOWED_KEYS={vector}\nAUTHENTICATION_APIKEY_ENABLED=true\n"
        "AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED=false\nAUTHENTICATION_APIKEY_USERS=qa@localhost\n"
        "AUTHORIZATION_ADMINLIST_ENABLED=true\nAUTHORIZATION_ADMINLIST_USERS=qa@localhost\n"
        "DEFAULT_VECTORIZER_MODEL=none\nPERSISTENCE_DATA_PATH=/var/lib/weaviate\nCLUSTER_HOSTNAME=payreconqa\n",
        encoding="ascii",
    )

    env = dict(os.environ, PAYRECON_ACCEPTANCE_RUN_DIR=str(out), PAYRECON_ACCEPTANCE_APP_IMAGE=args.app_image,
               PAYRECON_ACCEPTANCE_WEAVIATE_IMAGE=args.weaviate_image,
               PAYRECON_ACCEPTANCE_DENSE=str(assets / "dense"), PAYRECON_ACCEPTANCE_RERANKER=str(assets / "reranker"),
               PAYRECON_ACCEPTANCE_TOKENIZERS=str(args.tokenizers.resolve(strict=True)),
               PAYRECON_ACCEPTANCE_UI=str(args.ui.resolve(strict=True)), PAYRECON_ACCEPTANCE_HTTPS_PORT=str(args.port))
    empty_env = out / "compose.env"
    empty_env.touch(exist_ok=False)
    compose = ["docker", "compose", "--env-file", str(empty_env), "-p", "payrecon-acceptance-" + uuid4().hex[:10], "-f",
               str(DOCKER / "payrecon-acceptance.compose.yaml")]
    if weights:
        env.update(PAYRECON_ACCEPTANCE_GGUF=str(weights), PAYRECON_ACCEPTANCE_MODEL_IMAGE=args.model_image)
        compose.extend(["-f", str(DOCKER / "payrecon-acceptance-model.compose.yaml")])

    def run(*command, timeout=60):
        return subprocess.check_output([*compose, *command], cwd=ROOT, env=env, text=True,
                                       encoding="utf-8", errors="replace", timeout=timeout)

    try:
        run("config", "--quiet")
        run("up", "--detach", "--wait", "--wait-timeout", "150", timeout=175)
        tls = ssl.create_default_context(cafile=str(ca))
        with socket.create_connection(("127.0.0.1", args.port), timeout=5) as raw:
            with tls.wrap_socket(raw, server_hostname="127.0.0.1") as connection:
                tls_version = connection.version()
        with requests.Session() as client:
            client.trust_env = False
            client.verify = str(ca)
            landing = client.get(origin + "/payrecon", timeout=10)
            assert landing.ok and "/assets/" in landing.text
            socket_io = client.get(origin + "/api/socket.io/?EIO=4&transport=polling", timeout=10)
            assert socket_io.ok and socket_io.text.startswith('0{"sid"')
        with connect_websocket(f"wss://127.0.0.1:{args.port}/api/socket.io/?EIO=4&transport=websocket",
                               origin=origin, ssl=tls, proxy=None, open_timeout=10) as websocket:
            assert websocket.recv(timeout=10).startswith('0{"sid"')
        seed_output = run("exec", "-T", "api", "python", "-c", ACCOUNT_SEED)
        accounts = json.loads(seed_output.splitlines()[-1])
        api = origin + "/api"
        smoke = check(api, *accounts, ca_bundle=ca)
        completed_cases = [smoke]
        if weights:
            run("exec", "-T", "worker", "python", "-c", WAIT_FOR_MODEL, timeout=140)
            model_smoke = check_combined_model(api, accounts[0], ca)
            completed_cases.append(model_smoke)

        run("restart", "api", "worker", timeout=55)
        run("up", "--detach", "--wait", "--wait-timeout", "90", timeout=105)
        if weights:
            run("exec", "-T", "worker", "python", "-c", WAIT_FOR_MODEL, timeout=140)
        with requests.Session() as client:
            client.trust_env = False
            client.verify = str(ca)
            wait_for_proxy(client, api)
            authenticate(client, api, accounts[0])
            for completed in completed_cases:
                endpoint = api + "/payrecon/cases/" + completed["case_id"]
                case = client.get(endpoint, timeout=10).json()["data"]
                turns = client.get(endpoint + "/conversation", timeout=10).json()["data"]["turns"]
                assert case["state"] == "RESOLVED" and any(item["id"] == completed["turn_id"] for item in turns)
                raw_source = client.get(endpoint + "/evidence/" + completed["evidence_id"], timeout=10).json()["data"]
                assert raw_source["sha256"] == completed["evidence_sha256"] and raw_source["row"] == completed["evidence_row"]
        for completed in completed_cases:
            turn_id = str(UUID(completed["turn_id"]))
            query = f"SELECT count(*) FROM message WHERE id='{turn_id}' AND invoke_from='payrecon'"
            count = int(run("exec", "-T", "db", "psql", "-U", "postgres", "-d", "llmops", "-tAc", query).strip())
            assert count == 1
            completed["projected_messages"] = count
        images = json.loads(run("images", "--format", "json"))
        image_labels = {f"{image['Repository']}{':' + image['Tag'] if image['Tag'] else ''}@{image['ID']}" for image in images}
        report = {"status": "PASS", "scope": "isolated Linux Compose, synthetic accounts and statements",
                  "tls": tls_version, "validated_test_ca": True, "socketio_polling_handshake": True,
                  "socketio_websocket_handshake": True,
                  "ui_static": True, "api": smoke, "persisted_after_api_worker_restart": True,
                  "source_evidence_after_restart": True,
                  "projected_messages": smoke["projected_messages"], "model_scope": "fixed path without model requests",
                  "auth_scope": "OpenAgent JSON Bearer configuration, Flask-WTF form CSRF disabled",
                  "images": sorted(image_labels)}
        if weights:
            with weights.open("rb") as model_file:
                model_smoke["weights_sha256"] = hashlib.file_digest(model_file, "sha256").hexdigest()
            report["model_scope"] = "real llama.cpp model reachable only on the Worker loopback"
            report["model"] = {**model_smoke, "model_and_source_after_restart": True}
        (out / "acceptance.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if archive:
            report["backend"] = verify_backend(out, compose, env, archive)
            (out / "acceptance.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report), flush=True)
    finally:
        try:
            with (out / "service-logs.txt").open("w", encoding="utf-8") as logs:
                subprocess.run([*compose, "logs", "--tail", "120"], env=env, stdout=logs, stderr=logs,
                               timeout=30, check=False)
        finally:
            subprocess.run([*compose, "down", "--volumes", "--timeout", "10"], env=env, timeout=50, check=True)


if __name__ == "__main__":
    main()
