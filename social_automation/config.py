"""Configuration management and secure local OAuth token storage."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional at unit-test time
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False


BASE_DIR = Path(__file__).resolve().parent


@dataclass
class Settings:
    """Application settings loaded from environment variables / .env."""

    # Token & credential storage
    token_dir: Path

    # Google Sheets
    google_sheet_id: str
    google_sheet_tab: str
    google_client_secrets_file: str
    google_service_account_file: str

    # Meta (Facebook Page + Instagram Business + Marketing API)
    meta_app_id: str
    meta_app_secret: str
    meta_redirect_uri: str
    meta_api_version: str
    meta_page_id: str
    meta_ig_user_id: str
    meta_ad_account_id: str
    meta_special_ad_categories: list[str]

    # TikTok Content Posting API (Organic Drafts)
    tiktok_client_key: str
    tiktok_client_secret: str
    tiktok_redirect_uri: str

    # TikTok Marketing API v1.3 (Ad Drafts)
    tiktok_ads_app_id: str
    tiktok_ads_app_secret: str
    tiktok_ads_redirect_uri: str
    tiktok_advertiser_id: str
    tiktok_identity_id: str
    tiktok_identity_type: str
    tiktok_ads_use_sandbox: bool

    # General behavior
    oauth_callback_host: str
    oauth_callback_port: int
    http_timeout_seconds: int

    @classmethod
    def load(cls, env_file: str | Path | None = None) -> "Settings":
        env_path = Path(env_file) if env_file else BASE_DIR / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)

        raw_cats = os.getenv("META_SPECIAL_AD_CATEGORIES", "").strip()
        special_cats = [c.strip() for c in raw_cats.split(",") if c.strip()] if raw_cats else []

        token_dir_raw = os.getenv("TOKEN_DIR", str(BASE_DIR / ".tokens"))
        callback_host = os.getenv("OAUTH_CALLBACK_HOST", "localhost")
        callback_port = int(os.getenv("OAUTH_CALLBACK_PORT", "8765"))

        return cls(
            token_dir=Path(token_dir_raw).expanduser().resolve(),
            google_sheet_id=os.getenv("GOOGLE_SHEET_ID", "").strip(),
            google_sheet_tab=os.getenv("GOOGLE_SHEET_TAB", "Queue").strip() or "Queue",
            google_client_secrets_file=os.getenv(
                "GOOGLE_CLIENT_SECRETS_FILE",
                str(BASE_DIR / "google_client_secrets.json"),
            ).strip(),
            google_service_account_file=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip(),
            meta_app_id=os.getenv("META_APP_ID", "").strip(),
            meta_app_secret=os.getenv("META_APP_SECRET", "").strip(),
            meta_redirect_uri=os.getenv(
                "META_REDIRECT_URI",
                f"http://{callback_host}:{callback_port}/callback/meta",
            ).strip(),
            meta_api_version=os.getenv("META_API_VERSION", "v25.0").strip() or "v25.0",
            meta_page_id=os.getenv("META_PAGE_ID", "").strip(),
            meta_ig_user_id=os.getenv("META_IG_USER_ID", "").strip(),
            meta_ad_account_id=os.getenv("META_AD_ACCOUNT_ID", "").strip().removeprefix("act_"),
            meta_special_ad_categories=special_cats,
            tiktok_client_key=os.getenv("TIKTOK_CLIENT_KEY", "").strip(),
            tiktok_client_secret=os.getenv("TIKTOK_CLIENT_SECRET", "").strip(),
            tiktok_redirect_uri=os.getenv(
                "TIKTOK_REDIRECT_URI",
                f"http://{callback_host}:{callback_port}/callback/tiktok",
            ).strip(),
            tiktok_ads_app_id=os.getenv("TIKTOK_ADS_APP_ID", "").strip(),
            tiktok_ads_app_secret=os.getenv("TIKTOK_ADS_APP_SECRET", "").strip(),
            tiktok_ads_redirect_uri=os.getenv(
                "TIKTOK_ADS_REDIRECT_URI",
                f"http://{callback_host}:{callback_port}/callback/tiktok-ads",
            ).strip(),
            tiktok_advertiser_id=os.getenv("TIKTOK_ADVERTISER_ID", "").strip(),
            tiktok_identity_id=os.getenv("TIKTOK_IDENTITY_ID", "").strip(),
            tiktok_identity_type=os.getenv("TIKTOK_IDENTITY_TYPE", "CUSTOMIZED_USER").strip()
            or "CUSTOMIZED_USER",
            tiktok_ads_use_sandbox=os.getenv("TIKTOK_ADS_USE_SANDBOX", "false").lower()
            in ("1", "true", "yes"),
            oauth_callback_host=callback_host,
            oauth_callback_port=callback_port,
            http_timeout_seconds=int(os.getenv("HTTP_TIMEOUT_SECONDS", "60")),
        )


class TokenStore:
    """Persists OAuth tokens locally as JSON with owner-only permissions (0600)."""

    def __init__(self, token_dir: Path) -> None:
        self.token_dir = Path(token_dir)
        self.token_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.token_dir, stat.S_IRWXU)
        except OSError:
            pass

    def path_for(self, provider: str) -> Path:
        safe_name = "".join(ch for ch in provider if ch.isalnum() or ch in ("-", "_"))
        return self.token_dir / f"{safe_name}.json"

    def save(self, provider: str, payload: dict[str, Any]) -> Path:
        target = self.path_for(provider)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        try:
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        return target

    def load(self, provider: str) -> dict[str, Any] | None:
        target = self.path_for(provider)
        if not target.exists():
            return None
        return json.loads(target.read_text(encoding="utf-8"))

    def exists(self, provider: str) -> bool:
        return self.path_for(provider).exists()
