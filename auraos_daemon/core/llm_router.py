"""
LLM router: the single place AuraOS talks to a text model.

Local Ollama is tried first by default. Cloud providers (Groq, OpenRouter,
OpenAI) all speak the same chat-completions API and are used when they have a
key. Keys come from the environment, config.json, `auraos.sh keys add`
(encrypted store) or `auraos.sh keys onboard` (~/.auraos/api_keys.json).
"""
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit

import requests

from core.config import load_config

CLOUD_PROVIDERS = {
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "openai/gpt-4o-mini"),
    "openai": ("https://api.openai.com/v1/chat/completions", "gpt-4o-mini"),
}
OLLAMA_RECHECK_SECONDS = 10


def _stored_keys():
    """Read both on-disk key stores. Returns (keys, ollama_metadata)."""
    keys, ollama = {}, {}
    try:
        with open(os.path.expanduser("~/.auraos/api_keys.json")) as f:
            keys.update(json.load(f).get("keys", {}))
    except (OSError, ValueError):
        pass
    # Only open the encrypted store if it exists: KeyManager() creates one.
    if os.path.exists(os.path.expanduser("~/.auraos/keys/keys.enc")):
        try:
            from core.key_manager import KeyManager
            manager = KeyManager()
            for provider in CLOUD_PROVIDERS:
                key = manager.get_key(provider)
                if key:
                    keys[provider] = key
            ollama = manager.get_ollama_config() or {}
        except Exception as e:
            logging.warning(f"Could not read key store: {e}")
    return keys, ollama


def _ollama_base_url(settings):
    url = settings.get("url") or f"http://{settings.get('host', 'localhost')}:{settings.get('port', 11434)}"
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)  # tolerate a full endpoint such as .../api/chat
    return f"{parts.scheme}://{parts.netloc}"


