"""管理后台的登录鉴权：访问令牌（JWT）和登录限次。

- 访问令牌：HS256 签名的 JWT，15 分钟有效。前端只放在内存里，每个请求带在
  `Authorization: Bearer` 头上。载荷里有用户 ID 和 token_version，改密码、停用时
  token_version 加一，之前发的立即作废（每个请求查一次用户）；
- 刷新令牌：随机串，放在 HttpOnly cookie 里，只发给 /api/auth，页面脚本读不到。
  访问令牌过期了拿它换新的，见 app/users.py；
- 签名密钥：data/auth.key，第一次启动时生成。删掉它再重启，发出去的访问令牌全部作废
  （刷新令牌还在，页面会自动换新的）。
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import jwt

from xianyu_core.errors import InvalidInput

if TYPE_CHECKING:
    from app.users import User

KEY_PATH = Path("data/auth.key")
ACCESS_TTL = 15 * 60
ALGORITHM = "HS256"
# 同一个用户名 15 分钟里输错 5 次，就等这 15 分钟过去再试；
# 同一个 IP 输错 20 次也一样（换着用户名猜）
MAX_FAILURES = 5
MAX_FAILURES_PER_IP = 20
FAILURE_WINDOW = 15 * 60.0


class NotSignedInError(Exception):
    """没登录，或者访问令牌过期、作废了。前端拿刷新令牌换一个新的再试。"""


class LoginFailedError(Exception):
    """用户名、密码或动态验证码不对。"""


class TotpRequiredError(Exception):
    """密码已通过，等待第二步。此时不能清空失败次数。"""


class TooManyAttemptsError(Exception):
    pass


def load_key(path: str | Path = KEY_PATH) -> bytes:
    """从指定文件读密钥，没有就生成一个（32 字节，文件权限 0600）。"""
    path = Path(path)
    try:
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # 别的进程刚生成好
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(key.hex())
    return key


class AccessTokens:
    def __init__(self, key: bytes, *, ttl: int = ACCESS_TTL):
        self._key = key
        self.ttl = ttl

    def issue(self, user: User) -> str:
        now = int(time.time())
        claims = {"sub": str(user.id), "ver": user.token_version, "iat": now, "exp": now + self.ttl}
        return jwt.encode(claims, self._key, algorithm=ALGORITHM)

    def verify(self, token: str) -> tuple[int, int]:
        """签名对、没过期时返回 (用户 ID, token_version)。用户还在不在、版本对不对由调用方查。"""
        try:
            claims = jwt.decode(
                token, self._key, algorithms=[ALGORITHM], options={"require": ["exp", "sub"]}
            )
            return int(claims["sub"]), int(claims.get("ver", -1))
        except jwt.ExpiredSignatureError as exc:
            raise NotSignedInError("登录过期了") from exc
        except (jwt.InvalidTokenError, ValueError) as exc:
            raise NotSignedInError("登录凭证不对") from exc


@dataclass
class _Attempts:
    failures: deque[float] = field(default_factory=deque)
    active: int = 0


class LoginLimiter:
    """检查与占位在同一事件循环内完成；验证期间保留名额。"""

    def __init__(self, *, max_failures: int = MAX_FAILURES, window: float = FAILURE_WINDOW):
        self._max = max_failures
        self._window = window
        self._next_sweep = 0.0
        self._entries: dict[str, _Attempts] = {}

    @contextmanager
    def attempt(self, key: str | None, *, reset_on_success: bool = False) -> Iterator[None]:
        if key is None:
            yield
            return
        now = time.monotonic()
        cutoff = now - self._window
        if now >= self._next_sweep:
            self._next_sweep = now + min(60, self._window)
            for stale in [
                k for k, e in self._entries.items() if not e.active and e.failures[-1] <= cutoff
            ]:
                del self._entries[stale]
        entry = self._entries.get(key)
        if entry is None:
            if len(self._entries) >= 10000:
                raise TooManyAttemptsError("登录请求太多，请稍后再试")
            entry = self._entries[key] = _Attempts()
        while entry.failures and entry.failures[0] <= cutoff:
            entry.failures.popleft()
        if len(entry.failures) + entry.active >= self._max:
            raise TooManyAttemptsError("尝试次数太多，请稍后再试")
        entry.active += 1
        try:
            yield
        except (LoginFailedError, InvalidInput):
            entry.failures.append(time.monotonic())
            raise
        else:
            if reset_on_success:
                entry.failures.clear()
        finally:
            entry.active -= 1
            if not entry.active and not entry.failures:
                del self._entries[key]


def client_ip(host: str | None) -> str | None:
    """按 IP 限次用的来源地址。本机来的（SSH 隧道、本机开发）不按 IP 限，大家看起来都是 127.0.0.1。

    经过 Caddy 时 uvicorn 从 X-Forwarded-For 取真实地址（只信本机的代理，见 uvicorn 的
    forwarded_allow_ips），Caddy 不信客户端自己带的 X-Forwarded-For，伪造不了。
    """
    try:
        return None if not host or ipaddress.ip_address(host).is_loopback else host
    except ValueError:
        return host
