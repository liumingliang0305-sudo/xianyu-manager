import base64
import json
from functools import partial

import httpx
import pytest
from fake_im import FakeIm
from fakes import UNB, add_user, png, sign_in
from fastapi.testclient import TestClient

from app.api import create_app
from xianyu_core.im import SEND_API, ImConnection

BASE = f"/api/accounts/{UNB}"
LIB = BASE + "/items/1001/delivery"
ORDER = "1000000001"
OTHER = "1000000002"


@pytest.fixture
def client(tmp_path, accounts, platform, database, monkeypatch):
    app = create_app(
        database_url=database.url,
        accounts_dir=accounts.root,
        images_dir=tmp_path / "images",
        transport=httpx.MockTransport(platform),
        web_dist=None,
        interval=0,
    )
    add_user(database.url, accounts=[UNB])
    with TestClient(app) as client:
        sign_in(client)
        platform.orders[ORDER] = platform.orders[OTHER] = dict(
            platform.orders["5002"], status="等待卖家发货"
        )
        for oid in (ORDER, OTHER):
            assert client.post(BASE + "/orders", json={"order": oid}).is_success
        database.execute(
            "INSERT INTO conversations(account_id,cid,peer_id,biz_type,item_id,first_seen_at)"
            " VALUES (%s,'777','7','1','1001',0)",
            (UNB,),
        )
        client.im = FakeIm()
        conn = client.portal.call(
            partial(
                ImConnection.open,
                cookies={"unb": UNB},
                token="tok",
                device_id="test",
                connect=client.im.connect,
                response_timeout=0.5,
            )
        )
        monkeypatch.setattr(app.state.messages, "_online", lambda account: conn)
        try:
            yield client
        finally:
            client.portal.call(conn.close)


def add(client, content="test-code-1234", kind="code"):
    return client.post(LIB, json={"kind": kind, "content": content})


def materials(client, oid=None):
    return client.get(LIB, params={"order_id": oid} if oid else {}).json()["materials"]


def send(client, mid, oid=ORDER, peer="7"):
    return client.post(f"{LIB}/{mid}/send", json={"order_id": oid, "peer_id": peer})


def test_single_use_per_order_and_per_code(client, database):
    assert add(client, "test-code-1234\n\n second-code-4444 ").json() == {"added": 2}
    assert add(client, "no-partial-insert\ntest-code-1234").status_code == 400
    first, second = materials(client)
    assert "test-code" not in str(first)
    assert "test-code" not in str(database.execute("SELECT * FROM delivery_materials").fetchall())
    assert send(client, first["id"]).is_success
    assert send(client, first["id"], OTHER).status_code == 400
    assert send(client, second["id"]).status_code == 400
    assert client.delete(f"{LIB}/{first['id']}").status_code == 400
    assert materials(client) == [second]
    assert materials(client, ORDER)[0]["sent"]
    assert client.app.state.orders.get(UNB, ORDER).delivery_status == "sent"
    assert send(client, second["id"], OTHER).is_success
    assert client.im.sends == 2
    model, receivers = client.im.last.requests(SEND_API)[0]["body"]
    assert receivers["actualReceivers"][0] == "7@goofish"
    assert (
        json.loads(base64.b64decode(model["content"]["custom"]["data"]))["text"]["text"]
        == "test-code-1234"
    )
    assert add(client).status_code == 400


def test_images_and_reusable_text(client, platform, tmp_path):
    assert client.post(LIB + "/images", content=b"bad").status_code == 400
    assert client.post(LIB + "/images", content=png()).is_success
    assert add(client, "请查收", "text").is_success
    image, text = materials(client)
    assert not platform.uploads
    data = client.get(f"{LIB}/{image['id']}/image").content
    assert data.startswith(b"\xff\xd8")
    for m in (image, text):
        assert send(client, m["id"]).is_success
        assert send(client, m["id"]).status_code == 400
        assert send(client, m["id"], OTHER).is_success
    assert len(platform.uploads) == 2
    assert data in platform.uploads[0]
    model, _ = client.im.last.requests(SEND_API)[0]["body"]
    assert model["content"]["custom"]["type"] == 2
    messages = client.get(BASE + "/conversations/777/messages").json()["messages"]
    assert messages[0]["images"] == [
        {"url": "https://img.example/up1.jpg", "width": 80, "height": 60}
    ]
    assert messages[-1]["text"] == "请查收"
    assert client.delete(f"{LIB}/{image['id']}").is_success
    assert not list((tmp_path / "images").glob("*.jpg"))


