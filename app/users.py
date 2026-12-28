"""管理后台的用户：密码、刷新令牌、插件令牌，和闲鱼账号归属。

用户由命令行 `xym users add` 建，没有注册入口。一个闲鱼账号只归一个用户，管理后台里每个用户
只看得到、只能操作自己名下的账号；商品、订单、消息这些表本来就按账号分开存，账号归属定了数据也就分开了。

密码用 argon2id 存。刷新令牌、插件令牌是随机串，库里只存 SHA-256，库被拿走也拿不到能用的令牌。
访问令牌（JWT）见 app/auth.py。
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.auth import LoginFailedError
from app.db import Database, Row
from xianyu_core.errors import InvalidInput

# 刷新令牌多久没用就过期（每用一次往后顺延），和最长能用多久（到了要重新输密码）
REFRESH_IDLE = 7 * 24 * 3600.0
REFRESH_MAX_AGE = 30 * 24 * 3600.0
# 插件令牌带个前缀，接口一看就知道是插件令牌、不是访问令牌
PLUGIN_TOKEN_PREFIX = "xymp_"
# 从生成时起算，使用时不续期，升级前签发的令牌也按原生成时间算
PLUGIN_TOKEN_MAX_AGE = 30 * 24 * 3600.0
MIN_PASSWORD = 15
MIN_PASSWORD_WITH_TOTP = 8
MAX_PASSWORD = 128

_USERNAME = re.compile(r"[\w.-]{2,32}")
_hasher = PasswordHasher()


class AccountTakenError(Exception):
    """这个闲鱼账号已经归别的用户了。"""

    def __init__(self, account_id: str):
        super().__init__(f"闲鱼账号 {account_id} 已经绑定在别的用户名下了")


@dataclass(frozen=True)
class User:
    id: int
    username: str
    token_version: int
    disabled: bool
    is_admin: bool  # 管理员：看所有人的问题反馈、推到 GitHub
    created_at: float
    plugin_token_at: float | None  # 插件令牌生成的时间，没有是 None
    totp_secret: str | None = field(repr=False)  # 密文

    @property
    def min_password(self) -> int:
        return MIN_PASSWORD_WITH_TOTP if self.totp_secret else MIN_PASSWORD

    @classmethod
    def from_row(cls, row: Row) -> User:
        return cls(**{name: row[name] for name in cls.__dataclass_fields__})


def normalize_username(text: str) -> str:
    """用户名不分大小写：2～32 个字母、数字、汉字或 _ . -"""
    name = text.strip().lower()
    if not _USERNAME.fullmatch(name):
        raise InvalidInput("用户名要 2～32 个字，只能用字母、数字、汉字和 _ . -")
    return name


def check_password_rule(password: str, minimum: int = MIN_PASSWORD) -> None:
    if not minimum <= len(password) <= MAX_PASSWORD:
        raise InvalidInput(f"密码要 {minimum}～{MAX_PASSWORD} 位")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@functools.cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_hex(16))


def _verify(password_hash: str | None, password: str) -> bool:
    """没有这个用户时也拿一个假的哈希算一遍，从响应时间上看不出用户名存不存在。"""
    try:
        return _hasher.verify(password_hash or _dummy_hash(), password) and bool(password_hash)
    except (VerificationError, InvalidHashError):
        return False


class Users:
    def __init__(self, db: Database):
        self._db = db

    # ---- 用户 ----

    async def create(self, username: str, password: str, *, is_admin: bool = False) -> User:
        name = normalize_username(username)
        check_password_rule(password)
        if self.find(name):
            raise InvalidInput(f"用户 {name} 已经有了")
        password_hash = await asyncio.to_thread(_hasher.hash, password)
        row = self._db.execute(
            "INSERT INTO users (username, password_hash, is_admin, created_at)"
            " VALUES (%s, %s, %s, %s) RETURNING *",
            (name, password_hash, is_admin, time.time()),
        ).fetchone()
        return User.from_row(row)

    def get(self, user_id: int) -> User | None:
        row = self._db.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        return User.from_row(row) if row else None

    def find(self, username: str) -> User | None:
        row = self._db.execute(
            "SELECT * FROM users WHERE username = %s", (username.strip().lower(),)
        ).fetchone()
        return User.from_row(row) if row else None

    def list(self) -> list[User]:
        rows = self._db.execute("SELECT * FROM users ORDER BY id").fetchall()
        return [User.from_row(row) for row in rows]

    async def authenticate(self, username: str, password: str) -> User | None:
        """用户名和密码对得上、用户没停用时返回用户。算哈希放到线程里，不卡住事件循环。"""
        row = self._db.execute(
            "SELECT * FROM users WHERE username = %s", (username.strip().lower(),)
        ).fetchone()
        password_hash = row["password_hash"] if row else None
        if len(password) > MAX_PASSWORD or not await asyncio.to_thread(
            _verify, password_hash, password
        ):
            return None
        if row["disabled"]:
            return None
        if _hasher.check_needs_rehash(password_hash):
            new_hash = await asyncio.to_thread(_hasher.hash, password)
            result = self._db.execute(
                "UPDATE users SET password_hash = %s WHERE id = %s AND token_version = %s",
                (new_hash, row["id"], row["token_version"]),
            )
            if not result.rowcount:
                return None
        return User.from_row(row)

    async def set_password(self, user: User, password: str) -> User:
        """改密码时撤销所有访问令牌、刷新令牌和插件令牌。"""
        check_password_rule(password, user.min_password)
        password_hash = await asyncio.to_thread(_hasher.hash, password)
        with self._db.transaction():
            row = self._db.execute(
                "UPDATE users SET password_hash = %s, token_version = token_version + 1,"
                " plugin_token_hash = NULL, plugin_token_at = NULL"
                " WHERE id = %s AND token_version = %s RETURNING *",
                (password_hash, user.id, user.token_version),
            ).fetchone()
            if not row:
                raise LoginFailedError("账号状态已变更，请重新登录")
            self._db.execute("DELETE FROM refresh_tokens WHERE user_id = %s", (user.id,))
        return User.from_row(row)

    def set_disabled(self, user_id: int, disabled: bool) -> None:
        """停用：登录、刷新、插件令牌都不认了，已经发出去的访问令牌立即失效。恢复以后要重新登录。"""
        with self._db.transaction():
            self._db.execute(
                "UPDATE users SET disabled = %s, token_version = token_version + 1,"
                " plugin_token_hash = NULL, plugin_token_at = NULL WHERE id = %s",
                (disabled, user_id),
            )
            self._db.execute("DELETE FROM refresh_tokens WHERE user_id = %s", (user_id,))

    def set_admin(self, user_id: int, is_admin: bool) -> None:
        """设成、取消管理员。每个请求都重新查用户，马上生效，不用重新登录。"""
        self._db.execute("UPDATE users SET is_admin = %s WHERE id = %s", (is_admin, user_id))

    # ---- 刷新令牌 ----

    def new_refresh_token(self, user: User) -> str:
        now = time.time()
        token = secrets.token_urlsafe(32)
        with self._db.transaction():
            # 和撤销令牌的操作锁同一行，避免旧登录在改密或绑定验证器后补发令牌。
            current = self._db.execute(
                "SELECT id FROM users WHERE id = %s AND token_version = %s"
                " AND NOT disabled FOR UPDATE",
                (user.id, user.token_version),
            ).fetchone()
            if not current:
                raise LoginFailedError("账号状态已变更，请重新登录")
            # 顺手清掉过期的
            self._db.execute(
                "DELETE FROM refresh_tokens WHERE used_at < %s OR created_at < %s",
                (now - REFRESH_IDLE, now - REFRESH_MAX_AGE),
            )
            self._db.execute(
                "INSERT INTO refresh_tokens (token_hash, user_id, created_at, used_at)"
                " VALUES (%s, %s, %s, %s)",
                (_digest(token), user.id, now, now),
            )
        return token

    def use_refresh_token(self, token: str) -> User | None:
        """刷新令牌还有效（没过期、用户没停用）时返回用户，顺带把过期时间往后顺延。"""
        now = time.time()
        row = self._db.execute(
            "UPDATE refresh_tokens r SET used_at = %s FROM users u"
            " WHERE r.token_hash = %s AND u.id = r.user_id AND NOT u.disabled"
            " AND r.used_at >= %s AND r.created_at >= %s RETURNING u.*",
            (now, _digest(token), now - REFRESH_IDLE, now - REFRESH_MAX_AGE),
        ).fetchone()
        return User.from_row(row) if row else None

    def drop_refresh_token(self, token: str) -> None:
        self._db.execute("DELETE FROM refresh_tokens WHERE token_hash = %s", (_digest(token),))

    # ---- 插件令牌：只能同步闲鱼登录和导入拼多多商品 ----

    def new_plugin_token(self, user: User) -> tuple[str, float]:
        """生成新的插件令牌，旧的作废。令牌只在这时候拿得到，库里只存哈希。"""
        token = PLUGIN_TOKEN_PREFIX + secrets.token_urlsafe(32)
        now = time.time()
        result = self._db.execute(
            "UPDATE users SET plugin_token_hash = %s, plugin_token_at = %s"
            " WHERE id = %s AND token_version = %s AND NOT disabled",
            (_digest(token), now, user.id, user.token_version),
        )
        if not result.rowcount:
            raise LoginFailedError("账号状态已变更，请重新登录")
        return token, now

    def drop_plugin_token(self, user_id: int) -> None:
        self._db.execute(
            "UPDATE users SET plugin_token_hash = NULL, plugin_token_at = NULL WHERE id = %s",
            (user_id,),
        )

    def by_plugin_token(self, token: str) -> User | None:
        if not token.startswith(PLUGIN_TOKEN_PREFIX):
            return None
        row = self._db.execute(
            "SELECT * FROM users WHERE plugin_token_hash = %s AND NOT disabled"
            " AND plugin_token_at > %s",
            (_digest(token), time.time() - PLUGIN_TOKEN_MAX_AGE),
        ).fetchone()
        return User.from_row(row) if row else None

    # ---- 闲鱼账号归属 ----

    def owner(self, account_id: str) -> int | None:
        row = self._db.execute(
            "SELECT user_id FROM account_owners WHERE account_id = %s", (account_id,)
        ).fetchone()
        return row["user_id"] if row else None

    def owns(self, user_id: int, account_id: str) -> bool:
        return self.owner(account_id) == user_id

    def can_stream(self, user: User, account_id: str) -> bool:
        """推送前用一次查询同时确认登录版本和账号归属。"""
        return (
            self._db.execute(
                "SELECT 1 FROM users u JOIN account_owners a ON a.user_id = u.id"
                " WHERE u.id = %s AND u.token_version = %s AND NOT u.disabled"
                " AND a.account_id = %s",
                (user.id, user.token_version, account_id),
            ).fetchone()
            is not None
        )

    def account_ids(self, user_id: int) -> set[str]:
        return set(self.accounts_added(user_id))

    def accounts_added(self, user_id: int) -> dict[str, float]:
        """名下的账号 → 归到名下的时间，先归来的在前。"""
        rows = self._db.execute(
            "SELECT account_id, created_at FROM account_owners WHERE user_id = %s"
            " ORDER BY created_at, account_id",
            (user_id,),
        ).fetchall()
        return {row["account_id"]: row["created_at"] for row in rows}

    def release(self, account_id: str, user_id: int) -> None:
        """移除账号：不再归这个用户。之后谁登录这个账号就归谁。"""
        self._db.execute(
            "DELETE FROM account_owners WHERE account_id = %s AND user_id = %s",
            (account_id, user_id),
        )

    def claim(self, account_id: str, user_id: int) -> None:
        """登录了一个闲鱼账号：还没有归属就归这个用户；已经归别人了抛 AccountTakenError。"""
        self._db.execute(
            "INSERT INTO account_owners (account_id, user_id, created_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (account_id) DO NOTHING",
            (account_id, user_id, time.time()),
        )
        if self.owner(account_id) != user_id:
            raise AccountTakenError(account_id)

    def assign(self, account_id: str, user_id: int) -> None:
        """把账号分给用户，原来归别人的直接转过来（建第一个用户时接手已有的账号用）。"""
        self._db.execute(
            "INSERT INTO account_owners (account_id, user_id, created_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (account_id) DO UPDATE"
            " SET user_id = EXCLUDED.user_id, created_at = EXCLUDED.created_at",
            (account_id, user_id, time.time()),
        )
