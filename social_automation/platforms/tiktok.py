"""TikTok Content Posting API v2 (organic inbox drafts) & Marketing API v1.3 (ad drafts)."""

from __future__ import annotations

import hashlib
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from ..auth.tiktok_auth import load_tiktok_ads_tokens, load_tiktok_organic_tokens
from ..config import Settings, TokenStore
from ..models import ContentRow, DraftResult, MediaType, PostType, parse_iso_timestamp
from .base import PlatformDrafter, PlatformError, is_local_file, safe_json

TIKTOK_OPEN_API_BASE = "https://open.tiktokapis.com"
TIKTOK_ADS_PROD_BASE = "https://business-api.tiktok.com/open_api/v1.3"
TIKTOK_ADS_SANDBOX_BASE = "https://sandbox-ads.tiktok.com/open_api/v1.3"

# Common ISO-2 country codes -> TikTok Marketing API GeoNames location_ids
COUNTRY_TO_TIKTOK_LOCATION_ID: dict[str, str] = {
    "US": "6252001",
    "CA": "6251999",
    "GB": "2635167",
    "UK": "2635167",
    "AU": "2077456",
    "NZ": "2186224",
    "FR": "3017382",
    "DE": "2921044",
    "ES": "2510769",
    "IT": "3175395",
    "NL": "2750405",
    "BR": "3469034",
    "MX": "3996063",
    "JP": "1861060",
    "KR": "1835841",
    "SG": "1880251",
    "AE": "290557",
    "ZA": "953987",
    "MU": "934292",
}

TIKTOK_OBJECTIVE_TO_OPT_GOAL: dict[str, tuple[str, str]] = {
    # objective_type -> (optimization_goal, billing_event)
    "TRAFFIC": ("CLICK", "CPC"),
    "REACH": ("REACH", "CPM"),
    "VIDEO_VIEWS": ("VIDEO_VIEW", "CPM"),
    "LEAD_GENERATION": ("LEAD_GENERATION", "OCPM"),
    "WEB_CONVERSIONS": ("CONVERT", "OCPM"),
    "APP_PROMOTION": ("INSTALL", "OCPM"),
}

# TikTok FILE_UPLOAD chunk rules: 5MB <= chunk_size <= 64MB (or single chunk if file <= 64MB)
CHUNK_SIZE_BYTES = 10 * 1024 * 1024
MAX_SINGLE_CHUNK_BYTES = 64 * 1024 * 1024


