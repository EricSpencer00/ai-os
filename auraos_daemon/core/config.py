"""
Config loader for the AuraOS daemon.

Precedence: environment variables > config.json > built-in defaults.
config.json is optional and must never be committed (it may hold API keys);
start from config.sample.json.
"""
import copy
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    "HOST": "127.0.0.1",
    "PORT": 5050,
    "API_TIMEOUT": 60,
    "OLLAMA": {
        "enabled": True,
        "host": "localhost",
        "port": 11434,
        "model": "gemma:2b",
    },
    "LLM_ROUTING": {
        "prefer_local": True,
        "complexity_threshold": 50,
        "fallback_to_cloud": True,
    },
    "PLUGINS": {
        "shell": {"enabled": True, "max_execution_time": 30},
        "selenium_automation": {"enabled": True, "headless": False, "browser": "chrome"},
        "window_manager": {"enabled": True},
        "vm_manager": {"enabled": True},
    },
    "SELF_IMPROVEMENT": {"auto_install_packages": False},
    "OUTPUT_VALIDATION": {"auto_improve": True, "max_improvement_attempts": 2},
    "LOGGING": {"level": "INFO", "file": "aura_os.log", "max_size_mb": 10, "backup_count": 3},
}

# Environment variables copied to the top level of the config.
_ENV_KEYS = (
    "GROQ_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY",
    "GROQ_MODEL", "OPENAI_MODEL", "OPENROUTER_MODEL",
)


def state_dir() -> str:
    """Directory for logs and command history (outside the git checkout)."""
    path = os.environ.get("AURAOS_STATE_DIR") or os.path.expanduser("~/.auraos/daemon")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _apply_env(config: Dict[str, Any]) -> None:
    env = os.environ
    for key in _ENV_KEYS:
        if env.get(key):
            config[key] = env[key]
    if env.get("AURAOS_HOST"):
        config["HOST"] = env["AURAOS_HOST"]
    if env.get("AURAOS_PORT"):
        config["PORT"] = int(env["AURAOS_PORT"])
    if env.get("OLLAMA_URL"):
        config["OLLAMA"]["url"] = env["OLLAMA_URL"]
    model = env.get("AURAOS_TEXT_MODEL") or env.get("OLLAMA_MODEL")
    if model:
        config["OLLAMA"]["model"] = model


class AuraConfig:
    """Configuration manager for AuraOS"""

    def __init__(self, config_path: str = None):
        if config_path is None:
            config_path = os.environ.get("AURAOS_CONFIG") or Path(__file__).parent.parent / "config.json"
        self.config_path = Path(config_path)
        self.config = self._load_config()

    def _load_config(self) -> Dict[str, Any]:
        config = copy.deepcopy(DEFAULT_CONFIG)
        try:
            if self.config_path.exists():
                with open(self.config_path, "r") as f:
                    _merge(config, json.load(f))
        except (OSError, ValueError) as e:
            logging.error(f"Ignoring unreadable config {self.config_path}: {e}")
        # The sample file ships placeholder keys; they are not credentials.
        for key in [k for k, v in config.items() if k.endswith("_API_KEY")]:
            if not config[key] or str(config[key]).startswith("your-"):
                del config[key]
        _apply_env(config)
        return config

    def get(self, key: str, default=None):
        return self.config.get(key, default)

    def set(self, key: str, value):
        self.config[key] = value

    def save(self):
        try:
            with open(self.config_path, "w") as f:
                json.dump(self.config, f, indent=2)
        except OSError as e:
            logging.error(f"Failed to save config: {e}")


def load_config() -> Dict[str, Any]:
    """Return the effective configuration as a plain dict."""
    return AuraConfig().config
