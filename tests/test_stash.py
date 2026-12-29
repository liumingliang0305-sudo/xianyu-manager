import httpx
import pytest
from fakes import PASSWORD, UNB, add_user, png, sign_in
from fastapi.testclient import TestClient

from app.api import create_app
from app.stash import MAX_TAGS, StashedItem
from xianyu_core.guard import Guard

URL = "/api/search/stash"


@pytest.fixture
def client(tmp_path, accounts, platform, database_url):
    app = create_app(
        database_url=database_url,
        guard=Guard(),
        accounts_dir=accounts.root,
        images_dir=tmp_path / "images",
        transport=httpx.MockTransport(platform),
        interval=0,
        web_dist=None,
    )
    add_user(database_url, accounts=[UNB])
    with TestClient(app) as client:
        sign_in(client)
        yield client


def card(item_id="1001", **change):
    """搜索接口返回的一条（页面原样发回来），加上搜索词。"""
    body = {
        "item_id": item_id,
        "title": "九成新洗衣机 自提",
        "price_cent": 35800,
        "orig_price_cent": 99900,
        "pic_url": "http://img.alicdn.com/bao/uploaded/i4/1.heic",
        "area": "广东",
        "seller_nick": "外设小铺",
        "want_count": 7,
        "published_at": 1774544225.0,
        "free_ship": True,
        "tags": ["几乎全新", "累计降价13%"],
        "seller_tags": ["卖家信用极好"],
        "url": f"https://www.goofish.com/item?id={item_id}",
        "keyword": "洗衣机",
    }
    return {**body, **change}


def test_stash_list_and_remove_without_asking_xianyu(client, platform):
    sent = len(platform.calls)
    resp = client.post(URL, json=card())
    assert resp.status_code == 200
    body = resp.json()
    assert body["added"] is True
    assert body["item"]["keyword"] == "洗衣机"
    assert body["item"]["url"] == "https://www.goofish.com/item?id=1001"
    client.post(URL, json=card("1002", keyword="平板"))

    items = client.get(URL).json()["items"]
    assert [it["item_id"] for it in items] == ["1002", "1001"]  # 最近暂存的在前
    first = items[1]
    assert first["price_cent"] == 35800
    assert first["tags"] == ["几乎全新", "累计降价13%"]
    assert first["free_ship"] is True
    assert first["saved_at"] > 0
    # 别人商品的详情不从后台拉（pc.detail 一调就要滑块），这几项是空的
    assert (first["description"], first["images"], first["detail_at"]) == ("", [], None)

    assert client.delete(f"{URL}/1001").json() == {"removed": True}
    assert client.delete(f"{URL}/1001").json() == {"removed": False}  # 连点两下不报错
    assert [it["item_id"] for it in client.get(URL).json()["items"]] == ["1002"]
    assert len(platform.calls) == sent


def test_stash_again_updates_and_keeps_saved_time(client):
    first = client.post(URL, json=card()).json()["item"]
    again = client.post(URL, json=card(price_cent=30000, want_count=9, keyword="滚筒")).json()
    assert again["added"] is False
    assert again["item"]["price_cent"] == 30000
    assert again["item"]["want_count"] == 9
    assert again["item"]["keyword"] == "滚筒"
    assert again["item"]["saved_at"] == first["saved_at"]
    assert again["item"]["updated_at"] >= first["updated_at"]
    assert len(client.get(URL).json()["items"]) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"item_id": "abc"},
        {"item_id": ""},
        {"title": "  "},
        {"price_cent": -1},
        {"pic_url": "javascript:alert(1)"},
    ],
)
def test_bad_card_is_400(client, change):
    resp = client.post(URL, json=card(**change))
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid"
    assert client.get(URL).json()["items"] == []


def test_clean_trims_and_caps():
    item = StashedItem.clean(
        card(
            title="  洗衣机  ",
            orig_price_cent=0,
            want_count=None,
            published_at=None,
            tags=["", " 全新 ", *[f"t{i}" for i in range(40)]],
            free_ship="yes",
        )
    )
    assert item.title == "洗衣机"
    assert item.orig_price_cent is None
    assert item.want_count is None
    assert item.published_at is None
    assert item.tags[0] == "全新"
    assert len(item.tags) == MAX_TAGS
    assert item.free_ship is False


