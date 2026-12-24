# AuraOS

An LLM-driven operating shell. You say what you want; a language model writes a
shell script; AuraOS checks it, runs it, and asks the model for a fix if it fails.

```
$ ai show the three largest files here
[ai] $ du -a . | sort -rn | grep -v '\.$' | head -n 3
296	./photo.raw
40	./report.txt
12	./old.log
```

It can also drive a graphical Ubuntu desktop in a VM from screenshots (macOS hosts only).

**Status: experimental.** See [What has been tested](#what-has-been-tested).

## Try it

You need Linux or macOS, Bash and Python 3 with `venv`. The first command that
needs it creates a virtual environment in `auraos_daemon/venv`.

```bash
./auraos.sh demo     # no model, API key or VM needed
```

The demo starts a real daemon and runs the real `ai` command in a throwaway
directory. Only the model's replies are canned (`demo/fake_ollama.py`). It shows a
question, a task, a failing script being repaired, a deletion that needs
confirmation, and `rm -rf /` being refused.

## Use it with a model

Pick one:

- **Local:** install [Ollama](https://ollama.com), then `ollama pull gemma:2b`. To
  use another model, set `AURAOS_TEXT_MODEL`; larger models write better scripts.
- **Cloud:** set `GROQ_API_KEY`, `OPENROUTER_API_KEY` or `OPENAI_API_KEY`, or save a
  key with `./auraos.sh keys add groq <key>`.

Then:

```bash
./auraos.sh daemon                           # terminal 1
./auraos.sh ai find python files changed today   # terminal 2
./auraos.sh ai                               # interactive shell
```

To get a plain `ai` command, link `auraos_daemon/ai` into a directory on your `PATH`.

| Option | Effect |
| --- | --- |
| `-n`, `--dry-run` | Show the script without running it |
| `-y`, `--yes` | Do not ask before scripts that need confirmation |

Options go before the request. Scripts run in your current directory, and new
files are created there. `./auraos.sh demo --real` runs the harmless demo steps
against your own model.

## Safety

Every shell script is sorted by `auraos_daemon/core/security.py`:

| Level | Examples | What happens |
| --- | --- | --- |
| allow | `ls`, `grep`, creating files | Runs immediately |
| confirm | `rm`, `sudo`, `kill`, installing packages, `git push` | Runs only if you agree |
| block | `rm -rf /` or `~`, `mkfs`, `curl … \| sh`, writing to `/etc` | Never runs |

> **This is pattern matching, not a sandbox.** It catches common accidents. Scripts
> run with your full permissions, and a script can do harm without matching a
> pattern: `mv` can overwrite a file without asking, for example. Use `--dry-run`,
> or a VM or container, when that matters.

- The daemon runs commands for anyone who can reach it and has no login. It
  listens on `127.0.0.1` only; do not expose it. Requests from web pages are refused.
- With a cloud model, your requests, script output and error messages are sent to
  that provider. Similar earlier requests are included as context.
- Request history and logs are stored in `~/.auraos/daemon`.

## How it works

```
ai (CLI) ──► daemon :5050 ──► decision engine ──► plugin ──► LLM router ──► Ollama / cloud
                                                    │
                         safety check ◄── script ◄──┘
                              │
                              └──► run ──► failed? ask for a fix, check it, retry (at most twice)
```

| Path | Purpose |
| --- | --- |
| `auraos_daemon/ai` | Command-line client and interactive shell |
| `auraos_daemon/core/` | Daemon, LLM router, safety policy, routing |
| `auraos_daemon/plugins/` | `shell`, `selenium_automation`, `window_manager`, `vm_manager` |
| `auraos_daemon/inference_server.py` | Model server (:8081) for the desktop apps |
| `auraos_terminal.py` | Graphical terminal (needs Tk and the inference server) |
| `gui_agent.py` | Runs in the VM; takes screenshots, clicks and types (:8765) |
| `demo/`, `tests/` | Demo and test suite |

Requests about browsers, windows and VMs go to those plugins, and everything else
goes to `shell`. On Linux the window manager plugin can only launch applications.

### HTTP API

POST bodies are JSON. For example:

```bash
curl -s localhost:5050/ai -H 'Content-Type: application/json' \
     -d '{"input": "count the files here", "context": {"cwd": "/tmp"}}'
```

| Endpoint | Body | Purpose |
| --- | --- | --- |
| `GET /health` | | Model availability and loaded plugins |
| `POST /ai` | `input`, `context` | Answer a question or write a script |
| `POST /generate_script` | `intent`, `context` | Write a script |
| `POST /execute_script` | `script`, `script_type`, `context` | Check and run a script |
| `POST /chat` | `message` | Answer a question |
| `POST /validate_output` | `intent`, `script`, `output`, `error` | Judge a result |
| `POST /improve_script` | `intent`, `script`, `output`, `error` | Propose a corrected script |

`context` may hold `cwd`, `intent` (enables repair), `display` and `confirmed`.
Scripts needing confirmation return 409, blocked ones 403.

## Configuration

Everything has a default. To change settings, copy
`auraos_daemon/config.sample.json` to `auraos_daemon/config.json`. That file is
ignored by git because it may hold keys. Environment variables take precedence:

| Variable | Default |
| --- | --- |
| `AURAOS_HOST`, `AURAOS_PORT` | `127.0.0.1`, `5050` |
| `OLLAMA_URL` | `http://localhost:11434` |
| `AURAOS_TEXT_MODEL`, `AURAOS_VISION_MODEL` | `gemma:2b`, `llava:13b` |
| `GROQ_MODEL`, `OPENROUTER_MODEL`, `OPENAI_MODEL` | see `core/llm_router.py` |
| `AURAOS_INFERENCE_HOST`, `AURAOS_INFERENCE_PORT` | `0.0.0.0`, `8081` |
| `AURAOS_INFERENCE_URL`, `AURAOS_AGENT_URL` | `http://localhost:8081`, `http://localhost:8765` |

Providers retire models. If a cloud model is rejected, set its `*_MODEL` variable.

## Desktop VM (macOS)

This part creates an Ubuntu VM with an XFCE desktop using Multipass. It expects an
Apple Silicon Mac, 8 GB of RAM and 30 GB of free disk space.

```bash
./auraos.sh install          # Homebrew, Multipass, Ollama, models, Python packages
./auraos.sh vm-setup         # create the VM
./auraos.sh inference start  # model server used by the VM and by automate
./auraos.sh health
./auraos.sh automate "click on the file manager icon"
```

The desktop is at <http://localhost:6080/vnc.html>, password `auraos123`.

> The VM uses fixed default passwords, and the inference server listens on all
> interfaces so that the VM can reach it. Use this on a trusted network only.

If something is off, try `./auraos.sh gui-reset`, `./auraos.sh forward start` or
`multipass restart auraos-multipass`. `./auraos.sh disable-screensaver` stops the VM
from locking its screen. `./auraos.sh help` lists every command.

## Tests

```bash
./auraos.sh test
```

The desktop click test also needs Tk, Xvfb, xterm, scrot and xdotool, and is skipped
without them (`sudo apt install python3-tk xvfb xterm scrot xdotool`). The older
`test_*.py` scripts in the repository root are not part of this suite; some of them
need the VM.

## What has been tested

| Part | State |
| --- | --- |
| Daemon, `ai` command, safety policy, repair loop | Automated tests on Linux with a stand-in model |
| Graphical terminal | Command handling has automated tests; the window was run on Linux |
| Screenshot → model → click | Automated test on a virtual X display with a stand-in model |
| Quality of scripts from real models | Not tested |
| Cloud providers | Not tested against the live services |
| macOS, `install`, `vm-setup` and other VM commands | Not tested in the latest rework |
| Browser and VM plugins | Loading and routing only |

The many other `.md` and `.txt` files in the repository root are notes from earlier
development sessions. They describe past states and may be wrong today. Also unused:
`auraos_daemon/daemon.py`, `daemon_backup.py` and `updater.py` (an earlier daemon),
and `auraos_terminal_old.py` and `auraos_terminal_hardened.py`.

## License

[MIT](LICENSE)
