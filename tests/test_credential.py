import json
import os
import shutil
import stat

import httpx
import pytest
from cryptography.fernet import Fernet

from app import cli
from xianyu_core.credential import Credential, CredentialStoreError, jar_to_cookies


def test_save_and_load_roundtrip_with_private_permissions(tmp_path, credential_key):
    cred = Credential(cookies={"unb": "42", "cookie2": "test-cookie-value", "_m_h5_tk": "tok_1"})
    path = cred.save(tmp_path / "accounts" / "42.json")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert set(json.loads(path.read_bytes())) == {"fernet_v1"}
    assert "test-cookie-value" not in repr(cred)
    assert "test-cookie-value" not in path.read_text()
    assert credential_key not in path.read_text()
    loaded = Credential.load(path)
    assert loaded.cookies == cred.cookies
    assert loaded.h5_token == "tok"
    assert loaded.saved_at is not None


@pytest.mark.parametrize("failure", ["missing", "malformed", "wrong"])
def test_missing_or_wrong_key_preserves_files(tmp_path, monkeypatch, capsys, failure):
    cred = Credential(cookies={"unb": "42", "cookie2": "test-cookie-value"})
    path = cred.save(tmp_path / "42.json")
    first = tmp_path / "11.json"
    first.write_text('{"cookies":{"unb":"11","cookie2":"legacy-cookie-value"}}')
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    key = Fernet.generate_key().decode() if failure == "wrong" else "bad-key"
    if failure == "missing":
        monkeypatch.delenv("XYM_CREDENTIAL_KEY")
    else:
        monkeypatch.setenv("XYM_CREDENTIAL_KEY", key)

    with pytest.raises(CredentialStoreError, match="XYM_CREDENTIAL_KEY"):
        Credential.load(path)
    with pytest.raises(CredentialStoreError, match="XYM_CREDENTIAL_KEY"):
        cred.save(path)
    if failure != "wrong":
        with pytest.raises(CredentialStoreError, match="XYM_CREDENTIAL_KEY"):
            cred.save(tmp_path / "new.json")
    assert cli.main(["--accounts", str(tmp_path), "credentials", "migrate"]) == 1
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    out, err = capsys.readouterr()
    assert "XYM_CREDENTIAL_KEY" in err
    assert "cookie-value" not in out + err
    assert key not in out + err


def test_migrate_and_restore_credentials(tmp_path, monkeypatch, credential_key, capsys):
    root = tmp_path / "accounts"
    root.mkdir()
    path = root / "42.json"
    cookies = {"unb": "42", "cookie2": "legacy-cookie-value", "昵称": "小鱼"}
    path.write_text(json.dumps({"unb": "42", "saved_at": 123.4, "cookies": cookies}))
    device = root / "42.im.json"
    device.write_text('{"device_id":"old-id"}')
    args = ["--accounts", str(root), "credentials"]
    assert cli.main([*args, "check"]) == 1
    with pytest.raises(CredentialStoreError, match="credentials migrate"):
        Credential.load(path)
    with pytest.raises(CredentialStoreError, match="credentials migrate"):
        Credential(cookies={"unb": "42"}).save(path)
    assert cli.main([*args, "migrate"]) == 0
    encrypted = path.read_bytes()
    assert b"legacy-cookie-value" not in encrypted
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert cli.main([*args, "migrate"]) == 0
    assert path.read_bytes() == encrypted
    assert device.read_text() == '{"device_id":"old-id"}'
    out, err = capsys.readouterr()
    assert "legacy-cookie-value" not in out + err
    assert credential_key not in out + err

    # 仅恢复备份文件不够，还需要从独立存放处恢复原密钥。
    restored = shutil.copytree(root, tmp_path / "restore")
    monkeypatch.delenv("XYM_CREDENTIAL_KEY")
    check = ["--accounts", str(restored), "credentials", "check"]
    assert cli.main(check) == 1
    monkeypatch.setenv("XYM_CREDENTIAL_KEY", credential_key)
    assert cli.main(check) == 0
    assert Credential.load(restored / path.name) == Credential(cookies=cookies, saved_at=123.4)


@pytest.mark.parametrize(
    "invalid",
    [
        b'{"fernet_v1":"corrupted"}',
        b'{"cookies":{"unb":"42"},"fernet_v1":"corrupted"}',
        b'{"cookies":{"unb":"43"}}',
        b'{"cookies":{"unb":"42","cookie2":123}}',
        b'{"cookies":"broken',
    ],
)
def test_migration_rejects_damaged_or_mismatched_files(tmp_path, invalid):
    path = tmp_path / "42.json"
    path.write_bytes(invalid)
    assert cli.main(["--accounts", str(tmp_path), "credentials", "migrate"]) == 1
    with pytest.raises(CredentialStoreError):
        Credential(cookies={"unb": "42"}).save(path)
    assert path.read_bytes() == invalid


def test_failed_replace_leaves_original_and_removes_temporary_file(tmp_path, monkeypatch):
    path = Credential(cookies={"unb": "42"}).save(tmp_path / "42.json")
    original = path.read_bytes()

    def failed_replace(src, dst):
        with open(src, "rb") as f:
            assert b"new-cookie-value" not in f.read()
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failed_replace)
    with pytest.raises(OSError, match="disk full"):
        Credential(cookies={"unb": "42", "cookie2": "new-cookie-value"}).save(path)
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == original


def test_from_cookie_header():
    cred = Credential.from_cookie_header("unb=42; cookie2=a=b; _m_h5_tk=tok_1; broken")
    assert cred.cookies == {"unb": "42", "cookie2": "a=b", "_m_h5_tk": "tok_1"}
    assert cred.missing_login_cookies() == []


def test_jar_prefers_shared_domain_cookie():
    jar = httpx.Cookies()
    jar.set("cookie2", "host-only", domain="passport.goofish.com")
    jar.set("cookie2", "shared", domain=".goofish.com")
    jar.set("x", "1", domain="passport.goofish.com")
    assert jar_to_cookies(jar) == {"cookie2": "shared", "x": "1"}
