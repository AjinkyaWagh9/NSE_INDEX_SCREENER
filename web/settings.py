"""Runtime configuration for the web app, read once from environment variables."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from cryptography.fernet import Fernet

from web.auth import PASSWORD_MIN_LEN, USERNAME_RULE


class SettingsError(RuntimeError):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    env: str
    kite_api_key: str
    kite_api_secret: str = field(repr=False)
    kite_allowed_user_ids: frozenset
    token_enc_key: str = field(repr=False)
    data_dir: Path
    public_origin: str
    alert_sns_topic_arn: str
    aws_region: str
    fake_feed: bool
    seed_funds_path: Path
    admin_bootstrap_username: str = ""
    admin_bootstrap_password: str = field(default="", repr=False)

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    def user_allowed(self, user_id: str) -> bool:
        """Zerodha accounts allowed to become the data source. Dev with an empty list allows any."""
        if not self.kite_allowed_user_ids:
            return not self.is_prod
        return (user_id or "").strip().upper() in self.kite_allowed_user_ids

    def fernet(self) -> Fernet:
        """Cipher for the stored Kite token. Dev without a key gets a throwaway key per call."""
        key = self.token_enc_key.encode() if self.token_enc_key else Fernet.generate_key()
        return Fernet(key)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Settings":
        def get(name: str, default: str = "") -> str:
            return (environ.get(name) or default).strip()

        env = get("ENV", "dev")
        if env not in ("dev", "prod"):
            raise SettingsError("ENV must be 'dev' or 'prod'")
        kite_api_key = get("KITE_API_KEY")
        kite_api_secret = get("KITE_API_SECRET")
        if environ is os.environ and env == "dev" and (not kite_api_key or not kite_api_secret):
            try:
                import screener.secrets_local as local_secrets
                kite_api_key = kite_api_key or str(getattr(local_secrets, "KITE_API_KEY", "") or "").strip()
                kite_api_secret = kite_api_secret or str(getattr(local_secrets, "KITE_API_SECRET", "") or "").strip()
            except ImportError:
                pass
        s = cls(
            env=env,
            kite_api_key=kite_api_key,
            kite_api_secret=kite_api_secret,
            kite_allowed_user_ids=frozenset(
                u.strip().upper() for u in get("KITE_ALLOWED_USER_IDS").split(",") if u.strip()),
            token_enc_key=get("TOKEN_ENC_KEY"),
            data_dir=Path(get("DATA_DIR", "./.devdata")),
            public_origin=get("PUBLIC_ORIGIN", "http://localhost:8000").rstrip("/"),
            alert_sns_topic_arn=get("ALERT_SNS_TOPIC_ARN"),
            aws_region=get("AWS_REGION", "ap-south-1"),
            fake_feed=get("FAKE_FEED") == "1",
            seed_funds_path=Path(get("SEED_FUNDS_PATH", "data/ETF_Index_Shortlist.xlsx")),
            admin_bootstrap_username=get("ADMIN_BOOTSTRAP_USERNAME").lower(),
            # Not stripped: spaces are legal in passwords.
            admin_bootstrap_password=environ.get("ADMIN_BOOTSTRAP_PASSWORD") or "",
        )
        # For hosts without a shell (Render free plan): create this admin on boot if it doesn't exist.
        if bool(s.admin_bootstrap_username) != bool(s.admin_bootstrap_password):
            raise SettingsError("Set both ADMIN_BOOTSTRAP_USERNAME and ADMIN_BOOTSTRAP_PASSWORD, or neither")
        if s.admin_bootstrap_username and not USERNAME_RULE.match(s.admin_bootstrap_username):
            raise SettingsError("ADMIN_BOOTSTRAP_USERNAME must be 3-32 characters: letters, digits, '.', '_' or '-'")
        if s.admin_bootstrap_password and len(s.admin_bootstrap_password) < PASSWORD_MIN_LEN:
            raise SettingsError(f"ADMIN_BOOTSTRAP_PASSWORD must be at least {PASSWORD_MIN_LEN} characters")
        if s.token_enc_key:
            try:
                Fernet(s.token_enc_key.encode())
            except (ValueError, TypeError) as e:
                raise SettingsError("TOKEN_ENC_KEY is not a valid Fernet key "
                                    "(generate one with: python -m web.manage gen-key)") from e
        if s.is_prod:
            required = (("KITE_API_KEY", s.kite_api_key), ("KITE_API_SECRET", s.kite_api_secret),
                        ("KITE_ALLOWED_USER_IDS", s.kite_allowed_user_ids),
                        ("TOKEN_ENC_KEY", s.token_enc_key), ("PUBLIC_ORIGIN", get("PUBLIC_ORIGIN")))
            missing = [name for name, value in required if not value]
            if missing:
                raise SettingsError("Missing required settings: " + ", ".join(missing))
            if not s.public_origin.startswith("https://"):
                raise SettingsError("PUBLIC_ORIGIN must start with https:// in prod")
            if s.fake_feed:
                raise SettingsError("FAKE_FEED is not allowed in prod")
        return s
