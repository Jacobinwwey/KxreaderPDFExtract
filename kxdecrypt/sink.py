"""把渲染进程里的大块二进制搬回 Python 的小型 HTTP 接收端。

为什么需要它：页面位图（1bit + deflate / JPEG）和文本矩形都在 Chromium 渲染进程中，
用 CDP 的 returnByValue 传 45MB 级的 base64 又慢又容易超时。这里起一个只有
127.0.0.1 能访问的临时 HTTP 服务，页面里 fetch POST 上来，Python 直接落盘。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _QuietServer(ThreadingHTTPServer):
    """浏览器关连接时 socketserver 会打一堆 ConnectionReset 堆栈，这里吞掉。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class SinkServer:
    def __init__(self, root: str, port: int = 0, zlib_level: int = 6):
        self.root = root
        self.zlib_level = zlib_level
        self.pages_dir = os.path.join(root, "pages")
        self.text_dir = os.path.join(root, "text")
        os.makedirs(self.pages_dir, exist_ok=True)
        os.makedirs(self.text_dir, exist_ok=True)
        self.meta_path = os.path.join(root, "pages.jsonl")
        self.toc_path = os.path.join(root, "toc.json")
        self.started = time.time()

        self._lock = threading.Lock()
        self._counts = {"page": 0, "text": 0}
        self._last = {"page": -1, "text": -1}
        self._busy = 0
        self._errors: list[str] = []
        self._server: ThreadingHTTPServer | None = None

        sink = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "*")
                self.send_header("Access-Control-Allow-Methods", "POST,GET,OPTIONS")

            def _ok(self, body: bytes = b"ok", ctype="text/plain"):
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self.send_response(200)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/status":
                    with sink._lock:
                        payload = {
                            "pages": sink._counts["page"],
                            "texts": sink._counts["text"],
                            "last_page": sink._last["page"],
                            "busy": sink._busy,
                            "errors": sink._errors[-5:],
                            "uptime": round(time.time() - sink.started, 1),
                        }
                    self._ok(json.dumps(payload).encode(), "application/json")
                    return
                self._ok(b"alive")

            def do_POST(self):
                u = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                try:
                    sink._dispatch(u.path.strip("/"), q, body)
                except Exception as exc:  # 不让单个坏包打断整个流程
                    sink._errors.append("%s: %s" % (u.path, exc))
                self._ok()

            def log_message(self, *args):
                pass

        self._handler = Handler
        self._requested_port = port

    # ---- lifecycle -------------------------------------------------
    def start(self):
        srv = _QuietServer(("127.0.0.1", self._requested_port), self._handler)
        srv.daemon_threads = True
        self._server = srv
        self.port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, name="kx-sink", daemon=True)
        t.start()
        return self.port

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def base_url(self) -> str:
        return "http://127.0.0.1:%d/" % self.port

    # ---- storage ---------------------------------------------------
    def _dispatch(self, kind: str, q: dict, body: bytes):
        if kind == "page":
            i = int(q["i"])
            page_kind = q.get("kind", "bw")
            raw_len = len(body)
            if page_kind == "bw" and not body[:1] == b"\x78":
                # 页面里发的是原始 1bit 位图，压缩放在这边做（zlib 是 C 实现，比浏览器快一个数量级）
                body = zlib.compress(body, self.zlib_level)
            rec = {
                "i": i,
                "kind": page_kind,
                "w": int(q["w"]),
                "h": int(q["h"]),
                "ptw": float(q.get("ptw", 0)),
                "pth": float(q.get("pth", 0)),
                "bytes": len(body),
                "raw": raw_len,
            }
            ext = "bw" if rec["kind"] == "bw" else "jpg"
            with open(os.path.join(self.pages_dir, "%05d.%s" % (i, ext)), "wb") as f:
                f.write(body)
            with self._lock:
                with open(self.meta_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                self._counts["page"] += 1
                self._last["page"] = i
            return

        if kind == "text":
            i = int(q["i"])
            with open(os.path.join(self.text_dir, "%05d.json" % i), "wb") as f:
                f.write(body)
            with self._lock:
                self._counts["text"] += 1
                self._last["text"] = i
            return

        if kind == "toc":
            with open(self.toc_path, "wb") as f:
                f.write(body)
            return

        if kind == "busy":
            with self._lock:
                self._busy = int(q.get("n", 0))
            return

        raise ValueError("unknown sink path: %s" % kind)

    # ---- accessors -------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            return {
                "pages": self._counts["page"],
                "texts": self._counts["text"],
                "last_page": self._last["page"],
                "errors": list(self._errors[-5:]),
            }

    def load_pages(self) -> list[dict]:
        if not os.path.exists(self.meta_path):
            return []
        out = [json.loads(line) for line in open(self.meta_path, encoding="utf-8") if line.strip()]
        out.sort(key=lambda r: r["i"])
        return out

    def load_toc(self) -> dict | None:
        if not os.path.exists(self.toc_path):
            return None
        try:
            return json.load(open(self.toc_path, encoding="utf-8"))
        except Exception:
            return None