class LLMRouter:
    """Routes LLM requests to the most appropriate available model"""

    def __init__(self, config=None):
        config = config if config is not None else load_config()
        stored, stored_ollama = _stored_keys()
        ollama = dict(config.get("OLLAMA", {}))
        routing = config.get("LLM_ROUTING", {})

        self.timeout = config.get("API_TIMEOUT", 60)
        self.ollama_enabled = ollama.get("enabled", True)
        env_model = os.environ.get("AURAOS_TEXT_MODEL") or os.environ.get("OLLAMA_MODEL")
        self.ollama_model = env_model or stored_ollama.get("model") or ollama.get("model", "gemma:2b")
        if not ollama.get("url") and stored_ollama.get("base_url"):
            ollama["url"] = stored_ollama["base_url"]
        self.ollama_url = _ollama_base_url(ollama)

        self.cloud = {}
        for name, (url, model) in CLOUD_PROVIDERS.items():
            prefix = name.upper()
            key = config.get(f"{prefix}_API_KEY") or stored.get(name)
            if key:
                self.cloud[name] = {
                    "key": key,
                    "url": config.get(f"{prefix}_API_URL", url),
                    "model": config.get(f"{prefix}_MODEL", model),
                }

        self.prefer_local = routing.get("prefer_local", True)
        self.complexity_threshold = routing.get("complexity_threshold", 50)
        self.fallback_to_cloud = routing.get("fallback_to_cloud", True)

        self._ollama_checked = None
        self._ollama_ok = False
        self._ollama_problem = None

    # -- availability -----------------------------------------------------

    @property
    def ollama_available(self):
        """True if Ollama is up and has the model. Rechecked periodically, so
        starting Ollama after the daemon works without a restart."""
        now = time.monotonic()
        if self._ollama_checked is None or now - self._ollama_checked > OLLAMA_RECHECK_SECONDS:
            self._ollama_ok = self._check_ollama()
            self._ollama_checked = now
        return self._ollama_ok

    @property
    def groq_available(self):
        return "groq" in self.cloud

    def _check_ollama(self):
        if not self.ollama_enabled:
            self._ollama_problem = "Ollama is disabled in config"
            return False
        try:
            response = requests.get(f"{self.ollama_url}/api/tags", timeout=2)
            response.raise_for_status()
            names = [m.get("name", "") for m in response.json().get("models", [])]
        except (requests.exceptions.RequestException, ValueError):
            self._ollama_problem = f"Ollama is not reachable at {self.ollama_url}"
            return False
        if self.ollama_model in names or f"{self.ollama_model}:latest" in names:
            self._ollama_problem = None
            return True
        self._ollama_problem = (
            f"Ollama model '{self.ollama_model}' is not installed "
            f"(run: ollama pull {self.ollama_model}); installed: {', '.join(names) or 'none'}"
        )
        return False

    # -- routing ----------------------------------------------------------

    def calculate_complexity(self, prompt, context=None):
        """Score a request 0-100 from its length and wording."""
        words = len(prompt.split())
        score = 30 if words > 100 else 20 if words > 50 else 10 if words > 20 else 0
        text = prompt.lower()

        def count(keywords):
            return sum(1 for kw in keywords if re.search(rf"\b{re.escape(kw)}\b", text))

        score += 10 * count([
            'analyze', 'compare', 'evaluate', 'complex', 'comprehensive', 'detailed',
            'multi-step', 'algorithm', 'optimize', 'architecture', 'design pattern', 'refactor'])
        score -= 5 * count([
            'list', 'show', 'what is', 'hello', 'hi', 'help', 'simple', 'quick',
            'basic', 'open', 'close'])
        if count(['script', 'code', 'function', 'class', 'generate']):
            score += 15
        if isinstance(context, dict):
            size = len(str(context))
            score += 15 if size > 1000 else 10 if size > 500 else 0
        return max(0, min(100, score))

    def _provider_order(self, prompt, context):
        local = ["ollama"] if self.ollama_available else []
        cloud = list(self.cloud)
        if not self.prefer_local:
            return cloud + local
        if self.calculate_complexity(prompt, context) >= self.complexity_threshold:
            return cloud + local if self.fallback_to_cloud else local or cloud
        # With fallback off, cloud is still used when there is no local model.
        return local + cloud if self.fallback_to_cloud or not local else local

    def route(self, prompt, context=None, force_model=None):
        """Send a prompt to the best available model.

        context may hold 'system_prompt'. Returns a dict with 'success' and
        either 'response' or 'error', plus 'model' and 'latency_ms'.
        """
        if force_model:
            usable = force_model in self.cloud or (force_model == "ollama" and self.ollama_available)
            order = [force_model] if usable else []
        else:
            order = self._provider_order(prompt, context)

        errors = []
        for provider in order:
            result = self._call(provider, prompt, context)
            if result["success"]:
                return result
            errors.append(f"{result['model']}: {result['error']}")
            logging.warning(f"LLM call failed ({errors[-1]})")
        if not errors:
            detail = self._ollama_problem or "requested provider is not available"
            errors = [f"No LLM available. {detail}. Start Ollama or set GROQ_API_KEY, "
                      "OPENROUTER_API_KEY or OPENAI_API_KEY."]
        return {"success": False, "error": "; ".join(errors), "model": None}

    def _call(self, provider, prompt, context=None):
        messages = []
        if context and context.get("system_prompt"):
            messages.append({"role": "system", "content": context["system_prompt"]})
        messages.append({"role": "user", "content": prompt})

        headers = {}
        if provider == "ollama":
            url, model = f"{self.ollama_url}/api/chat", self.ollama_model
            payload = {"model": model, "messages": messages, "stream": False,
                       "options": {"temperature": 0.1}}
        else:
            cloud = self.cloud[provider]
            url, model = cloud["url"], cloud["model"]
            payload = {"model": model, "messages": messages, "temperature": 0.1}
            headers["Authorization"] = f"Bearer {cloud['key']}"

        started = time.monotonic()
        result = {"success": False, "model": f"{provider}/{model}"}
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            response.raise_for_status()
            data = response.json()
            message = data["message"] if provider == "ollama" else data["choices"][0]["message"]
            result["response"] = message["content"] or ""
            result["tokens"] = (data.get("eval_count", 0) if provider == "ollama"
                                else data.get("usage", {}).get("total_tokens", 0))
            result["success"] = True
        except requests.exceptions.RequestException as e:
            result["error"] = str(e)
        except (KeyError, IndexError, TypeError, ValueError) as e:
            result["error"] = f"unexpected response format ({type(e).__name__}: {e})"
        result["latency_ms"] = int((time.monotonic() - started) * 1000)
        return result

    def get_status(self):
        """Describe available LLMs (never includes keys)."""
        local = self.ollama_available
        return {
            "available": bool(local or self.cloud),
            "ollama": {"available": local, "url": self.ollama_url,
                       "model": self.ollama_model, "problem": self._ollama_problem},
            "cloud": {name: {"model": c["model"]} for name, c in self.cloud.items()},
            "routing": {
                "prefer_local": self.prefer_local,
                "complexity_threshold": self.complexity_threshold,
                "fallback_to_cloud": self.fallback_to_cloud,
            },
        }


_GLOBAL_LLM_ROUTER = None


def get_router():
    """Return the shared LLMRouter instance (created on first use)."""
    global _GLOBAL_LLM_ROUTER
    if _GLOBAL_LLM_ROUTER is None:
        _GLOBAL_LLM_ROUTER = LLMRouter()
    return _GLOBAL_LLM_ROUTER


def extract_script(text):
    """Pull the script out of a model reply (first fenced block, else all of it)."""
    match = re.search(r"```[a-zA-Z]*[ \t]*\n(.*?)```", text, re.DOTALL)
    return (match.group(1) if match else text.replace("```", "")).strip().strip("`").strip()