def test_rejected_releases_but_uncertain_keeps_code(client):
    add(client)
    mid = materials(client)[0]["id"]
    client.im.send_reply = "reject"
    assert send(client, mid).status_code == 502
    assert materials(client)[0]["created_at"] is None
    client.im.send_reply = "no_id"
    assert send(client, mid).status_code == 504
    assert not materials(client)
    [locked] = materials(client, ORDER)
    assert locked["created_at"] and not locked["sent"]
    assert client.app.state.orders.get(UNB, ORDER).delivery_status == "uncertain"
    assert send(client, mid, OTHER).status_code == 400
    assert client.im.sends == 2


def test_scope_relist_and_wrong_recipient(client, database, platform):
    add(client)
    mid = materials(client)[0]["id"]
    assert client.get(LIB.replace(f"/{UNB}/", "/999/")).status_code == 404
    assert client.get(LIB.replace("1001", "999")).status_code == 400
    client.post(BASE + "/items/sync")
    other = LIB.replace("1001", "1002")
    assert client.get(other).json()["materials"] == []
    assert client.delete(f"{other}/{mid}").status_code == 400
    database.execute(
        """INSERT INTO item_ops(account_id,item_id,action,detail,ok,created_at)
        VALUES (%s,'1002','relist','{"from_item":"1001"}',true,0)""",
        (UNB,),
    )
    assert client.get(other).json()["materials"] == materials(client)
    assert send(client, mid, peer="8").status_code == 400
    database.execute("UPDATE conversations SET peer_id='8'")
    assert send(client, mid).status_code == 400
    database.execute("UPDATE conversations SET peer_id='7'")
    platform.orders[ORDER]["status"] = "交易关闭"
    assert send(client, mid).status_code == 400
    assert client.im.sends == 0


@pytest.mark.parametrize(
    "change",
    [
        {"status": "已付款，退款中"},
        {"status": "已发货"},
        {"bought": True},
        {"item_id": "1002"},
    ],
)
def test_recheck_before_send(client, platform, change):
    add(client)
    mid = materials(client)[0]["id"]
    platform.orders[ORDER].update(change)
    assert send(client, mid).status_code == 400
    assert client.im.sends == 0
    assert materials(client)[0]["id"] == mid


def test_concurrent_orders_cannot_share_one_code(client):
    from concurrent.futures import ThreadPoolExecutor

    add(client)
    mid = materials(client)[0]["id"]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda oid: send(client, mid, oid).status_code, [ORDER, OTHER]))
    assert sorted(results) == [200, 400]
    assert client.im.sends == 1
    assert not materials(client)


def test_duplicate_images_and_shared_file_cleanup(client, tmp_path):
    for _ in range(2):
        assert client.post(LIB + "/images", content=png()).is_success
    first, second = materials(client)
    assert client.delete(f"{LIB}/{first['id']}").is_success
    assert client.get(f"{LIB}/{second['id']}/image").is_success
    assert client.delete(f"{LIB}/{second['id']}").is_success
    assert not list((tmp_path / "images").glob("*.jpg"))


def test_ambiguous_chat_is_not_guessed(client, database):
    database.execute(
        "INSERT INTO conversations(account_id,cid,peer_id,biz_type,item_id,first_seen_at)"
        " VALUES (%s,'778','7','1','1001',0)",
        (UNB,),
    )
    add(client)
    mid = materials(client)[0]["id"]
    assert send(client, mid).status_code == 400
    assert not client.im.sends
    database.execute("UPDATE conversations SET order_id=%s WHERE cid='778'", (ORDER,))
    assert send(client, mid).is_success
    assert client.im.last.requests(SEND_API)[0]["body"][0]["cid"] == "778@goofish"
