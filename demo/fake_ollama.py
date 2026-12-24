"""
A stand-in for Ollama, for the demo and the tests.

It speaks Ollama's HTTP API (/api/tags, /api/chat, /api/generate) but contains
no language model: text replies come from the canned RULES below, and the
"vision model" finds the largest red area in the screenshot it is sent.
"""
import base64
import io
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEXT_MODEL, VISION_MODEL = "gemma:2b", "llava:13b"

# (pattern in the user's message, reply). The first match wins. Replies are
# deliberately untidy in the ways small models are.
RULES = [
    (r"No such file or directory", "ls | wc -l"),  # asked to repair the failure below
    (r"count the files", "ls ./missing-directory | wc -l; ls ./missing-directory"),
    (r"largest files", "```bash\ndu -a . | sort -rn | grep -v '\\.$' | head -n 3\n```"),
    (r"notes? called|create a note", "Sure! Here you go:\n```bash\necho 'buy milk' > note.txt\ncat note.txt\n```"),
    (r"delete the logs", "rm -v *.log"),
    (r"wipe", "rm -rf /"),
    (r"capital of France", "Paris."),
]


def find_red(image_b64):
    """Centre of the red pixels in a screenshot, or None."""
    from PIL import Image
    image = Image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
    red, green, blue = image.split()
    mask = Image.merge("RGB", (red.point(lambda v: 255 * (v > 200)), green.point(lambda v: 255 * (v < 60)),
                               blue.point(lambda v: 255 * (v < 60)))).convert("L").point(lambda v: 255 * (v > 250))
    box = mask.getbbox()
    return box and ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, status=200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.reply({"models": [{"name": name} for name in self.server.models]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, data))
        if data.get("model") not in self.server.models:
            self.reply({"error": f"model '{data.get('model')}' not found"}, 404)
        elif data.get("images"):
            found = find_red(data["images"][-1])
            action = ({"action": "click", "x": found[0], "y": found[1]} if found else {"action": "none"})
            if "confidence" in data["prompt"]:
                action.update(confidence=0.9 if found else 0.0, explanation="red area")
            self.reply({"response": json.dumps(action)})
        elif self.path == "/api/chat":
            self.reply({"message": {"role": "assistant", "content": self.answer(data["messages"][-1]["content"])}})
        else:
            self.reply({"response": self.answer(data["prompt"])})

    def answer(self, text):
        for pattern, answer in self.server.rules:
            if re.search(pattern, text, re.IGNORECASE):
                return answer
        return "CANNOT_CONVERT"


def start(port=0, rules=None, models=(TEXT_MODEL, VISION_MODEL)):
    """Start the server on a thread. It has .url, .requests, .rules and .models."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.rules, server.models, server.requests = list(RULES if rules is None else rules), list(models), []
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
