import json

from core.config import AuraConfig
from core.llm_router import LLMRouter, extract_script
from core.local_planner import LocalPlanner


def test_config_ignores_placeholders_and_prefers_environment(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"GROQ_API_KEY": "your-api-key-here", "PORT": 1, "OLLAMA": {"model": "a"}}))
    monkeypatch.setenv("AURAOS_PORT", "6000")
    config = AuraConfig(path)
    assert config.get("GROQ_API_KEY") is None
    assert config.get("PORT") == 6000
    assert config.get("OLLAMA")["model"] == "a"
    assert config.get("OLLAMA")["port"] == 11434  # defaults survive a partial section


def test_router_uses_ollama(ollama):
    ollama.rules = [("hello", "hi")]
    result = LLMRouter().route("hello", {"system_prompt": "be brief"})
    assert result["success"] and result["response"] == "hi"
    assert ollama.requests[0][1]["messages"][0] == {"role": "system", "content": "be brief"}


def test_router_reports_missing_model(ollama):
    ollama.models = ["other:1b"]
    error = LLMRouter().route("hello")["error"]
    assert "ollama pull gemma:2b" in error and "other:1b" in error


def test_router_notices_ollama_starting_later(ollama):
    ollama.models = []
    router = LLMRouter()
    assert not router.ollama_available
    ollama.models = ["gemma:2b"]
    router._ollama_checked -= 60
    assert router.ollama_available


def test_router_falls_back_to_cloud(ollama, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    router = LLMRouter()
    calls = []

    def call(provider, prompt, context):
        calls.append(provider)
        return {"success": provider == "groq", "model": provider, "response": "ok", "error": "down"}
    monkeypatch.setattr(router, "_call", call)
    assert router.route("hello")["success"] and calls == ["ollama", "groq"]
    assert "test-key" not in json.dumps(router.get_status())


def test_extract_script():
    assert extract_script("Sure:\n```bash\nls -la\n```\nEnjoy") == "ls -la"
    assert extract_script("`ls`") == "ls"
    assert extract_script("echo \"it's\"") == "echo \"it's\""


def test_planner_terminates_and_normalizes(ollama):
    ollama.rules = [("goal", 'Plan: [{"action": "click", "x": 1, "y": 2, "junk": 1}, "bad"]')]
    actions = LocalPlanner(model="gemma:2b", ollama_url=ollama.url).plan("goal", "desktop")
    assert actions == [{"action": "click", "x": 1, "y": 2}]
