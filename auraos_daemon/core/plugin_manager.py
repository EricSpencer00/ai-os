"""
Plugin manager for the AuraOS daemon: discovers plugins and runs their scripts.
"""
import importlib
import logging
import os

from flask import jsonify, make_response

from core.security import BLOCK, check_script

# Which plugin runs each script type. Unlisted types are refused: vm_manager
# would otherwise run them as plain shell without the safety check.
SCRIPT_TYPE_PLUGINS = {
    "shell": "shell",
    "selenium": "selenium_automation",
    "window_manager": "window_manager",
    "vm_start": "vm_manager",
    "vm_stop": "vm_manager",
    "vm_execute": "vm_manager",
    "vm_bootstrap": "vm_manager",
    "vm_get_user_data": "vm_manager",
}


class PluginManager:
    def __init__(self, config):
        self.config = config
        self.plugins = {}
        self.plugins_dir = os.path.join(os.path.dirname(__file__), '..', 'plugins')
        self._discover_plugins()

    def _discover_plugins(self):
        """Load every enabled plugin that is not loaded yet"""
        settings = self.config.get("PLUGINS", {})
        for fname in sorted(os.listdir(self.plugins_dir)):
            name = fname[:-3]
            if not fname.endswith('.py') or fname == '__init__.py' or name in self.plugins:
                continue
            if not settings.get(name, {}).get("enabled", True):
                logging.info(f"Plugin disabled in config: {name}")
                continue
            try:
                module = importlib.import_module(f'plugins.{name}')
                if hasattr(module, 'Plugin'):
                    self.plugins[name] = module.Plugin()
                    logging.info(f"Loaded plugin: {name}")
            except Exception as e:
                # Plugins have optional dependencies; the daemon runs without them.
                logging.warning(f"Plugin {name} is unavailable: {e}")

    def get_plugin(self, name):
        """Get a plugin by name"""
        return self.plugins.get(name)

    def execute(self, script, script_type="shell", context=None):
        """Run a script with the plugin that produced it."""
        if not script:
            return jsonify({"status": "error", "error": "No script provided."}), 400
        if script_type in ("chat", "info"):
            return jsonify({"status": "error", "error": f"'{script_type}' replies are not executable."}), 400
        plugin = self.get_plugin(SCRIPT_TYPE_PLUGINS.get(script_type))
        if not plugin:
            return jsonify({"status": "error", "error": f"No plugin can run '{script_type}' scripts."}), 400
        if script_type == "vm_execute" and check_script((context or {}).get("vm_command")).level == BLOCK:
            return jsonify({"status": "blocked", "error": "Blocked for safety."}), 403
        try:
            response = make_response(plugin.execute(script, {**(context or {}), "script_type": script_type}))
            body = response.get_json(silent=True)
            if isinstance(body, dict) and "status" not in body:
                body["status"] = "success" if response.status_code < 400 else "error"
                return jsonify(body), response.status_code
            return response
        except Exception as e:
            logging.exception("Script execution failed")
            return jsonify({"status": "error", "error": f"Error executing script: {e}"}), 500
