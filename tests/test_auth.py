"""管理后台的登录鉴权（app/auth.py、app/users.py）和用户之间的数据隔离。"""

import asyncio
import os
import re
import time

import httpx
import jwt
import pyotp
import pytest
from argon2 import PasswordHasher
from fakes import PASSWORD, UNB, add_user, sign_in
from fastapi.testclient import TestClient

from app import auth, cli, db
from app.api import create_app
from app.users import REFRESH_IDLE, AccountTakenError, Users
from xianyu_core.credential import Credential
from xianyu_core.guard import Guard

OTHER = "43"
# 不用登录就能调的接口；别的 /api 接口都要登录
PUBLIC = {"/api/auth/login", "/api/auth/refresh", "/api/auth/logout", "/api/health"}


@pytest.fixture
def app(accounts, platform, database_url):
    return create_app(
        database_url=database_url,
        guard=Guard(),
        accounts_dir=accounts.root,
        transport=httpx.MockTransport(platform),
        interval=0,
        web_dist=None,
    )


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def users(database):
    return Users(database)


def bearer(token):
    return {"authorization": f"Bearer {token}"}


def test_every_api_needs_sign_in(app, client):
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        if path in PUBLIC:
            continue
        url = re.sub(r"\{\w+\}", UNB, path)
        for method in operations:
            resp = client.request(method, url, json={})
            assert (resp.status_code, resp.json()["code"]) == (401, "unauthenticated"), url
            checked += 1
    assert checked > 25
    assert client.get("/api/health").json() == {"ok": True}  # 发版脚本用，不用登录


def test_sign_in_and_wrong_password(client, database_url):
    add_user(database_url, "alice", accounts=[UNB])
    resp = client.post("/api/auth/login", json={"username": " Alice ", "password": PASSWORD})
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["username"] == "alice"
    assert body["expires_in"] == auth.ACCESS_TTL
    assert client.get("/api/accounts", headers=bearer(body["access_token"])).status_code == 200

    # 刷新令牌在 HttpOnly cookie 里，只发给 /api/auth
    cookie = resp.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Path=/api/auth" in cookie and "SameSite=strict" in cookie

    for username, password in (("alice", "wrong-password"), ("nobody", PASSWORD)):
        resp = client.post("/api/auth/login", json={"username": username, "password": password})
        assert (resp.status_code, resp.json()["code"]) == (401, "login_failed")
        assert resp.json()["message"] == "用户名或密码不对"  # 看不出是用户名还是密码不对


def test_too_many_wrong_passwords_locks_the_username(client, database_url):
    add_user(database_url, "alice")
    for _ in range(auth.MAX_FAILURES):
        client.post("/api/auth/login", json={"username": "alice", "password": "wrong-password"})
    resp = client.post("/api/auth/login", json={"username": "alice", "password": PASSWORD})
    assert (resp.status_code, resp.json()["code"]) == (429, "too_many_attempts")


def test_wrong_current_password_counts_toward_login_limit(client, database_url):
    add_user(database_url)
    sign_in(client)
    body = {"old_password": "wrong", "new_password": "new-password-for-xym"}
    for _ in range(auth.MAX_FAILURES):
        assert client.post("/api/auth/password", json=body).status_code == 400
    assert client.post("/api/auth/password", json=body).status_code == 429


@pytest.mark.parametrize("action", ["login", "password"])
def test_in_flight_request_cannot_undo_password_reset(client, database_url, monkeypatch, action):
    add_user(database_url)
    if action == "password":
        sign_in(client)
    original = Users.authenticate

    async def reset_after_verification(users, username, password):
        verified = await original(users, username, password)
        await users.set_password(verified, "admin-reset-password")
        return verified

    monkeypatch.setattr(Users, "authenticate", reset_after_verification)
    body = (
        {"username": "tester", "password": PASSWORD}
        if action == "login"
        else {"old_password": PASSWORD, "new_password": "late-password-change"}
    )
    resp = client.post(f"/api/auth/{action}", json=body)
    assert resp.status_code == 401 and "set-cookie" not in resp.headers
    assert client.post("/api/auth/refresh").status_code == 401
    monkeypatch.setattr(Users, "authenticate", original)
    assert sign_in(client, password="admin-reset-password")


