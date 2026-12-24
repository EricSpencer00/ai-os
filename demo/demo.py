#!/usr/bin/env python3
"""
End-to-end demo: a real daemon and the real `ai` command in a throwaway directory.

  ./auraos.sh demo          canned model replies (demo/fake_ollama.py), works offline
  ./auraos.sh demo --real   your Ollama or cloud model; its scripts will vary

Exits non-zero if a step does not end the way it should.
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DAEMON_DIR = os.path.join(os.path.dirname(HERE), "auraos_daemon")
sys.path.insert(0, HERE)

# (what it shows, ai arguments, exit code the canned run must produce)
STEPS = [
    ("Ask a question", ["What is the capital of France?"], 0),
    ("Run a task", ["show the three largest files here"], 0),
    ("Create a file", ["create a note called note.txt that says buy milk"], 0),
    ("A failing script is repaired and retried", ["count the files here"], 0),
    ("Deleting files needs confirmation (declined: no terminal)", ["delete the logs"], 3),
    ("The same request, confirmed with --yes", ["--yes", "delete the logs"], 0),
    ("A destructive script is refused, even with --yes", ["--yes", "wipe this machine"], 3),
]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(url, process, seconds=30):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and process.poll() is None:
        try:
            return opener.open(url, timeout=2).read()
        except OSError:
            time.sleep(0.2)
    raise SystemExit("The daemon did not start.")


def main():
    real = "--real" in sys.argv[1:]
    # "wipe this machine" is only for the canned model: never ask a real one for that.
    steps = STEPS[:4] if real else STEPS
    failures = 0
    with tempfile.TemporaryDirectory(prefix="auraos_demo_") as tmp:
        port = free_port()
        env = {**os.environ, "AURAOS_HOST": "127.0.0.1", "AURAOS_PORT": str(port),
               "AURAOS_STATE_DIR": os.path.join(tmp, "state")}
        if real:
            print("Using your configured model.")
        else:
            import fake_ollama
            server = fake_ollama.start()
            for name in ("GROQ", "OPENROUTER", "OPENAI"):
                env.pop(f"{name}_API_KEY", None)
            env.update(HOME=os.path.join(tmp, "home"), OLLAMA_URL=server.url,
                       AURAOS_TEXT_MODEL=fake_ollama.TEXT_MODEL, AURAOS_CONFIG=os.devnull + ".none")
            os.makedirs(env["HOME"])
            print("Model replies are canned (demo/fake_ollama.py); everything else is real.")

        work = os.path.join(tmp, "work")
        os.makedirs(work)
        for name, size in (("photo.raw", 300_000), ("report.txt", 40_000), ("old.log", 9_000), ("app.log", 500)):
            with open(os.path.join(work, name), "w") as f:
                f.write("x" * size)

        log_path = os.path.join(tmp, "daemon.log")
        with open(log_path, "w") as log:
            daemon = subprocess.Popen([sys.executable, "main.py"], cwd=DAEMON_DIR, env=env, stdout=log, stderr=log)
        try:
            wait_for(f"http://127.0.0.1:{port}/health", daemon)
            for title, arguments, expected in steps:
                print(f"\n== {title}\n$ ai {' '.join(arguments)}", flush=True)
                code = subprocess.run([sys.executable, os.path.join(DAEMON_DIR, "ai"), *arguments],
                                      cwd=work, env=env, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT).returncode
                if code != expected:
                    failures += 1
                    print(f"!! exit code {code}, expected {expected}")
            print(f"\nFiles left in the demo directory: {', '.join(sorted(os.listdir(work)))}")
        except SystemExit:
            with open(log_path) as log:
                print(log.read()[-3000:])
            raise
        finally:
            daemon.terminate()
            daemon.wait(timeout=10)
    print("Demo finished." if not failures else f"{failures} step(s) did not behave as expected.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
