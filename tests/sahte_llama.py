"""test_gemma.py'nin sahte llama-server'ı: aynı seçenekleri ve aynı HTTP yanıtlarını verir. Ayarlar FAKE_LLAMA içinde."""

import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

args = sys.argv[1:]
rules = json.loads(os.environ["FAKE_LLAMA"])
with open(rules["log"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"pid": os.getpid(), "args": args}) + "\n")
no_card = "--device" in args
if rules.get("dead") == "always" or (rules.get("dead") == "card" and not no_card):
    sys.exit(3)
lock, busy, most = threading.Lock(), 0, 0


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send({"status": "ok"})

    def do_POST(self):
        if self.headers["Authorization"] != "Bearer " + os.environ["LLAMA_API_KEY"]:
            return self._send({}, 401)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        global busy, most
        if rules.get("slow"):
            with lock:
                busy += 1
                most = max(most, busy)
            time.sleep(rules["slow"])
            with lock:
                busy -= 1
            with open(rules["log"] + ".most", "w") as f:
                f.write(str(most))
        lines = [re.match(r"(\d+)\. (.*)", line).groups() for line in body["messages"][1]["content"].split("\n")]
        assert body["grammar"].count(". ") == len(lines)
        if rules.get("crash") and any(rules["crash"] in t for _, t in lines) and not no_card:
            os._exit(9)
        if rules.get("full") and any(rules["full"] in t for _, t in lines) and not no_card:
            return self._send({}, 500)
        if any("Huge" in t for _, t in lines):
            return self._send({}, 400)
        answers = rules["answers"]
        out = []
        for n, text in lines:
            said = answers.get(text, f"<{text}>")
            if isinstance(said, list):  # [toplu sorulunca, tek başına sorulunca]
                said = said[len(lines) == 1]
            out.append(f"{n}. {said}")
        self._send({"choices": [{"message": {"content": "\n".join(out)}, "finish_reason": "stop"}]})

    def log_message(self, *_):
        pass


ThreadingHTTPServer(("127.0.0.1", int(args[args.index("--port") + 1])), Handler).serve_forever()