@pytest.fixture
def bound(client, database_url, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    add_user(database_url)
    sign_in(client)
    setup = client.post("/api/auth/totp/setup", json={"password": PASSWORD}).json()
    otp = pyotp.TOTP(setup["secret"])
    # 上一个时间步完成绑定，这一组留给登录。冻结时钟避免恰好跨过 30 秒。
    body = {"ticket": setup["ticket"], "code": otp.at(now - 30)}
    resp = client.post("/api/auth/totp/confirm", json=body)
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
    client.headers["authorization"] = f"Bearer {resp.json()['access_token']}"
    return otp, resp.json()["recovery_code"]


def test_totp_binding_checks_password_code_and_revokes_old_access(client, database_url, users):
    user_id = add_user(database_url)
    access = sign_in(client)
    refresh = client.cookies["xym_refresh"]
    plugin = client.post("/api/auth/plugin-token").json()["token"]
    path = "/api/auth/totp/setup"
    assert client.post(path, json={"password": "wrong"}).status_code == 401
    setup = client.post(path, json={"password": PASSWORD})
    assert setup.headers["cache-control"] == "no-store"
    assert setup.json()["qr"].startswith("data:image/png;base64,")
    secret = setup.json()["secret"]
    body = {"ticket": setup.json()["ticket"], "code": "invalid"}
    assert client.post("/api/auth/totp/confirm", json=body).status_code == 401
    assert not users.get(user_id).totp_secret
    body["code"] = pyotp.TOTP(secret).now()
    result = client.post("/api/auth/totp/confirm", json=body).json()
    assert result["user"]["totp_enabled"] and result["user"]["min_password"] == 8
    assert secret not in users.get(user_id).totp_secret and secret not in str(result)
    assert users.by_plugin_token(plugin) is None
    assert users.use_refresh_token(refresh) is None
    assert client.get("/api/accounts", headers=bearer(access)).status_code == 401
    client.headers.update(bearer(result["access_token"]))
    assert client.post(path, json={"password": PASSWORD}).status_code == 400
    assert client.post("/api/auth/refresh").status_code == 200
    # 刚用来绑定的验证码不能再登录
    login = {"username": "tester", "password": PASSWORD, "code": body["code"]}
    assert client.post("/api/auth/login", json=login).status_code == 401


def test_totp_ticket_is_short_lived_and_user_specific(client, database_url, monkeypatch):
    add_user(database_url)
    add_user(database_url, "other")
    sign_in(client)
    data = client.post("/api/auth/totp/setup", json={"password": PASSWORD}).json()
    body = {"ticket": data["ticket"], "code": pyotp.TOTP(data["secret"]).now()}
    sign_in(client, "other")
    assert client.post("/api/auth/totp/confirm", json=body).status_code == 400
    sign_in(client)
    later = time.time() + 601
    monkeypatch.setattr(time, "time", lambda: later)
    body["code"] = pyotp.TOTP(data["secret"]).now()
    assert client.post("/api/auth/totp/confirm", json=body).status_code == 400


def test_totp_requires_both_factors_and_prevents_reuse(bound, client):
    otp, recovery = bound
    login = "/api/auth/login"
    client.cookies.clear()
    body = {"username": "tester", "password": PASSWORD}
    resp = client.post(login, json=body)
    assert (resp.status_code, resp.json()["code"]) == (401, "totp_required")
    for args in ({"password": "wrong", "code": otp.now()}, {"code": "invalid"}):
        resp = client.post(login, json={**body, **args})
        assert resp.status_code == 401 and "access_token" not in resp.json()
    assert "xym_refresh" not in client.cookies
    for code in (otp.now(), recovery):
        wrong = {**body, "password": "wrong", "code": code}
        assert client.post(login, json=wrong).status_code == 401
        success = client.post(login, json={**body, "code": code})
        assert success.status_code == 200 and success.json()["access_token"]
        assert client.cookies["xym_refresh"] and "recovery_code" not in success.json()
        client.cookies.clear()
        assert client.post(login, json={**body, "code": code}).status_code == 401
        assert "xym_refresh" not in client.cookies


def test_wrong_totp_is_rate_limited_even_with_password_only_retries(bound, client):
    otp, _ = bound
    body = {"username": "tester", "password": PASSWORD}
    wrong = next(f"{i:06}" for i in range(4) if not otp.verify(f"{i:06}", valid_window=1))
    for _ in range(auth.MAX_FAILURES):
        resp = client.post("/api/auth/login", json=body)
        assert resp.json()["code"] == "totp_required"
        resp = client.post("/api/auth/login", json={**body, "code": wrong})
        assert resp.status_code == 401
    resp = client.post("/api/auth/login", json={**body, "code": otp.now()})
    assert resp.status_code == 429


def test_force_totp_rejects_previous_sessions_and_allows_cli_binding(
    client, database_url, accounts, monkeypatch
):
    add_user(database_url)
    access = sign_in(client)
    plugin = client.post("/api/auth/plugin-token").json()["token"]
    monkeypatch.setenv("XYM_REQUIRE_TOTP", "1")
    app = create_app(database_url=database_url, accounts_dir=accounts.root, web_dist=None)
    with TestClient(app) as forced:
        forced.cookies.update(client.cookies)
        assert forced.post("/api/auth/refresh").status_code == 401
        assert forced.get("/api/accounts", headers=bearer(access)).status_code == 401
        assert forced.post("/api/login/import", json={}, headers=bearer(plugin)).status_code == 401
        body = {"username": "tester", "password": PASSWORD}
        assert forced.post("/api/auth/login", json=body).status_code == 401
        now = int(time.time())
        monkeypatch.setattr(time, "time", lambda: now)
        secret = pyotp.random_base32()
        otp = pyotp.TOTP(secret)
        monkeypatch.setattr(pyotp, "random_base32", lambda: secret)
        monkeypatch.setattr(cli.getpass, "getpass", lambda _: otp.at(now - 30))
        assert cli.main(["--db", database_url, "users", "setup-totp", "tester"]) == 0
        assert forced.post("/api/auth/login", json=body).status_code == 401
        body["code"] = otp.now()
        assert forced.post("/api/auth/login", json=body).status_code == 200
        assert forced.post("/api/auth/refresh").status_code == 200


def test_password_lengths_and_legacy_login(client, users, database, database_url, monkeypatch):
    base = ["--db", database_url, "users"]
    monkeypatch.setattr("sys.stdin", _Stdin("q" * 14 + "\n" + "x" * 15 + "\n" + "q" * 14 + "\n"))
    assert cli.main([*base, "add", "tester"]) == 1
    assert cli.main([*base, "add", "tester"]) == 0
    assert cli.main([*base, "passwd", "tester"]) == 1
    assert sign_in(client, password="x" * 15)
    legacy = "shortold"
    database.execute("UPDATE users SET password_hash = %s", (PasswordHasher().hash(legacy),))
    assert sign_in(client, password=legacy)
    for n in (14, 129, 15):
        body = {"old_password": legacy, "new_password": "鱼" * n}
        assert client.post("/api/auth/password", json=body).status_code == (200 if n == 15 else 400)
    user = users.find("tester")
    asyncio.run(users.set_password(user, "x" * 128))
    assert sign_in(client, password="x" * 128)
    resp = client.post("/api/auth/login", json={"username": "tester", "password": "x" * 129})
    assert resp.status_code == 401


def test_totp_password_change_checks_code_and_minimum(bound, client, users):
    otp, _ = bound
    with pytest.raises(ValueError, match="8～128"):
        asyncio.run(users.set_password(users.find("tester"), "q" * 7))
    body = {"old_password": PASSWORD, "new_password": "q" * 8}
    assert client.post("/api/auth/password", json=body).status_code == 401
    body["code"] = otp.now()
    assert client.post("/api/auth/password", json=body).status_code == 200
    resp = client.post("/api/auth/login", json={"username": "tester", "password": "q" * 8})
    assert resp.json()["code"] == "totp_required"


def test_auth_validation_errors_do_not_echo_secrets(client, database_url):
    add_user(database_url)
    sign_in(client)
    private = "do-not-reflect"
    for route, body in (
        ("/api/auth/login", {"password": private}),
        ("/api/auth/totp/confirm", {"ticket": private}),
        ("/api/login/import", {"cookie": [private]}),
    ):
        resp = client.post(route, json=body)
        assert resp.status_code == 422 and private not in resp.text


def test_too_many_wrong_passwords_from_one_ip(client, database_url):
    add_user(database_url, "alice")
    for n in range(auth.MAX_FAILURES_PER_IP):  # 换着用户名猜
        client.post("/api/auth/login", json={"username": f"guess{n}", "password": "x" * 8})
    resp = client.post("/api/auth/login", json={"username": "alice", "password": PASSWORD})
    assert (resp.status_code, resp.json()["code"]) == (429, "too_many_attempts")


def test_local_clients_are_not_limited_by_ip():
    # SSH 隧道、本机开发进来的都是 127.0.0.1，按 IP 限会互相连累
    assert auth.client_ip("127.0.0.1") is None
    assert auth.client_ip("::1") is None
    assert auth.client_ip(None) is None
    assert auth.client_ip("203.0.113.9") == "203.0.113.9"


def test_security_headers_and_no_api_docs(client):
    resp = client.get("/api/health")
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_refresh_and_sign_out(client, database_url):
    add_user(database_url, accounts=[UNB])
    sign_in(client)
    refresh_token = client.cookies["xym_refresh"]
    del client.headers["authorization"]

    resp = client.post("/api/auth/refresh")
    assert resp.status_code == 200
    assert (
        client.get("/api/accounts", headers=bearer(resp.json()["access_token"])).status_code == 200
    )

    assert client.post("/api/auth/logout").json() == {"ok": True}
    assert "xym_refresh" not in client.cookies
    # 退出以后这个刷新令牌在服务端也删了，留着 cookie 的副本也换不出访问令牌
    client.cookies.set("xym_refresh", refresh_token)
    resp = client.post("/api/auth/refresh")
    assert (resp.status_code, resp.json()["code"]) == (401, "unauthenticated")


def test_refresh_token_expires_when_unused(client, database_url, monkeypatch):
    add_user(database_url)
    sign_in(client)
    later = time.time() + REFRESH_IDLE + 60
    monkeypatch.setattr(time, "time", lambda: later)
    assert client.post("/api/auth/refresh").status_code == 401


def test_expired_or_forged_access_token_is_rejected(client, database_url, auth_key):
    user_id = add_user(database_url, accounts=[UNB])
    sign_in(client)
    expired = jwt.encode(
        {"sub": str(user_id), "ver": 0, "exp": int(time.time()) - 1},
        auth.load_key(auth_key),
        algorithm=auth.ALGORITHM,
    )
    forged = jwt.encode(
        {"sub": str(user_id), "ver": 0, "exp": int(time.time()) + 600},
        b"x" * 32,
        algorithm=auth.ALGORITHM,
    )
    for token in (expired, forged, "garbage"):
        resp = client.get("/api/accounts", headers=bearer(token))
        assert (resp.status_code, resp.json()["code"]) == (401, "unauthenticated")


def test_password_change_signs_out_everywhere_else(client, database_url):
    add_user(database_url, accounts=[UNB])
    other_access = sign_in(client)  # 另一个浏览器上的登录
    other_refresh = client.cookies["xym_refresh"]
    client.cookies.clear()
    sign_in(client)

    resp = client.post(
        "/api/auth/password", json={"old_password": "wrong-password", "new_password": "x" * 8}
    )
    assert (resp.status_code, resp.json()["message"]) == (400, "原密码不对")
    resp = client.post("/api/auth/password", json={"old_password": PASSWORD, "new_password": "x"})
    assert resp.status_code == 400

    resp = client.post(
        "/api/auth/password",
        json={"old_password": PASSWORD, "new_password": "new-password-for-xym"},
    )
    assert resp.status_code == 200
    # 这个浏览器换了一套新令牌，接着能用
    assert (
        client.get("/api/accounts", headers=bearer(resp.json()["access_token"])).status_code == 200
    )
    assert client.post("/api/auth/refresh").status_code == 200
    # 别处的访问令牌、刷新令牌都作废了
    assert client.get("/api/accounts", headers=bearer(other_access)).status_code == 401
    client.cookies.set("xym_refresh", other_refresh)
    assert client.post("/api/auth/refresh").status_code == 401
    assert sign_in(client, password="new-password-for-xym")


def test_disabled_user_is_locked_out(client, database_url, users):
    user_id = add_user(database_url, accounts=[UNB])
    token = sign_in(client)
    users.set_disabled(user_id, True)

    assert client.get("/api/accounts", headers=bearer(token)).status_code == 401
    assert client.post("/api/auth/refresh").status_code == 401
    resp = client.post("/api/auth/login", json={"username": "tester", "password": PASSWORD})
    assert resp.status_code == 401

    users.set_disabled(user_id, False)
    assert sign_in(client)


@pytest.mark.parametrize("action", ["web", "passwd", "disable"])
def test_plugin_token_revoked_on_user_changes(client, users, database_url, monkeypatch, action):
    user_id = add_user(database_url)
    sign_in(client)
    token = client.post("/api/auth/plugin-token").json()["token"]
    assert users.by_plugin_token(token).id == user_id

    base = ["--db", database_url, "users"]
    if action == "web":
        body = {"old_password": PASSWORD, "new_password": "updated-password-2026"}
        assert client.post("/api/auth/password", json=body).status_code == 200
    elif action == "passwd":
        monkeypatch.setattr("sys.stdin", _Stdin("reset-password-2026\n"))
        assert cli.main([*base, "passwd", "tester"]) == 0
    else:
        assert cli.main([*base, "disable", "tester"]) == 0
        assert users.get(user_id).plugin_token_at is None
        assert cli.main([*base, "enable", "tester"]) == 0
    assert users.get(user_id).plugin_token_at is None
    assert users.by_plugin_token(token) is None
    resp = client.post("/api/login/import", json={"cookie": "cookie2=fake"}, headers=bearer(token))
    assert (resp.status_code, resp.json()["code"]) == (401, "unauthenticated")


def test_users_only_see_their_own_accounts(client, accounts, database_url):
    Credential(cookies={"unb": OTHER, "_m_h5_tk": "tok_1"}).save(accounts.path(OTHER))
    add_user(database_url, "alice", accounts=[UNB])
    add_user(database_url, "bob", accounts=[OTHER])
    sign_in(client, "alice")

    assert [a["id"] for a in client.get("/api/accounts").json()["accounts"]] == [UNB]
    assert client.get(f"/api/accounts/{UNB}/items").status_code == 200

    base = f"/api/accounts/{OTHER}"
    requests = [
        ("GET", f"{base}/items"),
        ("POST", f"{base}/items/sync"),
        ("GET", f"{base}/items/1001/detail"),
        ("POST", f"{base}/items/1001/price"),
        ("DELETE", f"{base}/items/1001"),
        ("GET", f"{base}/item-ops"),
        ("GET", f"{base}/orders"),
        ("GET", f"{base}/orders/5001/detail"),
        ("GET", f"{base}/conversations"),
        ("POST", f"{base}/conversations/777/messages"),
        ("GET", f"{base}/messages/stream"),
        ("POST", f"{base}/check"),
        ("DELETE", f"{base}/block"),
    ]
    bodies = {"items/sync": {}, "price": {"price": "1"}, "messages": {"text": "在的"}}
    for method, url in requests:
        body = next((v for k, v in bodies.items() if url.endswith(k)), None)
        resp = client.request(method, url, json=body)
        assert resp.status_code == 404, url
        # 和不存在的账号返回一样，看不出别人有没有这个账号
        assert resp.json() == {"code": "account_not_found", "message": f"找不到账号 {OTHER}"}
    assert client.get("/api/accounts/999/items").json()["message"] == "找不到账号 999"


def test_claim_and_assign(users):
    alice = run_create(users, "alice")
    bob = run_create(users, "bob")
    users.claim(UNB, alice.id)
    users.claim(UNB, alice.id)  # 再登录一次没事
    with pytest.raises(AccountTakenError):
        users.claim(UNB, bob.id)
    users.assign(UNB, bob.id)
    assert users.account_ids(bob.id) == {UNB}
    assert users.account_ids(alice.id) == set()


def test_stream_and_plugin_require_current_user_version(users):
    alice = run_create(users, "alice")
    users.claim(UNB, alice.id)
    assert users.can_stream(alice, UNB)
    assert not users.can_stream(alice, OTHER)
    current = asyncio.run(users.set_password(alice, "new-password-for-xym"))
    assert not users.can_stream(alice, UNB)
    assert users.can_stream(current, UNB)
    with pytest.raises(auth.LoginFailedError):
        users.new_plugin_token(alice)
    users.release(UNB, alice.id)
    assert not users.can_stream(current, UNB)


@pytest.mark.parametrize("name", ["a", "has space", "x" * 33, "a/b"])
def test_username_rules(users, name):
    with pytest.raises(ValueError, match="用户名"):
        run_create(users, name)


def test_cli_first_user_takes_existing_accounts(accounts, database_url, monkeypatch):
    Credential(cookies={"unb": OTHER}).save(accounts.path(OTHER))
    base = ["--accounts", str(accounts.root), "--db", database_url]
    monkeypatch.setattr("sys.stdin", _Stdin("first-password-for-xym\nsecond-password-for-xym\n"))
    assert cli.main([*base, "users", "add", "Alice"]) == 0
    assert cli.main([*base, "users", "add", "bob"]) == 0
    assert cli.main([*base, "users", "add", "bob"]) == 1  # 重名

    conn = db.connect(database_url)
    users = Users(conn)
    alice, bob = users.find("alice"), users.find("bob")
    # 第一个用户接手已有的账号，后来的不接
    assert users.account_ids(alice.id) == {UNB, OTHER}
    assert users.account_ids(bob.id) == set()

    assert cli.main([*base, "users", "disable", "bob"]) == 0
    assert users.find("bob").disabled

    # 第一个用户是管理员，后来的不是；用 admin 设、--off 取消
    assert alice.is_admin and not bob.is_admin
    assert cli.main([*base, "users", "admin", "bob"]) == 0
    assert users.find("bob").is_admin
    assert cli.main([*base, "users", "admin", "alice", "--off"]) == 0
    assert not users.find("alice").is_admin
    assert cli.main([*base, "users", "admin", "nobody"]) == 1
    conn.close()


class _Stdin:
    """假的标准输入：不是终端，按行读密码。"""

    def __init__(self, text):
        self._lines = iter(text.splitlines(keepends=True))

    def isatty(self):
        return False

    def readline(self):
        return next(self._lines, "")


def run_create(users, name):
    return asyncio.run(users.create(name, PASSWORD))


def test_xym_command_reads_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("XYM_TEST_FROM_FILE=file\nXYM_TEST_ALREADY_SET=file\n")
    monkeypatch.setattr(cli, "ENV_FILE", env)
    monkeypatch.setattr(cli, "main", lambda: 0)
    monkeypatch.setenv("XYM_TEST_FROM_FILE", "")
    monkeypatch.delenv("XYM_TEST_FROM_FILE")  # 先没有；测完 monkeypatch 再删掉 .env 设的
    monkeypatch.setenv("XYM_TEST_ALREADY_SET", "shell")
    assert cli.entry() == 0
    assert os.environ["XYM_TEST_FROM_FILE"] == "file"
    assert os.environ["XYM_TEST_ALREADY_SET"] == "shell"  # 终端里设了的优先

    monkeypatch.setattr(cli, "ENV_FILE", tmp_path / "missing.env")
    assert cli.entry() == 0  # 没有 .env 也照常跑


def test_concurrent_password_checks_reserve_attempts(client, monkeypatch):
    import concurrent.futures
    import threading

    reached = threading.Event()
    release = threading.Event()
    attempts = 0

    async def authenticate(*args):
        nonlocal attempts
        attempts += 1
        if attempts == auth.MAX_FAILURES:
            reached.set()
        await asyncio.to_thread(release.wait, 5)
        return None

    monkeypatch.setattr(Users, "authenticate", authenticate)
    body = {"username": "tester", "password": "wrong"}
    with concurrent.futures.ThreadPoolExecutor(max_workers=auth.MAX_FAILURES) as pool:
        requests = [
            pool.submit(client.post, "/api/auth/login", json=body) for _ in range(auth.MAX_FAILURES)
        ]
        try:
            assert reached.wait(5)
            assert client.post("/api/auth/login", json=body).status_code == 429
            assert attempts == auth.MAX_FAILURES
        finally:
            release.set()
        assert all(r.result().status_code == 401 for r in requests)
