import pytest
from cryptography.fernet import Fernet

from web.settings import Settings, SettingsError

PROD = {
    "ENV": "prod",
    "KITE_API_KEY": "key",
    "KITE_API_SECRET": "secret",
    "KITE_ALLOWED_USER_IDS": "ab1234, CD5678",
    "TOKEN_ENC_KEY": Fernet.generate_key().decode(),
    "PUBLIC_ORIGIN": "https://indices.example.com/",
    "DATA_DIR": "/data",
}


def test_dev_defaults():
    s = Settings.from_env({})
    assert s.env == "dev" and not s.is_prod
    assert s.public_origin == "http://localhost:8000"
    assert s.kite_allowed_user_ids == frozenset()
    assert s.fake_feed is False


def test_prod_parses_and_normalises():
    s = Settings.from_env(PROD)
    assert s.is_prod
    assert s.kite_allowed_user_ids == frozenset({"AB1234", "CD5678"})
    assert s.public_origin == "https://indices.example.com"
    assert str(s.data_dir) == "/data"


def test_prod_missing_values_are_listed():
    env = {k: v for k, v in PROD.items() if k not in ("KITE_API_SECRET", "TOKEN_ENC_KEY")}
    with pytest.raises(SettingsError) as e:
        Settings.from_env(env)
    assert "KITE_API_SECRET" in str(e.value) and "TOKEN_ENC_KEY" in str(e.value)


def test_prod_requires_https_origin():
    with pytest.raises(SettingsError, match="https"):
        Settings.from_env({**PROD, "PUBLIC_ORIGIN": "http://indices.example.com"})


def test_prod_rejects_fake_feed():
    with pytest.raises(SettingsError, match="FAKE_FEED"):
        Settings.from_env({**PROD, "FAKE_FEED": "1"})


def test_invalid_fernet_key_rejected():
    with pytest.raises(SettingsError, match="TOKEN_ENC_KEY"):
        Settings.from_env({"TOKEN_ENC_KEY": "not-a-key"})


def test_user_allowed():
    prod = Settings.from_env(PROD)
    assert prod.user_allowed("ab1234") and not prod.user_allowed("ZZ0000")
    dev = Settings.from_env({})
    assert dev.user_allowed("ANYONE")  # dev with empty allowlist allows any account
    dev_with_list = Settings.from_env({"KITE_ALLOWED_USER_IDS": "AB1234"})
    assert not dev_with_list.user_allowed("X")


def test_fernet_round_trip():
    s = Settings.from_env(PROD)
    f = s.fernet()
    assert f.decrypt(f.encrypt(b"tok")) == b"tok"


def test_admin_bootstrap_optional_and_validated():
    s = Settings.from_env({})
    assert s.admin_bootstrap_username == "" and s.admin_bootstrap_password == ""
    s = Settings.from_env({"ADMIN_BOOTSTRAP_USERNAME": "Admin", "ADMIN_BOOTSTRAP_PASSWORD": "a long password 1"})
    assert s.admin_bootstrap_username == "admin" and s.admin_bootstrap_password == "a long password 1"
    with pytest.raises(SettingsError, match="both"):
        Settings.from_env({"ADMIN_BOOTSTRAP_USERNAME": "admin"})
    with pytest.raises(SettingsError, match="both"):
        Settings.from_env({"ADMIN_BOOTSTRAP_PASSWORD": "a long password 1"})
    with pytest.raises(SettingsError, match="12"):
        Settings.from_env({"ADMIN_BOOTSTRAP_USERNAME": "admin", "ADMIN_BOOTSTRAP_PASSWORD": "short"})


def test_admin_bootstrap_username_validated_and_secrets_hidden_from_repr():
    with pytest.raises(SettingsError, match="ADMIN_BOOTSTRAP_USERNAME"):
        Settings.from_env({"ADMIN_BOOTSTRAP_USERNAME": "my admin", "ADMIN_BOOTSTRAP_PASSWORD": "a long password 1"})
    s = Settings.from_env({**PROD, "ADMIN_BOOTSTRAP_USERNAME": "admin",
                           "ADMIN_BOOTSTRAP_PASSWORD": "a long password 1"})
    text = repr(s)
    for secret in ("a long password 1", PROD["TOKEN_ENC_KEY"], "secret"):
        assert secret not in text
