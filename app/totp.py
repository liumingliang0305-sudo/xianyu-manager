"""后台验证器。数据库只保存加密的种子和一次性恢复码的摘要。"""

from __future__ import annotations

import base64
import hashlib
import io
import secrets
from pathlib import Path

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken

from app import auth
from app.auth import LoginFailedError
from app.db import Database
from app.users import User
from xianyu_core.errors import InvalidInput


def _step(secret: str, code: str) -> int:
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        raise LoginFailedError("请输入 6 位动态验证码")
    try:
        return pyotp.TOTP(secret).verify_and_get_timecode(code, valid_window=1)
    except pyotp.OTPVerificationError:
        raise LoginFailedError("动态验证码不对或已过期，请等下一组再试") from None


class Totp:
    def __init__(self, db: Database, key_path: Path):
        self._db = db
        self._cipher = Fernet(base64.urlsafe_b64encode(auth.load_key(key_path)))

    def setup(self, user: User) -> dict[str, str]:
        """确认前不改库。票据绑定用户和当前登录版本，十分钟内有效。"""
        secret = pyotp.random_base32()
        uri = pyotp.TOTP(secret).provisioning_uri(user.username, issuer_name="Xianyu Manager")
        image = io.BytesIO()
        qrcode.make(uri).save(image, format="PNG")
        ticket = self._cipher.encrypt(f"{user.id}:{user.token_version}:{secret}".encode())
        return {
            "secret": secret,
            "qr": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode(),
            "ticket": ticket.decode(),
        }

    def bind(self, user: User, ticket: str, code: str) -> tuple[User, str]:
        """网页首次绑定、管理员重新绑定共用。成功后旧会话和插件授权全部作废。"""
        try:
            payload = self._cipher.decrypt(ticket.encode(), ttl=600).decode()
        except InvalidToken:
            raise InvalidInput("绑定已过期，请重新获取二维码") from None
        prefix = f"{user.id}:{user.token_version}:"
        if not payload.startswith(prefix):
            raise InvalidInput("绑定信息已失效，请重新获取二维码")
        secret = payload.removeprefix(prefix)
        step = _step(secret, code)
        recovery = secrets.token_hex(16)
        with self._db.transaction():
            row = self._db.execute(
                "UPDATE users SET totp_secret = %s, totp_last_step = %s, totp_recovery_hash = %s,"
                " token_version = token_version + 1,"
                " plugin_token_hash = NULL, plugin_token_at = NULL"
                " WHERE id = %s AND token_version = %s RETURNING *",
                (
                    self._cipher.encrypt(secret.encode()).decode(),
                    step,
                    hashlib.sha256(recovery.encode()).hexdigest(),
                    user.id,
                    user.token_version,
                ),
            ).fetchone()
            if not row:
                raise InvalidInput("账号状态已变更，请重新绑定")
            self._db.execute("DELETE FROM refresh_tokens WHERE user_id = %s", (user.id,))
        return User.from_row(row), recovery

    def verify(self, user: User, code: str, *, allow_recovery: bool = False) -> None:
        """密码已通过。验证码和恢复码均由数据库保证只能用一次。"""
        if not user.totp_secret:
            return
        code = code.strip()
        if allow_recovery and len(code) == 32:
            result = self._db.execute(
                "UPDATE users SET totp_recovery_hash = NULL"
                " WHERE id = %s AND token_version = %s AND totp_recovery_hash = %s",
                (user.id, user.token_version, hashlib.sha256(code.encode()).hexdigest()),
            )
        else:
            try:
                secret = self._cipher.decrypt(user.totp_secret.encode()).decode()
            except InvalidToken:
                raise LoginFailedError("验证器密钥不可用，请联系管理员重新绑定") from None
            step = _step(secret, code)
            result = self._db.execute(
                "UPDATE users SET totp_last_step = %s"
                " WHERE id = %s AND token_version = %s AND totp_last_step < %s",
                (step, user.id, user.token_version, step),
            )
        if not result.rowcount:
            raise LoginFailedError("验证码无效或已使用，请换一个再试")
