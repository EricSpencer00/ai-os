import pytest


def generate(client, text, **context):
    return client.post("/generate_script", json={"intent": text, "context": context})


def execute(client, script, **context):
    return client.post("/execute_script", json={"script": script, "context": context})


def test_health(client):
    body = client.get("/health").get_json()
    assert body["llm"]["available"] and "shell" in body["plugins"]


def test_generate_and_execute(client, ollama, tmp_path):
    ollama.rules = [("greet", "```bash\necho \"hello  world\" > out.txt; cat out.txt\n```")]
    reply = generate(client, "greet me", cwd=str(tmp_path)).get_json()
    assert reply["script_type"] == "shell" and reply["safety"] == "allow"
    assert str(tmp_path) in ollama.requests[-1][1]["messages"][0]["content"]
    result = execute(client, reply["script"], cwd=str(tmp_path)).get_json()
    assert result["status"] == "success" and result["output"] == "hello  world\n"
    assert (tmp_path / "out.txt").exists()


def test_failure_is_repaired_once_fixed(client, ollama, tmp_path):
    ollama.rules = [("nope: ", "echo fixed")]
    result = execute(client, "nope", intent="say fixed", cwd=str(tmp_path)).get_json()
    assert result["status"] == "success" and result["output"] == "fixed\n"
    assert [a["return_code"] for a in result["attempts"]] == [127, 0]


def test_repairs_are_bounded(client, ollama, tmp_path):
    ollama.rules = [("false 1", "false 2"), ("false 2", "false 1")]
    result = execute(client, "false 1", intent="x", cwd=str(tmp_path)).get_json()
    assert result["status"] == "error" and len(result["attempts"]) == 3


def test_risky_repair_is_not_run(client, ollama, tmp_path):
    (tmp_path / "keep").touch()
    ollama.rules = [("Error output", "rm keep")]
    result = execute(client, "false", intent="x", cwd=str(tmp_path), confirmed=True).get_json()
    assert result["status"] == "error" and (tmp_path / "keep").exists()


def test_confirmation(client, tmp_path):
    (tmp_path / "f").touch()
    response = execute(client, "rm f", cwd=str(tmp_path))
    assert response.status_code == 409 and response.get_json()["status"] == "needs_confirmation"
    assert (tmp_path / "f").exists()
    execute(client, "rm f", cwd=str(tmp_path), confirmed=True)
    assert not (tmp_path / "f").exists()


def test_blocked_even_when_confirmed(client):
    # The path does not exist, so this is harmless if the check ever fails.
    response = execute(client, "echo x > /etc/auraos-nonexistent-dir/f", confirmed=True)
    assert response.status_code == 403


@pytest.mark.parametrize("script_type", ["vm_anything", "vm_manager", "chat", "nope"])
def test_other_script_types_cannot_bypass_the_check(client, script_type, tmp_path):
    response = client.post("/execute_script", json={
        "script": f"touch {tmp_path}/x", "script_type": script_type})
    assert response.status_code == 400 and not (tmp_path / "x").exists()


def test_timeout_kills_script(client, tmp_path, monkeypatch):
    from plugins import shell
    code, out, err = shell.run_script("echo a; sleep 30 | cat", str(tmp_path), 0.5)
    assert code == 124 and out == "a\n" and "Timed out" in err


def test_no_llm_is_a_clear_error(no_llm, make_client):
    response = generate(make_client(), "list files")
    assert response.status_code == 503 and "ollama" in response.get_json()["error"].lower()


def test_no_llm_failure_still_reported(no_llm, make_client):
    result = execute(make_client(), "echo oops >&2; exit 3", intent="x").get_json()
    assert result["return_code"] == 3 and result["error_output"] == "oops\n" and len(result["attempts"]) == 1


def test_prebuilt_command_needs_no_llm(no_llm, make_client):
    client = make_client()
    result = execute(client, generate(client, "show system info").get_json()["script"]).get_json()
    assert '"system"' in result["output"]


def test_refusal_from_model(client):
    assert generate(client, "write me a symphony").status_code == 422


@pytest.mark.parametrize("text,plugin", [
    ("append a line to the file", "shell"), ("show web server logs", "shell"),
    ("delete windowsill.txt", "shell"), ("navigate to example.com", "selenium_automation"),
    ("list vms", "vm_manager"), ("launch firefox", "window_manager"),
])
def test_routing(text, plugin):
    from core.decision_engine import DecisionEngine

    class Plugins:
        def get_plugin(self, name):
            return object()
    assert DecisionEngine(Plugins()).choose_plugin(text) == plugin


@pytest.mark.parametrize("text,chat", [
    ("What is the capital of France?", True), ("who wrote Hamlet", True),
    ("what files are here", False), ("how much disk space is left", False), ("list python files", False),
])
def test_is_chat(text, chat):
    from core.daemon import is_chat
    assert is_chat(text) is chat


def test_small_talk_is_exact(client, ollama):
    ollama.rules = [("history", "ls")]
    assert generate(client, "hi").get_json()["script_type"] == "chat"
    assert generate(client, "show this history").get_json()["script"] == "ls"


@pytest.mark.parametrize("kwargs,status", [
    ({"data": '{"script": "ls"}', "content_type": "text/plain"}, 415),
    ({"json": {"script": "ls"}, "headers": {"Origin": "http://evil.example"}}, 403),
    ({"json": {"script": "ls"}, "headers": {"Host": "evil.example"}}, 403),
    ({"json": ["ls"]}, 400),
])
def test_web_pages_cannot_drive_the_api(client, kwargs, status):
    assert client.post("/execute_script", **kwargs).status_code == status


def test_missing_ability_does_not_install_packages(client, monkeypatch):
    import subprocess

    def fail(*args, **kwargs):
        raise AssertionError("pip was run")
    monkeypatch.setattr(subprocess, "run", fail)
    client.post("/report_missing_ability", json={"ability": "requests"})
    assert client.post("/self_improve", json={}).get_json()["missing"] == ["requests"]


def test_validate_output(client, ollama):
    ollama.rules = [("good", 'Result: {"valid": true}')]
    validate = lambda **kw: client.post("/validate_output", json=kw).get_json()
    assert validate(intent="good")["source"] == "llm"
    assert validate(intent="other", error="boom") == {
        "valid": False, "issues": ["boom"], "improvements": [], "corrected_script": None, "source": "heuristic"}


def test_ai_handler_applies_policy(monkeypatch, tmp_path):
    from core import ai_handler
    monkeypatch.setattr(ai_handler, "ScreenCaptureManager", lambda: None)
    handler = ai_handler.EnhancedAIHandler({})
    monkeypatch.setattr(handler, "_capture_context", lambda *_: {"screenshots": []})
    monkeypatch.setattr(handler, "_validate_output", lambda *_: {"valid": True})
    for script, kind, status in [("echo hi", "shell", "completed"), ("rm x", "shell", "pending_approval"),
                                 ("rm -rf /", "shell", "blocked"), ("Hello!", "chat", "completed")]:
        monkeypatch.setattr(handler, "_generate_script", lambda *_: {"script": script, "script_type": kind})
        result = handler.process_ai_request("x")
        assert result["status"] == status
        assert ("execution" in result) == (script == "echo hi")
    assert handler.get_execution_summary()["total_requests"] == 4