def test_stash_belongs_to_the_user(client, database_url):
    client.post(URL, json=card())
    add_user(database_url, username="other")
    resp = client.post("/api/auth/login", json={"username": "other", "password": PASSWORD})
    other = {"authorization": f"Bearer {resp.json()['access_token']}"}

    assert client.get(URL, headers=other).json()["items"] == []
    assert client.delete(f"{URL}/1001", headers=other).json() == {"removed": False}
    assert len(client.get(URL).json()["items"]) == 1


def test_stash_needs_sign_in(client):
    client.headers.pop("authorization", None)
    assert client.get(URL).status_code == 401
    assert client.post(URL, json=card()).status_code == 401


IMG = "img.alicdn.com/bao/uploaded/i4"


def item_do(item_id="1001", **change):
    """浏览器插件发来的 pc.detail itemDO（挑过字段）。

    结构照 2026-11-07 在商品页上实际拿到的，数值是编的。
    """
    body = {
        "itemId": int(item_id),
        "title": "九成新洗衣机 自提",
        "desc": "九成新洗衣机，自提优先\n功能完好，送原装配件",
        "soldPrice": "320",
        "originalPrice": "0",
        "wantCnt": 12,
        "browseCnt": 2275,
        "collectCnt": 30,
        "itemStatus": 0,
        "itemStatusStr": "在线",
        "gmtCreate": 1778761517000,
        "imageInfos": [
            {"url": f"http://{IMG}/1.jpg", "widthSize": 900, "heightSize": 1200},
            {"url": f"//{IMG}/2.jpg", "widthSize": 900, "heightSize": 1200},
            {"url": f"http://{IMG}/1.jpg"},
            {"url": "javascript:alert(1)"},
        ],
    }
    return {**body, **change}


def test_save_detail_from_extension_without_asking_xianyu(client, platform):
    client.post(URL, json=card())
    sent = len(platform.calls)
    resp = client.post(f"{URL}/1001/detail", json={"item": item_do()})
    assert resp.status_code == 200
    item = resp.json()
    assert item["description"] == "九成新洗衣机，自提优先\n功能完好，送原装配件"
    assert item["images"] == [f"http://{IMG}/1.jpg", f"https://{IMG}/2.jpg"]
    assert (item["browse_count"], item["collect_count"], item["want_count"]) == (2275, 30, 12)
    assert (item["status"], item["status_text"]) == (0, "在线")
    assert item["price_cent"] == 32000  # 详情里的售价比搜到时新
    assert item["orig_price_cent"] == 99900  # 详情里没有原价，留着搜到的
    assert item["detail_at"] > 0
    assert len(platform.calls) == sent

    listed = client.get(URL).json()["items"][0]
    assert listed["description"].startswith("九成新")
    # 再暂存一次（更新搜到的样子）不丢详情
    again = client.post(URL, json=card(keyword="滚筒")).json()["item"]
    assert again["description"] == listed["description"]
    assert again["detail_at"] == listed["detail_at"]


@pytest.mark.parametrize(
    "item",
    [
        item_do(itemId=1002),  # 不是这一件的详情
        item_do(soldPrice="abc"),
        item_do(wantCnt="很多"),
        {"title": "没有商品 ID"},
    ],
)
def test_bad_detail_is_400(client, item):
    client.post(URL, json=card())
    resp = client.post(f"{URL}/1001/detail", json={"item": item})
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid"
    assert client.get(URL).json()["items"][0]["detail_at"] is None


def test_detail_needs_a_stashed_item_of_this_user(client, database_url):
    resp = client.post(f"{URL}/1001/detail", json={"item": item_do()})
    assert resp.status_code == 404
    assert resp.json()["code"] == "stash_not_found"

    client.post(URL, json=card())
    add_user(database_url, username="other")
    token = client.post("/api/auth/login", json={"username": "other", "password": PASSWORD})
    other = {"authorization": f"Bearer {token.json()['access_token']}"}
    resp = client.post(f"{URL}/1001/detail", json={"item": item_do()}, headers=other)
    assert resp.json()["code"] == "stash_not_found"
    assert client.get(URL).json()["items"][0]["detail_at"] is None


LINK = "/api/search/link"
DRAFT = f"/api/accounts/{UNB}/search/stash/1001/draft"


