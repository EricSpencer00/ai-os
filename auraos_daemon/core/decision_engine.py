"""
Decision engine for the AuraOS daemon: picks the plugin that handles an intent.
"""
import logging
import re

from flask import jsonify

# Checked in order; the first loaded plugin with a matching phrase wins.
# Phrases match on word boundaries, so "app" does not fire on "append".
# Keep them specific: anything unmatched goes to the shell plugin.
ROUTES = [
    ("vm_manager", ["vm", "vms", "virtual machine", "qemu"]),
    ("selenium_automation", [
        "browser", "selenium", "navigate to", "open website", "click on",
        "take a screenshot of", "search google", "fill form", "fill in the form", "scrape",
    ]),
    ("window_manager", [
        "window", "windows", "open app", "close app", "launch", "list apps",
        "focus", "click at", "type into",
    ]),
]


class DecisionEngine:
    def __init__(self, plugin_manager):
        self.plugin_manager = plugin_manager

    def choose_plugin(self, intent):
        """Return the name of the plugin that should handle an intent."""
        text = intent.lower()
        for name, phrases in ROUTES:
            if self.plugin_manager.get_plugin(name) and any(
                re.search(rf"\b{re.escape(p)}\b", text) for p in phrases
            ):
                return name
        return "shell"

    def generate(self, intent, context=None):
        if not isinstance(intent, str) or not intent.strip():
            return jsonify({"error": "No intent specified."}), 400
        name = self.choose_plugin(intent)
        plugin = self.plugin_manager.get_plugin(name)
        if not plugin:
            return jsonify({"error": "No suitable plugin found."}), 500
        logging.info(f"Routing intent to {name}: {intent[:100]}")
        return plugin.generate_script(intent, context or {})
