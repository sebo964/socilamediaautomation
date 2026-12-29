"""TikTok OAuth 2.0 flows for BOTH:
1. TikTok Content Posting API v2 (organic inbox drafts, with PKCE & refresh_token)
2. TikTok Marketing API v1.3 (TikTok for Business ad drafts)
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Any

import requests

from ..config import Settings, TokenStore
from .oauth_server import generate_pkce_pair, generate_state, wait_for_oauth_callback

TIKTOK_ORGANIC_AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_ORGANIC_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
# video.upload allows sending drafts to the creator's TikTok Inbox (without direct auto-publishing)
TIKTOK_ORGANIC_SCOPES = ["user.info.basic", "video.upload"]

TIKTOK_ADS_AUTH_URL = "https://business-api.tiktok.com/portal/auth"
TIKTOK_ADS_TOKEN_URL = "https://business-api.tiktok.com/open_api/v1.3/oauth2/access_token/"


# ---------------------------------------------------------------------------
# 1. TikTok Organic (Content Posting API v2)
# ---------------------------------------------------------------------------

def build_tiktok_organic_auth_url(
    settings: Settings, state: str, code_challenge: str
) -> str:
    params = {
        "client_key": settings.tiktok_client_key,
        "response_type": "code",
        "scope": ",".join(TIKTOK_ORGANIC_SCOPES),
        "redirect_uri": settings.tiktok_redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{TIKTOK_ORGANIC_AUTH_URL}?{urllib.parse.urlencode(params)}"


def authenticate_tiktok_organic(
    settings: Settings,
    token_store: TokenStore,
    *,
    open_browser: bool = True,
) -> dict[str, Any]:
    """Run TikTok v2 OAuth with PKCE for organic inbox drafting (`video.upload`)."""
    if not settings.tiktok_client_key or not settings.tiktok_client_secret:
        raise ValueError("TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET must be set in .env")

    state = generate_state()
    code_verifier, code_challenge = generate_pkce_pair()
    auth_url = build_tiktok_organic_auth_url(settings, state, code_challenge)

    callback = wait_for_oauth_callback(
        auth_url,
        settings.tiktok_redirect_uri,
        expected_state=state,
        open_browser=open_browser,
    )
    code = callback.params.get("code")
    if not code:
        raise RuntimeError("TikTok OAuth callback did not contain 'code'.")

    resp = requests.post(
        TIKTOK_ORGANIC_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": settings.tiktok_client_key,
            "client_secret": settings.tiktok_client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": settings.tiktok_redirect_uri,
            "code_verifier": code_verifier,
        },
        timeout=settings.http_timeout_seconds,
    )
    data = _parse_tiktok_oauth_response(resp, "TikTok organic token exchange")
    payload = _normalize_organic_token_payload(data)
    saved = token_store.save("tiktok_organic", payload)
    print(f"\nTikTok Organic authentication succeeded! Saved to {saved}")
    print(f"  open_id : {payload.get('open_id', '(unknown)')}")
    print(f"  scope   : {payload.get('scope', '')}")
    return payload


def load_tiktok_organic_tokens(
    settings: Settings, token_store: TokenStore
) -> dict[str, Any]:
    """Load TikTok organic tokens, automatically refreshing if expired."""
    tokens = token_store.load("tiktok_organic")
    if not tokens:
        raise RuntimeError(
            "TikTok Organic is not authenticated yet. "
            "Run: python -m social_automation.cli auth tiktok-organic"
        )

    # Refresh 2 minutes early if expired or about to expire
    if time.time() >= int(tokens.get("expires_at", 0)) - 120:
        refresh_token = tokens.get("refresh_token")
        if not refresh_token:
            raise RuntimeError(
                "TikTok Organic access token expired and no refresh_token is available. "
                "Re-run: python -m social_automation.cli auth tiktok-organic"
            )
        resp = requests.post(
            TIKTOK_ORGANIC_TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_key": settings.tiktok_client_key,
                "client_secret": settings.tiktok_client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=settings.http_timeout_seconds,
        )
        data = _parse_tiktok_oauth_response(resp, "TikTok organic token refresh")
        tokens = _normalize_organic_token_payload(data)
        token_store.save("tiktok_organic", tokens)

    return tokens


def _normalize_organic_token_payload(data: dict[str, Any]) -> dict[str, Any]:
    now = int(time.time())
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token", ""),
        "open_id": data.get("open_id", ""),
        "scope": data.get("scope", ""),
        "token_type": data.get("token_type", "Bearer"),
        "expires_at": now + int(data.get("expires_in", 86400)),
        "refresh_expires_at": now + int(data.get("refresh_expires_in", 365 * 86400)),
    }


def _parse_tiktok_oauth_response(resp: requests.Response, context: str) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"{context} failed (HTTP {resp.status_code}): {resp.text}") from exc
    if not resp.ok or "error" in body and body.get("error"):
        err = body.get("error_description") or body.get("error") or resp.text
        raise RuntimeError(f"{context} failed (HTTP {resp.status_code}): {err}")
    if "access_token" not in body:
        raise RuntimeError(f"{context} response missing access_token: {body}")
    return body


# ---------------------------------------------------------------------------
# 2. TikTok Marketing API v1.3 (Ads)
# ---------------------------------------------------------------------------

def build_tiktok_ads_auth_url(settings: Settings, state: str) -> str:
    params = {
        "app_id": settings.tiktok_ads_app_id,
        "state": state,
        "redirect_uri": settings.tiktok_ads_redirect_uri,
    }
    return f"{TIKTOK_ADS_AUTH_URL}?{urllib.parse.urlencode(params)}"


def authenticate_tiktok_ads(
    settings: Settings,
    token_store: TokenStore,
    *,
    open_browser: bool = True,
) -> dict[str, Any]:
    """Run TikTok for Business Marketing API v1.3 OAuth flow."""
    if not settings.tiktok_ads_app_id or not settings.tiktok_ads_app_secret:
        raise ValueError(
            "TIKTOK_ADS_APP_ID and TIKTOK_ADS_APP_SECRET must be set in .env"
        )

    state = generate_state()
    auth_url = build_tiktok_ads_auth_url(settings, state)
    callback = wait_for_oauth_callback(
        auth_url,
        settings.tiktok_ads_redirect_uri,
        expected_state=state,
        open_browser=open_browser,
    )
    auth_code = callback.params.get("auth_code") or callback.params.get("code")
    if not auth_code:
        raise RuntimeError("TikTok Ads OAuth callback did not contain 'auth_code'.")

    resp = requests.post(
        TIKTOK_ADS_TOKEN_URL,
        headers={"Content-Type": "application/json"},
        json={
            "app_id": settings.tiktok_ads_app_id,
            "secret": settings.tiktok_ads_app_secret,
            "auth_code": auth_code,
        },
        timeout=settings.http_timeout_seconds,
    )
    try:
        body = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"TikTok Ads token exchange failed: {resp.text}") from exc

    if not resp.ok or body.get("code") != 0:
        raise RuntimeError(
            f"TikTok Ads token exchange failed: code={body.get('code')} message={body.get('message')}"
        )

    data = body.get("data", {})
    advertiser_ids = [str(aid) for aid in data.get("advertiser_ids", [])]
    selected_advertiser_id = settings.tiktok_advertiser_id or (
        advertiser_ids[0] if advertiser_ids else ""
    )

    payload = {
        "access_token": data["access_token"],
        "advertiser_id": selected_advertiser_id,
        "advertiser_ids": advertiser_ids,
        "scope": data.get("scope", []),
    }
    saved = token_store.save("tiktok_ads", payload)
    print(f"\nTikTok Ads authentication succeeded! Saved to {saved}")
    print(f"  Advertiser ID : {selected_advertiser_id or '(none returned)'}")
    if len(advertiser_ids) > 1 and not settings.tiktok_advertiser_id:
        print(
            f"  Available IDs : {', '.join(advertiser_ids)} "
            "(set TIKTOK_ADVERTISER_ID in .env to pin one)"
        )
    return payload


def load_tiktok_ads_tokens(token_store: TokenStore) -> dict[str, Any]:
    tokens = token_store.load("tiktok_ads")
    if not tokens:
        raise RuntimeError(
            "TikTok Ads is not authenticated yet. "
            "Run: python -m social_automation.cli auth tiktok-ads"
        )
    return tokens
