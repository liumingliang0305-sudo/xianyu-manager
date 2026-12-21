import time

import httpx
import pytest
from fakes import UNB, FakePlatform, FakeXianyu, add_user, sign_in
from fastapi.testclient import TestClient

from app.api import create_app
from xianyu_core.auth.qr_login import H5_TOKEN_API
from xianyu_core.credential import Credential, CredentialStoreError
from xianyu_core.guard import Guard

QUERY = "/newlogin/qrcode/query.do"


def route(login: FakeXianyu, platform: FakePlatform):
    """扫码登录的请求给 login，登录以后的 mtop 接口和免密续期给 platform。"""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "h5api.m.goofish.com":
            api = request.url.params["api"]
            return login(request) if api == H5_TOKEN_API else platform(request)
        if request.url.path == "/newlogin/silentHasLogin.do":
            return platform(request)
        return login(request)

    return httpx.MockTransport(handle)


@pytest.fixture
def fake_login():
    return FakeXianyu(["NEW"])


@pytest.fixture
def accounts_dir(tmp_path):
    return tmp_path / "accounts"


@pytest.fixture
def client(accounts_dir, platform, fake_login, database_url):
    app = create_app(
        database_url=database_url,
        guard=Guard(),
        accounts_dir=accounts_dir,
        transport=route(fake_login, platform),
        interval=0,
        web_dist=None,
        login_poll_interval=0.01,
    )
    add_user(database_url)
    with TestClient(app) as client:
        sign_in(client)
        yield client


def wait_for(client, session_id, phase):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        progress = client.get(f"/api/login/{session_id}").json()
        if progress["phase"] == phase:
            return progress
        time.sleep(0.01)
    raise AssertionError(f"等不到 {phase}，最后是 {progress}")


def test_scan_login_saves_credential_and_account_shows_up(client, accounts_dir, fake_login):
    assert client.get("/api/accounts").json() == {"accounts": []}

    started = client.post("/api/login").json()
    assert started["phase"] == "waiting"
    assert "<svg" in started["qr_svg"]
    session = started["id"]

    fake_login.statuses = ["SCANED"]
    wait_for(client, session, "scanned")
    assert not (accounts_dir / f"{UNB}.json").exists()

    fake_login.statuses = ["CONFIRMED"]
    done = wait_for(client, session, "done")
    assert done["account_id"] == UNB
    assert done["message"].startswith("保持登录到 ")

    credential = Credential.load(accounts_dir / f"{UNB}.json")
    assert credential.cookies["cookie2"] == "c2"
    assert credential.keep_login_until is not None
    accounts = client.get("/api/accounts").json()["accounts"]
    assert [a["id"] for a in accounts] == [UNB]
    assert accounts[0]["login"]["state"] == "valid"


def test_keep_login_dialog_is_confirmed_in_web_login(client, accounts_dir, fake_login):
    fake_login.keep_login_dialog = True
    session = client.post("/api/login").json()["id"]
    fake_login.statuses = ["CONFIRMED"]

    # 个人信息里的开关不给开（canOpenLongLogin=false），但弹窗里开成了
    assert wait_for(client, session, "done")["message"].startswith("保持登录到 ")
    assert Credential.load(accounts_dir / f"{UNB}.json").keep_login_until is not None


def test_relogin_replaces_expired_credential(
    client, accounts_dir, platform, fake_login, database_url
):
    Credential(cookies={"unb": UNB, "cookie2": "old"}).save(accounts_dir / f"{UNB}.json")
    add_user(database_url, accounts=[UNB])
    platform.session_expired = True
    assert client.get("/api/accounts").json()["accounts"][0]["login"]["state"] == "expired"

    session = client.post("/api/login").json()["id"]
    fake_login.statuses = ["CONFIRMED"]
    platform.session_expired = False  # 新扫到的会话是好的
    wait_for(client, session, "done")

    assert Credential.load(accounts_dir / f"{UNB}.json").cookies["cookie2"] == "c2"
    # 凭证文件更新了，记下的"已失效"作废，重新确认一次
    assert client.get("/api/accounts").json()["accounts"][0]["login"]["state"] == "valid"


