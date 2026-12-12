"""礼貌的 HTTP 客户端：全局限速、有限重试、gzip、统计计数。纯标准库。

规则（见 AGENTS.md「访问上游」）：
- 所有请求经过同一个限速器，不做绕过 CDN 缓存的查询参数；
- 4xx 不重试；5xx、429、网络错误按退避重试，次数有限；
- 不在 User-Agent 或请求中携带个人信息，部署方可通过配置自行加联系方式。
"""

from __future__ import annotations

import gzip
import logging
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import Message

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


@dataclass
class Response:
    url: str
    status: int
    headers: Message
    body: bytes

    @property
    def content_type(self) -> str:
        return (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")


class RateLimiter:
    """所有线程共享的最小请求间隔。"""

    def __init__(self, max_rps: float):
        self.interval = 1.0 / max_rps if max_rps > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.interval
        delay = slot - now
        if delay > 0:
            time.sleep(delay)


@dataclass
class HttpStats:
    requests: int = 0
    errors: int = 0
    bytes: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, *, ok: bool, nbytes: int) -> None:
        with self._lock:
            self.requests += 1
            self.bytes += nbytes
            if not ok:
                self.errors += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {"requests": self.requests, "errors": self.errors, "bytes": self.bytes}


class HttpError(Exception):
    """网络层失败（重试耗尽）。HTTP 4xx/5xx 不抛异常，而是以 Response.status 返回。"""


class HttpClient:
    def __init__(
        self,
        user_agent: str,
        *,
        max_rps: float = 4.0,
        timeout_s: float = 20.0,
        retries: int = 2,
        backoff_s: tuple[float, ...] = (2.0, 6.0),
    ):
        self.user_agent = user_agent
        self.timeout_s = timeout_s
        self.retries = retries
        self.backoff_s = backoff_s
        self.limiter = RateLimiter(max_rps)
        self.stats = HttpStats()
        self._opener = urllib.request.build_opener()

    def get(self, url: str, *, method: str = "GET") -> Response:
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            if attempt:
                time.sleep(self.backoff_s[min(attempt - 1, len(self.backoff_s) - 1)])
            self.limiter.wait()
            req = urllib.request.Request(
                url,
                method=method,
                headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip"},
            )
            try:
                with self._opener.open(req, timeout=self.timeout_s) as resp:
                    body = resp.read()
                    status, headers, final_url = resp.status, resp.headers, resp.geturl()
            except urllib.error.HTTPError as exc:
                body = exc.read() if exc.fp else b""
                status, headers, final_url = exc.code, exc.headers, url
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                self.stats.add(ok=False, nbytes=0)
                last_exc = exc
                log.debug("GET %s failed (%s), attempt %d", url, exc, attempt + 1)
                continue
            self.stats.add(ok=status < 400, nbytes=len(body))
            if (headers.get("Content-Encoding") or "").lower() == "gzip" and body:
                body = gzip.decompress(body)
            if status in RETRY_STATUS and attempt < self.retries:
                log.debug("GET %s -> %d, retrying", url, status)
                continue
            return Response(url=final_url, status=status, headers=headers, body=body)
        raise HttpError(f"GET {url} failed after {self.retries + 1} attempts: {last_exc}")
