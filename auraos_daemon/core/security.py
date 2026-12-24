"""
Safety policy for generated scripts.

check_script() sorts a script into one of three levels:

  allow    run without asking
  confirm  run only after the user explicitly agrees
  block    never run

This is a pattern-based guard against obvious accidents by an LLM. It is NOT a
sandbox: scripts run with the daemon user's full permissions, and a determined
author can evade pattern matching.
"""
import os
import re
import shlex
from typing import List, NamedTuple, Tuple

ALLOW, CONFIRM, BLOCK = "allow", "confirm", "block"
_RANK = {ALLOW: 0, CONFIRM: 1, BLOCK: 2}


class Verdict(NamedTuple):
    level: str
    reason: str = ""


_SYSTEM_DIRS = (
    "bin|boot|dev|etc|home|lib|lib64|opt|proc|root|sbin|srv|sys|usr|var|"
    "Applications|Library|System|Users|private"
)
# "/", "~", "$HOME" or a top-level system directory, optionally followed by /*
_CRITICAL_PATH = re.compile(
    rf"^(?:/+|~|\$HOME|\$\{{HOME\}}|/(?:{_SYSTEM_DIRS}))/*(?:\.?\*)?$"
)
_HOME = os.path.expanduser("~").rstrip("/")
_RAW_DISK = r"/dev/(?:sd|hd|vd|xvd|nvme|disk|rdisk|mmcblk)"

_BLOCK_PATTERNS = [
    (rf">\s*['\"]?{_RAW_DISK}", "writes to a raw disk device"),
    (r">\s*['\"]?/(?:etc|usr|boot|bin|sbin|lib|var|System|Library)/", "writes into a system directory"),
    (r"\b(?:curl|wget)\b[^\n;]*\|\s*(?:sudo\s+)?(?:\S*/)?(?:ba|z|k|da)?sh\b", "pipes a download into a shell"),
    (r"\b(?:ba|z)?sh\s+<\(\s*(?:curl|wget)\b", "pipes a download into a shell"),
]
_CONFIRM_PATTERNS = [
    (r"\|\s*(?:sudo\s+)?(?:\S*/)?(?:ba|z|k|da)?sh\b", "pipes generated text into a shell"),
    (r"\b(?:shutil\.rmtree|os\.(?:remove|unlink|rmdir|system)|subprocess\.)", "Python code that deletes files or runs commands"),
]

_BLOCK_COMMANDS = {"shutdown", "reboot", "halt", "poweroff"}
_CONFIRM_COMMANDS = {
    "rm": "deletes files", "rmdir": "deletes directories", "unlink": "deletes files",
    "shred": "destroys files", "truncate": "truncates files", "dd": "raw data copy",
    "kill": "stops processes", "killall": "stops processes", "pkill": "stops processes",
    "ssh": "opens a remote connection", "scp": "copies to or from a remote host",
    "nc": "opens a raw network connection", "ncat": "opens a raw network connection",
    "crontab": "changes scheduled jobs", "eval": "runs dynamically built code",
    "sudo": "needs administrator rights", "doas": "needs administrator rights",
    "su": "switches user",
}
_PACKAGE_MANAGERS = {"apt", "apt-get", "dnf", "yum", "pacman", "brew", "snap", "pip", "pip3", "npm", "dpkg", "zypper"}
_PACKAGE_ACTIONS = {"install", "remove", "purge", "uninstall", "upgrade", "full-upgrade", "dist-upgrade", "autoremove", "-S", "-R", "-Syu", "-i", "-r"}
_SERVICE_ACTIONS = {"start", "stop", "restart", "reload", "enable", "disable", "mask", "isolate", "poweroff", "reboot"}
_WRAPPERS = {"sudo", "doas", "env", "nohup", "time", "command", "exec", "nice", "xargs", "builtin",
             "then", "do", "else", "if", "while", "until", "!", "{", "("}


def _is_critical(path: str) -> bool:
    return bool(_CRITICAL_PATH.match(path)) or (_HOME != "" and path.rstrip("/*") == _HOME)


def _tokens(segment: str) -> List[str]:
    try:
        return shlex.split(segment, comments=True)
    except ValueError:
        return segment.split()


def _split_commands(script: str) -> Tuple[List[str], bool]:
    """Split a script into simple commands, including those nested in $( ) and ` `.

    Returns (commands, balanced). balanced is False when a quote never closes,
    which means the split cannot be trusted.
    """
    parts, current, quote, i = [], [], None, 0
    stack = []  # quote state to restore when a ( or ` closes

    def flush():
        nonlocal current
        parts.append("".join(current) + (quote or ""))
        current = []

    while i < len(script):
        ch = script[i]
        if ch == "\\" and quote != "'" and i + 1 < len(script):
            if script[i + 1] != "\n":
                current.append(script[i:i + 2])
            i += 2
            continue
        if quote != "'" and script.startswith("$(", i):
            flush()
            stack.append(("(", quote))
            quote, i = None, i + 2
            continue
        if quote != "'" and ch == "`":
            flush()
            if stack and stack[-1][0] == "`":
                quote = stack.pop()[1]
                current = [quote] if quote else []
            else:
                stack.append(("`", quote))
                quote = None
        elif quote:
            current.append(ch)
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            current.append(ch)
        elif ch == "#" and (i == 0 or script[i - 1] in " \t\n;"):
            end = script.find("\n", i)
            i = len(script) if end == -1 else end
            continue
        elif ch in ";&|\n()":
            flush()
            if ch == "(":
                stack.append(("(", None))
            elif ch == ")" and stack and stack[-1][0] == "(":
                quote = stack.pop()[1]
                current = [quote] if quote else []
        else:
            current.append(ch)
        i += 1
    balanced = quote is None
    flush()
    return [p.strip() for p in parts if p.strip()], balanced


