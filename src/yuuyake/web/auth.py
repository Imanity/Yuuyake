"""人工打分的登录，做法与 DenshaNihongo 相同。

- 访问密钥只在 VM 的 ``/etc/yuuyake/web.env``（``YUUYAKE_WEB_KEY``），由部署脚本随机生成，从不打印；
- cookie 里存密钥的 HMAC，不是密钥本身；换了密钥，旧 cookie 自动失效；有效一年；
- 同一 IP 10 分钟内失败 5 次后拒绝，直到窗口结束。
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from http.cookies import CookieError, SimpleCookie

COOKIE = "yy_auth"
YEAR_S = 365 * 24 * 3600
WINDOW_S = 10 * 60
MAX_FAILURES = 5


def token(key: str) -> str:
    return hmac.new(key.encode("utf-8"), b"yuuyake-auth-v1", hashlib.sha256).hexdigest()


class Auth:
    def __init__(self, key: str | None, *, secure: bool = True, clock=time.monotonic):
        key = (key or "").strip()
        self._expected = token(key) if key else None
        self.secure = secure
        self.clock = clock
        self._failures: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._expected is not None

    def is_logged_in(self, cookie_header: str | None) -> bool:
        if not self._expected or not cookie_header:
            return False
        try:
            jar = SimpleCookie(cookie_header)
        except CookieError:
            return False
        morsel = jar.get(COOKIE)
        return bool(morsel) and hmac.compare_digest(morsel.value, self._expected)

    def login(self, ip: str, key: str) -> tuple[int, dict, str | None]:
        """返回 (状态码, 响应体, Set-Cookie 值或 None)。"""
        if not self._expected:
            return 503, {"error": "还没有配置访问密钥"}, None
        now = self.clock()
        with self._lock:
            n, first = self._failures.get(ip, (0, now))
            if now - first >= WINDOW_S:
                n, first = 0, now
            if n >= MAX_FAILURES:
                return 429, {"error": "尝试次数过多，请 10 分钟后再试"}, None
            if not key or not hmac.compare_digest(token(key.strip()), self._expected):
                self._failures[ip] = (n + 1, first)
                return 401, {"error": "访问密钥不正确"}, None
            self._failures.pop(ip, None)
        return 200, {"ok": True}, self._cookie(self._expected, YEAR_S)

    def logout_cookie(self) -> str:
        return self._cookie("", 0)

    def _cookie(self, value: str, max_age: int) -> str:
        parts = [f"{COOKIE}={value}", "Path=/", f"Max-Age={max_age}", "HttpOnly", "SameSite=Lax"]
        if self.secure:
            parts.append("Secure")
        return "; ".join(parts)
