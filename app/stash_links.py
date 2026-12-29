"""识别闲鱼商品链接。只向已知短链站点发请求，商品详情仍由用户的浏览器插件读取。"""

import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

import httpx

from app.webpage import canonical_url, fetch, host_in, public_client
from xianyu_core.errors import InvalidInput

_LINK = re.compile(r"""https?://[^\s<>"'，。】]+""", re.I)
_SHORT_HOSTS = {"m.tb.cn", "s.tb.cn", "e.tb.cn"}


def _item_id(link: str) -> str | None:
    parts = urlsplit(canonical_url(link))
    if not host_in(parts.hostname, ("goofish.com", "2.taobao.com", "xianyu.taobao.com")):
        return None
    if parts.path.rstrip("/").split("/")[-1].lower() not in {
        "item",
        "item.htm",
        "item.html",
        "detail",
    }:
        return None
    params = parse_qs(parts.query)
    ids = [value for name in ("id", "itemId", "itemid") for value in params.get(name, [])]
    return ids[0] if len(ids) == 1 and re.fullmatch("[0-9]{1,32}", ids[0]) else None


async def resolve_item_link(text: str) -> str:
    match = _LINK.search(text)
    if not match:
        raise InvalidInput("请粘贴闲鱼商品链接")
    link = canonical_url(match[0])
    if item_id := _item_id(link):
        return item_id
    if urlsplit(link).hostname in _SHORT_HOSTS:

        def stop(url: str) -> bool:
            parts = urlsplit(url)
            return parts.hostname not in _SHORT_HOSTS or parts.scheme != "https"

        try:
            async with public_client() as client:
                page = await fetch(client, link, stop=stop, max_bytes=512 * 1024)
        except httpx.HTTPError as exc:
            raise InvalidInput("闲鱼短链接打不开，请复制商品页的完整链接") from exc
        if item_id := _item_id(page.url):
            return item_id
        # 有些短链把目标写在网页中，不执行其中的脚本。
        links = _LINK.findall(unescape(page.text()).replace(r"\/", "/"))
        ids = {item_id for url in links if (item_id := _item_id(url))}
        if len(ids) == 1:
            return ids.pop()
    raise InvalidInput("没认出闲鱼商品，请复制 www.goofish.com/item?id=… 格式的链接")
