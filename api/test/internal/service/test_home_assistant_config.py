from config.config import Config
from config.default_config import DEFAULT_CONFIG
from internal.service.language_model_service import LanguageModelService


def test_homepage_empty_id_uses_default(monkeypatch):
    monkeypatch.setenv("ASSISTANT_AGENT_ID", " ")
    assert Config().ASSISTANT_AGENT_ID == DEFAULT_CONFIG["ASSISTANT_AGENT_ID"]


def test_homepage_model_switch(monkeypatch):
    monkeypatch.setenv("OPENAGENT_LOCAL_ASSISTANT", "true")
    assert LanguageModelService.get_assistant_agent_model_config()["model"] == "qwen-local"
    monkeypatch.delenv("OPENAGENT_LOCAL_ASSISTANT")
    assert LanguageModelService.get_assistant_agent_model_config()["model"] == "deepseek-chat"