class TikTokDrafter(PlatformDrafter):
    """Drafts TikTok organic inbox uploads (v2) and DISABLED TikTok Ads (Marketing API v1.3)."""

    def __init__(
        self,
        settings: Settings,
        token_store: TokenStore,
        *,
        session: requests.Session | None = None,
    ) -> None:
        self.settings = settings
        self.token_store = token_store
        self.session = session or requests.Session()
        self.ads_base = (
            TIKTOK_ADS_SANDBOX_BASE if settings.tiktok_ads_use_sandbox else TIKTOK_ADS_PROD_BASE
        )

    def draft(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        if row.post_type == PostType.AD:
            return self.draft_ad(row, dry_run=dry_run)
        return self.draft_organic(row, dry_run=dry_run)

    # ------------------------------------------------------------------
    # 1. TikTok Organic Draft (Content Posting API v2 -> Creator Inbox)
    # ------------------------------------------------------------------

    def draft_organic(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        if dry_run:
            access_token = "<TIKTOK_ORGANIC_ACCESS_TOKEN>"
        else:
            tokens = load_tiktok_organic_tokens(self.settings, self.token_store)
            access_token = tokens["access_token"]

        if row.media_type == MediaType.VIDEO:
            return self._draft_organic_video(row, access_token, dry_run=dry_run)
        if row.media_type in (MediaType.IMAGE, MediaType.CAROUSEL):
            return self._draft_organic_photo(row, access_token, dry_run=dry_run)

        raise PlatformError(
            f"TikTok organic drafts require video, image, or carousel media (got '{row.media_type.value}')."
        )

    def _draft_organic_video(
        self, row: ContentRow, access_token: str, *, dry_run: bool
    ) -> DraftResult:
        endpoint = f"{TIKTOK_OPEN_API_BASE}/v2/post/publish/inbox/video/init/"
        media = row.primary_media_url
        local = is_local_file(media)

        notes = [
            "Sent to TikTok creator Inbox as an unpublished draft (open TikTok mobile app notifications to review, add caption/audio, and post).",
            "Note: TikTok allows up to 5 pending unposted inbox drafts per account in a 24h window.",
        ]

        if local:
            file_path = Path(media).expanduser()
            video_size = file_path.stat().st_size
            if video_size <= MAX_SINGLE_CHUNK_BYTES:
                chunk_size = video_size
                total_chunks = 1
            else:
                chunk_size = CHUNK_SIZE_BYTES
                total_chunks = math.ceil(video_size / chunk_size)
            payload = {
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": video_size,
                    "chunk_size": chunk_size,
                    "total_chunk_count": total_chunks,
                }
            }
        else:
            payload = {
                "source_info": {
                    "source": "PULL_FROM_URL",
                    "video_url": media,
                }
            }
            notes.append(
                "PULL_FROM_URL requires the media host domain to be verified in your TikTok Developer App."
            )

        if dry_run:
            return DraftResult(
                row_id=row.row_id,
                sheet_row_number=row.sheet_row_number,
                platform=row.platform.value,
                post_type=row.post_type.value,
                success=True,
                external_ids={"tiktok_inbox_publish_id": "DRY_RUN_TIKTOK_VIDEO_DRAFT"},
                notes=notes,
                dry_run=True,
                payload_preview={"endpoint": endpoint, "payload": payload},
            )

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        resp = self.session.post(
            endpoint, headers=headers, json=payload, timeout=self.settings.http_timeout_seconds
        )
        data = self._check_organic_response(resp, "Initializing TikTok inbox video draft")
        publish_id = str(data["publish_id"])

        if local:
            upload_url = data.get("upload_url")
            if not upload_url:
                raise PlatformError(f"TikTok FILE_UPLOAD init did not return upload_url: {data}")
            self._upload_video_chunks(Path(media).expanduser(), upload_url, chunk_size)

        final_status = self._poll_organic_status(publish_id, access_token)
        notes.append(f"TikTok upload status: {final_status}")

        return DraftResult(
            row_id=row.row_id,
            sheet_row_number=row.sheet_row_number,
            platform=row.platform.value,
            post_type=row.post_type.value,
            success=True,
            external_ids={"tiktok_inbox_publish_id": publish_id},
            notes=notes,
        )

    def _draft_organic_photo(
        self, row: ContentRow, access_token: str, *, dry_run: bool
    ) -> DraftResult:
        endpoint = f"{TIKTOK_OPEN_API_BASE}/v2/post/publish/content/init/"
        for url in row.media_urls:
            if is_local_file(url):
                raise PlatformError(
                    "TikTok Content Posting API photo drafts require public HTTPS URLs (PULL_FROM_URL) on a verified domain."
                )

        payload = {
            "post_info": {
                "title": (row.title or row.caption)[:90],
                "description": row.caption[:4000],
            },
            "source_info": {
                "source": "PULL_FROM_URL",
                "photo_cover_index": 0,
                "photo_images": row.media_urls,
            },
            "post_mode": "MEDIA_UPLOAD",  # MEDIA_UPLOAD sends photo draft to creator Inbox
            "media_type": "PHOTO",
        }
        notes = [
            "Sent photo draft to TikTok creator Inbox (post_mode=MEDIA_UPLOAD); finalize and publish inside the TikTok mobile app."
        ]

        if dry_run:
            return DraftResult(
                row_id=row.row_id,
                sheet_row_number=row.sheet_row_number,
                platform=row.platform.value,
                post_type=row.post_type.value,
                success=True,
                external_ids={"tiktok_inbox_publish_id": "DRY_RUN_TIKTOK_PHOTO_DRAFT"},
                notes=notes,
                dry_run=True,
                payload_preview={"endpoint": endpoint, "payload": payload},
            )

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        resp = self.session.post(
            endpoint, headers=headers, json=payload, timeout=self.settings.http_timeout_seconds
        )
        data = self._check_organic_response(resp, "Initializing TikTok inbox photo draft")
        publish_id = str(data["publish_id"])
        final_status = self._poll_organic_status(publish_id, access_token)
        notes.append(f"TikTok upload status: {final_status}")

        return DraftResult(
            row_id=row.row_id,
            sheet_row_number=row.sheet_row_number,
            platform=row.platform.value,
            post_type=row.post_type.value,
            success=True,
            external_ids={"tiktok_inbox_publish_id": publish_id},
            notes=notes,
        )

    def _upload_video_chunks(self, file_path: Path, upload_url: str, chunk_size: int) -> None:
        total_size = file_path.stat().st_size
        with file_path.open("rb") as fh:
            offset = 0
            while offset < total_size:
                chunk = fh.read(chunk_size)
                end = offset + len(chunk) - 1
                resp = self.session.put(
                    upload_url,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{total_size}",
                    },
                    data=chunk,
                    timeout=max(self.settings.http_timeout_seconds, 120),
                )
                if resp.status_code not in (200, 201, 206):
                    raise PlatformError(
                        f"TikTok video chunk upload failed (HTTP {resp.status_code}): {resp.text}"
                    )
                offset += len(chunk)

    def _poll_organic_status(
        self, publish_id: str, access_token: str, max_attempts: int = 20, sleep_sec: float = 3.0
    ) -> str:
        url = f"{TIKTOK_OPEN_API_BASE}/v2/post/publish/status/fetch/"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        last_status = "PROCESSING_UPLOAD"
        for _ in range(max_attempts):
            resp = self.session.post(
                url,
                headers=headers,
                json={"publish_id": publish_id},
                timeout=self.settings.http_timeout_seconds,
            )
            data = self._check_organic_response(resp, f"Polling TikTok publish_id {publish_id}")
            last_status = str(data.get("status", ""))
            if last_status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
                return last_status
            if last_status == "FAILED":
                reason = data.get("fail_reason", "unknown")
                raise PlatformError(f"TikTok draft upload failed ({publish_id}): {reason}")
            time.sleep(sleep_sec)
        return last_status

    def _check_organic_response(self, resp: requests.Response, context: str) -> dict[str, Any]:
        body = safe_json(resp)
        err = body.get("error") or {}
        err_code = err.get("code") if isinstance(err, dict) else None
        if not resp.ok or (err_code and err_code != "ok"):
            msg = err.get("message") if isinstance(err, dict) else resp.text
            raise PlatformError(
                f"TikTok Content Posting API error during {context} "
                f"(HTTP {resp.status_code}, code={err_code}): {msg}"
            )
        return body.get("data") or {}

    # ------------------------------------------------------------------
    # 2. TikTok Ad Draft (Marketing API v1.3 -> Campaign / AdGroup / Ad DISABLE)
    # ------------------------------------------------------------------

    def draft_ad(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        if dry_run:
            stored = self.token_store.load("tiktok_ads") or {}
            access_token = stored.get("access_token", "<TIKTOK_ADS_ACCESS_TOKEN>")
            advertiser_id = self.settings.tiktok_advertiser_id or stored.get(
                "advertiser_id", "<TIKTOK_ADVERTISER_ID>"
            )
        else:
            stored = load_tiktok_ads_tokens(self.token_store)
            access_token = stored["access_token"]
            advertiser_id = self.settings.tiktok_advertiser_id or stored.get("advertiser_id", "")
            if not advertiser_id:
                raise PlatformError(
                    "Missing TikTok advertiser_id. Set TIKTOK_ADVERTISER_ID in .env or re-run 'auth tiktok-ads'."
                )

        identity_id = self.settings.tiktok_identity_id
        identity_type = self.settings.tiktok_identity_type or "CUSTOMIZED_USER"
        if not dry_run and not identity_id:
            raise PlatformError(
                "TIKTOK_IDENTITY_ID is required by TikTok Marketing API v1.3 for ad creation. "
                "Set TIKTOK_IDENTITY_ID and TIKTOK_IDENTITY_TYPE in .env."
            )

        notes = [
            "All TikTok Ads objects (Campaign, Ad Group, Ad) created with operation_status=DISABLE so no budget spends until reviewed in TikTok Ads Manager."
        ]

        objective = row.objective or "TRAFFIC"
        opt_goal, billing_event = TIKTOK_OBJECTIVE_TO_OPT_GOAL.get(objective, ("CLICK", "CPC"))
        placements = row.ad_placements or ["PLACEMENT_TIKTOK"]
        location_ids = resolve_tiktok_location_ids(row.countries)

        if row.scheduled_time:
            start_dt = parse_iso_timestamp(row.scheduled_time)
        else:
            start_dt = datetime.now(timezone.utc) + timedelta(hours=1)
        schedule_start_time = start_dt.strftime("%Y-%m-%d %H:%M:%S")

        campaign_name = row.campaign_name or f"[DRAFT] {row.title or row.row_id}"
        adgroup_name = f"[DRAFT] {row.title or row.row_id} - AdGroup"
        ad_name = f"[DRAFT] {row.title or row.row_id} - Ad"

        campaign_payload = {
            "advertiser_id": advertiser_id,
            "campaign_name": campaign_name,
            "objective_type": objective,
            "budget_mode": "BUDGET_MODE_INFINITE",
            "operation_status": "DISABLE",
        }

        adgroup_payload: dict[str, Any] = {
            "advertiser_id": advertiser_id,
            "campaign_id": row.campaign_id or "<CREATED_CAMPAIGN_ID>",
            "adgroup_name": adgroup_name,
            "placement_type": "PLACEMENT_TYPE_NORMAL",
            "placements": placements,
            "location_ids": location_ids,
            "budget_mode": "BUDGET_MODE_DAY",
            "budget": float(row.daily_budget or 20.0),
            "schedule_type": "SCHEDULE_FROM_NOW",
            "schedule_start_time": schedule_start_time,
            "optimization_goal": opt_goal,
            "billing_event": billing_event,
            "bid_type": "BID_TYPE_NO_BID",
            "operation_status": "DISABLE",
        }

        ad_format = (
            "SINGLE_VIDEO"
            if row.media_type == MediaType.VIDEO
            else ("CAROUSEL_ADS" if row.media_type == MediaType.CAROUSEL else "SINGLE_IMAGE")
        )

        creative_item: dict[str, Any] = {
            "ad_name": ad_name,
            "ad_format": ad_format,
            "ad_text": (row.caption or row.title)[:100],
            "call_to_action": row.call_to_action or "LEARN_MORE",
            "landing_page_url": row.link_url,
            "identity_id": identity_id or "<TIKTOK_IDENTITY_ID>",
            "identity_type": identity_type,
            "operation_status": "DISABLE",
        }

        if dry_run:
            if row.media_type == MediaType.VIDEO:
                creative_item["video_id"] = "<UPLOADED_TIKTOK_VIDEO_ID>"
                if row.thumbnail_url:
                    creative_item["image_ids"] = ["<UPLOADED_THUMBNAIL_IMAGE_ID>"]
            else:
                creative_item["image_ids"] = [
                    f"<UPLOADED_TIKTOK_IMAGE_ID_{i + 1}>" for i, _ in enumerate(row.media_urls)
                ]

            ad_payload = {
                "advertiser_id": advertiser_id,
                "adgroup_id": "<CREATED_ADGROUP_ID>",
                "creatives": [creative_item],
            }
            return DraftResult(
                row_id=row.row_id,
                sheet_row_number=row.sheet_row_number,
                platform=row.platform.value,
                post_type=row.post_type.value,
                success=True,
                external_ids={
                    "campaign": row.campaign_id or "DRY_RUN_TT_CAMPAIGN",
                    "adgroup": "DRY_RUN_TT_ADGROUP",
                    "ad": "DRY_RUN_TT_AD",
                },
                notes=notes,
                dry_run=True,
                payload_preview={
                    "campaign": campaign_payload if not row.campaign_id else {"reused": row.campaign_id},
                    "adgroup": adgroup_payload,
                    "ad": ad_payload,
                },
            )

        # 1. Upload media assets to TikTok Ads Asset Library
        if row.media_type == MediaType.VIDEO:
            video_id = self._upload_ad_video(advertiser_id, row.primary_media_url, access_token)
            creative_item["video_id"] = video_id
            if row.thumbnail_url:
                thumb_id = self._upload_ad_image(advertiser_id, row.thumbnail_url, access_token)
                creative_item["image_ids"] = [thumb_id]
        else:
            image_ids = [
                self._upload_ad_image(advertiser_id, url, access_token) for url in row.media_urls
            ]
            creative_item["image_ids"] = image_ids

        # 2. Campaign (DISABLE)
        if row.campaign_id:
            campaign_id = row.campaign_id
        else:
            camp_data = self._ads_post("/campaign/create/", campaign_payload, access_token)
            campaign_id = str(camp_data["campaign_id"])

        # 3. Ad Group (DISABLE)
        adgroup_payload["campaign_id"] = campaign_id
        adgroup_data = self._ads_post("/adgroup/create/", adgroup_payload, access_token)
        adgroup_id = str(adgroup_data["adgroup_id"])

        # 4. Ad (DISABLE)
        ad_payload = {
            "advertiser_id": advertiser_id,
            "adgroup_id": adgroup_id,
            "creatives": [creative_item],
        }
        ad_data = self._ads_post("/ad/create/", ad_payload, access_token)
        ad_ids = ad_data.get("ad_ids") or []
        ad_id = str(ad_ids[0]) if ad_ids else str(ad_data.get("ad_id", ""))

        return DraftResult(
            row_id=row.row_id,
            sheet_row_number=row.sheet_row_number,
            platform=row.platform.value,
            post_type=row.post_type.value,
            success=True,
            external_ids={
                "campaign": campaign_id,
                "adgroup": adgroup_id,
                "ad": ad_id,
            },
            notes=notes,
        )

    def _upload_ad_video(self, advertiser_id: str, source: str, access_token: str) -> str:
        url = f"{self.ads_base}/file/video/ad/upload/"
        if is_local_file(source):
            path = Path(source).expanduser()
            file_bytes = path.read_bytes()
            signature = hashlib.md5(file_bytes).hexdigest()  # noqa: S324 - required by TikTok API
            resp = self.session.post(
                url,
                headers={"Access-Token": access_token},
                data={
                    "advertiser_id": advertiser_id,
                    "upload_type": "UPLOAD_BY_FILE",
                    "video_signature": signature,
                    "file_name": path.name,
                },
                files={"video_file": (path.name, file_bytes)},
                timeout=max(self.settings.http_timeout_seconds, 120),
            )
            data = self._check_ads_response(resp, "Uploading TikTok ad video file")
        else:
            file_name = Path(source.split("?", 1)[0]).name or f"video_{int(time.time())}.mp4"
            data = self._ads_post(
                "/file/video/ad/upload/",
                {
                    "advertiser_id": advertiser_id,
                    "upload_type": "UPLOAD_BY_URL",
                    "video_url": source,
                    "file_name": file_name,
                },
                access_token,
            )

        if isinstance(data, list) and data:
            video_id = data[0].get("video_id")
        else:
            video_id = data.get("video_id") if isinstance(data, dict) else None
        if not video_id:
            raise PlatformError(f"TikTok /file/video/ad/upload/ did not return video_id: {data}")
        return str(video_id)

    def _upload_ad_image(self, advertiser_id: str, source: str, access_token: str) -> str:
        url = f"{self.ads_base}/file/image/ad/upload/"
        if is_local_file(source):
            path = Path(source).expanduser()
            file_bytes = path.read_bytes()
            signature = hashlib.md5(file_bytes).hexdigest()  # noqa: S324 - required by TikTok API
            resp = self.session.post(
                url,
                headers={"Access-Token": access_token},
                data={
                    "advertiser_id": advertiser_id,
                    "upload_type": "UPLOAD_BY_FILE",
                    "image_signature": signature,
                    "file_name": path.name,
                },
                files={"image_file": (path.name, file_bytes)},
                timeout=self.settings.http_timeout_seconds,
            )
            data = self._check_ads_response(resp, "Uploading TikTok ad image file")
        else:
            file_name = Path(source.split("?", 1)[0]).name or f"image_{int(time.time())}.jpg"
            data = self._ads_post(
                "/file/image/ad/upload/",
                {
                    "advertiser_id": advertiser_id,
                    "upload_type": "UPLOAD_BY_URL",
                    "image_url": source,
                    "file_name": file_name,
                },
                access_token,
            )

        image_id = data.get("image_id") if isinstance(data, dict) else None
        if not image_id:
            raise PlatformError(f"TikTok /file/image/ad/upload/ did not return image_id: {data}")
        return str(image_id)

    def _ads_post(
        self, endpoint_path: str, payload: dict[str, Any], access_token: str
    ) -> Any:
        url = f"{self.ads_base}{endpoint_path}"
        resp = self.session.post(
            url,
            headers={
                "Access-Token": access_token,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=self.settings.http_timeout_seconds,
        )
        return self._check_ads_response(resp, f"POST {endpoint_path}")

    def _check_ads_response(self, resp: requests.Response, context: str) -> Any:
        body = safe_json(resp)
        if not resp.ok or body.get("code") != 0:
            raise PlatformError(
                f"TikTok Marketing API error during {context} "
                f"(HTTP {resp.status_code}, code={body.get('code')}): "
                f"{body.get('message') or body.get('raw') or resp.text}"
            )
        return body.get("data")


def resolve_tiktok_location_ids(countries: list[str]) -> list[str]:
    """Convert ISO-2 country codes (or pass-through numeric IDs) to TikTok GeoNames IDs."""
    resolved: list[str] = []
    for item in countries:
        code = item.strip().upper()
        if not code:
            continue
        if code.isdigit():
            resolved.append(code)
        elif code in COUNTRY_TO_TIKTOK_LOCATION_ID:
            resolved.append(COUNTRY_TO_TIKTOK_LOCATION_ID[code])
        else:
            raise PlatformError(
                f"Unknown TikTok country code '{code}'. Either pass a numeric TikTok GeoNames "
                f"location_id in the 'countries' column or add '{code}' to COUNTRY_TO_TIKTOK_LOCATION_ID."
            )
    return resolved or [COUNTRY_TO_TIKTOK_LOCATION_ID["US"]]
