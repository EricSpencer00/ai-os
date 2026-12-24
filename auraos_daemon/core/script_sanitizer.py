"""
Script sanitizer for the AuraOS daemon.
Repairs platform compatibility problems before a script runs. It is not a
security check; see core/security.py for that.
"""
import logging
import platform

from core.output_validator import OutputValidator


class ScriptSanitizer:
    def __init__(self, config=None):
        self.output_validator = OutputValidator(config)

    def sanitize(self, script, intent):
        """Return a dict with the script to run, whether it changed, and the issues found"""
        issues = []
        if platform.system() == "Darwin" and isinstance(script, str):
            issues = self.output_validator._check_macos_compatibility(script)
        if issues:
            logging.warning(f"Script has compatibility issues: {', '.join(issues)}")
            fix = self.output_validator.auto_improve_script(
                intent, script, "", "Not compatible with macOS: " + "; ".join(issues))
            if fix["improved"]:
                return {"sanitized": True, "script": fix["script"], "issues": issues}
        return {"sanitized": False, "script": script, "issues": issues}
