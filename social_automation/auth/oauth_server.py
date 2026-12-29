"""Local HTTP callback server and PKCE helpers for interactive OAuth 2.0 flows."""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import urllib.parse
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer


@dataclass
class OAuthCallbackResult:
    params: dict[str, str]
    path: str


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a (code_verifier, code_challenge) S256 PKCE pair."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def generate_state() -> str:
    return secrets.token_urlsafe(24)


def wait_for_oauth_callback(
    auth_url: str,
    redirect_uri: str,
    *,
    expected_state: str | None = None,
    timeout_seconds: int = 300,
    open_browser: bool = True,
) -> OAuthCallbackResult:
    """Start a one-shot local HTTP server matching redirect_uri and wait for the OAuth redirect.

    If redirect_uri is not localhost/127.0.0.1 (for example, an HTTPS ngrok tunnel required by
    Meta or TikTok), prompts the user to paste the full redirected URL instead.
    """
    parsed = urllib.parse.urlparse(redirect_uri)
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    is_local_http = parsed.scheme == "http" and host in ("localhost", "127.0.0.1")

    print("\nAuthorize this application by opening the URL below:\n")
    print(f"  {auth_url}\n")

    if not is_local_http:
        if open_browser:
            webbrowser.open(auth_url)
        print(
            f"Note: redirect_uri ({redirect_uri}) is not plain http://localhost.\n"
            "After authorizing in your browser, copy the FULL redirected URL from the address bar"
            " (containing ?code=... or ?auth_code=...) and paste it below."
        )
        pasted = input("Redirected URL: ").strip()
        pasted_parsed = urllib.parse.urlparse(pasted)
        raw_params = urllib.parse.parse_qs(pasted_parsed.query)
        params = {k: v[0] for k, v in raw_params.items() if v}
        _verify_state(params, expected_state)
        return OAuthCallbackResult(params=params, path=pasted_parsed.path)

    captured: dict[str, OAuthCallbackResult] = {}
    done_event = threading.Event()

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req = urllib.parse.urlparse(self.path)
            if parsed.path and req.path != parsed.path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not Found")
                return

            raw_params = urllib.parse.parse_qs(req.query)
            params = {k: v[0] for k, v in raw_params.items() if v}
            captured["result"] = OAuthCallbackResult(params=params, path=req.path)

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body style='font-family:sans-serif;padding:2rem'>"
                b"<h2>Authorization received</h2>"
                b"<p>You can close this tab and return to your terminal.</p>"
                b"</body></html>"
            )
            done_event.set()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = HTTPServer((host, port), CallbackHandler)
    server.timeout = 1.0

    def serve() -> None:
        while not done_event.is_set():
            server.handle_request()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    if open_browser:
        webbrowser.open(auth_url)

    print(f"Waiting for OAuth callback on http://{host}:{port}{parsed.path or '/'} ...")
    if not done_event.wait(timeout=timeout_seconds):
        server.server_close()
        raise TimeoutError(f"Timed out after {timeout_seconds}s waiting for OAuth callback.")

    server.server_close()
    result = captured["result"]
    _verify_state(result.params, expected_state)
    return result


def _verify_state(params: dict[str, str], expected_state: str | None) -> None:
    if "error" in params:
        desc = params.get("error_description") or params.get("error_reason") or ""
        raise RuntimeError(f"OAuth provider returned error '{params['error']}': {desc}")
    if expected_state and params.get("state") != expected_state:
        raise RuntimeError(
            "OAuth state mismatch (possible CSRF or stale browser tab). Please retry."
        )