def test_link_resolves_own_stash_only(client, database_url):
    card_url = "https://www.goofish.com/item?spm=abc&id=1001"
    body = {"text": f"【闲鱼】{card_url} 点击打开"}
    assert client.post(LINK, json=body).json() == {"item_id": "1001", "item": None}
    client.post(URL, json=card())
    assert client.post(LINK, json=body).json()["item"]["title"] == card()["title"]
    for bad in ("https://goofish.com.test/item?id=1001", "https://goofish.com/item?id=1&id=2"):
        assert client.post(LINK, json={"text": bad}).status_code == 400
    add_user(database_url, username="other", accounts=["43"])
    sign_in(client, username="other")
    assert client.post(LINK, json=body).json()["item"] is None
    assert client.post(DRAFT, json={"images": [card()["pic_url"]]}).status_code == 404


@pytest.fixture
def cdn(monkeypatch):
    from app import drafts, stash_links, webpage

    seen = []

    async def public_ip(url):
        return "1.2.3.4"

    def respond(request):
        seen.append(str(request.url))
        if request.url.host == "m.tb.cn":
            return httpx.Response(302, headers={"location": "https://www.goofish.com/item?id=1001"})
        if "redirect" in request.url.path:
            return httpx.Response(302, headers={"location": "https://untrusted.test/1.jpg"})
        assert request.url.host == "img.alicdn.com" and request.url.scheme == "https"
        data = png("blue", (40, 90)) if "2.jpg" in request.url.path else png()
        return httpx.Response(200, headers={"content-type": "image/png"}, content=data)

    def mock_client():
        return webpage.public_client(httpx.MockTransport(respond))

    monkeypatch.setattr(webpage, "public_url", public_ip)
    monkeypatch.setattr(drafts, "public_client", mock_client)
    monkeypatch.setattr(stash_links, "public_client", mock_client)
    return seen


def test_short_link_and_first_import_are_atomic(client, cdn):
    assert client.post(LINK, json={"text": "https://m.tb.cn/h.test"}).json()["item_id"] == "1001"
    assert cdn == ["https://m.tb.cn/h.test"]
    url = f"{URL}/1001/import"
    assert client.post(url, json={"item": item_do(itemId=1002)}).status_code == 400
    assert client.get(URL).json()["items"] == []
    item = client.post(url, json={"item": item_do()}).json()
    assert item["price_cent"] == 32000
    assert item["description"] == item_do()["desc"]
    assert len(item["images"]) == 2
    draft = client.post(DRAFT, json={"images": item["images"][::-1]}).json()
    assert [(i["width"], i["height"]) for i in draft["images"]] == [(40, 90), (80, 60)]
    assert draft["description"] == item["description"] and draft["price_cent"] == 32000


@pytest.mark.parametrize(("layout", "size"), [("square", (1200, 1200)), ("portrait", (960, 1200))])
def test_stash_cover_to_draft_without_plugin(client, cdn, platform, layout, size):
    item = client.post(URL, json=card()).json()["item"]
    draft = client.post(DRAFT, json={"images": [item["pic_url"]], "layout": layout}).json()
    assert draft["description"] == item["title"]
    assert draft["price_cent"] == item["price_cent"]
    assert not draft["item_id"] and not platform.published
    [image] = draft["images"]
    assert (image["width"], image["height"]) == size and image["url"] is None
    assert cdn == [f"https://{IMG}/1.heic_1200x1200.jpg"]
    client.delete(f"{URL}/1001")
    url = f"/api/accounts/{UNB}/drafts/{draft['id']}/images/{image['sha']}"
    assert client.get(url).content.startswith(b"\xff\xd8")


def test_stash_rejects_unselected_and_offsite_images_without_partial_draft(client, cdn, tmp_path):
    for bad in ["https://img.alicdn.com.evil.test/x.jpg", f"https://{IMG}/redirect.jpg"]:
        item = item_do(imageInfos=[{"url": f"https://{IMG}/1.jpg"}, {"url": bad}])
        saved = client.post(f"{URL}/1001/import", json={"item": item}).json()
        urls = saved["images"]
        for selection in [[urls[0], urls[0]], [f"https://{IMG}/other.jpg"], urls]:
            assert client.post(DRAFT, json={"images": selection}).status_code == 400
        assert not list((tmp_path / "images").iterdir())
    assert cdn == [f"https://{IMG}/1.jpg", f"https://{IMG}/1.jpg", f"https://{IMG}/redirect.jpg"]
    assert client.get(f"/api/accounts/{UNB}/drafts").json()["drafts"] == []
