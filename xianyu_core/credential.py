"""账号凭证。Cookie 和保存时间一起加密，旧版明文只允许离线迁移。"""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from cryptography.fernet import Fernet, InvalidToken

from xianyu_core.constants import COOKIE_DOMAIN, KEEP_LOGIN_COOKIES, LOGIN_COOKIES
from xianyu_core.sign import h5_token


class CredentialStoreError(ValueError):
    """凭证文件或密钥有问题。只报告处理方法，不带密钥和文件内容。"""


def _cipher() -> Fernet:
    key = os.environ.get("XYM_CREDENTIAL_KEY")
    if not key:
        raise CredentialStoreError("未配置 XYM_CREDENTIAL_KEY，请先按配置文档设置凭证加密密钥")
    try:
        return Fernet(key)
    except ValueError:
        raise CredentialStoreError("XYM_CREDENTIAL_KEY 格式不正确，需要 Fernet 密钥") from None


@dataclass
class Credential:
    cookies: dict[str, str] = field(default_factory=dict, repr=False)
    saved_at: float | None = None

    @property
    def unb(self) -> str:
        """用户 ID。"""
        return self.cookies.get("unb", "")

    @property
    def h5_token(self) -> str:
        return h5_token(self.cookies.get("_m_h5_tk"))

    @property
    def keep_login_until(self) -> float | None:
        """保持登录（长登录）的到期时间，秒级时间戳。没开保持登录时是 None。"""
        times = [cookie_time(self.cookies.get(name)) for name in KEEP_LOGIN_COOKIES]
        return max((t for t in times if t), default=None)

    def missing_login_cookies(self) -> list[str]:
        return [name for name in LOGIN_COOKIES if not self.cookies.get(name)]

    def save(self, path: str | Path) -> Path:
        """扫码、导入和续期共用。覆盖前确认原文件能用同一把密钥解密。"""
        path = Path(path)
        cipher = _cipher()
        if path.exists():
            _read(path, cipher)
        saved_at = time.time()
        self._write(path, cipher, saved_at)
        self.saved_at = saved_at
        return path

    def _write(self, path: Path, cipher: Fernet, saved_at: float | None) -> None:
        if path.stem.isdigit() and self.unb != path.stem:
            raise CredentialStoreError("凭证与账号不一致，未写入")
        payload = json.dumps(
            {"unb": self.unb, "saved_at": saved_at, "cookies": self.cookies}
        ).encode()
        token = cipher.encrypt(payload).decode("ascii")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(fd, 0o600)
                json.dump({"fernet_v1": token}, f)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @staticmethod
    def load(path: str | Path) -> Credential:
        credential, _ = _read(Path(path), _cipher())
        return credential

    @classmethod
    def from_cookie_header(cls, header: str) -> Credential:
        """从浏览器复制的 `a=1; b=2` 形式的 cookie 串构造。"""
        cookies = {}
        for part in header.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name:
                cookies[name] = value
        return cls(cookies=cookies)


def _read(path: Path, cipher: Fernet, *, migrate: bool = False) -> tuple[Credential, bool]:
    """返回凭证和是否需要迁移。只接受原来的 JSON 结构或带版本的密文。"""
    try:
        raw = json.loads(path.read_bytes())
        if not isinstance(raw, dict):
            raise ValueError
        legacy = "cookies" in raw and raw.keys() <= {"cookies", "unb", "saved_at"}
        if not legacy:
            if raw.keys() != {"fernet_v1"} or not isinstance(raw["fernet_v1"], str):
                raise ValueError
            raw = json.loads(cipher.decrypt(raw["fernet_v1"]))
        cookies = raw["cookies"]
        saved_at = raw.get("saved_at")
        if not isinstance(cookies, dict) or not all(isinstance(v, str) for v in cookies.values()):
            raise ValueError
        if saved_at is not None and not isinstance(saved_at, int | float):
            raise ValueError
    except InvalidToken:
        raise CredentialStoreError("凭证解密失败，请核对 XYM_CREDENTIAL_KEY 和备份文件") from None
    except (ValueError, KeyError, TypeError):
        raise CredentialStoreError("凭证文件格式错误，请检查备份") from None
    if path.stem.isdigit() and cookies.get("unb") != path.stem:
        raise CredentialStoreError("凭证与账号不一致，请检查备份中的文件名")
    if legacy and not migrate:
        raise CredentialStoreError("发现明文凭证，先停服备份并执行 xym credentials migrate")
    return Credential(cookies=cookies, saved_at=saved_at), legacy


def check_credential_files(paths: Iterable[Path], *, migrate: bool = False) -> int:
    """先检查所有文件，密钥错误或有坏文件时一个也不改。迁移保留原保存时间，可重复执行。"""
    cipher = _cipher()
    pending: list[tuple[Path, Credential]] = []
    for path in paths:
        credential, legacy = _read(path, cipher, migrate=migrate)
        if legacy:
            pending.append((path, credential))
    for path, credential in pending:
        credential._write(path, cipher, credential.saved_at)
    return len(pending)


def cookie_time(value: str | None) -> float | None:
    """毫秒时间戳形式的 cookie 值（havana_lgc_exp、sdkSilent 等）→ 秒。没有或不是数字时是 None。"""
    try:
        return int(value) / 1000 if value else None
    except ValueError:
        return None


def cookies_to_jar(cookies: dict[str, str], jar: httpx.Cookies) -> None:
    for name, value in cookies.items():
        jar.set(name, value, domain=COOKIE_DOMAIN)


def jar_to_cookies(jar: httpx.Cookies) -> dict[str, str]:
    """把 cookie jar 压平成 name → value。

    同名 cookie 可能同时种在 `.goofish.com` 和某个子域上，以 `.goofish.com` 的为准，
    因为它是各子域共用的那份。
    """
    shared: dict[str, str] = {}
    others: dict[str, str] = {}
    for cookie in jar.jar:
        if cookie.value is None:
            continue
        target = shared if cookie.domain.lstrip(".") == COOKIE_DOMAIN.lstrip(".") else others
        target[cookie.name] = cookie.value
    return others | shared
