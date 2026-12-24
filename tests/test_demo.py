import os
import subprocess
import sys

from conftest import DAEMON_DIR, ROOT


def test_demo_runs_end_to_end():
    """Real daemon process, real `ai` command, canned model."""
    result = subprocess.run([sys.executable, os.path.join(ROOT, "demo", "demo.py")],
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Files left in the demo directory: note.txt, photo.raw, report.txt" in result.stdout


def test_ai_explains_a_missing_daemon():
    result = subprocess.run([sys.executable, os.path.join(DAEMON_DIR, "ai"), "--url", "http://127.0.0.1:9", "hi"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2 and "./auraos.sh daemon" in result.stderr
