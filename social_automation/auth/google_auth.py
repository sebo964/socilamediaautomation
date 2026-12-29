"""Google Sheets OAuth 2.0 (desktop InstalledAppFlow) and Service Account authentication."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import Settings, TokenStore

GOOGLE_SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def authenticate_google(settings: Settings, token_store: TokenStore, *, open_browser: bool = True) -> Any:
    """Authenticate with Google Sheets API and save reusable credentials."""
    if settings.google_service_account_file:
        from google.oauth2 import service_account

        sa_path = Path(settings.google_service_account_file).expanduser()
        if not sa_path.exists():
            raise FileNotFoundError(f"Google service account file not found: {sa_path}")
        creds = service_account.Credentials.from_service_account_file(
            str(sa_path), scopes=GOOGLE_SHEETS_SCOPES
        )
        print(f"Google Service Account credentials verified from {sa_path}")
        return creds

    secrets_path = Path(settings.google_client_secrets_file).expanduser()
    if not secrets_path.exists():
        raise FileNotFoundError(
            f"Google OAuth client secrets file not found: {secrets_path}\n"
            "Download a Desktop App OAuth JSON from Google Cloud Console -> Credentials "
            "and set GOOGLE_CLIENT_SECRETS_FILE in .env (or use GOOGLE_SERVICE_ACCOUNT_FILE)."
        )

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), GOOGLE_SHEETS_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=open_browser)
    token_path = token_store.path_for("google")
    token_path.write_text(creds.to_json(), encoding="utf-8")
    print(f"Google OAuth token saved to {token_path}")
    return creds


def load_google_credentials(settings: Settings, token_store: TokenStore) -> Any:
    """Load existing Google credentials, refreshing OAuth tokens automatically if expired."""
    if settings.google_service_account_file:
        from google.oauth2 import service_account

        sa_path = Path(settings.google_service_account_file).expanduser()
        if not sa_path.exists():
            raise FileNotFoundError(f"Google service account file not found: {sa_path}")
        return service_account.Credentials.from_service_account_file(
            str(sa_path), scopes=GOOGLE_SHEETS_SCOPES
        )

    token_path = token_store.path_for("google")
    if not token_path.exists():
        raise RuntimeError(
            "Google is not authenticated yet. Run: python -m social_automation.cli auth google"
        )

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_file(str(token_path), GOOGLE_SHEETS_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds
