#!/usr/bin/env python3
"""Web UI for pdf_edit. Run: .venv/bin/python app.py  ->  http://127.0.0.1:8765

Locally it listens on loopback only. On Render, render.yaml sets HOST=0.0.0.0
and Render provides PORT and RENDER_EXTERNAL_HOSTNAME. Requests whose Host
header isn't an expected name are rejected (blocks DNS rebinding).
Files are processed in memory, never saved.
"""
import base64
import io
import json
import os
import sys
import zipfile
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf

from pdf_edit import replace_in_doc

HOST = os.environ.get("HOST", "127.0.0.1")  # loopback unless explicitly overridden
PORT = int(os.environ.get("PORT", "8765"))
MAX_BODY = 100 * 1024 * 1024  # 100 MB request cap (fits Render free tier's 512 MB RAM)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.add(os.environ["RENDER_EXTERNAL_HOSTNAME"])
INDEX = (Path(__file__).parent / "index.html").read_bytes()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        if self.headers.get("Host") in ALLOWED_HOSTS:
            return True
        self._send(403, {"error": "forbidden host"})
        return False

    def do_GET(self):
        if not self._host_ok():
            return
        if self.path == "/":
            self._send(200, INDEX, "text/html; charset=utf-8")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok():
            return
        if self.headers.get("Content-Type") != "application/json":
            return self._send(415, {"error": "expected application/json"})
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self._send(413, {"error": "file too large or empty"})
        try:
            req = json.loads(self.rfile.read(length))
        except Exception:
            return self._send(400, {"error": "bad JSON"})

        if self.path == "/api/zip":
            return self._zip(req)

        try:
            pdf = base64.b64decode(req["pdf"], validate=True)
            doc = pymupdf.open(stream=pdf, filetype="pdf")
        except Exception as e:
            return self._send(400, {"error": f"could not open PDF: {e}"})

        try:
            if self.path == "/api/text":
                return self._send(200, {"pages": [p.get_text() for p in doc]})

            if self.path == "/api/replace":
                pairs = [
                    (str(o).strip(), str(n).strip())
                    for o, n in req.get("pairs", [])
                    if str(o).strip()
                ]
                if not pairs:
                    return self._send(400, {"error": "add at least one 'Find' value"})
                counts = replace_in_doc(
                    doc, pairs,
                    ignore_case=bool(req.get("ignore_case")),
                    allow_overflow=bool(req.get("allow_overflow")),
                )
                out = doc.tobytes(garbage=3, deflate=True)
                return self._send(200, {
                    "pdf": base64.b64encode(out).decode(),
                    "counts": [{"old": o, "new": n, "count": counts[o]} for o, n in pairs],
                })

            self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(500, {"error": str(e)})
        finally:
            doc.close()

    def _zip(self, req):
        """Bundle already-edited PDFs ({files: [{name, pdf}]}) into one zip."""
        buf, used = io.BytesIO(), set()
        try:
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for f in req["files"]:
                    name = Path(str(f["name"])).name or "document.pdf"  # no paths
                    base, n = name, 1
                    while name in used:
                        n += 1
                        name = f"{Path(base).stem} ({n}).pdf"
                    used.add(name)
                    z.writestr(name, base64.b64decode(f["pdf"], validate=True))
        except Exception as e:
            return self._send(400, {"error": f"could not build zip: {e}"})
        self._send(200, buf.getvalue(), "application/zip")

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}\n")


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}"
    print(f"PDF editor running at {url}  (Ctrl+C to stop)", flush=True)
    if HOST == "127.0.0.1" and "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
