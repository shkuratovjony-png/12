"""Temporary read-only rollout health endpoint. Never imports or runs the production bot."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BODY = json.dumps({
    "ok": True,
    "project": "sovpali",
    "mode": "amvera-preflight",
    "release": "sovpali-amvera-20261130-v1",
    "bot": False,
    "payments": False,
}).encode("utf-8")


class Health(BaseHTTPRequestHandler):
    def answer(self, body=True):
        if self.path not in ("/", "/health"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        if body:
            self.wfile.write(BODY)

    def do_GET(self):
        self.answer()

    def do_HEAD(self):
        self.answer(False)

    def log_message(self, fmt, *args):
        # No request URLs or incoming data are stored in diagnostic logs.
        pass


if __name__ == "__main__":
    print("SOVPALI_AMVERA_PREFLIGHT_READY 20261130-v1; bot and payments disabled", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 10000), Health).serve_forever()
