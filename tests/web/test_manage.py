from cryptography.fernet import Fernet

from web.manage import main


def test_create_and_list_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    out = []
    assert main(["create-admin", "Bob"], prompt=lambda: "a very long password", out=out.append) == 0
    assert out == ["Created admin 'bob'"]
    out.clear()
    assert main(["list-admins"], out=out.append) == 0
    assert out == ["bob"]


def test_create_admin_error_returns_1(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    out = []
    assert main(["create-admin", "bob"], prompt=lambda: "short", out=out.append) == 1
    assert out[0].startswith("Error:")


def test_reset_password(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    main(["create-admin", "bob"], prompt=lambda: "a very long password", out=lambda s: None)
    out = []
    assert main(["reset-password", "bob"], prompt=lambda: "another long password", out=out.append) == 0
    assert out == ["Password reset for 'bob'"]


def test_gen_key():
    out = []
    assert main(["gen-key"], out=out.append) == 0
    Fernet(out[0].encode())  # valid key
