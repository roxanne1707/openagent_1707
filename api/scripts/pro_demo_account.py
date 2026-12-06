"""Seed a demo in the project-local database and exercise the normal login API."""
import json
import secrets
from pathlib import Path
from urllib.parse import urlparse

import requests
from app.http.app import app, injector
from internal.service import AccountService

base = "http://127.0.0.1:5001"
file = Path(__file__).resolve().parents[1] / "tmp" / "pro-demo.json"
email = "openagent-pro@example.com"
with app.app_context():
    uri = urlparse(app.config["SQLALCHEMY_DATABASE_URI"])
    if uri.hostname != "127.0.0.1" or uri.path != "/llmops":
        raise SystemExit("This demo only supports the local llmops database")
    service = injector.get(AccountService)
    account = service.get_account_by_email(email)
    if file.exists():
        settings = json.loads(file.read_text(encoding="utf-8"))
    else:
        if account:
            raise SystemExit("There is an existing account with this name")
        settings = {"email": email, "password": secrets.token_urlsafe(24)}
        with file.open("x", encoding="utf-8") as stream:
            json.dump(settings, stream)
    if not account:
        account = service.create_account(email=email, name="OpenAgent Pro Demo")
        service.update_password(settings["password"], account)
with requests.Session() as client:
    def request(method, path, **kwargs):
        result = client.request(method, base + path, timeout=25, **kwargs).json()
        if result["code"] != "success":
            raise RuntimeError(f"{path} returned {result['code']}")
        return result["data"]
    login = request("POST", "/auth/password-login", json={k:settings[k] for k in ("email", "password")})
    if not login.get("access_token"):
        raise SystemExit("Login requires verification on this device")
    client.headers["Authorization"] = "Bearer " + login["access_token"]
    assert request("GET", "/account")["email"] == email
    if "app_id" not in settings:
        settings["app_id"] = request("POST", "/apps", json={"name": "OpenAgent Pro", "icon": "http://127.0.0.1:3000/favicon.webp", "description": "本地研究演示"})["id"]
        file.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    app_path = "/apps/" + settings["app_id"]
    request("GET", app_path)
    request("GET", app_path + "/research/memory")
    print("Verified password login, authenticated account, draft app and research memory endpoint.")
    print("App:", settings["app_id"])

