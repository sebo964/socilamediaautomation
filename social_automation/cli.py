"""CLI runner for Google Sheets -> Meta & TikTok organic and ad drafting automation."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from .auth.google_auth import authenticate_google, load_google_credentials
from .auth.meta_auth import authenticate_meta
from .auth.tiktok_auth import authenticate_tiktok_ads, authenticate_tiktok_organic
from .config import Settings, TokenStore
from .models import ContentRow, DraftResult, Platform
from .platforms.meta import MetaDrafter
from .platforms.tiktok import TikTokDrafter
from .sheets_client import GoogleSheetsClient


def load_rows_from_csv(
    csv_path: str | Path,
    *,
    status_filter: str | None = "READY",
    platform_filter: str | None = None,
) -> tuple[list[ContentRow], list[tuple[int, str]]]:
    """Read rows from a local CSV file using the same schema as Google Sheets."""
    path = Path(csv_path).expanduser()
    rows: list[ContentRow] = []
    parse_errors: list[tuple[int, str]] = []

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, raw in enumerate(reader, start=2):
            normalized = {
                (k or "").strip().lower(): (v or "").strip() for k, v in raw.items()
            }
            if not any(normalized.values()):
                continue
            if status_filter and normalized.get("status", "").upper() != status_filter.upper():
                continue
            if platform_filter:
                rp = normalized.get("platform", "").lower()
                if platform_filter.lower() == "meta":
                    if rp not in ("meta", "facebook", "instagram"):
                        continue
                elif rp != platform_filter.lower():
                    continue
            try:
                rows.append(ContentRow.from_sheet_dict(idx, normalized))
            except ValueError as exc:
                parse_errors.append((idx, str(exc)))

    return rows, parse_errors


def run_sync(
    settings: Settings,
    token_store: TokenStore,
    *,
    platform_filter: str | None = None,
    status_filter: str = "READY",
    dry_run: bool = False,
    csv_path: str | None = None,
    meta_drafter: MetaDrafter | None = None,
    tiktok_drafter: TikTokDrafter | None = None,
    sheets_client: GoogleSheetsClient | None = None,
) -> list[DraftResult]:
    """Read queued rows and draft them on Meta and/or TikTok, writing status back to Sheets."""
    if csv_path:
        rows, parse_errors = load_rows_from_csv(
            csv_path, status_filter=status_filter, platform_filter=platform_filter
        )
        client = None
    else:
        client = sheets_client
        if client is None:
            creds = load_google_credentials(settings, token_store)
            client = GoogleSheetsClient(
                settings.google_sheet_id, settings.google_sheet_tab, creds
            )
        rows, parse_errors = client.fetch_rows(
            status_filter=status_filter, platform_filter=platform_filter
        )

    results: list[DraftResult] = []

    for row_num, err in parse_errors:
        results.append(
            DraftResult(
                row_id=f"ROW-{row_num}",
                sheet_row_number=row_num,
                platform="unknown",
                post_type="unknown",
                success=False,
                error=err,
                dry_run=dry_run,
            )
        )
        if client and not dry_run:
            client.update_row_status(row_num, status="ERROR", last_error=err)

    meta = meta_drafter or MetaDrafter(settings, token_store)
    tiktok = tiktok_drafter or TikTokDrafter(settings, token_store)

    for row in rows:
        validation_errors = row.validate()
        if validation_errors:
            err_msg = "; ".join(validation_errors)
            results.append(
                DraftResult(
                    row_id=row.row_id,
                    sheet_row_number=row.sheet_row_number,
                    platform=row.platform.value,
                    post_type=row.post_type.value,
                    success=False,
                    error=err_msg,
                    dry_run=dry_run,
                )
            )
            if client and not dry_run:
                client.update_row_status(
                    row.sheet_row_number, status="ERROR", last_error=err_msg
                )
            continue

        drafter = (
            tiktok
            if row.platform == Platform.TIKTOK
            else meta
        )
        try:
            res = drafter.draft(row, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001
            res = DraftResult(
                row_id=row.row_id,
                sheet_row_number=row.sheet_row_number,
                platform=row.platform.value,
                post_type=row.post_type.value,
                success=False,
                error=str(exc),
                dry_run=dry_run,
            )

        results.append(res)
        if client and not dry_run:
            if res.success:
                client.update_row_status(
                    row.sheet_row_number,
                    status="DRAFTED",
                    external_draft_id=res.format_external_id(),
                    last_error="",
                )
            else:
                client.update_row_status(
                    row.sheet_row_number,
                    status="ERROR",
                    last_error=res.error,
                )

    return results


def _cmd_auth(args: argparse.Namespace, settings: Settings, token_store: TokenStore) -> int:
    open_browser = not args.no_browser
    targets = (
        ["google", "meta", "tiktok-organic", "tiktok-ads"]
        if args.provider == "all"
        else [args.provider]
    )
    for target in targets:
        print(f"\n=== Authenticating: {target} ===")
        if target == "google":
            authenticate_google(settings, token_store, open_browser=open_browser)
        elif target == "meta":
            authenticate_meta(settings, token_store, open_browser=open_browser)
        elif target == "tiktok-organic":
            authenticate_tiktok_organic(settings, token_store, open_browser=open_browser)
        elif target == "tiktok-ads":
            authenticate_tiktok_ads(settings, token_store, open_browser=open_browser)
    return 0


def _cmd_init_sheet(_args: argparse.Namespace, settings: Settings, token_store: TokenStore) -> int:
    creds = load_google_credentials(settings, token_store)
    client = GoogleSheetsClient(settings.google_sheet_id, settings.google_sheet_tab, creds)
    headers = client.ensure_headers()
    print(f"Sheet '{settings.google_sheet_tab}' headers ready ({len(headers)} columns):")
    print("  " + ", ".join(headers))
    return 0


def _cmd_status(_args: argparse.Namespace, settings: Settings, token_store: TokenStore) -> int:
    print(f"Token directory: {token_store.token_dir}")
    print(f"Google Sheet   : {settings.google_sheet_id or '(unset)'} [{settings.google_sheet_tab}]")
    providers = [
        ("google", "Google Sheets"),
        ("meta", "Meta (FB Page / IG / Ads)"),
        ("tiktok_organic", "TikTok Organic (v2)"),
        ("tiktok_ads", "TikTok Ads (v1.3)"),
    ]
    for key, label in providers:
        data = token_store.load(key)
        if key == "google" and settings.google_service_account_file:
            print(f"  [OK] {label}: service account ({settings.google_service_account_file})")
        elif data:
            extra = ""
            if key == "meta":
                extra = (
                    f"page={settings.meta_page_id or data.get('page_id', '')}, "
                    f"ig={settings.meta_ig_user_id or data.get('ig_user_id', '')}, "
                    f"ad_acct={settings.meta_ad_account_id or data.get('ad_account_id', '')}"
                )
            elif key == "tiktok_organic":
                extra = f"open_id={data.get('open_id', '')}"
            elif key == "tiktok_ads":
                extra = f"advertiser_id={settings.tiktok_advertiser_id or data.get('advertiser_id', '')}"
            print(f"  [OK] {label}" + (f" ({extra})" if extra else ""))
        else:
            print(f"  [--] {label}: not authenticated")
    return 0


def _cmd_validate(args: argparse.Namespace, settings: Settings, token_store: TokenStore) -> int:
    platform_filter = None if args.platform == "all" else args.platform
    if args.csv:
        rows, parse_errors = load_rows_from_csv(
            args.csv, status_filter=args.status or None, platform_filter=platform_filter
        )
    else:
        creds = load_google_credentials(settings, token_store)
        client = GoogleSheetsClient(settings.google_sheet_id, settings.google_sheet_tab, creds)
        rows, parse_errors = client.fetch_rows(
            status_filter=args.status or None, platform_filter=platform_filter
        )

    failures = 0
    for row_num, err in parse_errors:
        print(f"[INVALID] Sheet row {row_num}: {err}")
        failures += 1

    for row in rows:
        errs = row.validate()
        if errs:
            print(f"[INVALID] {row.row_id} (row {row.sheet_row_number}): {'; '.join(errs)}")
            failures += 1
        else:
            print(
                f"[VALID]   {row.row_id} (row {row.sheet_row_number}): "
                f"{row.platform.value}/{row.post_type.value}/{row.media_type.value}"
            )

    print(f"\nChecked {len(rows) + len(parse_errors)} row(s): {failures} invalid.")
    return 1 if failures else 0


def _cmd_sync(args: argparse.Namespace, settings: Settings, token_store: TokenStore) -> int:
    platform_filter = None if args.platform == "all" else args.platform
    results = run_sync(
        settings,
        token_store,
        platform_filter=platform_filter,
        status_filter=args.status,
        dry_run=args.dry_run,
        csv_path=args.csv,
    )

    if args.json:
        output = [
            {
                "row_id": r.row_id,
                "sheet_row_number": r.sheet_row_number,
                "platform": r.platform,
                "post_type": r.post_type,
                "success": r.success,
                "dry_run": r.dry_run,
                "external_ids": r.external_ids,
                "notes": r.notes,
                "error": r.error,
                "payload_preview": r.payload_preview,
            }
            for r in results
        ]
        print(json.dumps(output, indent=2))
    else:
        if not results:
            print(f"No rows matched status='{args.status}' and platform='{args.platform}'.")
            return 0
        for r in results:
            tag = "DRY-RUN" if r.dry_run else ("OK" if r.success else "ERROR")
            print(f"[{tag}] {r.row_id} (row {r.sheet_row_number}) [{r.platform}/{r.post_type}]")
            if r.external_ids:
                print(f"    IDs  : {r.format_external_id()}")
            for note in r.notes:
                print(f"    Note : {note}")
            if r.error:
                print(f"    Error: {r.error}")
            if r.dry_run and r.payload_preview:
                print(f"    Plan : {json.dumps(r.payload_preview, indent=2)}")

    return 1 if any(not r.success for r in results) else 0


def _cmd_publish_ig(args: argparse.Namespace, settings: Settings, token_store: TokenStore) -> int:
    meta = MetaDrafter(settings, token_store)
    media_id = meta.publish_instagram_container(args.container_id)
    print(f"Published Instagram media ID: {media_id}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="social_automation",
        description="Read a Google Sheet queue and draft organic posts & ads on Meta and TikTok.",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to .env configuration file (defaults to social_automation/.env).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_auth = sub.add_parser("auth", help="Run interactive OAuth authentication for a platform.")
    p_auth.add_argument(
        "provider",
        choices=["google", "meta", "tiktok-organic", "tiktok-ads", "all"],
        help="Which provider to authenticate.",
    )
    p_auth.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the OAuth URL instead of automatically opening a web browser.",
    )

    sub.add_parser("status", help="Show authentication and account configuration status.")
    sub.add_parser("init-sheet", help="Write the expected column headers to row 1 of the Google Sheet.")

    p_val = sub.add_parser("validate", help="Validate rows without calling Meta or TikTok APIs.")
    p_val.add_argument("--platform", choices=["all", "meta", "facebook", "instagram", "tiktok"], default="all")
    p_val.add_argument("--status", default="READY", help="Only inspect rows matching this status (empty for all).")
    p_val.add_argument("--csv", default=None, help="Read from a local CSV file instead of Google Sheets.")

    p_sync = sub.add_parser("sync", help="Draft queued rows on Meta and/or TikTok.")
    p_sync.add_argument("--platform", choices=["all", "meta", "facebook", "instagram", "tiktok"], default="all")
    p_sync.add_argument("--status", default="READY", help="Only process rows matching this status.")
    p_sync.add_argument("--dry-run", action="store_true", help="Build and print payloads without making API calls or editing the sheet.")
    p_sync.add_argument("--csv", default=None, help="Read from a local CSV file instead of Google Sheets.")
    p_sync.add_argument("--json", action="store_true", help="Print structured JSON output.")

    p_ig = sub.add_parser("publish-ig", help="Publish a previously staged Instagram container ID.")
    p_ig.add_argument("container_id", help="Instagram media container creation_id.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings.load(args.env_file)
    token_store = TokenStore(settings.token_dir)

    dispatch: dict[str, Any] = {
        "auth": _cmd_auth,
        "status": _cmd_status,
        "init-sheet": _cmd_init_sheet,
        "validate": _cmd_validate,
        "sync": _cmd_sync,
        "publish-ig": _cmd_publish_ig,
    }
    try:
        return int(dispatch[args.command](args, settings, token_store))
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
