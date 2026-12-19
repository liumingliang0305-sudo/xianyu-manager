"""xianyu_core 的异常。业务层按异常类型分流即可，不需要自己解析平台错误码。"""

from __future__ import annotations

from typing import Any


class XianyuError(Exception):
    """所有底座异常的基类。`ret` 是平台返回的原始错误码列表，`raw` 是完整响应。"""

    def __init__(
        self,
        message: str,
        *,
        ret: list[str] | None = None,
        raw: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.ret = ret or []
        self.raw = raw


class AuthRequiredError(XianyuError):
    """登录态失效（cookie 过期或缺失），需要重新扫码。"""


class RiskControlError(XianyuError):
    """触发风控（RGV587、punish 页、用户验证）。应暂停这个账号的请求，交给人工处理。"""


class SignError(XianyuError):
    """平台判定签名或请求参数非法。"""


class MtopError(XianyuError):
    """其他 mtop 业务错误。"""


class PublishBlockedError(XianyuError):
    """平台不让发：账号被限制发布、描述里有违禁词。"""


class WebUnsupportedError(PublishBlockedError):
    """这个商品网页端发布、编辑不了，平台让去闲鱼 App（图书这类分类）。

    发布、编辑接口回 FAIL_BIZ_PC_NOT_SUPPORT_PUBLISH_OR_EDIT 时抛。
    和违禁词不同，改描述、重试都没用。
    """


class QRLoginError(XianyuError):
    """扫码登录失败：取码失败、二维码过期、用户取消、平台持续报错等。"""

    def __init__(self, message: str, *, status: str = "", **kwargs: Any):
        super().__init__(message, **kwargs)
        self.status = status


class VerificationRequiredError(QRLoginError):
    """扫码确认后平台要求额外身份验证（人脸、短信等），需要人工处理。"""

    def __init__(self, message: str, *, verification_url: str = "", **kwargs: Any):
        super().__init__(message, status="CONFIRMED", **kwargs)
        self.verification_url = verification_url


class ImError(XianyuError):
    """即时消息出错：连接断了、请求没有回应、服务端返回的不是 200。重连一般就好。

    `code` 是服务端返回的状态码，没有时是 None。
    """

    def __init__(self, message: str, *, code: int | None = None, **kwargs: Any):
        super().__init__(message, **kwargs)
        self.code = code


class ImRejectedError(ImError):
    """服务端拒绝这条连接，`reason` 是下面三种之一：

    - `invalid_token`：注册时 accessToken 无效（或和设备 ID 对不上），换一个 token 再连；
    - `kickout`：连着的时候被踢下线（服务端推 /push/kickout）；
    - `session_removed`：连接数超限，会话被服务端移除。
    """

    INVALID_TOKEN = "invalid_token"
    KICKOUT = "kickout"
    SESSION_REMOVED = "session_removed"

    def __init__(self, message: str, *, reason: str, **kwargs: Any):
        super().__init__(message, **kwargs)
        self.reason = reason


class ImSendUncertainError(ImError):
    """发消息的请求已经发出去了，但没等到服务端的结果（没回应、等的时候连接断了）。

    消息可能已经发给对方了，不要自动重发：等推送或者重新拉一次消息再看。
    """


class RateLimitedError(XianyuError):
    """本地限流：这个账号请求太频繁，请求没有发出去。`retry_after` 秒后再试。"""

    def __init__(self, message: str, *, retry_after: float, **kwargs: Any):
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class CircuitOpenError(XianyuError):
    """账号触发风控后处在熔断期，请求没有发出去。

    到 `until`（秒级时间戳）自动恢复，也可以手动解除。
    """

    def __init__(self, message: str, *, until: float, reason: str = "", **kwargs: Any):
        super().__init__(message, **kwargs)
        self.until = until
        self.reason = reason


class InvalidInput(ValueError):
    """可安全返回给客户端的业务校验错误。"""
