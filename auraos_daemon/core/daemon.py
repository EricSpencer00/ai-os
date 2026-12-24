"""
Core daemon: the HTTP API that turns requests into scripts and runs them.
"""
import logging
import re

from flask import Flask, jsonify, request

from core import llm_router
from core.config import load_config
from core.decision_engine import DecisionEngine
from core.dependency_checker import check_and_install_dependencies
from core.logger import init_logger
from core.output_validator import OutputValidator
from core.plugin_manager import PluginManager
from core.self_improvement import SelfImprovement

_QUESTION = re.compile(r"^(who|what|why|when|where|which|how|explain|tell me|define)\b", re.IGNORECASE)
_MACHINE_WORDS = re.compile(
    r"\b(file|files|folder|folders|directory|directories|disk|memory|cpu|process|processes|port|ports|"
    r"running|installed|space|usage|network|ip|uptime|kernel|system|user|users|here|my|this)\b", re.IGNORECASE)


def is_chat(text):
    """True for general-knowledge questions; questions about the machine are tasks."""
    return bool(_QUESTION.match(text.strip())) and not _MACHINE_WORDS.search(text)


class AuraOSDaemon:
    def __init__(self, config=None):
        self.config = config or load_config()
        self.logger = init_logger(self.config)
        check_and_install_dependencies(
            auto_install=self.config.get("SELF_IMPROVEMENT", {}).get("auto_install_packages", False))

        self.app = Flask(__name__)
        self.plugin_manager = PluginManager(self.config)
        self.decision_engine = DecisionEngine(self.plugin_manager)
        self.llm_router = llm_router.get_router()
        self.self_improvement = SelfImprovement(self)
        self.ability_tree = self.self_improvement.ability_tree
        self.output_validator = OutputValidator(self.config)
        self._setup_routes()
        logging.info("AuraOS daemon initialized")

    def _setup_routes(self):
        app = self.app

        @app.before_request
        def guard():
            # This API runs commands. Browsers can send cross-site requests to
            # localhost, so refuse anything a web page could send: no foreign
            # Origin, no unexpected Host (DNS rebinding), and JSON bodies only
            # (a cross-site JSON request needs a CORS preflight, which fails).
            if request.headers.get("Origin"):
                return jsonify({"error": "Browser requests are not accepted."}), 403
            host = request.host.rsplit(":", 1)[0].strip("[]")
            allowed = {"localhost", "127.0.0.1", "::1", self.config.get("HOST")}
            allowed.update(self.config.get("ALLOWED_HOSTS", []))
            if host not in allowed:
                return jsonify({"error": "Unexpected Host header."}), 403
            if request.method == "POST":
                if not request.is_json:
                    return jsonify({"error": "Content-Type must be application/json."}), 415
                if not isinstance(request.get_json(silent=True), dict):
                    return jsonify({"error": "Body must be a JSON object."}), 400

        @app.get("/health")
        def health():
            return jsonify({
                "service": "auraos-daemon",
                "status": "ok",
                "llm": self.llm_router.get_status(),
                "plugins": list(self.plugin_manager.plugins),
            })

        @app.post("/generate_script")
        def generate_script():
            data = request.get_json()
            return self.decision_engine.generate(data.get("intent"), data.get("context"))

        @app.post("/execute_script")
        def execute_script():
            data = request.get_json()
            return self.plugin_manager.execute(
                data.get("script"), data.get("script_type") or "shell", data.get("context"))

        @app.post("/chat")
        def chat():
            message = request.get_json().get("message")
            if not message:
                return jsonify({"error": "No message specified."}), 400
            return self._chat(message)

        @app.post("/ai")
        def ai():
            """Single entry point: answers questions, writes scripts for tasks."""
            data = request.get_json()
            text = data.get("input")
            if not isinstance(text, str) or not text.strip():
                return jsonify({"error": "No input specified."}), 400
            if is_chat(text):
                return self._chat(text)
            return self.decision_engine.generate(text, data.get("context"))

        @app.post("/validate_output")
        def validate_output():
            return jsonify(self.output_validator.validate_output(*self._script_fields()))

        @app.post("/improve_script")
        def improve_script():
            return jsonify(self.output_validator.auto_improve_script(*self._script_fields()))

        @app.post("/report_missing_ability")
        def report_missing_ability():
            ability = request.get_json().get("ability")
            if not isinstance(ability, str) or not ability:
                return jsonify({"error": "No ability specified."}), 400
            self.ability_tree.report_missing(ability)
            return jsonify({"status": f"Reported missing ability: {ability}"})

        @app.post("/self_improve")
        @app.post("/self_reflect")
        def self_improve():
            return self.self_improvement.handle_self_improve()

    @staticmethod
    def _script_fields():
        data = request.get_json()
        return tuple(data.get(k) or "" for k in ("intent", "script", "output", "error"))

    def _chat(self, message):
        result = self.llm_router.route(
            message, {"system_prompt": "You are AuraOS, a concise and helpful assistant."})
        if not result["success"]:
            return jsonify({"error": result["error"]}), 503
        return jsonify({"script_type": "chat", "script": result["response"].strip(), "model": result["model"]})

    def run(self):
        host, port = self.config["HOST"], self.config["PORT"]
        if host not in ("127.0.0.1", "localhost", "::1"):
            logging.warning(f"Listening on {host}: anyone who can reach this port can run commands as you.")
        logging.info(f"AuraOS daemon listening on http://{host}:{port}")
        self.app.run(host=host, port=port, threaded=True)
