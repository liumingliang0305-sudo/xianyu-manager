"""按商品备货。只有在卖家确认后才向订单对应的商品会话发送一条消息。"""

from __future__ import annotations

import base64
import hmac
import time
from dataclasses import dataclass, field
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from psycopg.errors import UniqueViolation

from app.accounts import Accounts
from app.db import Database, Row
from app.images import ImageStore, drop_unused, image_transaction, publish_images, stage_images
from app.messages import MAX_TEXT, ImOfflineError, MessageHub
from app.orders import OrderRecord, OrderService
from xianyu_core.errors import (
    CircuitOpenError,
    ImError,
    ImSendUncertainError,
    InvalidInput,
    RateLimitedError,
)
from xianyu_core.im import ChatImage
from xianyu_core.order import SOLD, TO_SHIP
from xianyu_core.publish import PublishApi


@dataclass
class Delivery:
    db: Database
    images: ImageStore
    key: bytes = field(repr=False)
    accounts: Accounts
    orders: OrderService
    hub: MessageHub

    def library(self, user: int, account: str, item: str) -> Library:
        if (
            not item
            or not self.db.execute(
                "SELECT 1 FROM items WHERE account_id=%s AND item_id=%s"
                " UNION SELECT 1 FROM orders WHERE account_id=%s AND item_id=%s AND side='sold'",
                (account, item, account, item),
            ).fetchone()
        ):
            raise InvalidInput("找不到这个商品，请先同步商品或卖出的订单")
        # 只有本系统成功重新上架的商品才沿用同一个库，不按标题猜测。
        row = self.db.execute(
            """
            WITH RECURSIVE chain(id) AS (
                SELECT %s::text
                UNION
                SELECT op.detail::jsonb->>'from_item' FROM item_ops op JOIN chain c
                  ON op.item_id=c.id AND op.account_id=%s AND op.ok AND op.action='relist'
            )
            SELECT id FROM chain WHERE NOT EXISTS (
              SELECT 1 FROM item_ops WHERE account_id=%s AND item_id=chain.id
                AND ok AND action='relist'
            )
            """,
            (item, account, account),
        ).fetchone()
        if not row or not row["id"]:
            raise InvalidInput("无法确认重新上架前的商品")
        return Library(self, user, account, item, row["id"])


