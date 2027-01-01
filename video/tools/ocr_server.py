"""Loopback OCR for captures made on Linux, where Windows' own text reader does not exist (the app's OCR_BASE_URL option).

Reads the picture with tesseract from memory: nothing is written and nothing leaves 127.0.0.1.
"""
import base64
import json
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        url = next(p["image_url"]["url"] for p in body["messages"][-1]["content"] if p["type"] == "image_url")
        out = subprocess.run(["tesseract", "-", "-", "--psm", "6"], input=base64.b64decode(url.split(",", 1)[1]), capture_output=True).stdout
        data = json.dumps({"choices": [{"message": {"content": out.decode("utf-8", "replace")}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", 8091), H).serve_forever()
