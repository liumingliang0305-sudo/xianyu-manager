"""消息：即时消息进本地库，管理后台实时看到。

- `MessageStore`：会话和消息的本地库；
- `MessageHub`：`xym serve` 里每个账号一条即时消息长连接（xianyu_core/im.py 的 ImClient）。
  新消息一推下来就存库，再通知订阅的页面；停下了（登录失效、风控、被踢太多次）等条件变了再连。
  一个账号同一时间只能有一个进程在连（`ImLock`）：两个进程用同一个设备 ID 连，会互相挤掉线。

补拉：每次连上先拉会话列表，最近的 BACKFILL_CONVERSATIONS 个会话里本地没跟上的，补拉最新的消息，
一直拉到和本地接上；别的会话等页面上点开时再拉。更早的消息在页面上往前翻时再拉。

只存和人的聊天：平台的活动推广、通知号、客服机器人之类的会话（见 xianyu_core/im.py 的
USER_SESSION_TYPES）列会话时跳过，推下来的消息也不存；以前存进来的，启动时删掉。

发消息：只能在商品会话里发文本或图片，走同一条连接，过账号的限流（发消息每分钟 10 条）和熔断；
发出去的消息马上存库、通知页面。

标已读：页面上点开有未读的会话时清掉会话的红点（mark_read），和网页版一样；不给对方发已读回执。

对方读没读：每条消息存平台的 unreadCount（自己发的消息上 0 就是对方读了，网页版也按这个显示
"已读"、"未读"）。对方读了平台实时推已读回执，收到就改；拉消息时平台给的也会改。只往"读了"改，
读过的不会变回没读。回执会漏（断线的时候、平台没推），所以不只靠它：
- 拉一个会话最新的消息时，一直翻到盖住自己发的、还没被读的消息（最新 READ_WINDOW 条里的），
  不是只看第一页；
- 对方在会话里有动静（发来消息、读了其中一条）而自己还有消息没被读，过 RECHECK_DELAY 秒向平台
  核对一次（见 `_recheck_soon`）；
- 页面开着会话、最新一条自己发的还没被读时，隔一阵调一次 `fetch`（间隔在页面上控制）。

订单：新存进来的消息里带订单号的（交易卡片之类，见 xianyu_core/im.py 的 `_order_ref`），
交给 `on_order`，`xym serve` 里是 app/orders.py 的 `OrderFeed`，在后台把订单记进本地库。
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import httpx
import websockets

from app.accounts import Accounts
from app.db import Database, Row
from app.locks import KeyedLocks
from app.login import same_login
from xianyu_core.credential import Credential
from xianyu_core.errors import (
    AuthRequiredError,
    CircuitOpenError,
    ImRejectedError,
    InvalidInput,
    RiskControlError,
    XianyuError,
)
from xianyu_core.im import (
    NEWEST_CURSOR,
    PERSON_CONTENT_TYPES,
    PERSON_NOTICE,
    SEND_API,
    SYSTEM_USER_ID,
    USER_SESSION_TYPES,
    AccessToken,
    ChatImage,
    ChatMessage,
    Conversation,
    ImClient,
    ImConnection,
    ImEvent,
    ImStatus,
    MessageRead,
    fetch_access_token,
    fetch_peer_nick,
)

log = logging.getLogger(__name__)

CONVERSATION_PAGE = 50  # 会话列表每页几个，实测 50 可以
MAX_CONVERSATION_PAGES = 10
MESSAGE_PAGE = 20  # 历史消息每页几条，和网页版一样
MAX_NEWEST_PAGES = 5  # 补拉最新消息时最多往前翻几页去和本地接上
BACKFILL_CONVERSATIONS = 20  # 每次连上最多补拉几个会话
NAME_LOOKUPS = 20  # 每次连上最多向平台查几个对方昵称（别的等页面上点开时再查）
REQUEST_INTERVAL = 0.5  # 补拉时连续请求之间停几秒
WATCH_INTERVAL = 30.0  # 隔多久看一次有没有要连的账号
RETRY_AFTER = 60.0  # 意外停下的，或者风控解除了的，至少隔这么久再连
SUBSCRIBER_QUEUE = 100
CLOSING = {"type": "closing"}  # 服务要退出了，订阅到此结束
IMAGE_CONTENT_TYPE = 2  # 消息的内层内容类型：图片
MAX_TEXT = 500  # 一条消息最多几个字。平台的上限没查到，这是自己定的，防止误贴一大段
READ_WINDOW = 50  # 核对对方读没读时只管会话最新的这么多条（页面打开会话时显示的条数）
RECHECK_DELAY = 2.0  # 对方有动静以后等几秒再向平台核对：回执常常是连着来的，等它们到齐
RECHECK_INTERVAL = 30.0  # 同一个会话两次核对至少隔多久

# 不知道对方昵称的，用对方最近一条本人发的消息里的昵称补上（见 ChatMessage.sender_name）
_CONVERSATION_SELECT = """
SELECT c.account_id, c.cid, c.peer_id,
       COALESCE(NULLIF(c.peer_name, ''), (
           SELECT sender_name FROM messages
           WHERE account_id = c.account_id AND cid = c.cid AND sender_id = c.peer_id
                 AND sender_name != ''
           ORDER BY sent_at DESC NULLS LAST LIMIT 1
       ), '') AS peer_name,
       c.peer_type, c.biz_type, c.item_id, c.item_title,
       c.item_pic, c.order_id, c.unread, c.updated_at, c.fetched_at, c.older_more,
       c.first_seen_at,
       COALESCE(m.text, '') AS last_text, COALESCE(m.sender_id, '') AS last_sender_id,
       m.sent_at AS last_sent_at
