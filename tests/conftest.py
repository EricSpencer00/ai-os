import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON_DIR = os.path.join(ROOT, "auraos_daemon")
# auraos_daemon must win: the repository root has another package named "core".
sys.path[:0] = [DAEMON_DIR, os.path.join(ROOT, "demo")]

# Set before any AuraOS import, because plugins create directories in HOME.
os.environ["HOME"] = tempfile.mkdtemp(prefix="auraos_test_home_")
os.environ["AURAOS_CONFIG"] = os.path.join(os.environ["HOME"], "no-config.json")
for name in list(os.environ):
    if name.endswith("_API_KEY") or name.startswith("OLLAMA") or name in (
            "AURAOS_TEXT_MODEL", "AURAOS_HOST", "AURAOS_PORT", "AURAOS_STATE_DIR"):
        del os.environ[name]

import fake_ollama  # noqa: E402
from core import llm_router  # noqa: E402


@pytest.fixture
def ollama(monkeypatch):
    """A fake Ollama that the shared router talks to. Tests set .rules."""
    server = fake_ollama.start(rules=[])
    monkeypatch.setenv("OLLAMA_URL", server.url)
    monkeypatch.setattr(llm_router, "_GLOBAL_LLM_ROUTER", None)
    yield server
    server.shutdown()


@pytest.fixture
def no_llm(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(llm_router, "_GLOBAL_LLM_ROUTER", None)


@pytest.fixture
def make_client(monkeypatch, tmp_path):
    monkeypatch.setenv("AURAOS_STATE_DIR", str(tmp_path / "state"))

    def make():
        from core.daemon import AuraOSDaemon
        return AuraOSDaemon().app.test_client()
    return make


@pytest.fixture
def client(ollama, make_client):
    return make_client()