def _check_command(segment: str) -> Verdict:
    tokens = _tokens(segment)
    worst = Verdict(ALLOW)
    # Step over VAR=value prefixes, wrappers (sudo, env, ...) and their flags.
    wrapped = False
    while tokens:
        name = os.path.basename(tokens[0])
        if re.match(r"^\w+=", tokens[0]):
            tokens = tokens[1:]
        elif name in _WRAPPERS:
            if name in _CONFIRM_COMMANDS:
                worst = Verdict(CONFIRM, f"{name}: {_CONFIRM_COMMANDS[name]}")
            wrapped = True
            tokens = tokens[1:]
        elif wrapped and tokens[0].startswith("-"):
            tokens = tokens[1:]
        else:
            break
    if not tokens:
        return worst

    name, args = os.path.basename(tokens[0]), tokens[1:]
    paths = [a for a in args if not a.startswith("-")]
    flags = [a for a in args if a.startswith("-")]
    recursive = any(f == "--recursive" or re.match(r"^-[a-zA-Z]*[rR]", f) for f in flags)

    if name in _BLOCK_COMMANDS or name.startswith("mkfs") or (name == "init" and paths[:1] in (["0"], ["6"])):
        return Verdict(BLOCK, f"{name} is never run automatically")
    if name == "rm" and any(_is_critical(p) for p in paths):
        return Verdict(BLOCK, "rm on a system or home directory")
    if name in ("chmod", "chown", "chgrp") and recursive and any(_is_critical(p) for p in paths):
        return Verdict(BLOCK, f"recursive {name} on a system or home directory")
    if name == "dd" and any(re.match(rf"^of={_RAW_DISK}", a) for a in args):
        return Verdict(BLOCK, "dd onto a raw disk device")
    if name == "find" and ("-delete" in args or "-exec" in args or "-execdir" in args):
        nested = next((i for i, a in enumerate(args) if a in ("-exec", "-execdir")), None)
        deletes = "-delete" in args
        if nested is not None:
            inner = _check_command(" ".join(shlex.quote(a) for a in args[nested + 1:]))
            deletes = deletes or os.path.basename(args[nested + 1] if nested + 1 < len(args) else "") == "rm"
            if _RANK[inner.level] > _RANK[worst.level]:
                worst = inner
        if deletes:
            if any(_is_critical(p) for p in paths[:1]):
                return Verdict(BLOCK, "find that deletes from a system or home directory")
            return Verdict(CONFIRM, "find that deletes files")
    if name in ("bash", "sh", "zsh", "dash", "ksh", "eval"):
        code = args if name == "eval" else args[args.index("-c") + 1:][:1] if "-c" in args else []
        if code:
            inner = check_script(" ".join(code))
            if _RANK[inner.level] > _RANK[worst.level]:
                worst = inner
    if worst.level == ALLOW:
        if name in _CONFIRM_COMMANDS:
            return Verdict(CONFIRM, f"{name}: {_CONFIRM_COMMANDS[name]}")
        if name in _PACKAGE_MANAGERS and _PACKAGE_ACTIONS & set(args):
            return Verdict(CONFIRM, f"{name} changes installed packages")
        if name in ("systemctl", "service", "launchctl") and _SERVICE_ACTIONS & set(args):
            return Verdict(CONFIRM, f"{name} changes system services")
        if name == "git" and (("reset" in args and "--hard" in args) or {"clean", "push"} & set(args)):
            return Verdict(CONFIRM, "git command that discards or publishes work")
    return worst


def check_script(script: str) -> Verdict:
    """Classify a shell script as allow / confirm / block."""
    if not isinstance(script, str) or not script.strip():
        return Verdict(BLOCK, "empty script")
    if ":(){:|:&};:" in re.sub(r"\s+", "", script):
        return Verdict(BLOCK, "fork bomb")
    for pattern, reason in _BLOCK_PATTERNS:
        if re.search(pattern, script):
            return Verdict(BLOCK, reason)
    worst = Verdict(ALLOW)
    segments, balanced = _split_commands(script)
    if "<<" in script:
        # Here-document text can upset quote tracking, so also check line by line.
        for line in script.splitlines():
            segments += _split_commands(line)[0]
    if not balanced:
        worst = Verdict(CONFIRM, "script has an unterminated quote")
    for segment in segments:
        verdict = _check_command(segment)
        if _RANK[verdict.level] > _RANK[worst.level]:
            worst = verdict
    if worst.level == ALLOW:
        for pattern, reason in _CONFIRM_PATTERNS:
            if re.search(pattern, script):
                return Verdict(CONFIRM, reason)
    return worst
