from internal.service import AppService
from internal.core.research.memory import Memory
from internal.service import research_service

APP_ID = "e0d13c78-870b-46df-b2f5-693ae9d5d727"

def test_research_input_and_memory(app, tmp_path, monkeypatch, login_account):
    monkeypatch.setattr(AppService, "get_draft_app_config", lambda *args: {"long_term_memory": {"enable": True}})
    monkeypatch.setattr(research_service, "scoped_memory",
                        lambda owner, app_id, config: Memory(tmp_path / "m.sqlite", owner, app_id, True))
    with app.test_client() as client:
        invalid = client.post(f"/apps/{APP_ID}/research", json={"query": " "})
        assert invalid.json["code"] != "success"
        saved = client.post(f"/apps/{APP_ID}/research/memory", json={"format": "table"})
        assert saved.json["data"]["items"][0]["value"] == "table"
        found = client.get(f"/apps/{APP_ID}/research/memory")
        assert found.json["data"]["items"] == saved.json["data"]["items"]