@pytest.mark.parametrize(
    ("statuses", "phase"),
    [(["EXPIRED"], "expired"), (["CANCELED"], "canceled"), (["HAS_ERROR"], "failed")],
)
def test_login_failures(client, accounts_dir, fake_login, statuses, phase):
    session = client.post("/api/login").json()["id"]
    fake_login.statuses = statuses
    assert wait_for(client, session, phase)["message"]
    assert not accounts_dir.exists()


def test_verification_is_handed_to_human(client, accounts_dir, fake_login):
    fake_login.confirm_extra = {"iframeRedirect": True, "iframeRedirectUrl": "/iv/x"}
    session = client.post("/api/login").json()["id"]
    fake_login.statuses = ["CONFIRMED"]
    assert "身份验证" in wait_for(client, session, "verify")["message"]
    assert not accounts_dir.exists()


def test_new_qr_replaces_old_one(client):
    first = client.post("/api/login").json()["id"]
    second = client.post("/api/login").json()["id"]
    assert first != second

    resp = client.get(f"/api/login/{first}")
    assert resp.status_code == 404
    assert resp.json()["code"] == "login_not_found"
    assert client.delete(f"/api/login/{first}").json() == {"ok": False}
    assert client.get(f"/api/login/{second}").json()["phase"] == "waiting"


def test_cancel_stops_polling(client, fake_login):
    session = client.post("/api/login").json()["id"]
    wait_for(client, session, "waiting")
    assert client.delete(f"/api/login/{session}").json() == {"ok": True}
    assert client.get(f"/api/login/{session}").status_code == 404

    polls = len(fake_login.find(QUERY))
    time.sleep(0.1)
    assert len(fake_login.find(QUERY)) == polls


# ---- 导入浏览器的登录 ----

BROWSER_COOKIE = (
    f"Cookie: unb={UNB}; cookie2=b2; _m_h5_tk=tk_1; sgcookie=sg;\nhavana_lgc_exp=4102444800000"
)


def import_login(client, cookie):
    return client.post("/api/login/import", json={"cookie": cookie})


def test_startup_checks_credential_key_before_starting_background_tasks(accounts_dir, monkeypatch):
    monkeypatch.delenv("XYM_CREDENTIAL_KEY")
    with pytest.raises(CredentialStoreError, match="XYM_CREDENTIAL_KEY"):
        create_app(accounts_dir=accounts_dir, messages=True, auto_sync=True)


def test_import_cannot_replace_unreadable_credential(client, accounts_dir, monkeypatch, caplog):
    assert import_login(client, BROWSER_COOKIE).status_code == 200
    path = accounts_dir / f"{UNB}.json"
    before = path.read_bytes()
    assert b"cookie2" not in before
    monkeypatch.setenv("XYM_CREDENTIAL_KEY", "invalid-secret-key")
    resp = import_login(client, f"unb={UNB}; cookie2=secret-value")
    assert (resp.status_code, resp.json()["code"]) == (503, "credential_store_error")
    assert "invalid-secret-key" not in resp.text + caplog.text
    assert "secret-value" not in resp.text + caplog.text
    assert path.read_bytes() == before


def test_import_browser_login_with_keep_login(client, accounts_dir):
    resp = import_login(client, BROWSER_COOKIE)
    assert resp.status_code == 200
    body = resp.json()
    assert body["account_id"] == UNB
    assert body["keep_login_until"] == 4102444800
    assert body["message"].startswith("保持登录到 ")

    credential = Credential.load(accounts_dir / f"{UNB}.json")
    assert credential.cookies["cookie2"] == "b2"
    assert credential.keep_login_until == 4102444800
    accounts = client.get("/api/accounts").json()["accounts"]
    assert accounts[0]["login"]["state"] == "valid"


def test_import_without_keep_login_says_so(client):
    body = import_login(client, f"unb={UNB}; cookie2=b2").json()
    assert body["keep_login_until"] is None
    assert "没有开保持登录" in body["message"]


