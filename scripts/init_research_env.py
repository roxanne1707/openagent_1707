"""Create local-only development configuration without printing secrets."""
from pathlib import Path
import re
import secrets

root = Path(__file__).resolve().parents[1]
api = root / "api" / ".env"
compose = root / "docker" / ".env"
if api.exists() or compose.exists():
    raise SystemExit("Existing local configuration found. Preserve it and configure manually.")
password = secrets.token_hex(32)
key = secrets.token_hex(32)
values = {
    "SERVICE_IP": "127.0.0.1", "SERVICE_API_PREFIX": "http://127.0.0.1:5001",
    "JWT_SECRET_KEY": secrets.token_hex(48), "POSTGRES_PASSWORD": password,
    "SQLALCHEMY_DATABASE_URI": f"postgresql://postgres:{password}@127.0.0.1:5432/llmops?client_encoding=utf8",
    "REDIS_PASSWORD": secrets.token_hex(32), "WEAVIATE_API_KEY": key,
    "AUTHENTICATION_APIKEY_ALLOWED_KEYS": key, "FLASK_DEBUG": "false", "FLASK_ENV": "production",
    "LANGCHAIN_TRACING_V2": "false", "ASSISTANT_MCP_BINDINGS": "[]", "ASSISTANT_AGENT_ID": "",
    "CORS_ALLOW_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
    "OAUTH_ALLOWED_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
}
lines = []
for line in (api.parent / ".env.example").read_text(encoding="utf-8").splitlines():
    match = re.match(r"^(\w+)=", line)
    if match:
        name = match[1]
        if name in values:
            line = f"{name}={values[name]}"
        elif re.search(r"(?:API_KEY|SECRET|TOKEN|PASSWORD|CLIENT_ID|APPID|^qianfan_|^COS_BUCKET$|^COS_DOMAIN$|^MAIL_USERNAME$)", name, re.I):
            line = f"{name}="
    lines.append(line)
with api.open("x", encoding="utf-8") as stream:
    stream.write("\n".join(lines) + "\n")
with compose.open("x", encoding="utf-8") as stream:
    stream.write(f"WEAVIATE_API_KEY={key}\nNGINX_HTTP_PORT=127.0.0.1:8088\nNGINX_HTTPS_PORT=127.0.0.1:8443\n")
print("Created local API and Compose configuration.")

