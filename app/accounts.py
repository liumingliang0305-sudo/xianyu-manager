"""账号：凭证文件放在 data/accounts/<unb>.json（管理后台里登录闲鱼时生成），账号 ID 就是 unb。

登录态（有效 / 失效 / 风控）在每次和平台打交道时顺手记下，只放在内存里。
会话过期时 MtopClient 会先试免密续期，续期拿到的 cookie 随凭证一起写回文件。
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import httpx

from xianyu_core import AuthRequiredError, Credential, MtopClient, RiskControlError, XianyuError
from xianyu_core.errors import CircuitOpenError
from xianyu_core.guard import FileBlockStore, Guard
from xianyu_core.im import new_device_id

DEFAULT_DIR = Path("data/accounts")
GUARD_PATH = Path("data/guard.json")
# 只读接口，只返回 userId（等于 unb），用来确认登录态
LOGIN_USER_API = "mtop.taobao.idlemessage.pc.loginuser.get"
# 有效的登录态多久以后要重新确认，秒
CHECK_INTERVAL = 600


def make_guard(path: str | Path | None = GUARD_PATH) -> Guard:
    """限流和熔断。熔断状态存在 `path` 文件里，重启后还在；None 时只放内存。"""
    if path is None:
        return Guard()
    return Guard(FileBlockStore(path))


class AccountNotFoundError(LookupError):
    pass


class LoginState(StrEnum):
    VALID = "valid"
    EXPIRED = "expired"  # 免密续期也没成功，要重新扫码
    RISK = "risk"  # 触发风控，要人工处理
    ERROR = "error"  # 网络或平台出错，没判断出来


@dataclass(frozen=True)
class LoginStatus:
    state: LoginState
    checked_at: float
    renewed: bool = False  # 这次做了免密续期
    message: str = ""
    keep_login_until: float | None = None  # 保持登录到期时间，没开是 None


class Accounts:
    def __init__(
        self,
        root: str | Path = DEFAULT_DIR,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        guard: Guard | None = None,
    ):
        self.root = Path(root)
        self._transport = transport  # 测试注入 httpx.MockTransport
        self.guard = guard  # 不传就不限流、不熔断
        self._status: dict[str, LoginStatus] = {}

    def credential_files(self) -> list[Path]:
        """只处理账号凭证，跳过同目录的设备 ID 和锁文件。"""
        return sorted(p for p in self.root.glob("*.json") if p.stem.isdigit())

    def ids(self) -> list[str]:
        return [p.stem for p in self.credential_files()]

    def resolve(self, account_id: str | None) -> str:
        """没指定账号时，只有一个账号就用它，否则报错。"""
        ids = self.ids()
        if account_id:
            if account_id not in ids:
                raise AccountNotFoundError(f"找不到账号 {account_id}，先在管理后台登录闲鱼")
            return account_id
        if len(ids) == 1:
            return ids[0]
        if not ids:
            raise AccountNotFoundError(f"{self.root} 下没有账号，先在管理后台登录闲鱼")
        raise AccountNotFoundError(f"有 {len(ids)} 个账号，请指定一个：{', '.join(ids)}")

    def path(self, account_id: str) -> Path:
        return self.root / f"{account_id}.json"

    def load(self, account_id: str) -> Credential:
        return Credential.load(self.path(account_id))

    def device_id(self, account_id: str) -> str:
        """即时消息的设备 ID，存在凭证旁边的 <unb>.im.json。

        每个账号只在第一次用时生成，之后一直用同一个：每次都换，看起来就像换了设备。
        """
        path = self.root / f"{account_id}.im.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))["device_id"]
        device_id = new_device_id(account_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"device_id": device_id, "created_at": time.time()}, f)
        return device_id

    @asynccontextmanager
    async def mtop(self, account_id: str) -> AsyncIterator[MtopClient]:
        """拿这个账号的 MtopClient（带限流和熔断）。

        用完把续期过的 cookie 写回凭证文件，顺手记下登录态。
        """
        path = self.path(account_id)
        guard = self.guard.bind(account_id) if self.guard else None
        credential = Credential.load(path)
        async with MtopClient(credential, transport=self._transport, guard=guard) as client:
            state: LoginState | None = LoginState.VALID
            message = ""
            try:
                yield client
            except AuthRequiredError as exc:
                state, message = LoginState.EXPIRED, str(exc)
                raise
            except RiskControlError as exc:
                state, message = LoginState.RISK, str(exc)
                raise
            except BaseException:
                state = None  # 别的错误说明不了登录态
                raise
            finally:
                credential = client.credential
                credential.save(path)
                if state is not None:
                    self._status[account_id] = LoginStatus(
                        state=state,
                        checked_at=time.time(),
                        renewed=bool(client.renewal and client.renewal.ok),
                        message=message,
                        keep_login_until=credential.keep_login_until,
                    )

    async def check(self, account_id: str) -> LoginStatus:
        """调一次只读接口确认登录态。会话过期时会先试免密续期。"""
        try:
            async with self.mtop(account_id) as mtop:
                user = await mtop.call(LOGIN_USER_API)
                if str(user.get("userId", "")) != account_id:
                    raise AuthRequiredError("登录态对应的账号和凭证文件不一致")
        except (AuthRequiredError, RiskControlError):
            pass  # mtop() 已经记下了
        except CircuitOpenError as exc:
            # 熔断期间请求没发出去，登录态说不准，但账号正处在风控暂停里
            self._status[account_id] = LoginStatus(
                state=LoginState.RISK,
                checked_at=time.time(),
                message=str(exc),
                keep_login_until=self.load(account_id).keep_login_until,
            )
        except (XianyuError, httpx.HTTPError) as exc:
            self._status[account_id] = LoginStatus(
                state=LoginState.ERROR,
                checked_at=time.time(),
                message=str(exc) or type(exc).__name__,
                keep_login_until=self.load(account_id).keep_login_until,
            )
        return self._status[account_id]

    async def identify(self, credential: Credential) -> tuple[Credential, bool]:
        """cookie 里没有 unb 时，找出这份登录是哪个账号，补上 unb。

        浏览器里有时没有 unb，网页照样能用（2026-11-05 碰到过，见协议笔记"导入浏览器的登录"）。
        已保存的凭证里有同一个会话（cookie2 一样）的，就是那个账号，不请求平台；没有的问平台
        （loginuser.get，不续期，会话过期抛 AuthRequiredError）。
        返回 (补上了 unb 的凭证, 有没有向平台确认过)。
        """
        session = credential.cookies.get("cookie2")
        for account_id in self.ids():
            try:
                saved = self.load(account_id)
            except FileNotFoundError:
                continue
            if session and saved.cookies.get("cookie2") == session:
                return Credential(cookies={**credential.cookies, "unb": account_id}), False
        # 还不知道是哪个账号，没法按账号限流、熔断；只发这一个只读请求
        async with MtopClient(credential, transport=self._transport, auto_renew=False) as client:
            user = await client.call(LOGIN_USER_API)
            user_id = str(user.get("userId") or "")
            if not user_id.isdigit():
                raise AuthRequiredError("平台没说这份登录是哪个账号")
            return Credential(cookies={**client.credential.cookies, "unb": user_id}), True

    async def verify(self, credential: Credential) -> Credential:
        """确认一份还没保存的凭证（比如从浏览器导入的）登录态有效、属于 cookie 里的账号。

        不写文件，也不续期：会话过期就抛 AuthRequiredError。浏览器插件会反复推同一份过期的 cookie，
        续期的话每推一次续一次，等于绕开了平台的 sdkSilent 限频。
        返回请求以后的凭证（可能换发了 _m_h5_tk）。
        """
        guard = self.guard.bind(credential.unb) if self.guard else None
        async with MtopClient(
            credential, transport=self._transport, guard=guard, auto_renew=False
        ) as client:
            user = await client.call(LOGIN_USER_API)
            if str(user.get("userId", "")) != credential.unb:
                raise AuthRequiredError("登录态对应的账号和 cookie 里的 unb 不一致")
            return client.credential

    def remove(self, account_id: str) -> None:
        """删掉凭证文件，这个账号就不在 ids() 里了，后台的定时任务、即时消息都不会再碰它。

        即时消息的设备 ID（<unb>.im.json）留着：重新登录回来还用原来那个，不像换了设备。
        """
        self.path(account_id).unlink(missing_ok=True)
        self._status.pop(account_id, None)

    def forget_login(self, account_id: str) -> None:
        """忘掉记下的登录态，下次用到时重新确认（比如手动解除熔断以后）。"""
        self._status.pop(account_id, None)

    def unavailable(self, account_id: str) -> str | None:
        """现在不该向平台发请求的原因：熔断中、登录失效、风控。能发是 None。

        给可有可无的请求（比如编辑描述时顺手查违禁词）用，不发就不会碰到这些错误。
        """
        block = self.guard.block(account_id) if self.guard else None
        if block:
            return "账号触发风控后暂停了请求"
        status = self.login_status(account_id)
        if status and status.state == LoginState.EXPIRED:
            return "闲鱼登录已失效"
        if status and status.state == LoginState.RISK:
            return "账号触发了风控"
        return None

    def login_status(
        self, account_id: str, *, max_age: float = CHECK_INTERVAL
    ) -> LoginStatus | None:
        """记下的登录态，需要重新确认时返回 None。

        凭证文件更新过（比如重新扫码了）就要重新确认；有效的过了 max_age 也要。
        失效和风控不会自己好，不自动重查，免得反复续期或在风控期间继续发请求。
        """
        status = self._status.get(account_id)
        if status is None:
            return None
        if (self.load(account_id).saved_at or 0) > status.checked_at:
            return None
        if status.state in (LoginState.VALID, LoginState.ERROR):
            if time.time() - status.checked_at > max_age:
                return None
        return status
