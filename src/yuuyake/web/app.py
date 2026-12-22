"""网页的 HTTP 层：路由、静态文件、原图、登录与写接口。

``App.handle`` 是纯函数式的入口（方法、路径、头、请求体 → ``Response``），测试直接调用它；
``serve`` 用标准库 ``ThreadingHTTPServer`` 把它挂到端口上，前面由 nginx 做 TLS。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import mimetypes
import re
from dataclasses import dataclass, field
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from yuuyake import __version__
from yuuyake.web.auth import Auth
from yuuyake.web.repo import EVENTS, RAW_PATH, Repo

log = logging.getLogger(__name__)

ATTRIBUTION = {
    "jma": "出典：気象庁ホームページ（監視カメラ画像）",
    "open_meteo": "Weather data by Open-Meteo.com",
    "map": "地図：国土地理院",
}
# connect-src 里的 Open-Meteo：点地图推测时由浏览器直接取数（web/js/point.js），不经过本站
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https://cyberjapandata.gsi.go.jp; "
    "connect-src 'self' https://single-runs-api.open-meteo.com https://air-quality-api.open-meteo.com; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)
MAX_BODY = 16 * 1024
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".json": "application/json", ".ico": "image/x-icon"}


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


def _valid_date(text: str | None) -> bool:
    if not text or not DATE_RE.match(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


class App:
    def __init__(self, repo: Repo, auth: Auth, web_root: Path, revision: str | None = None):
        self.repo = repo
        self.auth = auth
        self.web_root = Path(web_root).resolve()
        self.revision = revision or __version__
        self._static: dict[Path, tuple[float, bytes, str]] = {}

    # ---- 响应工具 -------------------------------------------------------------

    def _json(self, status: int, obj, *, cache: str = "no-cache", extra: dict | None = None, gz: bool = False) -> Response:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8", "Cache-Control": cache}
        if gz and len(body) > 1024:
            body = gzip.compress(body, 6)
            headers["Content-Encoding"] = "gzip"
            headers["Vary"] = "Accept-Encoding"
        headers.update(extra or {})
        return Response(status, body, headers)

    def _error(self, status: int, message: str) -> Response:
        return self._json(status, {"error": message})

    # ---- 入口 -----------------------------------------------------------------

    def handle(self, method: str, target: str, headers: dict[str, str], body: bytes = b"") -> Response:
        h = {k.lower(): v for k, v in headers.items()}
        url = urlsplit(target)
        path = url.path
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        gz = "gzip" in h.get("accept-encoding", "")
        try:
            if path.startswith("/api/"):
                resp = self._api(method, path, q, h, body, gz)
            elif method in ("GET", "HEAD"):
                resp = self._raw(path) if path.startswith("/raw/") else self._file(path, h)
            else:
                resp = self._error(405, "不支持的方法")
        except Exception:  # 不把内部错误细节返回给浏览器
            log.exception("web: %s %s failed", method, path)
            resp = self._error(500, "服务器出错了")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Frame-Options", "DENY")
        if method == "HEAD":
            resp.body = b""
        return resp

    def _api(self, method: str, path: str, q: dict, h: dict, body: bytes, gz: bool) -> Response:
        logged_in = self.auth.is_logged_in(h.get("cookie"))
        if method == "GET":
            if path == "/api/health":
                return self._json(200, {"ok": True, "version": self.revision})
            if path == "/api/meta":
                return self._json(
                    200,
                    {
                        "version": self.revision,
                        "attribution": ATTRIBUTION,
                        "login_enabled": self.auth.enabled,
                        "logged_in": logged_in,
                        "retention_days": self.repo.settings.raw_retention_days,
                        "repo_url": "https://github.com/Imanity/Yuuyake",
                    },
                )
            if path == "/api/cameras":
                return self._json(200, self.repo.cameras_payload(), gz=gz)
            if path == "/api/guess":
                return self._json(200, self.repo.guess_payload(), gz=gz)
            if path == "/api/dates":
                return self._json(200, self.repo.dates_payload(), gz=gz)
            if path == "/api/review":
                if not _valid_date(q.get("date")) or q.get("event") not in EVENTS:
                    return self._error(400, "参数不正确")
                return self._json(200, self.repo.review_payload(q["date"], q["event"]), gz=gz)
            if path == "/api/camera":
                out = self.repo.camera_payload(q.get("id", ""))
                return self._json(200, out, gz=gz) if out else self._error(404, "没有这台相机")
            if path == "/api/event":
                if not _valid_date(q.get("date")) or q.get("event") not in EVENTS:
                    return self._error(400, "参数不正确")
                out = self.repo.event_payload(q.get("camera", ""), q["date"], q["event"])
                return self._json(200, out, gz=gz) if out else self._error(404, "没有这个事件")
            if path == "/api/board":
                return self._json(200, self.repo.board_payload(), gz=gz)
            return self._error(404, "没有这个接口")
        if method != "POST":
            return self._error(405, "不支持的方法")
        # ---- 写接口：JSON、同源、大小限制 ----
        if not h.get("content-type", "").startswith("application/json"):
            return self._error(415, "需要 JSON")
        origin = h.get("origin")
        if origin and urlsplit(origin).netloc != h.get("host", ""):
            return self._error(403, "来源不正确")
        if len(body) > MAX_BODY:
            return self._error(413, "请求太大")
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._error(400, "JSON 不正确")
        if not isinstance(data, dict):
            return self._error(400, "JSON 不正确")
        if path == "/api/login":
            ip = h.get("x-real-ip") or (h.get("x-forwarded-for") or "").split(",")[0].strip() or "local"
            key = data.get("key") if isinstance(data.get("key"), str) else ""
            status, out, cookie = self.auth.login(ip, key)
            return self._json(status, out, cache="no-store", extra={"Set-Cookie": cookie} if cookie else None)
        if path == "/api/logout":
            return self._json(200, {"ok": True}, cache="no-store", extra={"Set-Cookie": self.auth.logout_cookie()})
        if not logged_in:
            return self._error(401, "需要先登录")
        if path == "/api/label":
            cam, day, event = data.get("camera"), data.get("date"), data.get("event")
            if cam not in self.repo.cameras or not _valid_date(day) or event not in EVENTS:
                return self._error(400, "参数不正确")
            usable = data.get("usable", True) is not False
            grade = data.get("grade")
            if usable and (not isinstance(grade, int) or isinstance(grade, bool) or not 0 <= grade <= 4):
                return self._error(400, "等级要在 0–4 之间")
            notes = str(data.get("notes") or "")[:300]
            rec = self.repo.add_human_label(cam, day, event, grade if usable else None, usable, notes)
            return self._json(200, {"ok": True, "label": rec}, cache="no-store")
        if path == "/api/camera-flag":
            cam = data.get("camera")
            if cam not in self.repo.cameras or not isinstance(data.get("include"), bool):
                return self._error(400, "参数不正确")
            rec = self.repo.set_camera_flag(cam, data["include"], str(data.get("note") or "")[:200])
            return self._json(200, {"ok": True, "flag": rec}, cache="no-store")
        return self._error(404, "没有这个接口")

    # ---- 原图与静态文件 --------------------------------------------------------

    def _raw(self, path: str) -> Response:
        rel = path.lstrip("/")
        if not RAW_PATH.match(rel):
            return self._error(404, "没有这张图")
        root = (self.repo.data_dir / "raw").resolve()
        full = (self.repo.data_dir / rel).resolve()
        if root not in full.parents or not full.is_file():
            return self._error(404, "没有这张图（原图只保留 30 天）")
        return Response(200, full.read_bytes(), {"Content-Type": "image/jpeg", "Cache-Control": "public, max-age=604800, immutable"})

    def _file(self, path: str, h: dict) -> Response:
        rel = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        if ".." in rel.split("/") or rel.startswith("."):
            return self._error(404, "没有这个页面")
        full = (self.web_root / rel).resolve()
        if self.web_root not in full.parents or not full.is_file():
            return self._error(404, "没有这个页面")
        mtime = full.stat().st_mtime
        cached = self._static.get(full)
        if cached is None or cached[0] != mtime:
            data = full.read_bytes()
            if rel == "index.html":
                data = data.replace(b"{{REV}}", self.revision.encode("ascii", "ignore"))
            etag = '"' + hashlib.sha1(data).hexdigest()[:16] + '"'
            cached = (mtime, data, etag)
            self._static[full] = cached
        _, data, etag = cached
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if h.get("if-none-match") == etag:
            return Response(304, b"", headers)
        ctype = TYPES.get(full.suffix) or mimetypes.guess_type(full.name)[0] or "application/octet-stream"
        headers["Content-Type"] = ctype
        if full.suffix in (".js", ".css", ".html", ".svg", ".json") and "gzip" in h.get("accept-encoding", "") and len(data) > 1024:
            data = gzip.compress(data, 6)
            headers["Content-Encoding"] = "gzip"
            headers["Vary"] = "Accept-Encoding"
        return Response(200, data, headers)


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "yuuyake-web"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def _run(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self.send_error(413)
                return
            body = self.rfile.read(length) if length else b""
            resp = app.handle(self.command, self.path, dict(self.headers.items()), body)
            self.send_response(resp.status)
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp.body)))
            self.end_headers()
            if resp.body:
                self.wfile.write(resp.body)

        do_GET = do_HEAD = do_POST = _run

        def log_message(self, fmt, *args):  # 访问日志交给 nginx
            return

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd


def serve(app: App, host: str, port: int) -> None:
    httpd = make_server(app, host, port)
    log.info("web: listening on http://%s:%d", host, httpd.server_address[1])
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
