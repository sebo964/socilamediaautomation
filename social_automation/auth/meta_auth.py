"""Meta OAuth 2.0 flow for Facebook Page, Instagram Business Account, and Marketing API."""

from __future__ import annotations

import time
import urllib.parse
from typing import Any

import requests

from ..config import Settings, TokenStore
from .oauth_server import generate_state, wait_for_oauth_callback

# Scopes needed for:
# - Facebook Page organic drafts (pages_manage_posts, pages_read_engagement, pages_show_list)
# - Instagram Business Account staging (instagram_basic, instagram_content_publish)
# - Meta Marketing API ad drafts (ads_management, ads_read, business_management)
META_SCOPES = [
    "pages_show_list",
    "pages_read_engagement",
    "pages_manage_posts",
    "instagram_basic",
    "instagram_content_publish",
    "ads_management",
    "ads_read",
    "business_management",
]


def build_meta_auth_url(settings: Settings, state: str) -> str:
    params = {
        "client_id": settings.meta_app_id,
        "redirect_uri": settings.meta_redirect_uri,
        "state": state,
        "scope": ",".join(META_SCOPES),
        "response_type": "code",
    }
    return (
        f"https://www.facebook.com/{settings.meta_api_version}/dialog/oauth?"
        + urllib.parse.urlencode(params)
    )


def authenticate_meta(
    settings: Settings,
    token_store: TokenStore,
    *,
    open_browser: bool = True,
) -> dict[str, Any]:
    """Run Meta OAuth, upgrade to long-lived user token, and discover Page/IG/Ad accounts."""
    if not settings.meta_app_id or not settings.meta_app_secret:
        raise ValueError("META_APP_ID and META_APP_SECRET must be set in .env")

    state = generate_state()
    auth_url = build_meta_auth_url(settings, state)
    callback = wait_for_oauth_callback(
        auth_url,
        settings.meta_redirect_uri,
        expected_state=state,
        open_browser=open_browser,
    )

    code = callback.params.get("code")
    if not code:
        raise RuntimeError("Meta OAuth callback did not contain 'code'.")

    graph_base = f"https://graph.facebook.com/{settings.meta_api_version}"

    # 1. Exchange authorization code for short-lived User Access Token
    short_resp = requests.get(
        f"{graph_base}/oauth/access_token",
        params={
            "client_id": settings.meta_app_id,
            "client_secret": settings.meta_app_secret,
            "redirect_uri": settings.meta_redirect_uri,
            "code": code,
        },
        timeout=settings.http_timeout_seconds,
    )
    _raise_for_meta_error(short_resp, "Exchanging Meta authorization code")
    short_token = short_resp.json()["access_token"]

    # 2. Exchange short-lived token for 60-day long-lived User Access Token
    long_resp = requests.get(
        f"{graph_base}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": settings.meta_app_id,
            "client_secret": settings.meta_app_secret,
            "fb_exchange_token": short_token,
        },
        timeout=settings.http_timeout_seconds,
    )
    _raise_for_meta_error(long_resp, "Exchanging for long-lived Meta user token")
    long_data = long_resp.json()
    user_access_token = long_data["access_token"]
    expires_in = int(long_data.get("expires_in", 60 * 24 * 3600))

    # 3. Discover managed Facebook Pages (each carries a non-expiring Page Access Token
    #    when requested via a long-lived user token) and linked Instagram Business Accounts
    pages_resp = requests.get(
        f"{graph_base}/me/accounts",
        params={
            "fields": "id,name,access_token,instagram_business_account{id,username}",
            "access_token": user_access_token,
        },
        timeout=settings.http_timeout_seconds,
    )
    _raise_for_meta_error(pages_resp, "Fetching managed Facebook Pages")
    pages = pages_resp.json().get("data", [])

    # 4. Discover accessible Ad Accounts
    ad_accounts_resp = requests.get(
        f"{graph_base}/me/adaccounts",
        params={
            "fields": "id,account_id,name,currency,account_status",
            "access_token": user_access_token,
        },
        timeout=settings.http_timeout_seconds,
    )
    ad_accounts: list[dict[str, Any]] = []
    if ad_accounts_resp.ok:
        ad_accounts = ad_accounts_resp.json().get("data", [])

    selected_page = _select_page(pages, settings.meta_page_id)
    page_id = selected_page["id"] if selected_page else settings.meta_page_id
    page_access_token = selected_page.get("access_token", "") if selected_page else ""
    ig_account = (selected_page or {}).get("instagram_business_account") or {}
    ig_user_id = settings.meta_ig_user_id or ig_account.get("id", "")

    selected_ad_account_id = settings.meta_ad_account_id
    if not selected_ad_account_id and ad_accounts:
        selected_ad_account_id = str(ad_accounts[0].get("account_id", "")).removeprefix("act_")

    payload = {
        "user_access_token": user_access_token,
        "expires_at": int(time.time()) + expires_in,
        "page_id": page_id,
        "page_name": (selected_page or {}).get("name", ""),
        "page_access_token": page_access_token,
        "ig_user_id": ig_user_id,
        "ig_username": ig_account.get("username", ""),
        "ad_account_id": selected_ad_account_id,
        "available_pages": [
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "ig_user_id": (p.get("instagram_business_account") or {}).get("id", ""),
            }
            for p in pages
        ],
        "available_ad_accounts": [
            {
                "account_id": a.get("account_id"),
                "name": a.get("name"),
                "currency": a.get("currency"),
            }
            for a in ad_accounts
        ],
    }

    saved = token_store.save("meta", payload)
    print(f"\nMeta authentication succeeded! Saved to {saved}")
    print(f"  Facebook Page : {payload['page_name'] or '(none)'} ({payload['page_id'] or 'unset'})")
    print(f"  Instagram Biz : @{payload['ig_username'] or '(none)'} ({payload['ig_user_id'] or 'unset'})")
    print(f"  Ad Account ID : act_{payload['ad_account_id'] or 'unset'}")
    if len(pages) > 1 and not settings.meta_page_id:
        print("  Tip: Multiple pages found; set META_PAGE_ID in .env to pin a specific page.")
    if len(ad_accounts) > 1 and not settings.meta_ad_account_id:
        print("  Tip: Multiple ad accounts found; set META_AD_ACCOUNT_ID in .env to pin one.")
    return payload


def load_meta_tokens(token_store: TokenStore) -> dict[str, Any]:
    tokens = token_store.load("meta")
    if not tokens:
        raise RuntimeError(
            "Meta is not authenticated yet. Run: python -m social_automation.cli auth meta"
        )
    expires_at = int(tokens.get("expires_at", 0))
    if expires_at and time.time() > expires_at:
        raise RuntimeError(
            "Meta user access token has expired. Re-run: python -m social_automation.cli auth meta"
        )
    return tokens


def _select_page(pages: list[dict[str, Any]], preferred_page_id: str) -> dict[str, Any] | None:
    if not pages:
        return None
    if preferred_page_id:
        for page in pages:
            if str(page.get("id")) == str(preferred_page_id):
                return page
    return pages[0]


def _raise_for_meta_error(resp: requests.Response, context: str) -> None:
    if resp.ok:
        return
    try:
        err = resp.json().get("error", {})
        msg = f"{err.get('message', resp.text)} (code={err.get('code')}, subcode={err.get('error_subcode')})"
    except ValueError:
        msg = resp.text
    raise RuntimeError(f"{context} failed (HTTP {resp.status_code}): {msg}")
