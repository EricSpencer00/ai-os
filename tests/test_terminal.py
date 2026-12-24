"""Tests for the desktop terminal's command handling, using a real PTY shell but no window."""
import importlib.util
import os
import sys
import types

import pytest

from conftest import ROOT


@pytest.fixture(scope="module")
def module():
    try:
        import tkinter  # noqa: F401
    except ImportError:  # the logic under test does not need Tk itself
        tk = types.ModuleType("tkinter")
        tk.scrolledtext = types.ModuleType("tkinter.scrolledtext")
        sys.modules.update({"tkinter": tk, "tkinter.scrolledtext": tk.scrolledtext})
    spec = importlib.util.spec_from_file_location("auraos_terminal", os.path.join(ROOT, "auraos_terminal.py"))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture
def terminal(module):
    terminal = module.AuraOSTerminal.__new__(module.AuraOSTerminal)
    terminal._init_shell()
    yield terminal
    os.kill(terminal.shell_pid, 9)
    os.waitpid(terminal.shell_pid, 0)
    os.close(terminal.shell_fd)


def test_output_and_exit_code(terminal):
    assert terminal._run_in_shell("echo 'two  spaces' \"*\"")[:2] == (0, "two  spaces *")
    assert terminal._run_in_shell("ls /nonexistent")[0] != 0
    assert terminal._run_in_shell("(exit 7)")[0] == 7


def test_waits_for_quiet_commands(terminal):
    assert terminal._run_in_shell("sleep 1; echo done; false")[:2] == (1, "done")


def test_timeout_leaves_shell_usable(terminal):
    code, _, err, _ = terminal._run_in_shell("sleep 30", timeout=0.5)
    assert code == 124 and "Timed out" in err
    assert terminal._run_in_shell("echo ok")[:2] == (0, "ok")


def test_state_persists(terminal, tmp_path):
    assert terminal._run_in_shell(f"cd {tmp_path}\nexport GREETING=hey")[3] == str(tmp_path)
    assert terminal._run_in_shell("echo $GREETING $PWD")[1] == f"hey {tmp_path}"


def test_multiline_script(terminal):
    assert terminal._run_in_shell("for i in 1 2; do\n  echo \"n $i\"\ndone")[:2] == (0, "n 1\nn 2")


def test_shell_restarts_after_exit(terminal):
    terminal._run_in_shell("exit 3")
    assert terminal._run_in_shell("echo back")[:2] == (0, "back")


def test_validation_keeps_the_command_intact(terminal):
    command = "find . -name '*.py' -exec grep \"a b\" {} +"
    assert terminal._validate_command_safe(command) == (True, "", command)
    assert not terminal._validate_command_safe("no-such-program-xyz -a")[0]
    assert not terminal._validate_command_safe("if then")[0]


def test_extraction(terminal):
    extract = terminal._extract_command_from_response
    assert extract("Here is it:\n```bash\nif true; then\n  ls\nfi\n```\nThen enjoy") == "if true; then\n  ls\nfi"
    assert extract("`ls -la`") == "ls -la"


def test_safety_policy_is_wired_in(terminal, monkeypatch):
    questions = []
    monkeypatch.setattr(terminal, "_confirm", lambda q: questions.append(q) or False)
    assert terminal._validate_command("ls") == (True, "")
    assert terminal._validate_command("rm -rf /")[0] is False
    assert questions == []
    assert terminal._validate_command("rm notes.txt") == (False, "Not approved")
    assert len(questions) == 1


def test_password_in_successful_output_is_not_an_error(terminal):
    assert terminal._analyze_command_result("x", "password policy ok", "", 0)["success"]
