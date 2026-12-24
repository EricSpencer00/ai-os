#!/usr/bin/env python3
"""
AuraOS Unified Inference Server
Serves a vision model and a text model from Ollama, or a Hugging Face
Transformers text model. Exposes a REST API on port 8081 for the terminal,
the GUI agent and screen automation.

Environment: OLLAMA_URL, AURAOS_VISION_MODEL, AURAOS_TEXT_MODEL,
AURAOS_INFERENCE_BACKEND, AURAOS_INFERENCE_HOST, AURAOS_INFERENCE_PORT.
"""

import os
import sys
import json
import logging
import requests
import base64
import threading
import time
from pathlib import Path
from flask import Flask, request, jsonify
from typing import Optional, Dict, Any

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('/tmp/auraos_inference_server.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Configuration
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
HF_MODEL = os.environ.get("AURAOS_HF_MODEL", "microsoft/Fara-7B")
VISION_MODEL = os.environ.get("AURAOS_VISION_MODEL", "llava:13b")
TEXT_MODEL = os.environ.get("AURAOS_TEXT_MODEL") or os.environ.get("OLLAMA_MODEL", "gemma:2b")
# The VM reaches this server through the host's bridge address, so it listens on
# all interfaces by default. Set AURAOS_INFERENCE_HOST=127.0.0.1 without a VM.
HOST = os.environ.get("AURAOS_INFERENCE_HOST", "0.0.0.0")
PORT = int(os.environ.get("AURAOS_INFERENCE_PORT", "8081"))
INFERENCE_BACKEND = os.environ.get("AURAOS_INFERENCE_BACKEND", "auto")  # auto, ollama, or transformers
DEVICE = os.environ.get("AURAOS_DEVICE", "auto")  # auto, cuda, cpu

# State
inference_backend = None
vision_model = None
text_model = None
model_loaded = False


class OllamaBackend:
    """Inference via local Ollama service"""
    def __init__(self, ollama_url: str = "http://localhost:11434",
                 vision_model: str = VISION_MODEL, text_model: str = TEXT_MODEL):
        self.ollama_url = ollama_url
        self.vision_model = vision_model
        self.text_model = text_model
        self.name = f"Ollama(vision={vision_model}, text={text_model})"
        
    def installed_models(self) -> list:
        """Names of installed models; empty if Ollama is unreachable"""
        try:
            resp = requests.get(f"{self.ollama_url}/api/tags", timeout=3)
            resp.raise_for_status()
            return [m.get("name", "") for m in resp.json().get("models", [])]
        except Exception as e:
            logger.warning(f"Ollama check failed: {e}")
            return []

    def has_model(self, model: str) -> bool:
        names = self.installed_models()
        return model in names or f"{model}:latest" in names

    def is_available(self) -> bool:
        """True if at least one of the configured models is installed"""
        return self.has_model(self.vision_model) or self.has_model(self.text_model)
    
    def generate(self, prompt: str, images: Optional[list] = None, **kwargs) -> str:
        """Generate text from prompt and optional images"""
        try:
            if images:
                # Vision task
                payload = {
                    "model": self.vision_model,
                    "prompt": prompt,
                    "stream": False,
                    "images": images,
                    "format": "json"
                }
                url = f"{self.ollama_url}/api/generate"
            else:
                # Text-only. LLaVA can answer too, if it is all that is installed.
                model = self.text_model if self.has_model(self.text_model) else self.vision_model
                payload = {
                    "model": model,
                    "prompt": prompt,
                    "stream": False
                }
                url = f"{self.ollama_url}/api/generate"
            
            resp = requests.post(url, json=payload, timeout=120)
            if resp.status_code == 200:
                response = resp.json().get("response", "")
                
                # Log raw response for debugging
                if images:
                    logger.info(f"Raw Ollama response (first 200 chars): {response[:200]}")
                
                # If this looks like a JSON object but not a list, wrap it in an array
                # This handles cases where llava:13b returns {"action": "..."} instead of [{"action": "..."}]
                if response and images and ("action" in response or response.startswith("{")):
                    response = response.strip()
                    if response.startswith("{") and not response.startswith("["):
                        try:
                            # Verify it's valid JSON
                            parsed = json.loads(response)
                            # Wrap in array
                            response = f"[{response}]"
                            logger.info(f"✓ Wrapped single JSON object in array")
                        except json.JSONDecodeError as e:
                            # Not valid JSON, return as-is
                            logger.warning(f"Failed to parse response as JSON: {e}")
                
                return response
            else:
                raise RuntimeError(f"Ollama error {resp.status_code}: {resp.text[:200]}")
        except requests.RequestException as e:
            raise RuntimeError(f"Ollama request failed: {e}") from e


class TransformersBackend:
    """Inference via Hugging Face Transformers"""
    def __init__(self, model_name: str = "microsoft/Fara-7B", device: str = "auto"):
        self.model_name = model_name
        self.device = device
        self.name = f"Transformers({model_name})"
        self.pipeline = None
        self.vision_pipeline = None
        
    def load(self):
        """Load model pipelines"""
        try:
            from transformers import pipeline
            logger.info(f"Loading text-generation pipeline for {self.model_name}...")
            self.pipeline = pipeline(
                "text-generation",
                model=self.model_name,
                device_map=self.device if self.device != "auto" else "auto",
                trust_remote_code=True,
                torch_dtype="auto",
                model_kwargs={"load_in_8bit": True} if self.device == "cuda" else {}
            )
            logger.info(f"Text model loaded: {self.model_name}")
        except Exception as e:
            logger.error(f"Failed to load Transformers model: {e}")
            self.pipeline = None
    
    def is_available(self) -> bool:
        """Check if model is available"""
        return self.pipeline is not None
    
    def generate(self, prompt: str, images: Optional[list] = None, **kwargs) -> str:
        """Generate text from prompt"""
        if not self.pipeline:
            logger.warning("Pipeline not loaded")
            return ""
        
        try:
            max_new_tokens = kwargs.get("max_new_tokens", 256)
            outputs = self.pipeline(
                prompt,
                max_new_tokens=max_new_tokens,
                do_sample=True,
                temperature=0.7,
                top_p=0.9
            )
            return outputs[0]["generated_text"] if outputs else ""
        except Exception as e:
            logger.error(f"Transformers generate failed: {e}")
            return ""


def select_backend() -> Optional[Any]:
    """Auto-select or manually configure backend"""
    global inference_backend, model_loaded
    
    backend = os.environ.get("AURAOS_INFERENCE_BACKEND", "auto")
    
    if backend == "auto":
        # Try Ollama first (simpler, often already running)
        logger.info("Attempting auto-detection: trying Ollama first...")
        ollama_backend = OllamaBackend(OLLAMA_URL)
        if ollama_backend.is_available():
            logger.info(f"✓ Using backend: {ollama_backend.name}")
            inference_backend = ollama_backend
            model_loaded = True
            return ollama_backend
        
        # Fall back to Transformers
        logger.info("Ollama not available; trying Transformers backend...")
        tf_backend = TransformersBackend(HF_MODEL, DEVICE)
        tf_backend.load()
        if tf_backend.is_available():
            logger.info(f"✓ Using Transformers backend: {HF_MODEL}")
            inference_backend = tf_backend
            model_loaded = True
            return tf_backend
        
        logger.error("No backend available!")
        return None
    
    elif backend == "ollama":
        logger.info(f"Forcing Ollama backend...")
        ollama_backend = OllamaBackend(OLLAMA_URL)
        if ollama_backend.is_available():
            inference_backend = ollama_backend
            model_loaded = True
            return ollama_backend
        logger.error("Ollama not available")
        return None
    
    elif backend == "transformers":
        logger.info(f"Forcing Transformers backend: {HF_MODEL}")
        tf_backend = TransformersBackend(HF_MODEL, DEVICE)
        tf_backend.load()
        if tf_backend.is_available():
            inference_backend = tf_backend
            model_loaded = True
            return tf_backend
        logger.error(f"Failed to load Transformers model: {HF_MODEL}")
        return None
    
    return None


@app.route('/health', methods=['GET'])
def health():
    """Health check endpoint"""
    return jsonify({
        "status": "ok" if model_loaded else "loading",
        "backend": inference_backend.name if inference_backend else "none",
        "model_loaded": model_loaded
    })


@app.route('/models', methods=['GET'])
def list_models():
    """List configured models and whether each one is usable"""
    ollama = inference_backend if isinstance(inference_backend, OllamaBackend) else OllamaBackend(OLLAMA_URL)
    return jsonify({
        "backends": {
            "ollama": {
                "vision": {"model": ollama.vision_model, "available": ollama.has_model(ollama.vision_model)},
                "text": {"model": ollama.text_model, "available": ollama.has_model(ollama.text_model)}
            },
            "transformers": {
                "text": {"model": HF_MODEL, "available": isinstance(inference_backend, TransformersBackend)}
            }
        },
        "current": inference_backend.name if inference_backend else "none"
    })


@app.route('/generate', methods=['POST'])
def generate():
    """
    Generate endpoint compatible with gui_agent.py expectations.
    
    POST body:
    {
        "model": "llava:13b" or "fara-7b",
        "prompt": "...",
        "images": ["base64_encoded_image_1", "base64_encoded_image_2"],
        "max_new_tokens": 256,
        "format": "json" (optional)
    }
    
    Returns:
    {
        "response": "generated text",
        "status": "success" | "error"
    }
    """
    # Look again, so starting Ollama after this server works without a restart.
    if not inference_backend and not select_backend():
        return jsonify({"status": "error", "error": (
            f"No model available. Start Ollama and run: ollama pull {TEXT_MODEL}; ollama pull {VISION_MODEL}")}), 503
    
    if not model_loaded:
        return jsonify({"status": "error", "error": "Model still loading"}), 503
    
    try:
        data = request.json or {}
        prompt = data.get("prompt", "")
        images = data.get("images", [])
        max_new_tokens = data.get("max_new_tokens", 256)
        
        if not prompt:
            return jsonify({"status": "error", "error": "Missing prompt"}), 400
        
        logger.info(f"Generate request: backend={inference_backend.name}, prompt_len={len(prompt)}, images={len(images)}")
        
        response = inference_backend.generate(
            prompt,
            images=images if images else None,
            max_new_tokens=max_new_tokens
        )
        
        return jsonify({
            "status": "success",
            "response": response
        })
    
    except Exception as e:
        logger.error(f"Generate error: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


@app.route('/ask', methods=['POST'])
def ask():
    """
    Ask endpoint for GUI agent (mimics gui_agent.py interface).
    
    POST body:
    {
        "query": "describe what you see in the image",
        "images": ["base64_encoded_screenshot"],
        "parse_json": True/False
    }
    
    Returns:
    {
        "status": "success",
        "response": "...",
        "actions": [...] if parse_json
    }
    """
    # Look again, so starting Ollama after this server works without a restart.
    if not inference_backend and not select_backend():
        return jsonify({"status": "error", "error": (
            f"No model available. Start Ollama and run: ollama pull {TEXT_MODEL}; ollama pull {VISION_MODEL}")}), 503
    
    if not model_loaded:
        return jsonify({"status": "error", "error": "Model still loading"}), 503
    
    try:
        data = request.json or {}
        query = data.get("query", "")
        images = data.get("images", [])
        parse_json = data.get("parse_json", False)
        
        if not query:
            return jsonify({"status": "error", "error": "Missing query"}), 400
        
        logger.info(f"Ask request: query_len={len(query)}, images={len(images)}")
        
        response = inference_backend.generate(query, images=images if images else None)
        
        result = {
            "status": "success",
            "response": response
        }
        
        # Try to parse as JSON if requested
        if parse_json:
            try:
                result["actions"] = json.loads(response)
            except json.JSONDecodeError:
                result["actions"] = []
        
        return jsonify(result)
    
    except Exception as e:
        logger.error(f"Ask error: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500


def startup_check():
    """Run startup checks"""
    global inference_backend, model_loaded
    
    logger.info("Starting AuraOS Inference Server...")
    logger.info(f"  OLLAMA_URL={OLLAMA_URL}")
    logger.info(f"  HF_MODEL={HF_MODEL}")
    logger.info(f"  DEVICE={DEVICE}")
    logger.info(f"  BACKEND={INFERENCE_BACKEND}")
    
    # Attempt to load backend
    backend = select_backend()
    if not backend:
        logger.warning("No inference backend available at startup. Server will attempt to serve requests but may fail.")
    else:
        logger.info(f"✓ Inference backend ready: {backend.name}")


if __name__ == '__main__':
    startup_check()
    
    logger.info(f"Starting Flask app on {HOST}:{PORT}...")
    try:
        app.run(host=HOST, port=PORT, debug=False, use_reloader=False, threaded=True)
    except KeyboardInterrupt:
        logger.info("Shutting down.")
        sys.exit(0)