FROM conversations c
LEFT JOIN LATERAL (
    SELECT text, sender_id, sent_at FROM messages
    WHERE account_id = c.account_id AND cid = c.cid
    ORDER BY sent_at DESC NULLS LAST, message_id DESC LIMIT 1
) m ON true
"""


class ImOfflineError(RuntimeError):
    """即时消息没连上，没法向平台拉消息。"""


class ImBusyError(RuntimeError):
    """别的进程（另一个 xym serve）正在连这个账号的即时消息，这里不连。"""


class ImLock:
    """一个账号的即时消息只让一个进程连：`<账号目录>/<unb>.im.lock` 上的文件锁（flock）。

    进程退出（包括被杀掉）时系统自动放开，不会留下死锁。锁住以后文件里写上进程号，给没抢到的一边看。
    文件用完也不删：删了以后，别的进程可能锁在已经删掉的那个文件上，两边就都以为自己抢到了。
    """

    def __init__(self, path: Path):
        self.path = path
        self._file: IO[str] | None = None

    @property
    def held(self) -> bool:
        return self._file is not None

    def acquire(self) -> bool:
        """抢锁，抢到（或者本来就是自己的）返回 True，别的进程拿着返回 False。不等。"""
        if self._file:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        file = self.path.open("a+", encoding="utf-8")  # 先不清空，抢到了再写
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            file.close()
            return False
        file.seek(0)
        file.truncate()
        file.write(str(os.getpid()))
        file.flush()
        self._file = file
        return True

    def holder(self) -> str:
        """拿着锁的进程号，读不到是空字符串。"""
        try:
            return self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def release(self) -> None:
        if self._file:
            fcntl.flock(self._file, fcntl.LOCK_UN)
            self._file.close()
            self._file = None


@dataclass
class ConversationRecord:
    account_id: str
    cid: str
    peer_id: str
    peer_name: str
    peer_type: str
    biz_type: str
    item_id: str
    item_title: str
    item_pic: str
    order_id: str
    unread: int
    updated_at: float | None
    fetched_at: float | None
    older_more: bool | None  # 平台上还有没有更早的消息，没往前翻过是 None
    first_seen_at: float
    last_text: str
    last_sender_id: str
    last_sent_at: float | None
    stale: bool  # 平台上有本地还没拉的消息，点开时要补拉

    @classmethod
    def from_row(cls, row: Row) -> ConversationRecord:
        fetched_at = row["fetched_at"]
        return cls(**row, stale=fetched_at is None or (row["updated_at"] or 0) > fetched_at)


@dataclass
class MessageRecord:
    account_id: str
    message_id: str
    cid: str
    sender_id: str
    sender_name: str
    sent_at: float | None
    content_type: int | None
    text: str
    item_id: str
    received_at: float
    mine: bool  # 是不是这个账号自己发的
    images: list[ChatImage]  # 图片消息里的图，别的类型是空的
    # 自己发的消息对方读了没有；对方发的、或者平台没说的是 None
    read: bool | None

    @classmethod
    def from_row(cls, row: Row) -> MessageRecord:
        data = dict(row)
        raw = data.pop("raw")
        unread_count = data.pop("unread_count")
        mine = data["sender_id"] == data["account_id"]
        images = _stored_images(raw) if data["content_type"] == IMAGE_CONTENT_TYPE else []
        read = unread_count == 0 if mine and unread_count is not None else None
        return cls(**data, mine=mine, images=images, read=read)


def _stored_images(raw: str) -> list[ChatImage]:
    """从存下来的原始数据里重新解析出图（推送和历史消息两种格式都行）。"""
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    message = ChatMessage.from_history(data) or ChatMessage.parse(data)
    return message.images if message else []


class MessageStore:
    def __init__(self, db: Database):
        self._db = db

    # ---- 查询 ----

    def conversations(self, account_id: str) -> list[ConversationRecord]:
        """最近有动静的在前。和网页版一样不给 visible 是 false 的（在 App 里删掉的会话）。"""
        rows = self._db.execute(
            _CONVERSATION_SELECT + " WHERE c.account_id = %s AND c.visible"
            " ORDER BY COALESCE(c.updated_at, c.first_seen_at) DESC, c.cid",
            (account_id,),
        )
        return [ConversationRecord.from_row(r) for r in rows]

    def conversation(self, account_id: str, cid: str) -> ConversationRecord | None:
        row = self._db.execute(
            _CONVERSATION_SELECT + " WHERE c.account_id = %s AND c.cid = %s", (account_id, cid)
        ).fetchone()
        return ConversationRecord.from_row(row) if row else None

    def messages(
        self, account_id: str, cid: str, *, limit: int = 50
    ) -> tuple[list[MessageRecord], bool]:
        """一个会话最新的 `limit` 条消息（按时间正序），和本地还有没有更早的。"""
        rows = self._db.execute(
            "SELECT account_id, message_id, cid, sender_id, sender_name, sent_at, content_type,"
            " text, item_id, received_at, raw, unread_count FROM messages"
            " WHERE account_id = %s AND cid = %s"
            " ORDER BY sent_at DESC NULLS LAST, message_id DESC LIMIT %s",
            (account_id, cid, limit + 1),
        ).fetchall()
        records = [MessageRecord.from_row(r) for r in rows[:limit]]
        return records[::-1], len(rows) > limit

    def message(self, account_id: str, message_id: str) -> MessageRecord | None:
        row = self._db.execute(
            "SELECT account_id, message_id, cid, sender_id, sender_name, sent_at, content_type,"
            " text, item_id, received_at, raw, unread_count FROM messages"
            " WHERE account_id = %s AND message_id = %s",
            (account_id, message_id),
        ).fetchone()
        return MessageRecord.from_row(row) if row else None

    def stale(self, account_id: str, cids: list[str]) -> list[str]:
        """`cids` 里本地没跟上平台的会话，保持传进来的顺序。"""
        stale = {
            row["cid"]
            for row in self._db.execute(
                "SELECT cid FROM conversations WHERE account_id = %s"
                " AND (fetched_at IS NULL OR COALESCE(updated_at, 0) > fetched_at)",
                (account_id,),
            )
        }
        return [cid for cid in cids if cid in stale]

    def nameless(self, account_id: str, cids: list[str]) -> list[str]:
        """`cids` 里还不知道对方昵称、也没向平台查过的会话，保持传进来的顺序。

        对方本人发过消息的不算：昵称从消息里来。
        """
        rows = self._db.execute(
            """
            SELECT c.cid FROM conversations c
            WHERE c.account_id = %s AND c.peer_name = '' AND c.named_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM messages m
                  WHERE m.account_id = c.account_id AND m.cid = c.cid AND m.sender_id = c.peer_id
                        AND m.sender_name != '')
            """,
            (account_id,),
        )
        nameless = {row["cid"] for row in rows}
        return [cid for cid in cids if cid in nameless]

    def older(self, account_id: str, cid: str) -> tuple[int | None, bool | None]:
        """往前翻历史消息的 (游标, 平台上还有没有更早的)。"""
        row = self._db.execute(
            "SELECT older_cursor, older_more FROM conversations WHERE account_id = %s AND cid = %s",
            (account_id, cid),
        ).fetchone()
        if row is None or row["older_more"] is None:
            return None, None
        return row["older_cursor"], bool(row["older_more"])

    def newest_message_id(self, account_id: str, cid: str) -> str | None:
        row = self._db.execute(
            "SELECT message_id FROM messages WHERE account_id = %s AND cid = %s"
            " ORDER BY sent_at DESC NULLS LAST, message_id DESC LIMIT 1",
            (account_id, cid),
        ).fetchone()
        return row["message_id"] if row else None

    def oldest_sent_at(self, account_id: str, cid: str) -> float | None:
        row = self._db.execute(
            "SELECT MIN(sent_at) AS sent_at FROM messages WHERE account_id = %s AND cid = %s",
            (account_id, cid),
        ).fetchone()
        return row["sent_at"]

    def awaiting_read_since(
        self, account_id: str, cid: str, *, window: int = READ_WINDOW
    ) -> float | None:
        """会话最新的 `window` 条消息里，自己发的、对方还没读（或者不知道读没读）的最早一条的
        发送时间；都读了是 None。"""
        row = self._db.execute(
            """
            SELECT MIN(sent_at) AS sent_at FROM (
                SELECT sender_id, sent_at, unread_count FROM messages
                WHERE account_id = %s AND cid = %s
                ORDER BY sent_at DESC NULLS LAST, message_id DESC LIMIT %s
            ) newest
            WHERE sender_id = %s AND (unread_count IS NULL OR unread_count > 0)
            """,
            (account_id, cid, window, account_id),
        ).fetchone()
        return row["sent_at"]

    def order_refs(self, account_id: str) -> list[tuple[str, str]]:
        """本地存的消息里出现过的订单，每笔一条 (订单号, 当前账号的角色)，最近有动静的在前。

        一笔订单有好几张卡片，角色取看得出来的那张；会话列表里记的订单号（看不出角色）也算上。
        """
        rows = self._db.execute(
            "SELECT raw FROM messages WHERE account_id = %s"
            " AND COALESCE(content_type, 0) NOT IN (1, 2)"  # 文字、图片消息不带订单号
            " ORDER BY sent_at DESC NULLS LAST",
            (account_id,),
        )
        refs: dict[str, str] = {}
        for row in rows:
            try:
                data = json.loads(row["raw"])
            except ValueError:
                continue
            message = ChatMessage.from_history(data) or ChatMessage.parse(data)
            if message is None or not message.order_id:
                continue
            if not refs.get(message.order_id):
                refs[message.order_id] = message.order_role
        for row in self._db.execute(
            "SELECT order_id FROM conversations WHERE account_id = %s AND order_id != ''"
            " ORDER BY updated_at DESC NULLS LAST",
            (account_id,),
        ):
            refs.setdefault(row["order_id"], "")
        return list(refs.items())

    # ---- 写入 ----

    def save_conversations(
        self, account_id: str, conversations: list[Conversation], now: float | None = None
    ) -> None:
        """会话列表写进本地库。未读数以平台为准；补拉进度（fetched_at、older_*）不动。

        对方昵称：没向平台查过的，跟着会话列表走（最后一条是对方本人发的才有，不然是空的，
        显示时再从消息里找）；查过的，会话列表里有新的才换。
        """
        now = time.time() if now is None else now
        with self._db.transaction():
            for conv in conversations:
                self._db.execute(
                    """
                    INSERT INTO conversations (account_id, cid, peer_id, peer_name, peer_type,
                                               biz_type, item_id, item_title, item_pic, order_id,
                                               unread, visible, muted, updated_at, first_seen_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (account_id, cid) DO UPDATE SET
                        peer_id = COALESCE(NULLIF(excluded.peer_id, ''), conversations.peer_id),
                        peer_name = CASE WHEN conversations.named_at IS NULL
                                         THEN excluded.peer_name
                                         ELSE COALESCE(NULLIF(excluded.peer_name, ''),
                                                       conversations.peer_name) END,
                        peer_type = COALESCE(NULLIF(excluded.peer_type, ''),
                                             conversations.peer_type),
                        biz_type = COALESCE(NULLIF(excluded.biz_type, ''), conversations.biz_type),
                        item_id = COALESCE(NULLIF(excluded.item_id, ''), conversations.item_id),
                        item_title = COALESCE(NULLIF(excluded.item_title, ''),
                                              conversations.item_title),
                        item_pic = COALESCE(NULLIF(excluded.item_pic, ''), conversations.item_pic),
                        order_id = COALESCE(NULLIF(excluded.order_id, ''), conversations.order_id),
                        unread = excluded.unread,
                        visible = excluded.visible,
                        muted = excluded.muted,
                        updated_at = CASE
                            WHEN conversations.updated_at IS NULL
                                 OR excluded.updated_at > conversations.updated_at
                            THEN excluded.updated_at ELSE conversations.updated_at END
                    """,
                    (
                        account_id,
                        conv.cid,
                        conv.peer_id,
                        conv.peer_name,
                        conv.peer_type,
                        conv.biz_type,
                        conv.item_id,
                        conv.item_title,
                        conv.item_pic,
                        conv.order_id,
                        conv.unread,
                        conv.visible,
                        conv.muted,
                        conv.updated_at,
                        now,
                    ),
                )

    def save_messages(
        self, account_id: str, messages: list[ChatMessage], now: float | None = None
    ) -> list[ChatMessage]:
        """存消息，已经有的跳过。返回新存的。"""
        now = time.time() if now is None else now
        with self._db.transaction():
            return [m for m in messages if self._insert(account_id, m, now)]

    def add_live(self, account_id: str, message: ChatMessage, now: float | None = None) -> bool:
        """存一条实时推下来的消息，更新会话的时间和未读数。本地没有这个会话就先建一个。

        补拉进度原来跟上了的，收到推送以后仍然算跟上（连着的时候推送不会漏）。有新消息的会话
        重新显示（在 App 里删掉的会话，来了新消息也会再出现，下次会话列表会校正）。
        """
        now = time.time() if now is None else now
        mine = message.sender_id == account_id
        named = not mine and message.sender_name != ""
        at = message.sent_at or now
        with self._db.transaction():
            if not self._insert(account_id, message, now):
                return False
            self._db.execute(
                "INSERT INTO conversations"
                " (account_id, cid, peer_id, peer_name, biz_type, item_id, updated_at,"
                "  first_seen_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (
                    account_id,
                    message.cid,
                    "" if mine else message.sender_id,
                    message.sender_name if named else "",
                    message.session_type or ("1" if message.item_id else ""),
                    message.item_id,
                    at,
                    now,
                ),
            )
            self._db.execute(
                """
                UPDATE conversations SET
                    fetched_at = CASE WHEN fetched_at >= COALESCE(updated_at, 0)
                                      THEN GREATEST(fetched_at, %s) ELSE fetched_at END,
                    updated_at = GREATEST(COALESCE(updated_at, 0), %s),
                    unread = CASE WHEN %s THEN 0 ELSE unread + 1 END,
                    visible = true
                WHERE account_id = %s AND cid = %s
                """,
                (at, at, mine, account_id, message.cid),
            )
        return True

    def set_unread_counts(self, account_id: str, counts: Mapping[str, int]) -> set[str]:
        """记下平台说的每条消息还有几个接收方没读（消息 ID → 个数）。本地没有的消息跳过。

        只往小了改：读了就不会变回没读，晚到的旧数据不覆盖新的。返回有消息变了的会话。
        """
        changed: set[str] = set()
        with self._db.transaction():
            for message_id, count in counts.items():
                row = self._db.execute(
                    "UPDATE messages SET unread_count = %s"
                    " WHERE account_id = %s AND message_id = %s"
                    " AND (unread_count IS NULL OR unread_count > %s) RETURNING cid",
                    (count, account_id, message_id, count),
                ).fetchone()
                if row:
                    changed.add(row["cid"])
        return changed

    def mark_fetched(self, account_id: str, cid: str, now: float | None = None) -> None:
        """最新消息补拉完了：本地跟上了平台。"""
        now = time.time() if now is None else now
        with self._db.transaction():
            self._db.execute(
                "UPDATE conversations SET fetched_at = COALESCE(updated_at, %s)"
                " WHERE account_id = %s AND cid = %s",
                (now, account_id, cid),
            )

    def remove_non_user(self) -> int:
        """删掉不是和人聊天的会话（活动推广、通知号、客服机器人之类）和它们的消息，返回删了几个会话。

        会话类型还不知道的（推送先建出来的会话）留着，等会话列表补上类型。
        """
        types = sorted(USER_SESSION_TYPES)
        marks = ", ".join(["%s"] * len(types))
        with self._db.transaction():
            rows = self._db.execute(
                "SELECT account_id, cid FROM conversations"
                f" WHERE (biz_type != '' AND biz_type NOT IN ({marks})) OR peer_id = %s",
                (*types, SYSTEM_USER_ID),
            ).fetchall()
            for row in rows:
                key = (row["account_id"], row["cid"])
                for table in ("messages", "conversations"):
                    self._db.execute(f"DELETE FROM {table} WHERE account_id = %s AND cid = %s", key)
        return len(rows)

    def forget_unsure_names(self) -> int:
        """以前存的消息，sender_name 直接取的提醒标题，交易卡片、自动回复的标题不是昵称
        （"交易消息"、"你有一条新消息"），清掉。返回清了几条，清过一次以后是 0。"""
        types = sorted(PERSON_CONTENT_TYPES)
        marks = ", ".join(["%s"] * len(types))
        with self._db.transaction():
            cursor = self._db.execute(
                f"""
                UPDATE messages SET sender_name = ''
                WHERE sender_name != '' AND (
                    content_type IS NULL OR content_type NOT IN ({marks})
                    OR COALESCE(
                        raw::json #>> '{{message,extension,reminderNotice}}',
                        raw::json #>> '{{1,10,reminderNotice}}', '') != %s)
                """,
                (*types, PERSON_NOTICE),
            )
        return cursor.rowcount

    def set_peer_name(self, account_id: str, cid: str, name: str, now: float | None = None) -> None:
        """记下向平台查到的对方昵称。查不到（空字符串）也记下查过了，不再反复查。"""
        now = time.time() if now is None else now
        with self._db.transaction():
            self._db.execute(
                "UPDATE conversations SET peer_name = COALESCE(NULLIF(%s, ''), peer_name),"
                " named_at = %s WHERE account_id = %s AND cid = %s",
                (name, now, account_id, cid),
            )

    def clear_unread(self, account_id: str, cid: str) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE conversations SET unread = 0 WHERE account_id = %s AND cid = %s",
                (account_id, cid),
            )

    def set_older(self, account_id: str, cid: str, cursor: int | None, more: bool) -> None:
        with self._db.transaction():
            self._db.execute(
                "UPDATE conversations SET older_cursor = %s, older_more = %s"
                " WHERE account_id = %s AND cid = %s",
                (cursor, more, account_id, cid),
            )

    def _insert(self, account_id: str, m: ChatMessage, now: float) -> bool:
        cursor = self._db.execute(
            "INSERT INTO messages (account_id, message_id, cid, sender_id, sender_name,"
            " sent_at, content_type, text, item_id, raw, received_at, unread_count)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (
                account_id,
                m.message_id,
                m.cid,
                m.sender_id,
                m.sender_name,
                m.sent_at,
                m.content_type,
                m.text,
                m.item_id,
                json.dumps(m.raw, ensure_ascii=False, default=str),
                now,
                m.unread_count,
            ),
        )
        return cursor.rowcount > 0


# ---------- 长期在线 ----------


@dataclass
class _Line:
    """一个账号的即时消息。"""

    client: ImClient
    task: asyncio.Task[None] | None = None
    error: Exception | None = None  # 为什么停下的
    ended_at: float | None = None
    credential: Credential | None = None  # 停下时的凭证，换了登录就再连


def _needs(error: Exception | None) -> str | None:
    """停下以后要人做什么：login 重新登录；unblock 完成验证后解除熔断；reconnect 手动重新连接；
    elsewhere 别的 xym serve 在连，关掉它（这边会自动接上）。"""
    if isinstance(error, ImBusyError):
        return "elsewhere"
    if isinstance(error, AuthRequiredError):
        return "login"
    if isinstance(error, RiskControlError | CircuitOpenError):
        return "unblock"
    if isinstance(error, ImRejectedError):
        return "reconnect"
    return None


class MessageHub:
    """`xym serve` 里所有账号的即时消息。

    `start()` 以后每隔 `watch_interval` 秒看一遍账号：没连的连上；停下了的，条件变了再连——
    换了登录（重新扫码、导入、免密续期）、熔断解除了、意外停下的过了 RETRY_AFTER。
    被踢太多次、连接数超限的只等换登录或者手动重新连接，免得和网页版抢连接。

    连之前先抢这个账号的 `ImLock`，抢到了一直拿着，`aclose()` 时才放开；没抢到（另一个 xym serve
    在连）就不连，每隔 `watch_interval` 秒再抢一次，那边退出了这边自动接上。

    取 accessToken 走账号的锁（`locks`），和别的平台请求串行。

    `on_order(账号, 订单号, 当前账号的角色)`：新存进本地库的消息里有订单号时调，一条消息调一次。
    """

    def __init__(
        self,
        store: MessageStore,
        accounts: Accounts,
        locks: Mapping[str, asyncio.Lock],
        *,
        connect: Callable[..., Awaitable[Any]] = websockets.connect,
        client_options: dict[str, Any] | None = None,
        watch_interval: float = WATCH_INTERVAL,
        request_interval: float = REQUEST_INTERVAL,
        recheck_delay: float = RECHECK_DELAY,
        recheck_interval: float = RECHECK_INTERVAL,
        on_order: Callable[[str, str, str], None] | None = None,
    ):
        self.store = store
        self._accounts = accounts
        self._locks = locks
        self._connect = connect
        self._client_options = client_options or {}
        self._watch_interval = watch_interval
        self._interval = request_interval
        self._recheck_delay = recheck_delay
        self._recheck_interval = recheck_interval
        self._rechecking: set[tuple[str, str]] = set()  # 等着核对的 (账号, 会话)
        self._rechecked: dict[tuple[str, str], float] = {}  # 上次核对的时间（monotonic）
        # 没处理的推送 (lwp, 条目类型)，每种只记一次日志
        self._seen_pushes: set[tuple[str, int | None]] = set()
        self._on_order = on_order
        self._lines: dict[str, _Line] = {}
        self._claims: dict[str, ImLock] = {}
        self._subscribers: defaultdict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._fetch_locks: KeyedLocks[tuple[str, str]] = KeyedLocks()
        self._send_locks: KeyedLocks[str] = KeyedLocks()
        self._name_locks: KeyedLocks[str] = KeyedLocks()
        self._background: set[asyncio.Task[Any]] = set()
        self._watcher: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing = False

    @property
    def running(self) -> bool:
        return self._watcher is not None

    async def start(self) -> None:
        if removed := self.store.remove_non_user():
            log.info("删掉了 %d 个不是和人聊天的会话（活动推广、通知号之类）", removed)
        if forgotten := self.store.forget_unsure_names():
            log.info("清掉了 %d 条消息里不是昵称的发送人名字", forgotten)
        self._watcher = asyncio.create_task(self._watch())

    async def aclose(self) -> None:
        tasks = [line.task for line in self._lines.values() if line.task]
        tasks += self._background
        if self._watcher:
            tasks.append(self._watcher)
            self._watcher = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for claim in self._claims.values():
            claim.release()

    # ---- 状态和订阅 ----

    def status(self, account_id: str) -> dict[str, Any]:
        """state：connecting / online / waiting（等着重连）/ stopped / off（没开即时消息）。"""
        line = self._lines.get(account_id)
        if not self.running:
            return {
                "state": "off",
                "since": None,
                "message": "即时消息只在 xym serve 里连",
                "needs": None,
            }
        if line is None:
            return {"state": "stopped", "since": None, "message": "还没连", "needs": None}
        status: ImStatus = line.client.status
        if status.state == "stopped" and line.task and not line.task.done():
            # 刚开的还没跑起来（或者在等旧连接关掉）
            status = ImStatus("connecting", status.since)
        busy = isinstance(line.error, ImBusyError) and status.state == "stopped"
        return {
            "state": status.state,
            "since": line.ended_at if busy else status.since,
            "message": str(line.error) if busy else status.message,
            "needs": _needs(line.error) if status.state == "stopped" else None,
        }

    @contextlib.contextmanager
    def subscribe(self, account_id: str) -> Iterator[asyncio.Queue[dict[str, Any]]]:
        """订阅这个账号的变化：{"type": ..., ...}，type 是 message、messages、conversations、
        status、orders 之一。

        收到以后重新读本地库就行。订阅的人读得太慢时多出来的事件直接丢掉。
        收到 CLOSING 就该结束了。
        """
        self._loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(SUBSCRIBER_QUEUE)
        if self._closing:
            queue.put_nowait(CLOSING)
        self._subscribers[account_id].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[account_id].discard(queue)

    def close_streams(self) -> None:
        """服务要退出了，让所有订阅结束。可以在信号处理函数、别的线程里调。"""
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._close_streams)

    def _close_streams(self) -> None:
        self._closing = True
        for queues in self._subscribers.values():
            for queue in queues:
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(CLOSING)

    def publish(self, account_id: str, event: dict[str, Any]) -> None:
        """别处的变化也从这里推给页面，比如交易消息记下了订单（{"type": "orders"}）。"""
        self._publish(account_id, event)

    def _publish(self, account_id: str, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(account_id, ())):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    def _publish_status(self, account_id: str) -> None:
        self._publish(account_id, {"type": "status", **self.status(account_id)})

    # ---- 连接 ----

    def restart(self, account_id: str) -> None:
        """手动重新连接：断开现有的（如果有），马上重连。"""
        self._require_running()
        if account_id not in self._accounts.ids():
            raise InvalidInput(f"找不到账号 {account_id}")
        self._start(account_id)

    async def stop(self, account_id: str) -> None:
        """移除账号时调：断开这个账号的连接，放开它的 ImLock。凭证文件删了以后不会再连。"""
        line = self._lines.pop(account_id, None)
        if line and line.task and not line.task.done():
            line.task.cancel()
            await asyncio.gather(line.task, return_exceptions=True)
        claim = self._claims.pop(account_id, None)
        if claim:
            claim.release()
        self._publish_status(account_id)

    def resume(self, account_id: str) -> None:
        """登录、解除熔断以后调：这个账号没在连的话马上连。"""
        if not self.running:
            return
        line = self._lines.get(account_id)
        if line is None or (line.task is not None and line.task.done()):
            self._start(account_id)

    async def _watch(self) -> None:
        while True:
            try:
                for account_id in self._accounts.ids():
                    line = self._lines.get(account_id)
                    if line is None or self._may_restart(account_id, line):
                        self._start(account_id)
            except Exception:
                log.exception("检查即时消息连接出错")
            await asyncio.sleep(self._watch_interval)

    def _may_restart(self, account_id: str, line: _Line) -> bool:
        if line.task is None or not line.task.done() or line.ended_at is None:
            return False
        if isinstance(line.error, ImBusyError):
            return self._claim(account_id)  # 只是抢一下文件锁，不发请求
        waited = time.time() - line.ended_at
        try:
            current = self._accounts.load(account_id)
        except (OSError, ValueError):
            return False
        if line.credential and not same_login(current, line.credential):
            return True
        if isinstance(line.error, AuthRequiredError | ImRejectedError):
            return False
        if isinstance(line.error, RiskControlError | CircuitOpenError):
            guard = self._accounts.guard
            return guard is not None and guard.block(account_id) is None and waited >= RETRY_AFTER
        return waited >= RETRY_AFTER

    def _start(self, account_id: str) -> None:
        """开一条新的；原来那条还在跑就先停掉，等它关了新的再连。"""
        old = self._lines.get(account_id)
        previous = old.task if old and old.task and not old.task.done() else None
        if previous:
            previous.cancel()

        def changed(_status: ImStatus) -> None:
            if self._lines.get(account_id) is line:
                self._publish_status(account_id)

        line = _Line(client=self._client(account_id, changed))
        self._lines[account_id] = line
        line.task = asyncio.create_task(self._run(account_id, line, previous))

    def _claim(self, account_id: str) -> bool:
        """抢这个账号的 ImLock，抢到（或者本来就拿着）返回 True。"""
        claim = self._claims.get(account_id)
        if claim is None:
            claim = ImLock(self._accounts.root / f"{account_id}.im.lock")
            self._claims[account_id] = claim
        return claim.acquire()

    def _client(self, account_id: str, on_status: Callable[[ImStatus], None]) -> ImClient:
        device_id = self._accounts.device_id(account_id)

        async def fetch_token() -> AccessToken:
            async with self._locks[account_id]:
                async with self._accounts.mtop(account_id) as mtop:
                    return await fetch_access_token(mtop, device_id)

        return ImClient(
            device_id=device_id,
            fetch_token=fetch_token,
            load_cookies=lambda: self._accounts.load(account_id).cookies,
            connect=self._connect,
            on_status=on_status,
            **self._client_options,
        )

    async def _run(self, account_id: str, line: _Line, previous: asyncio.Task[None] | None) -> None:
        if previous:
            await asyncio.wait({previous})

        async def on_event(conn: ImConnection, event: ImEvent) -> None:
            await self._on_event(account_id, event)

        async def on_connected(conn: ImConnection) -> None:
            await self.backfill(account_id, conn)

        try:
            if not self._claim(account_id):
                pid = self._claims[account_id].holder()
                raise ImBusyError(
                    f"另一个 xym serve{f'（进程 {pid}）' if pid else ''}正在连这个账号，"
                    "这里先不连，那边退出以后自动接上"
                )
            await line.client.run(on_event, on_connected)
        except ImBusyError as exc:
            line.error = exc
            log.warning("账号 %s：%s", account_id, exc)
        except Exception as exc:
            line.error = exc
            log.warning("账号 %s 的即时消息停了：%s", account_id, exc)
        finally:
            line.ended_at = time.time()
            with contextlib.suppress(OSError, ValueError):
                line.credential = self._accounts.load(account_id)
            if self._lines.get(account_id) is line:
                self._publish_status(account_id)

    async def _on_event(self, account_id: str, event: ImEvent) -> None:
        if isinstance(event, MessageRead):
            changed = self.store.set_unread_counts(
                account_id, {event.message_id: event.unread_count}
            )
            # 记在日志里：这个推送有没有来、来的是什么，线上出了"已读不变"能从这里查
            log.info(
                "账号 %s 收到已读回执：会话 %s 的消息 %s 还有 %d 个接收方没读（%s）",
                account_id,
                event.cid,
                event.message_id,
                event.unread_count,
                "已更新" if changed else "本地没有这条，或者已经是读过的",
            )
            for cid in sorted(changed):
                self._publish(account_id, {"type": "messages", "cid": cid})
            # 对方在看这个会话：别的消息的回执可能没推、漏了，稍后核对一次
            for cid in sorted(changed | ({event.cid} - {""})):
                self._recheck_soon(account_id, cid)
            return
        if not isinstance(event, ChatMessage):
            if (event.lwp, event.object_type) not in self._seen_pushes:
                self._seen_pushes.add((event.lwp, event.object_type))
                data = event.data
                fields = sorted(data) if isinstance(data, dict) else type(data).__name__
                log.info(
                    "账号 %s 收到没处理的推送（这种只记这一次）：%s，条目类型 %s，字段 %s",
                    account_id,
                    event.lwp,
                    event.object_type,
                    fields,
                )
            return
        if event.session_type and event.session_type not in USER_SESSION_TYPES:
            log.debug(
                "跳过会话类型 %s 的消息 %s（不是和人的聊天）", event.session_type, event.message_id
            )
            return
        if self.store.add_live(account_id, event):
            self._publish(
                account_id, {"type": "message", "cid": event.cid, "message_id": event.message_id}
            )
            self._saved(account_id, [event])
            if event.sender_id != account_id:
                # 对方发来了消息，多半也看过了：自己还有没被读的，稍后向平台核对一次
                self._recheck_soon(account_id, event.cid)
            return
        log.debug("消息 %s 已经存过了（自己发的推回来、或者重复推送）", event.message_id)
        # 存过的这条再来一遍时带着的读没读照样记：只往"读了"改，旧的不会盖掉新的
        if event.unread_count is not None and self.store.set_unread_counts(
            account_id, {event.message_id: event.unread_count}
        ):
            self._publish(account_id, {"type": "messages", "cid": event.cid})

    def _recheck_soon(self, account_id: str, cid: str) -> None:
        """对方在这个会话里有动静了，稍后（RECHECK_DELAY 秒）在后台向平台核对一次读没读。

        到时候自己发的消息都被读了就不发请求。同一个会话等着的只有一个，两次核对至少隔
        RECHECK_INTERVAL 秒。
        """
        key = (account_id, cid)
        if key not in self._rechecking:
            self._rechecking.add(key)
            self._spawn(self._recheck(account_id, cid))

    async def _recheck(self, account_id: str, cid: str) -> None:
        key = (account_id, cid)
        wait = self._recheck_delay
        if key in self._rechecked:
            wait = max(wait, self._rechecked[key] + self._recheck_interval - time.monotonic())
        try:
            await asyncio.sleep(wait)
        finally:
            self._rechecking.discard(key)  # 从这以后再有动静，另排一次
        if self.store.awaiting_read_since(account_id, cid) is None:
            return
        now = time.monotonic()
        while self._rechecked:
            oldest = next(iter(self._rechecked))
            if (
                len(self._rechecked) < 4096
                and self._rechecked[oldest] > now - self._recheck_interval
            ):
                break
            del self._rechecked[oldest]
        self._rechecked.pop(key, None)
        self._rechecked[key] = now
        try:
            await self.fetch_newest(account_id, cid, self._online(account_id))
        except (ImOfflineError, XianyuError) as exc:
            log.debug("核对会话 %s 的消息读没读失败，下次再说：%s", cid, exc)

    def _store_page(self, account_id: str, messages: list[ChatMessage]) -> tuple[int, bool]:
        """从平台拉到的一页消息：新的存下来，本地已经有的更新对方读没读。
        返回 (新存了几条, 有没有消息的读没读变了)。"""
        new = self.store.save_messages(account_id, messages)
        self._saved(account_id, new)
        counts = {m.message_id: m.unread_count for m in messages if m.unread_count is not None}
        return len(new), bool(self.store.set_unread_counts(account_id, counts))

    def _saved(self, account_id: str, messages: list[ChatMessage]) -> None:
        """新存进本地库的消息里有订单号的，交给 on_order。"""
        if self._on_order is None:
            return
        for message in messages:
            if message.order_id:
                self._on_order(account_id, message.order_id, message.order_role)

    def _spawn(self, coro: Awaitable[Any]) -> None:
        """在后台跑，不耽误收推送；aclose() 时取消。"""
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _require_running(self) -> None:
        if not self.running:
            raise ImOfflineError("即时消息没有开，只在 xym serve 里连")

    def _online(self, account_id: str) -> ImConnection:
        self._require_running()
        line = self._lines.get(account_id)
        conn = line.client.connection if line else None
        if conn is None or conn.closed:
            if line and isinstance(line.error, ImBusyError):
                message = str(line.error)
            else:
                message = line.client.status.message if line else ""
            raise ImOfflineError(f"即时消息没连上{f'：{message}' if message else ''}")
        return conn

    # ---- 拉消息 ----

    async def backfill(self, account_id: str, conn: ImConnection) -> list[str]:
        """连上以后补拉：会话列表，和最近的会话里本地没跟上的消息。返回补拉了的会话。

        会话列表整个翻一遍（最多 MAX_CONVERSATION_PAGES 页，一页一个即时消息请求），顺便更新
        每个会话的未读数、对方昵称，和最后一条消息对方读没读。最近的会话里还不知道昵称的，
        在后台向平台查（见 lookup_names）。
        """
        listed: dict[str, Conversation] = {}
        cursor = NEWEST_CURSOR
        for n in range(MAX_CONVERSATION_PAGES):
            if n:
                await asyncio.sleep(self._interval)
            page = await conn.list_conversations(account_id, cursor, CONVERSATION_PAGE)
            listed.update((c.cid, c) for c in page.conversations if c.with_user)
            if not page.has_more or page.next_cursor is None:
                break
            cursor = page.next_cursor
        self.store.save_conversations(account_id, list(listed.values()))
        self._publish(account_id, {"type": "conversations"})
        # 每个会话的最后一条带着读没读：断线时漏掉的已读回执，最近的那条不用点开会话就能补上
        lasts = [c.last_message for c in listed.values() if c.last_message]
        counts = {m.message_id: m.unread_count for m in lasts if m.unread_count is not None}
        for cid in sorted(self.store.set_unread_counts(account_id, counts)):
            self._publish(account_id, {"type": "messages", "cid": cid})
            # 这个会话漏了回执：最后一条以外的也可能漏了，核对一次
            self._recheck_soon(account_id, cid)

        shown = [cid for cid, c in listed.items() if c.visible]  # 删掉的会话不补拉、不查昵称
        stale = self.store.stale(account_id, shown[:BACKFILL_CONVERSATIONS])
        for cid in stale:
            await asyncio.sleep(self._interval)
            await self.fetch_newest(account_id, cid, conn)
        nameless = self.store.nameless(account_id, shown)[:NAME_LOOKUPS]
        if nameless:
            self._spawn(self.lookup_names(account_id, nameless))
        return stale

    async def fetch(self, account_id: str, cid: str, *, older: bool = False) -> dict[str, Any]:
        """页面上用：拉一个会话最新的消息，或者往前翻一页。"""
        conn = self._online(account_id)
        if self.store.conversation(account_id, cid) is None:
            raise InvalidInput(f"本地没有会话 {cid}")
        if older:
            added = await self.fetch_older(account_id, cid, conn)
        else:
            added = await self.fetch_newest(account_id, cid, conn)
            if self.store.nameless(account_id, [cid]):
                await self.lookup_names(account_id, [cid])
        return {"added": added, "older_more": self.store.older(account_id, cid)[1]}

    async def mark_read(self, account_id: str, cid: str) -> int:
        """页面上看了这个会话：清掉平台上会话的红点（网页版点开会话时也是这样），本地未读数清零。

        要带会话里最新一条消息的 ID，本地没跟上平台就先补拉。没有未读的不发请求。
        返回清之前的未读数。
        """
        conversation = self.store.conversation(account_id, cid)
        if conversation is None:
            raise InvalidInput(f"本地没有会话 {cid}")
        if conversation.unread == 0:
            return 0
        conn = self._online(account_id)
        if conversation.stale:
            await self.fetch_newest(account_id, cid, conn)
        message_id = self.store.newest_message_id(account_id, cid)
        if message_id is None:  # 平台上一条消息也拉不到，没法清
            return 0
        await conn.clear_red_point(cid, message_id)
        self.store.clear_unread(account_id, cid)
        self._publish(account_id, {"type": "conversations"})
        return conversation.unread

    async def lookup_names(self, account_id: str, cids: list[str]) -> int:
        """向平台查这些会话里对方的昵称，一个会话一个 mtop 请求（网页版也是这样），
        走账号的锁、限流和熔断。

        查之前再看一眼还缺不缺（可能已经有了）。出错就先停下，下次再查。返回查了几个。
        """
        found = 0
        async with self._name_locks[account_id]:
            for cid in cids:
                conversation = self.store.conversation(account_id, cid)
                if conversation is None or not self.store.nameless(account_id, [cid]):
                    continue
                if found:
                    await asyncio.sleep(self._interval)
                try:
                    async with self._locks[account_id], self._accounts.mtop(account_id) as mtop:
                        name = await fetch_peer_nick(
                            mtop,
                            cid,
                            session_type=conversation.biz_type,
                            peer_type=conversation.peer_type,
                        )
                except (XianyuError, httpx.HTTPError) as exc:
                    log.warning("查会话 %s 对方的昵称失败，先停下：%s", cid, exc)
                    break
                self.store.set_peer_name(account_id, cid, name)
                found += 1
        if found:
            self._publish(account_id, {"type": "conversations"})
        return found

    async def fetch_newest(self, account_id: str, cid: str, conn: ImConnection) -> int:
        """从最新的往前拉，拉到本地已经有的消息（接上了）为止，最多 MAX_NEWEST_PAGES 页；
        本地还没有这个会话的消息时只拉一页。

        头一次拉、或者没接上（中间断了一截）时，往前翻的游标从这里接着往前，这样翻历史时能把
        断掉的一截补上。返回新存了几条。

        接上以后，自己发的消息里还有对方没读的（见 `MessageStore.awaiting_read_since`），接着翻到
        盖住最早的那条：平台给的是现在读没读，漏掉的已读回执靠这个补上，不只补第一页里的。
        """
        async with self._fetch_locks[account_id, cid]:
            _, older_more = self.store.older(account_id, cid)
            pages = MAX_NEWEST_PAGES if self.store.oldest_sent_at(account_id, cid) else 1
            awaiting = self.store.awaiting_read_since(account_id, cid)
            cursor, added, joined, read_changed = NEWEST_CURSOR, 0, False, False
            for n in range(pages):
                if n:
                    await asyncio.sleep(self._interval)
                page = await conn.list_messages(cid, cursor, MESSAGE_PAGE)
                new, changed = self._store_page(account_id, page.messages)
                added += new
                read_changed |= changed
                joined = joined or new < len(page.messages)
                more = page.has_more and page.next_cursor is not None
                times = [m.sent_at for m in page.messages if m.sent_at is not None]
                covered = awaiting is None or (bool(times) and min(times) <= awaiting)
                if not more or (joined and covered):
                    break
                cursor = page.next_cursor
            if older_more is None or not joined:
                self.store.set_older(account_id, cid, page.next_cursor if more else None, more)
            self.store.mark_fetched(account_id, cid)
        if added or read_changed:
            self._publish(account_id, {"type": "messages", "cid": cid})
        return added

    async def fetch_older(self, account_id: str, cid: str, conn: ImConnection) -> int:
        """往前翻一页历史消息，返回新存了几条（翻到本地已有的那一截时可能是 0）。"""
        async with self._fetch_locks[account_id, cid]:
            cursor, more = self.store.older(account_id, cid)
            if more is False:
                return 0
            if cursor is None:
                oldest = self.store.oldest_sent_at(account_id, cid)
                cursor = round(oldest * 1000) if oldest else NEWEST_CURSOR
            page = await conn.list_messages(cid, cursor, MESSAGE_PAGE)
            added, read_changed = self._store_page(account_id, page.messages)
            more = page.has_more and page.next_cursor is not None
            self.store.set_older(account_id, cid, page.next_cursor if more else None, more)
        if added or read_changed:
            self._publish(account_id, {"type": "messages", "cid": cid})
        return added

    # ---- 发消息 ----

    async def send(
        self,
        account_id: str,
        cid: str,
        text: str | ChatImage,
        *,
        expected_peer: str | None = None,
        expected_item: str | None = None,
    ) -> MessageRecord:
        """在商品会话里发一条文本或图片消息，存进本地库、通知页面，返回存下的这条。

        同一个账号的消息排队一条条发，发之前过限流和熔断。没等到平台的结果时抛
        ImSendUncertainError（消息可能已经发出去了），不自动重发。
        """
        if isinstance(text, str):
            text = text.strip()
            if not text:
                raise InvalidInput("消息不能是空的")
            if len(text) > MAX_TEXT:
                raise InvalidInput(f"一条消息最多 {MAX_TEXT} 个字，现在有 {len(text)} 个")
        conversation = self.store.conversation(account_id, cid)
        if conversation is None:
            raise InvalidInput(f"本地没有会话 {cid}")
        if conversation.biz_type != "1" or not conversation.peer_id:
            raise InvalidInput("只能回复商品会话")
        self._online(account_id)
        async with self._send_locks[account_id]:
            guard = self._accounts.guard
            if guard:
                await guard.acquire(account_id, SEND_API)
            conn = self._online(account_id)  # 排队、等限流的时候可能断了
            if expected_peer is not None:
                current = self.store.conversation(account_id, cid)
                if (
                    current is None
                    or current.peer_id != expected_peer
                    or current.item_id != expected_item
                    or current.biz_type != "1"
                    or conversation.peer_id != expected_peer
                ):
                    raise InvalidInput("会话与订单不符，请刷新后核对买家和商品")
            if isinstance(text, ChatImage):
                message = await conn.send_image(cid, text, me=account_id, peer=conversation.peer_id)
            else:
                message = await conn.send_text(cid, text, me=account_id, peer=conversation.peer_id)
        log.info("账号 %s 在会话 %s 发了一条消息 %s", account_id, cid, message.message_id)
        # 实测平台不会把这条推回发它的连接，所以用响应存库；万一推回来了，按消息 ID 去重只存一次
        await self._on_event(account_id, message)
        record = self.store.message(account_id, message.message_id)
        assert record is not None
        return record
