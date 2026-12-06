"""Run `yumareplay watch --once --webhook` against the live chain with a local HTTP server as the webhook, and print
what the server received. Writes nothing; output is docs/watch-webhook-run.txt.
    python scripts/watch_webhook_demo.py 13 3 --max-clipped 0.05"""
import json, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer

got = []


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        got.append((self.headers.get("Content-Type"), body))
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}/hook"
cmd = ["yumareplay", "watch", *sys.argv[1:], "--once", "--webhook", url]
print("# " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()) + "  (finney, public endpoint)")
print("$ " + " ".join(cmd).replace(url, "http://127.0.0.1:PORT/hook"))
r = subprocess.run(cmd, capture_output=True, text=True)
print(r.stdout.rstrip())
if r.stderr.strip():
    print(r.stderr.rstrip())
print(f"(exit {r.returncode})")
time.sleep(0.5)
print(f"\n# the webhook received {len(got)} POST{'s' if len(got) != 1 else ''}")
for ct, body in got:
    d = json.loads(body)
    print(f"Content-Type: {ct}")
    print("text: " + d.get("text", "").replace("\n", "\n      "))
    print("report keys: " + ", ".join(sorted((d.get("report") or {}).keys())))
