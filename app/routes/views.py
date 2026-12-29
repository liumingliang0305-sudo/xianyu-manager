from __future__ import annotations

from dataclasses import asdict
from typing import Any
from urllib.parse import urlsplit

from app.agent import AgentChat
from app.drafts import Draft
from app.feedback import Feedback
from app.pdd import PddGoods, PddImage
from app.prompt_templates import PromptTemplate
from app.source_parsers import parser_info
from app.sources import Source
from app.stash import StashedItem
from xianyu_core.errors import InvalidInput
from xianyu_core.guard import Block
from xianyu_core.item import yuan_to_cent
from xianyu_core.publish import strip_emoji


def _block(block: Block | None) -> dict[str, Any] | None:
    return asdict(block) if block else None


def _draft(draft: Draft) -> dict[str, Any]:
    """草稿给页面的样子：推荐卡片换成可选的属性列表。

    图片的 `url` 是闲鱼上的地址（传过或者编辑的商品原有的），还没传是 None。
    """
    category = draft.category or {}
    return {
        "id": draft.id,
        "description": draft.description,
        "price_cent": draft.price_cent,
        "orig_price_cent": draft.orig_price_cent,
        "post_mode": draft.post_mode,
        "post_price_cent": draft.post_price_cent,
        "post_keep": draft.can_keep_post(),
        "take_self": draft.take_self,
        "images": [
            {"sha": img.sha, "width": img.width, "height": img.height, "url": img.url}
            for img in draft.images
        ],
        "category": category.get("catName") or None,
        "properties": draft.properties(),
        "labels": draft.current_labels(),
        "unsupported": draft.unsupported(),
        "web_unsupported": draft.web_unsupported,
        "word_hits": [asdict(hit) for hit in draft.word_hits()],
        "platform_words": draft.platform_words(),
        "address": draft.address,
        "item_id": draft.item_id,
        "edit_item_id": draft.edit_item_id,
        "relist_item_id": draft.relist_item_id,
        "pdd_goods_id": draft.pdd_goods_id,
        "error": draft.error,
        "created_at": draft.created_at,
        "updated_at": draft.updated_at,
        "published_at": draft.published_at,
    }


def _pdd_goods(goods: PddGoods, *, detail: bool = False) -> dict[str, Any]:
    """拼多多货源给页面的样子。

    图片给拼多多 CDN 上的地址（页面直接显示），`saved` 是下载到本机没有，
    `sha` 是本机存的编号（建草稿挑图时用），没下载是 None。
    """
    body: dict[str, Any] = {
        "goods_id": goods.goods_id,
        "title": goods.title,
        "mall_name": goods.mall_name,
        "sales_tip": goods.sales_tip,
        "url": goods.url,
        "min_price_cent": goods.min_price_cent,
        "max_price_cent": goods.max_price_cent,
        "cover": goods.images[0].url if goods.images else "",
        "image_count": len(goods.images),
        "detail_count": len(goods.detail_images),
        "sku_count": len(goods.skus),
        "video_count": len(goods.videos),
        "missing_images": goods.missing(),
        "imported_at": goods.imported_at,
        "updated_at": goods.updated_at,
    }
    if not detail:
        return body

    def image(img: PddImage) -> dict[str, Any]:
        return {
            "url": img.url,
            "sha": img.sha,
            "width": img.width,
            "height": img.height,
            "saved": bool(img.sha),
        }

    return {
        **body,
        "min_normal_price_cent": goods.min_normal_price_cent,
        "max_normal_price_cent": goods.max_normal_price_cent,
        "images": [image(img) for img in goods.images],
        "detail_images": [image(img) for img in goods.detail_images],
        "videos": [asdict(video) for video in goods.videos],
        "skus": [
            {
                "sku_id": sku.sku_id,
                "name": sku.name,
                "specs": sku.specs,
                "price_cent": sku.price_cent,
                "normal_price_cent": sku.normal_price_cent,
                "quantity": sku.quantity,
                "on_sale": sku.on_sale,
                "thumb": sku.thumb.url if sku.thumb else "",
                "thumb_sha": sku.thumb.sha if sku.thumb else None,
            }
            for sku in goods.skus
        ],
        "properties": goods.properties,
    }


def _stashed(item: StashedItem) -> dict[str, Any]:
    return {**asdict(item), "url": item.url}


def _feedback(feedback: Feedback) -> dict[str, Any]:
    body = asdict(feedback)
    del body["user_id"]
    return body


def _source(source: Source, *, detail: bool = False) -> dict[str, Any]:
    cover = next((img for img in source.images if img.sha), None)
    body = {
        "source_id": source.source_id,
        "url": source.url,
        "title": source.title,
        "platform": source.platform,
        "host": urlsplit(source.url).hostname or "",
        "parser": source.parser,
        "parser_name": parser_info(source.parser).name,
        "author": source.author,
        "preview": source.content[:180],
        "content_length": len(source.content),
        "cover_sha": cover.sha if cover else None,
        "image_count": len(source.images),
        "missing_images": source.missing(),
        "imported_at": source.imported_at,
        "updated_at": source.updated_at,
    }
    if detail:
        body.update(content=source.content, images=[asdict(img) for img in source.images])
    return body


def _agent_chat(
    chat: AgentChat,
    goods: PddGoods | None,
    item: StashedItem | None,
    source: Source | None = None,
    template: PromptTemplate | None = None,
) -> dict[str, Any]:
    pdd_goods = stash_item = None
    if goods:
        pdd_goods = {
            "goods_id": goods.goods_id,
            "title": goods.title,
            "cover": goods.images[0].url if goods.images else "",
            "min_price_cent": goods.min_price_cent,
            "max_price_cent": goods.max_price_cent,
        }
    if item:
        stash_item = {
            "item_id": item.item_id,
            "title": item.title,
            "pic_url": item.pic_url,
            "price_cent": item.price_cent,
        }
    return {
        "id": chat.id,
        "title": chat.title,
        "pdd_goods_id": chat.pdd_goods_id,
        "pdd_goods": pdd_goods,
        "source_id": chat.source_id,
        "source": _source(source) if source else None,
        "stash_item_id": chat.stash_item_id,
        "stash_item": stash_item,
        "template_id": chat.template_id,
        "template": {
            "id": template.id,
            "name": template.name,
            "content_length": len(template.content),
        }
        if template
        else None,
        "created_at": chat.created_at,
        "updated_at": chat.updated_at,
    }


def _pdd_images(goods: PddGoods) -> dict[str, int]:
    total = len({img.url for img in goods.all_images()})
    return {"saved": total - goods.missing(), "total": total}


def _reply_text(text: str) -> str:
    """要放进草稿描述的回复：去掉 emoji 和首尾空白，不截断。"""
    text = strip_emoji(text).strip()
    if not text:
        raise InvalidInput("要放进草稿的文字是空的")
    return text


def _yuan_or_none(value: str | None) -> int | None:
    """价格：没填是 None（筛选里是不限），填了按元换算成分。"""
    return yuan_to_cent(value) if value and value.strip() else None