@pytest.mark.parametrize(
    ("cookie", "hint"),
    [
        (f"unb={UNB}; _m_h5_tk=tk_1", "cookie2"),
        ("unb=abc; cookie2=b2", "unb"),
    ],
)
def test_import_rejects_incomplete_cookie(client, accounts_dir, cookie, hint):
    resp = import_login(client, cookie)
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid"
    assert hint in resp.json()["message"]
    assert "b2" not in resp.json()["message"]  # 不把 cookie 值写进消息
    assert not accounts_dir.exists()


def test_import_expired_cookie_is_rejected_without_renewing(client, accounts_dir, platform):
    Credential(cookies={"unb": UNB, "cookie2": "old"}).save(accounts_dir / f"{UNB}.json")
    platform.session_expired = True

    resp = import_login(client, BROWSER_COOKIE)
    assert resp.status_code == 401
    # 插件会反复推同一份过期的 cookie，替它续期就绕开了 sdkSilent 限频
    assert platform.renews == 0
    assert Credential.load(accounts_dir / f"{UNB}.json").cookies["cookie2"] == "old"


def test_import_same_login_again_does_not_ask_platform(client, platform):
    assert import_login(client, BROWSER_COOKIE).json()["changed"] is True
    calls = len(platform.calls)

    # 插件推过来的同一份登录，只是 _m_h5_tk 之类的变了
    again = import_login(client, BROWSER_COOKIE.replace("tk_1", "tk_2"))
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert again.json()["message"].startswith("保持登录到 ")
    assert len(platform.calls) == calls

    changed = import_login(client, BROWSER_COOKIE.replace("cookie2=b2", "cookie2=b3"))
    assert changed.json()["changed"] is True
    assert len(platform.calls) == calls + 1


def test_import_without_unb_asks_platform_which_account(client, accounts_dir, platform):
    """浏览器里有时没有 unb，网页照样能用：问平台这是哪个账号，补上 unb 再保存。"""
    resp = import_login(client, BROWSER_COOKIE.replace(f"unb={UNB}; ", ""))
    assert resp.status_code == 200
    assert (resp.json()["account_id"], resp.json()["changed"]) == (UNB, True)
    assert [api for api, _ in platform.calls] == ["mtop.taobao.idlemessage.pc.loginuser.get"]
    assert Credential.load(accounts_dir / f"{UNB}.json").unb == UNB


def test_import_without_unb_matches_saved_login_without_asking(client, platform):
    """已保存的登录里有同一个会话的，就是那个账号，不请求平台。"""
    assert import_login(client, BROWSER_COOKIE).json()["changed"] is True
    calls = len(platform.calls)
    again = import_login(client, BROWSER_COOKIE.replace(f"unb={UNB}; ", ""))
    assert (again.json()["account_id"], again.json()["changed"]) == (UNB, False)
    assert len(platform.calls) == calls


def test_import_without_unb_expired_is_rejected(client, accounts_dir, platform):
    platform.session_expired = True
    resp = import_login(client, "cookie2=b9; havana_lgc_exp=4102444800000")
    assert resp.status_code == 401
    assert platform.renews == 0
    assert not accounts_dir.exists() or not list(accounts_dir.glob("*.json"))


def test_import_cookie_of_another_account_is_rejected(client, accounts_dir, platform):
    platform.login_user = UNB  # 平台说登录的是 42，cookie 里写的却是 43
    resp = import_login(client, "unb=43; cookie2=b2")
    assert resp.status_code == 401
    assert not (accounts_dir / "43.json").exists()


# ---- 多个用户 ----


def test_scan_login_of_someone_elses_account_is_refused(
    client, accounts_dir, fake_login, database_url
):
    add_user(database_url, "bob", accounts=[UNB])
    session = client.post("/api/login").json()["id"]
    fake_login.statuses = ["CONFIRMED"]
    assert "别的用户" in wait_for(client, session, "failed")["message"]
    assert not (accounts_dir / f"{UNB}.json").exists()
    assert client.get("/api/accounts").json() == {"accounts": []}


