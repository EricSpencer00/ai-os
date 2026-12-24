"""
Desktop automation on a virtual display: GUI agent, inference server and
screen automation are real; the model behind them is demo/fake_ollama.py.
"""
import os
import shutil
import subprocess
import sys
import time

import pytest
import requests

from conftest import DAEMON_DIR, ROOT
from demo import free_port

needs_x = pytest.mark.skipif(
    not all(shutil.which(p) for p in ("Xvfb", "xterm", "scrot", "xdotool")),
    reason="needs Xvfb, xterm, scrot and xdotool")


def wait_until(check, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except requests.RequestException:
            pass
        time.sleep(0.2)
    raise AssertionError("timed out")


@pytest.fixture
def spawn(tmp_path):
    processes = []

    def start(command, **kwargs):
        log = open(tmp_path / f"log{len(processes)}", "w")
        processes.append(subprocess.Popen(command, stdout=log, stderr=log, cwd=tmp_path, **kwargs))
    yield start
    for process in reversed(processes):
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture
def inference(ollama, spawn):
    port = free_port()
    spawn([sys.executable, os.path.join(DAEMON_DIR, "inference_server.py")],
          env={**os.environ, "OLLAMA_URL": ollama.url, "AURAOS_INFERENCE_PORT": str(port),
               "AURAOS_INFERENCE_HOST": "127.0.0.1", "AURAOS_INFERENCE_BACKEND": "ollama"})
    url = f"http://127.0.0.1:{port}"
    wait_until(lambda: requests.get(url + "/health", timeout=2).ok)
    return url


def test_inference_server_picks_text_model(inference, ollama):
    ollama.rules = [("list", "ls")]
    assert requests.post(inference + "/generate", json={"prompt": "list"}, timeout=10).json()["response"] == "ls"
    assert ollama.requests[-1][1]["model"] == "gemma:2b"
    ollama.models = []
    assert requests.post(inference + "/generate", json={"prompt": "list"}, timeout=10).status_code == 500


@needs_x
def test_click_what_the_screenshot_shows(inference, spawn, monkeypatch):
    display = f":{90 + os.getpid() % 900}"
    env = {**os.environ, "DISPLAY": display, "AURAOS_INFERENCE_URL": inference,
           "XAUTHORITY": os.path.join(os.environ["HOME"], ".Xauthority")}
    open(env["XAUTHORITY"], "a").close()
    x = lambda *a: subprocess.run(["xdotool", *a], env=env, capture_output=True, text=True)
    spawn(["Xvfb", display, "-screen", "0", "800x600x24", "-ac"])
    wait_until(lambda: x("getmouselocation").returncode == 0)
    # A red window stands in for the thing to click.
    spawn(["xterm", "-bg", "red", "-fg", "red", "-cr", "red", "-geometry", "30x10+400+300", "-e", "sleep", "60"], env=env)
    wait_until(lambda: x("search", "--onlyvisible", "--class", "xterm").stdout)
    probe = subprocess.run([sys.executable, "-c", "import pyautogui"], env=env, capture_output=True, text=True)
    if probe.returncode:
        pytest.skip(f"pyautogui is unusable: {probe.stderr.strip()[-100:]}")

    # Port 8765 is fixed in the agent, so run it through a small launcher.
    port = free_port()
    spawn([sys.executable, "-c",
           f"import sys; sys.path.insert(0, {ROOT!r}); import gui_agent; gui_agent.app.run(port={port})"], env=env)
    agent = f"http://127.0.0.1:{port}"
    wait_until(lambda: requests.get(agent + "/health", timeout=2).ok)

    def pointer_on_window():
        position = dict(p.split(":") for p in x("getmouselocation").stdout.split()[:2])
        return 400 <= int(position["x"]) < 600 and 300 <= int(position["y"]) < 450

    # ./auraos.sh automate
    from core.screen_automation import ScreenAutomation
    x("mousemove", "5", "5")
    assert not pointer_on_window()
    assert ScreenAutomation(agent_url=agent, inference_url=inference).automate_task("click the red window")
    assert pointer_on_window()

    # the agent's own /ask endpoint
    x("mousemove", "5", "5")
    reply = requests.post(agent + "/ask", json={"query": "click the red window"}, timeout=30).json()
    assert [a["status"] for a in reply["executed"]] == ["success"], reply
    assert pointer_on_window()
