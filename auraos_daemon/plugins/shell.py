"""
Shell plugin: turns an intent into a shell script and runs shell scripts.
"""
import logging
import os
import platform
import re
import signal
import subprocess

from flask import jsonify

from core.config import load_config
from core.intent_mapper import IntentMapper
from core.llm_router import extract_script, get_router
from core.memory import Memory
from core.output_validator import OutputValidator
from core.script_sanitizer import ScriptSanitizer
from core.security import ALLOW, BLOCK, CONFIRM, check_script

DOWNLOADS_DIR = os.path.expanduser('~/Downloads')
CANNOT_CONVERT = "CANNOT_CONVERT"

SYSTEM_PROMPT = """You turn a user's request into one shell script for {platform}.
The script runs non-interactively with bash in the directory {cwd}.
Create new files in that directory unless the user names another place.
Do not modify or delete existing files unless the user asks for it.
Reply with only the script: no explanation and no markdown.
If the request cannot be done with a shell script, reply only {cannot}."""


def working_dir(context):
    """Directory a script runs in: the caller's, or ~/Downloads by default."""
    cwd = (context or {}).get("cwd")
    if cwd and os.path.isdir(cwd):
        return os.path.abspath(cwd)
    os.makedirs(DOWNLOADS_DIR, exist_ok=True)
    return DOWNLOADS_DIR


def run_script(script, cwd, timeout, env=None):
    """Run a script with bash. Returns (return_code, stdout, stderr)."""
    process = subprocess.Popen(
        ["bash", "-c", script], cwd=cwd, env=env, text=True, errors="replace",
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        return process.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        # Kill the whole process group, not only bash.
        os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = process.communicate()
        return 124, stdout, stderr + f"Timed out after {timeout} seconds."


class Plugin:
    name = "shell"

    def __init__(self):
        config = load_config()
        self.timeout = config["PLUGINS"]["shell"].get("max_execution_time", 30)
        validation = config["OUTPUT_VALIDATION"]
        self.max_fixes = validation.get("max_improvement_attempts", 2) if validation.get("auto_improve", True) else 0
        self.memory = Memory()
        self.sanitizer = ScriptSanitizer()
        self.intent_mapper = IntentMapper()
        self.validator = OutputValidator()

    def classify_intent(self, intent):
        """Classify small talk that needs no script: greeting, chat or task"""
        text = intent.lower().strip(" !?.")
        if re.fullmatch(r"(hello|hi|hey|greetings)( there| auraos)?", text):
            return "greeting"
        if re.fullmatch(r"(how|who) are you|what('s| is) your name", text):
            return "chat"
        return "task"

    def generate_script(self, intent, context):
        category = self.classify_intent(intent)
        if category == "greeting":
            return jsonify({"script_type": "chat", "script": "Hello! How can I help you today?"}), 200
        if category == "chat":
            return jsonify({"script_type": "chat", "script": "I'm AuraOS, your AI assistant!"}), 200

        prebuilt = self.intent_mapper.get_command_for_intent(intent)
        if prebuilt:
            return self._script_response(prebuilt, "prebuilt")

        system_prompt = SYSTEM_PROMPT.format(
            platform="macOS" if platform.system() == "Darwin" else platform.system(),
            cwd=working_dir(context), cannot=CANNOT_CONVERT)
        history = self.memory.get_context_for_intent(intent)
        if history:
            system_prompt += f"\n\nFor reference, earlier requests on this machine:\n{history}"

        result = get_router().route(intent, {"system_prompt": system_prompt})
        if not result["success"]:
            return jsonify({"error": f"Failed to generate script: {result['error']}"}), 503
        script = extract_script(result["response"])
        if not script or CANNOT_CONVERT in script:
            return jsonify({"error": "The model could not turn this request into a script."}), 422
        return self._script_response(script, result["model"])

    @staticmethod
    def _script_response(script, model):
        verdict = check_script(script)
        return jsonify({"script_type": "shell", "script": script, "model": model,
                        "safety": verdict.level, "safety_reason": verdict.reason}), 200

    def execute(self, script, context):
        """Check and run a script; on failure ask the LLM for a fix and retry.

        context may hold 'intent', 'cwd', 'display' and 'confirmed'. A script
        that needs confirmation is returned unexecuted with status
        'needs_confirmation' (HTTP 409); a blocked one with 403.
        """
        context = context or {}
        intent = context.get("intent", "")
        env = dict(os.environ)
        if context.get("display"):
            env["DISPLAY"] = context["display"]
        cwd = working_dir(context)

        script = self.sanitizer.sanitize(script, intent)["script"]
        verdict = check_script(script)
        if verdict.level == BLOCK:
            logging.warning(f"Blocked script ({verdict.reason}): {script}")
            return jsonify({"status": "blocked", "script": script,
                            "error": f"Blocked for safety: {verdict.reason}."}), 403
        if verdict.level == CONFIRM and context.get("confirmed") is not True:
            return jsonify({"status": "needs_confirmation", "script": script,
                            "error": f"Confirmation required: {verdict.reason}."}), 409

        attempts = []
        while True:
            logging.info(f"Running script in {cwd}: {script}")
            code, stdout, stderr = run_script(script, cwd, self.timeout, env)
            attempts.append({"script": script, "return_code": code, "error_output": stderr})
            if intent:
                self.memory.add_command(intent, script, result=stdout,
                                        error=None if code == 0 else stderr or f"exit code {code}")
            # A timed-out script may have half finished, so it is not retried.
            if code in (0, 124) or not intent or len(attempts) > self.max_fixes:
                break
            fix = self.validator.auto_improve_script(intent, script, stdout, stderr or f"exit code {code}")
            # A fix runs unattended, so only a script that needs no approval qualifies.
            if not fix["improved"] or check_script(fix["script"]).level != ALLOW:
                break
            script = fix["script"]

        return jsonify({
            "status": "success" if code == 0 else "error",
            "return_code": code, "output": stdout, "error_output": stderr,
            "script": script, "cwd": cwd, "attempts": attempts,
        }), 200