@dataclass
class Library:
    service: Delivery
    user: int
    account: str
    item: str
    root: str

    @property
    def scope(self) -> tuple[int, str, str]:
        return self.user, self.account, self.root

    @property
    def db(self) -> Database:
        return self.service.db

    @property
    def cipher(self) -> Fernet:
        return Fernet(base64.urlsafe_b64encode(self.service.key))

    def list(self, order_id: str | None) -> dict[str, Any]:
        if order_id:
            self._order(order_id)
        rows = self.db.execute(
            """
            SELECT m.id, m.kind, m.preview, s.created_at, s.message_id IS NOT NULL AS sent
            FROM delivery_materials m LEFT JOIN delivery_sends s
              ON m.id=s.material_id AND (m.kind='code' OR s.order_id=%s)
            WHERE m.user_id=%s AND m.account_id=%s AND m.item_id=%s
              AND (s.order_id IS NULL OR s.order_id=%s)
            ORDER BY m.id
            """,
            (order_id, *self.scope, order_id),
        )
        return {"root": self.root, "materials": rows.fetchall()}

    def get(self, material_id: int) -> Row:
        row = self.db.execute(
            "SELECT * FROM delivery_materials WHERE user_id=%s AND account_id=%s"
            " AND item_id=%s AND id=%s",
            (*self.scope, material_id),
        ).fetchone()
        if not row:
            raise InvalidInput("找不到这条发货素材，请刷新")
        return row

    def add(self, kind: str, content: str) -> int:
        values = content.split("\n") if kind == "code" else [content]
        values = [v.strip() for v in values if v.strip()]
        if not values or len(values) > 200:
            raise InvalidInput("请填写内容，卡密每次最多导入 200 条")
        if any(len(v) > MAX_TEXT or "\x00" in v for v in values):
            raise InvalidInput(f"每条最多 {MAX_TEXT} 个字，不能含空字符")
        records = []
        for value in values:
            preview, secret, fingerprint = value, None, None
            if kind == "code":
                preview = "••••" + (value[-4:] if len(value) >= 8 else "")
                secret = self.cipher.encrypt(value.encode()).decode()
                fingerprint = hmac.digest(
                    self.service.key, b"delivery:" + value.encode(), "sha256"
                ).hex()
            records.append((*self.scope, kind, preview, secret, fingerprint))
        try:
            with self.db.transaction():
                self.db.executemany(
                    "INSERT INTO delivery_materials"
                    " (user_id,account_id,item_id,kind,preview,secret,fingerprint)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    records,
                )
        except UniqueViolation:
            raise InvalidInput("有重复或已用过的卡密，本次未导入，请去重后再试") from None
        return len(records)

    async def add_image(self, data: bytes) -> None:
        with stage_images(self.service.images) as staged:
            image = await staged.save_async(data)
            with image_transaction(self.db):
                self.db.execute(
                    "INSERT INTO delivery_materials"
                    " (user_id,account_id,item_id,kind,preview,sha,width,height)"
                    " VALUES (%s,%s,%s,'image',%s,%s,%s,%s)",
                    (
                        *self.scope,
                        f"{image.width} × {image.height}",
                        image.sha,
                        image.width,
                        image.height,
                    ),
                )
                publish_images(staged, self.service.images)

    def image(self, row: Row) -> bytes:
        if row["sha"]:
            try:
                return self.service.images.read(row["sha"])
            except FileNotFoundError:
                pass
        raise InvalidInput("找不到这张素材图片，请重新上传")

    def remove(self, material_id: int) -> None:
        with image_transaction(self.db):
            row = self.get(material_id)
            if (
                row["kind"] == "code"
                and self.db.execute(
                    "SELECT 1 FROM delivery_sends WHERE material_id=%s", (material_id,)
                ).fetchone()
            ):
                raise InvalidInput("这条卡密已经用于订单，不能删除")
            self.db.execute("DELETE FROM delivery_materials WHERE id=%s", (material_id,))
        if row["sha"]:
            drop_unused(self.db, self.service.images, [row["sha"]])

    def _order(self, order_id: str) -> OrderRecord:
        order = self.service.orders.get(self.account, order_id)
        if not order or order.side != SOLD or order.item_id != self.item:
            raise InvalidInput("找不到这个商品的卖出订单")
        return order

    def _conversation(self, order_id: str, peer_id: str) -> str:
        rows = self.db.execute(
            "SELECT cid, order_id FROM conversations WHERE account_id=%s AND visible"
            " AND peer_id=%s AND item_id=%s AND biz_type='1' AND order_id IN ('',%s)",
            (self.account, peer_id, self.item, order_id),
        ).fetchall()
        matches = [r for r in rows if r["order_id"] == order_id] or rows
        if len(matches) != 1:
            raise InvalidInput("无法确定买家的商品会话，请先在闲鱼确认聊天记录并同步消息")
        return matches[0]["cid"]

    def _reserve(self, row: Row, order_id: str, quantity: int) -> None:
        slot = None
        if row["kind"] == "code":
            used = self.db.execute(
                "SELECT count(*) AS n FROM delivery_sends WHERE account_id=%s"
                " AND order_id=%s AND code_slot IS NOT NULL",
                (self.account, order_id),
            ).fetchone()
            slot = used["n"] + 1
            if slot > quantity:
                raise InvalidInput("卡密数量已达到购买件数，请核对聊天记录")
        result = self.db.execute(
            "INSERT INTO delivery_sends (account_id,order_id,material_id,code_slot,created_at)"
            " VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (self.account, order_id, row["id"], slot, time.time()),
        )
        if not result.rowcount:
            raise InvalidInput("这条素材已发送或正在发送，请先核对聊天记录")

    async def send(self, order_id: str, material_id: int, peer_id: str) -> None:
        order = self._order(order_id)
        if (
            order.status != TO_SHIP
            or peer_id in ("", "0", self.account)
            or peer_id != order.peer_id
        ):
            raise InvalidInput("请刷新订单，确认买家和待发货状态")
        row = self.get(material_id)
        # 挡住旧页面重复点击，避免重复拉详情或上传图片。最终以数据库占位为准。
        if self.db.execute(
            "SELECT 1 FROM delivery_sends WHERE material_id=%s"
            " AND (code_slot IS NOT NULL OR order_id=%s)",
            (material_id, order_id),
        ).fetchone():
            raise InvalidInput("这条素材已发送或正在发送，请先核对聊天记录")
        detail = await self.service.orders.fetch_detail(self.account, order_id)
        if (
            detail.seller is not True
            or detail.status != TO_SHIP
            or detail.item_id != self.item
            or detail.peer_id != peer_id
            or str(detail.raw.get("orderId") or detail.order_id) != order_id
            or any(word in detail.status_title for word in ("退款", "关闭", "取消", "已发货"))
            or detail.quantity != order.quantity
        ):
            raise InvalidInput("闲鱼最新订单与待发货信息不符，已停止发送，请刷新核对")
        cid = self._conversation(order_id, peer_id)
        content: str | ChatImage = row["preview"]
        if row["kind"] == "image":
            data = self.image(row)
            async with self.service.accounts.mtop(self.account) as client:
                image = await PublishApi(client).upload(data, f"{row['sha'][:16]}.jpg")
            content = ChatImage(image.url, row["width"], row["height"])
        elif row["kind"] == "code":
            try:
                content = self.cipher.decrypt(row["secret"]).decode()
            except InvalidToken:
                raise InvalidInput("卡密解密失败，请检查发货密钥") from None

        # 占位必须在网络请求之前提交。只有明确没发出时释放，超时、进程退出都保留。
        self._reserve(row, order_id, detail.quantity)
        ref = (self.account, order_id, material_id)
        where = " WHERE account_id=%s AND order_id=%s AND material_id=%s"
        try:
            record = await self.service.hub.send(
                self.account, cid, content, expected_peer=peer_id, expected_item=self.item
            )
        except ImSendUncertainError:
            raise
        except (ImOfflineError, ImError, InvalidInput, RateLimitedError, CircuitOpenError):
            self.db.execute("DELETE FROM delivery_sends" + where, ref)
            raise
        self.db.execute(
            "UPDATE delivery_sends SET message_id=%s" + where, (record.message_id, *ref)
        )
