"""
Output validator for the AuraOS daemon.
Judges whether a script did what the user asked, and proposes corrected scripts.
"""
import json
import logging
import platform
import re

from core.llm_router import extract_script, get_router


def _platform_name():
    return "macOS" if platform.system() == "Darwin" else platform.system()


class OutputValidator:
    def __init__(self, config=None):
        self.config = config or {}

    def validate_output(self, intent, script, output, error=None):
        """
        Judge a finished script.

        Returns a dict with valid, issues, improvements, corrected_script and
        source. source is "llm", or "heuristic" when no model could answer; the
        heuristic only looks at whether there was error output.
        """
        issues = self._check_macos_compatibility(script) if platform.system() == "Darwin" else []
        notes = f"\nKnown compatibility issues: {'; '.join(issues)}" if issues else ""
        result = get_router().route(
            f"User intent: {intent}\n\nScript:\n{script}\n\nOutput:\n{output or '[empty]'}\n\n"
            f"Error output:\n{error or '[empty]'}{notes}",
            {"system_prompt": (
                f"You check whether a shell script run on {_platform_name()} fulfilled the user's intent. "
                "Reply with only a JSON object with these keys: valid (boolean), issues (list of strings), "
                "improvements (list of strings), corrected_script (string or null).")},
        )
        if result["success"]:
            match = re.search(r"\{.*\}", result["response"], re.DOTALL)
            try:
                verdict = json.loads(match.group(0)) if match else None
            except ValueError:
                verdict = None
            if isinstance(verdict, dict) and isinstance(verdict.get("valid"), bool):
                return {
                    "valid": verdict["valid"],
                    "issues": verdict.get("issues") or [],
                    "improvements": verdict.get("improvements") or [],
                    "corrected_script": verdict.get("corrected_script"),
                    "source": "llm",
                }
            logging.warning("Validator model did not return usable JSON")
        return {
            "valid": not (error or "").strip(),
            "issues": issues + ([error.strip()] if error and error.strip() else []),
            "improvements": [],
            "corrected_script": None,
            "source": "heuristic",
        }

    def auto_improve_script(self, intent, script, output, error=None):
        """
        Ask the LLM to correct a script that failed.

        Returns a dict with improved, script and explanation. improved is True
        only when the model returned a script different from the original.
        """
        result = get_router().route(
            f"User intent: {intent}\n\nScript:\n{script}\n\nOutput:\n{output or '[empty]'}\n\n"
            f"Error output:\n{error or '[empty]'}",
            {"system_prompt": (
                f"You fix shell scripts for {_platform_name()}. The script below failed. "
                "Reply with only a corrected script that fulfils the user's intent: "
                "no explanation and no markdown.")},
        )
        if not result["success"]:
            return {"improved": False, "script": script, "explanation": result["error"]}
        fixed = extract_script(result["response"])
        if not fixed or fixed == script.strip():
            return {"improved": False, "script": script, "explanation": "The model had no better script."}
        return {"improved": True, "script": fixed, "explanation": f"Corrected by {result['model']}."}

    @staticmethod
    def _check_macos_compatibility(script):
        """List constructs in a script that do not work on macOS"""
        checks = [
            (r"grep\s+-[a-zA-Z]*P", "grep -P is not supported"),
            (r"\b(apt|apt-get|yum|dnf)\b", "Linux package manager used"),
            (r"\b(systemctl|journalctl)\b", "systemd is not available"),
            (r"\bfind\s.*\s-printf\b", "find -printf is not supported"),
            (r"/proc/", "/proc is not available"),
        ]
        return [message for pattern, message in checks if re.search(pattern, script)]