def test_scan_sessions_are_per_user(client, database_url):
    mine = client.post("/api/login").json()["id"]
    add_user(database_url, "bob")
    sign_in(client, "bob")
    assert client.get(f"/api/login/{mine}").status_code == 404  # 看不到别人的扫码进度
    assert client.delete(f"/api/login/{mine}").json() == {"ok": False}
    client.post("/api/login")  # 也不会顶掉别人的码
    sign_in(client)
    assert client.get(f"/api/login/{mine}").json()["phase"] == "waiting"


def test_import_of_someone_elses_account_is_refused(client, accounts_dir, platform, database_url):
    add_user(database_url, "bob", accounts=[UNB])
    resp = import_login(client, BROWSER_COOKIE)
    assert (resp.status_code, resp.json()["code"]) == (409, "account_taken")
    assert platform.calls == []  # 没去问平台
    assert not (accounts_dir / f"{UNB}.json").exists()


def test_plugin_token_scope_rotation_and_revocation(client):
    path = "/api/auth/plugin-token"
    empty = {"created_at": None, "expires_at": None}
    assert client.get(path).json() == empty
    generated = client.post(path)
    assert generated.headers["cache-control"] == "no-store"
    issued = generated.json()
    token = issued.pop("token")
    assert token.startswith("xymp_")
    assert issued["expires_at"] == issued["created_at"] + 30 * 86400
    # 再查询只有签发和到期时间，不回显令牌
    assert client.get(path).json() == issued

    plugin = {"authorization": f"Bearer {token}"}
    resp = client.post("/api/login/import", json={"cookie": BROWSER_COOKIE}, headers=plugin)
    assert resp.status_code == 200
    # 推过来的账号归令牌的主人
    assert [a["id"] for a in client.get("/api/accounts").json()["accounts"]] == [UNB]
    # 插件令牌别的接口都不认
    assert client.get("/api/accounts", headers=plugin).status_code == 401
    assert client.post(path, headers=plugin).status_code == 401
    assert client.delete(path, headers=plugin).status_code == 401

    fresh = client.post(path).json()["token"]  # 重新生成，旧的作废
    resp = client.post("/api/login/import", json={"cookie": BROWSER_COOKIE}, headers=plugin)
    assert (resp.status_code, resp.json()["code"]) == (401, "unauthenticated")
    assert "重新绑定" in resp.json()["message"] and token not in resp.text
    plugin = {"authorization": f"Bearer {fresh}"}
    body = {"cookie": BROWSER_COOKIE}
    assert client.post("/api/login/import", json=body, headers=plugin).status_code == 200
    assert client.delete(path).status_code == 200
    assert client.get(path).json() == empty
    assert client.post("/api/login/import", json=body, headers=plugin).status_code == 401


def test_plugin_token_expires_even_after_use(client, monkeypatch):
    issued = client.post("/api/auth/plugin-token").json()
    plugin = {"authorization": f"Bearer {issued['token']}"}
    body = {"cookie": BROWSER_COOKIE}
    monkeypatch.setattr(time, "time", lambda: issued["expires_at"] - 1)
    assert client.post("/api/login/import", json=body, headers=plugin).status_code == 200
    monkeypatch.setattr(time, "time", lambda: issued["expires_at"])
    for url in ("/api/login/import", "/api/pdd/goods"):
        resp = client.post(url, json=body, headers=plugin)
        assert (resp.status_code, resp.json()["code"]) == (401, "unauthenticated")


def test_old_plugin_token_uses_original_creation_time(client, database):
    path = "/api/auth/plugin-token"
    token = client.post(path).json()["token"]
    plugin = {"authorization": f"Bearer {token}"}
    for issued in (time.time() - 31 * 86400, None):
        database.execute("UPDATE users SET plugin_token_at = %s", (issued,))
        assert client.get(path).json()["created_at"] == issued
        resp = client.post("/api/login/import", json={"cookie": BROWSER_COOKIE}, headers=plugin)
        assert resp.status_code == 401
