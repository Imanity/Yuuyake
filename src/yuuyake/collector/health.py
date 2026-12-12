"""本机 HTTP 健康检查（只监听 127.0.0.1，供 Remote Dashboard 探测）。

- ``GET /health``  200 正常 / 503 异常，JSON 正文含问题列表。Dashboard 探测超时 2 秒，这里只读内存状态。
- ``GET /status``  完整运行状态 JSON。
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from yuuyake.collector.status import Status

log = logging.getLogger(__name__)


def make_server(status: Status, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 — http.server 约定
            path = self.path.split("?", 1)[0]
            if path in ("/", "/health"):
                ok, body = status.health()
                self._send(200 if ok else 503, body)
            elif path == "/status":
                self._send(200, status.snapshot())
            else:
                self._send(404, {"error": "not found"})

        def log_message(self, fmt: str, *args) -> None:  # 探测每 5 秒一次，不写进日志
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def start_health_server(status: Status, host: str, port: int) -> ThreadingHTTPServer:
    server = make_server(status, host, port)
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    log.info("health endpoint on http://%s:%d/health", host, server.server_address[1])
    return server
