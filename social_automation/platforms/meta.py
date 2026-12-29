"""Meta Graph API & Marketing API drafter for Facebook Page, Instagram Business, and Ads."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import requests

from ..auth.meta_auth import load_meta_tokens
from ..config import Settings, TokenStore
from ..models import (
    ContentRow,
    DraftResult,
    MediaType,
    Platform,
    PostType,
    parse_iso_timestamp,
)
from .base import PlatformDrafter, PlatformError, guess_is_video_url, is_local_file, safe_json

META_OBJECTIVE_TO_OPT_GOAL: dict[str, str] = {
    "OUTCOME_TRAFFIC": "LINK_CLICKS",
    "OUTCOME_AWARENESS": "REACH",
    "OUTCOME_ENGAGEMENT": "POST_ENGAGEMENT",
    "OUTCOME_LEADS": "LEAD_GENERATION",
    "OUTCOME_SALES": "OFFSITE_CONVERSIONS",
    "OUTCOME_APP_PROMOTION": "APP_INSTALLS",
}


class MetaDrafter(PlatformDrafter):
    """Drafts Facebook Page unpublished posts, Instagram staged containers, and PAUSED Meta ads."""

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
        self.graph_base = f"https://graph.facebook.com/{settings.meta_api_version}"

    def _tokens(self, dry_run: bool) -> dict[str, Any]:
        if dry_run:
            stored = self.token_store.load("meta") or {}
            return {
                "user_access_token": stored.get("user_access_token", "<META_USER_TOKEN>"),
                "page_access_token": stored.get("page_access_token", "<META_PAGE_TOKEN>"),
                "page_id": self.settings.meta_page_id or stored.get("page_id", "<META_PAGE_ID>"),
                "ig_user_id": self.settings.meta_ig_user_id or stored.get("ig_user_id", "<META_IG_USER_ID>"),
                "ad_account_id": self.settings.meta_ad_account_id
                or stored.get("ad_account_id", "<META_AD_ACCOUNT_ID>"),
            }
        stored = load_meta_tokens(self.token_store)
        return {
            "user_access_token": stored.get("user_access_token", ""),
            "page_access_token": stored.get("page_access_token", ""),
            "page_id": self.settings.meta_page_id or stored.get("page_id", ""),
            "ig_user_id": self.settings.meta_ig_user_id or stored.get("ig_user_id", ""),
            "ad_account_id": self.settings.meta_ad_account_id or stored.get("ad_account_id", ""),
        }

    def draft(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        if row.post_type == PostType.AD:
            return self.draft_ad(row, dry_run=dry_run)
        return self.draft_organic(row, dry_run=dry_run)

    # ------------------------------------------------------------------
    # Organic drafting (Facebook Page unpublished draft + IG container)
    # ------------------------------------------------------------------

    def draft_organic(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        tokens = self._tokens(dry_run)
        external_ids: dict[str, str] = {}
        notes: list[str] = []
        previews: dict[str, Any] = {}

        do_fb = row.platform in (Platform.META, Platform.FACEBOOK)
        do_ig = row.platform in (Platform.META, Platform.INSTAGRAM)

        if do_fb:
            fb_id, fb_preview, fb_notes = self._draft_facebook_organic(row, tokens, dry_run=dry_run)
            external_ids["fb_draft"] = fb_id
            previews["facebook"] = fb_preview
            notes.extend(fb_notes)

        if do_ig:
            if row.media_type == MediaType.TEXT and row.platform == Platform.META:
                notes.append(
                    "Skipped Instagram organic draft: Instagram does not support text-only posts."
                )
            else:
                ig_id, ig_preview, ig_notes = self._draft_instagram_organic(
                    row, tokens, dry_run=dry_run
                )
                external_ids["ig_container"] = ig_id
                previews["instagram"] = ig_preview
                notes.extend(ig_notes)

        return DraftResult(
            row_id=row.row_id,
            sheet_row_number=row.sheet_row_number,
            platform=row.platform.value,
            post_type=row.post_type.value,
            success=True,
            external_ids=external_ids,
            notes=notes,
            dry_run=dry_run,
            payload_preview=previews if dry_run else {},
        )

    def _draft_facebook_organic(
        self, row: ContentRow, tokens: dict[str, Any], *, dry_run: bool
    ) -> tuple[str, dict[str, Any], list[str]]:
        page_id = tokens["page_id"]
        page_token = tokens["page_access_token"]
        if not dry_run and (not page_id or not page_token):
            raise PlatformError(
                "Missing Facebook page_id or page_access_token. Run 'auth meta' and ensure you "
                "selected a Facebook Page you manage."
            )

        notes: list[str] = []
        unpublished_type = "DRAFT"
        schedule_fields: dict[str, Any] = {}
        if row.scheduled_time:
            ts = int(parse_iso_timestamp(row.scheduled_time).timestamp())
            unpublished_type = "SCHEDULED"
            schedule_fields["scheduled_publish_time"] = ts
            notes.append(f"Facebook post scheduled (unpublished) for {row.scheduled_time}.")
        else:
            notes.append("Facebook Page unpublished draft created (visible in Meta Business Suite -> Drafts).")

        caption = _compose_caption(row.title, row.caption)

        if row.media_type == MediaType.TEXT:
            endpoint = f"{self.graph_base}/{page_id}/feed"
            payload: dict[str, Any] = {
                "message": caption,
                "published": "false",
                "unpublished_content_type": unpublished_type,
                **schedule_fields,
            }
            if row.link_url:
                payload["link"] = row.link_url
            if dry_run:
                return "DRY_RUN_FB_POST", {"endpoint": endpoint, "payload": payload}, notes
            resp = self._post(endpoint, data={**payload, "access_token": page_token})
            return str(resp.get("id", "")), {"endpoint": endpoint, "payload": payload}, notes

        if row.media_type == MediaType.IMAGE:
            endpoint = f"{self.graph_base}/{page_id}/photos"
            payload = {
                "caption": caption,
                "published": "false",
                "unpublished_content_type": unpublished_type,
                **schedule_fields,
            }
            media = row.primary_media_url
            if not is_local_file(media):
                payload["url"] = media
            if dry_run:
                return "DRY_RUN_FB_PHOTO", {"endpoint": endpoint, "payload": payload}, notes
            if is_local_file(media):
                with Path(media).expanduser().open("rb") as fh:
                    resp = self._post(
                        endpoint,
                        data={**payload, "access_token": page_token},
                        files={"source": fh},
                    )
            else:
                resp = self._post(endpoint, data={**payload, "access_token": page_token})
            return str(resp.get("post_id") or resp.get("id", "")), {"endpoint": endpoint, "payload": payload}, notes

        if row.media_type == MediaType.VIDEO:
            endpoint = f"{self.graph_base}/{page_id}/videos"
            payload = {
                "description": row.caption,
                "title": row.title,
                "published": "false",
                "unpublished_content_type": unpublished_type,
                **schedule_fields,
            }
            media = row.primary_media_url
            if not is_local_file(media):
                payload["file_url"] = media
            if dry_run:
                return "DRY_RUN_FB_VIDEO", {"endpoint": endpoint, "payload": payload}, notes
            if is_local_file(media):
                with Path(media).expanduser().open("rb") as fh:
                    resp = self._post(
                        endpoint,
                        data={**payload, "access_token": page_token},
                        files={"source": fh},
                    )
            else:
                resp = self._post(endpoint, data={**payload, "access_token": page_token})
            return str(resp.get("id", "")), {"endpoint": endpoint, "payload": payload}, notes

        # CAROUSEL: upload each photo unpublished, then attach to unpublished Page feed draft
        photo_endpoint = f"{self.graph_base}/{page_id}/photos"
        feed_endpoint = f"{self.graph_base}/{page_id}/feed"
        if dry_run:
            preview = {
                "step_1_photos": [
                    {"endpoint": photo_endpoint, "url": u, "published": "false"}
                    for u in row.media_urls
                ],
                "step_2_feed": {
                    "endpoint": feed_endpoint,
                    "message": caption,
                    "published": "false",
                    "unpublished_content_type": unpublished_type,
                    **schedule_fields,
                },
            }
            return "DRY_RUN_FB_CAROUSEL", preview, notes

        media_fbids: list[dict[str, str]] = []
        for url in row.media_urls:
            p_resp = self._post(
                photo_endpoint,
                data={"url": url, "published": "false", "access_token": page_token},
            )
            media_fbids.append({"media_fbid": str(p_resp["id"])})

        feed_payload: dict[str, Any] = {
            "message": caption,
            "published": "false",
            "unpublished_content_type": unpublished_type,
            **schedule_fields,
            "access_token": page_token,
        }
        for i, item in enumerate(media_fbids):
            feed_payload[f"attached_media[{i}]"] = json.dumps(item)

        resp = self._post(feed_endpoint, data=feed_payload)
        return str(resp.get("id", "")), {"endpoint": feed_endpoint}, notes

    def _draft_instagram_organic(
        self, row: ContentRow, tokens: dict[str, Any], *, dry_run: bool
    ) -> tuple[str, dict[str, Any], list[str]]:
        ig_user_id = tokens["ig_user_id"]
        access_token = tokens["user_access_token"] or tokens["page_access_token"]
        if not dry_run and (not ig_user_id or not access_token):
            raise PlatformError(
                "Missing Instagram Business Account ID (META_IG_USER_ID) or Meta access token. "
                "Ensure your Instagram Business account is linked to your Facebook Page and re-run 'auth meta'."
            )

        endpoint = f"{self.graph_base}/{ig_user_id}/media"
        caption = _compose_caption(row.title, row.caption)
        notes = [
            "Instagram Graph API does not offer a native inbox drafts folder; created a staged "
            "media container WITHOUT publishing. Publish within 24h via "
            "`python -m social_automation.cli publish-ig <container_id>`."
        ]

        if row.media_type == MediaType.IMAGE:
            payload: dict[str, Any] = {
                "image_url": row.primary_media_url,
                "caption": caption,
            }
            if dry_run:
                return "DRY_RUN_IG_IMAGE_CONTAINER", {"endpoint": endpoint, "payload": payload}, notes
            resp = self._post(endpoint, data={**payload, "access_token": access_token})
            container_id = str(resp["id"])
            self._wait_for_ig_container(container_id, access_token)
            return container_id, {"endpoint": endpoint, "payload": payload}, notes

        if row.media_type == MediaType.VIDEO:
            payload = {
                "media_type": "REELS",
                "video_url": row.primary_media_url,
                "caption": caption,
            }
            if row.thumbnail_url:
                payload["cover_url"] = row.thumbnail_url
            if dry_run:
                return "DRY_RUN_IG_REEL_CONTAINER", {"endpoint": endpoint, "payload": payload}, notes
            resp = self._post(endpoint, data={**payload, "access_token": access_token})
            container_id = str(resp["id"])
            self._wait_for_ig_container(container_id, access_token)
            return container_id, {"endpoint": endpoint, "payload": payload}, notes

        if row.media_type == MediaType.CAROUSEL:
            child_payloads = []
            for url in row.media_urls:
                if guess_is_video_url(url):
                    child_payloads.append(
                        {"media_type": "VIDEO", "video_url": url, "is_carousel_item": "true"}
                    )
                else:
                    child_payloads.append({"image_url": url, "is_carousel_item": "true"})

            parent_preview = {
                "media_type": "CAROUSEL",
                "caption": caption,
                "children": "<CHILD_CONTAINER_IDS>",
            }
            if dry_run:
                return (
                    "DRY_RUN_IG_CAROUSEL_CONTAINER",
                    {"endpoint": endpoint, "children": child_payloads, "parent": parent_preview},
                    notes,
                )

            child_ids: list[str] = []
            for cp in child_payloads:
                c_resp = self._post(endpoint, data={**cp, "access_token": access_token})
                cid = str(c_resp["id"])
                self._wait_for_ig_container(cid, access_token)
                child_ids.append(cid)

            parent_resp = self._post(
                endpoint,
                data={
                    "media_type": "CAROUSEL",
                    "caption": caption,
                    "children": ",".join(child_ids),
                    "access_token": access_token,
                },
            )
            parent_id = str(parent_resp["id"])
            self._wait_for_ig_container(parent_id, access_token)
            return parent_id, {"endpoint": endpoint, "children": child_ids}, notes

        raise PlatformError(f"Unsupported Instagram media_type: {row.media_type.value}")

    def publish_instagram_container(self, creation_id: str) -> str:
        """Manually publish a previously staged Instagram media container."""
        tokens = self._tokens(dry_run=False)
        ig_user_id = tokens["ig_user_id"]
        access_token = tokens["user_access_token"] or tokens["page_access_token"]
        if not ig_user_id or not access_token:
            raise PlatformError("Meta Instagram credentials not configured.")
        resp = self._post(
            f"{self.graph_base}/{ig_user_id}/media_publish",
            data={"creation_id": creation_id, "access_token": access_token},
        )
        return str(resp.get("id", ""))

    def _wait_for_ig_container(
        self, container_id: str, access_token: str, max_attempts: int = 20, sleep_sec: float = 3.0
    ) -> None:
        url = f"{self.graph_base}/{container_id}"
        for _ in range(max_attempts):
            resp = self.session.get(
                url,
                params={"fields": "status_code,status", "access_token": access_token},
                timeout=self.settings.http_timeout_seconds,
            )
            data = self._check_response(resp, f"Polling IG container {container_id}")
            code = str(data.get("status_code", "")).upper()
            if code in ("FINISHED", "PUBLISHED", ""):
                return
            if code in ("ERROR", "EXPIRED"):
                raise PlatformError(
                    f"Instagram container {container_id} failed processing: {data}"
                )
            time.sleep(sleep_sec)

    # ------------------------------------------------------------------
    # Meta Marketing API Ad Draft (Campaign -> Ad Set -> Creative -> Ad, ALL PAUSED)
    # ------------------------------------------------------------------

    def draft_ad(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        tokens = self._tokens(dry_run)
        ad_account_id = tokens["ad_account_id"]
        user_token = tokens["user_access_token"]
        page_id = tokens["page_id"]
        ig_user_id = tokens["ig_user_id"]

        if not dry_run:
            if not ad_account_id or not user_token:
                raise PlatformError(
                    "Missing Meta ad_account_id or user_access_token. Run 'auth meta' and set META_AD_ACCOUNT_ID."
                )
            if not page_id:
                raise PlatformError(
                    "Missing Meta page_id for ad creative object_story_spec. Set META_PAGE_ID or re-run 'auth meta'."
                )

        notes: list[str] = [
            "All Meta ad objects (Campaign, Ad Set, Ad) created with status=PAUSED so no budget spends until reviewed in Ads Manager."
        ]

        publisher_platforms = self._resolve_ad_placements(row, ig_user_id, notes)
        objective = row.objective or "OUTCOME_TRAFFIC"
        optimization_goal = META_OBJECTIVE_TO_OPT_GOAL.get(objective, "LINK_CLICKS")
        daily_budget_minor = int(round((row.daily_budget or 10.0) * 100))

        campaign_name = row.campaign_name or f"[DRAFT] {row.title or row.row_id}"
        adset_name = f"[DRAFT] {row.title or row.row_id} - Ad Set"
        creative_name = f"[DRAFT] {row.title or row.row_id} - Creative"
        ad_name = f"[DRAFT] {row.title or row.row_id} - Ad"

        targeting: dict[str, Any] = {
            "geo_locations": {"countries": row.countries},
            "publisher_platforms": publisher_platforms,
        }

        campaign_payload = {
            "name": campaign_name,
            "objective": objective,
            "status": "PAUSED",
            "special_ad_categories": json.dumps(self.settings.meta_special_ad_categories),
        }
        adset_payload: dict[str, Any] = {
            "name": adset_name,
            "campaign_id": row.campaign_id or "<CREATED_CAMPAIGN_ID>",
            "daily_budget": daily_budget_minor,
            "billing_event": "IMPRESSIONS",
            "optimization_goal": optimization_goal,
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
            "targeting": json.dumps(targeting),
            "status": "PAUSED",
        }
        if row.scheduled_time:
            adset_payload["start_time"] = parse_iso_timestamp(row.scheduled_time).isoformat()

        object_story_spec: dict[str, Any] = {"page_id": page_id}
        if "instagram" in publisher_platforms and ig_user_id:
            object_story_spec["instagram_actor_id"] = ig_user_id

        cta = {
            "type": row.call_to_action or "LEARN_MORE",
            "value": {"link": row.link_url},
        }

        if dry_run:
            if row.media_type == MediaType.VIDEO:
                object_story_spec["video_data"] = {
                    "video_id": "<UPLOADED_VIDEO_ID>",
                    "message": row.caption,
                    "title": row.title,
                    **({"image_url": row.thumbnail_url} if row.thumbnail_url else {}),
                    "call_to_action": cta,
                }
            elif row.media_type == MediaType.CAROUSEL:
                object_story_spec["link_data"] = {
                    "link": row.link_url,
                    "message": row.caption,
                    "child_attachments": [
                        {
                            "link": row.link_url,
                            "name": row.title,
                            "image_hash": f"<UPLOADED_IMAGE_HASH_{i + 1}>",
                            "call_to_action": cta,
                        }
                        for i, _ in enumerate(row.media_urls)
                    ],
                }
            else:
                object_story_spec["link_data"] = {
                    "link": row.link_url,
                    "message": row.caption,
                    "name": row.title,
                    **({"image_hash": "<UPLOADED_IMAGE_HASH>"} if row.media_urls else {}),
                    "call_to_action": cta,
                }

            creative_payload = {
                "name": creative_name,
                "object_story_spec": object_story_spec,
            }
            ad_payload = {
                "name": ad_name,
                "adset_id": "<CREATED_ADSET_ID>",
                "creative": {"creative_id": "<CREATED_CREATIVE_ID>"},
                "status": "PAUSED",
            }
            return DraftResult(
                row_id=row.row_id,
                sheet_row_number=row.sheet_row_number,
                platform=row.platform.value,
                post_type=row.post_type.value,
                success=True,
                external_ids={
                    "campaign": row.campaign_id or "DRY_RUN_CAMPAIGN",
                    "adset": "DRY_RUN_ADSET",
                    "creative": "DRY_RUN_CREATIVE",
                    "ad": "DRY_RUN_AD",
                },
                notes=notes,
                dry_run=True,
                payload_preview={
                    "campaign": campaign_payload if not row.campaign_id else {"reused": row.campaign_id},
                    "adset": adset_payload,
                    "creative": creative_payload,
                    "ad": ad_payload,
                },
            )

        acct_base = f"{self.graph_base}/act_{ad_account_id}"

        # 1. Upload ad media asset(s)
        if row.media_type == MediaType.VIDEO:
            video_id = self._upload_ad_video(acct_base, row.primary_media_url, user_token)
            video_data: dict[str, Any] = {
                "video_id": video_id,
                "message": row.caption,
                "title": row.title,
                "call_to_action": cta,
            }
            if row.thumbnail_url:
                video_data["image_url"] = row.thumbnail_url
            object_story_spec["video_data"] = video_data
        elif row.media_type == MediaType.CAROUSEL:
            attachments = []
            for url in row.media_urls:
                img_hash = self._upload_ad_image(acct_base, url, user_token)
                attachments.append(
                    {
                        "link": row.link_url,
                        "name": row.title,
                        "image_hash": img_hash,
                        "call_to_action": cta,
                    }
                )
            object_story_spec["link_data"] = {
                "link": row.link_url,
                "message": row.caption,
                "child_attachments": attachments,
            }
        else:
            link_data: dict[str, Any] = {
                "link": row.link_url,
                "message": row.caption,
                "name": row.title,
                "call_to_action": cta,
            }
            if row.primary_media_url:
                link_data["image_hash"] = self._upload_ad_image(
                    acct_base, row.primary_media_url, user_token
                )
            object_story_spec["link_data"] = link_data

        # 2. Campaign (PAUSED)
        if row.campaign_id:
            campaign_id = row.campaign_id
        else:
            camp_resp = self._post(
                f"{acct_base}/campaigns",
                data={**campaign_payload, "access_token": user_token},
            )
            campaign_id = str(camp_resp["id"])

        # 3. Ad Set (PAUSED)
        adset_payload["campaign_id"] = campaign_id
        adset_resp = self._post(
            f"{acct_base}/adsets",
            data={**adset_payload, "access_token": user_token},
        )
        adset_id = str(adset_resp["id"])

        # 4. Ad Creative
        creative_resp = self._post(
            f"{acct_base}/adcreatives",
            data={
                "name": creative_name,
                "object_story_spec": json.dumps(object_story_spec),
                "access_token": user_token,
            },
        )
        creative_id = str(creative_resp["id"])

        # 5. Ad (PAUSED)
        ad_resp = self._post(
            f"{acct_base}/ads",
            data={
                "name": ad_name,
                "adset_id": adset_id,
                "creative": json.dumps({"creative_id": creative_id}),
                "status": "PAUSED",
                "access_token": user_token,
            },
        )
        ad_id = str(ad_resp["id"])

        return DraftResult(
            row_id=row.row_id,
            sheet_row_number=row.sheet_row_number,
            platform=row.platform.value,
            post_type=row.post_type.value,
            success=True,
            external_ids={
                "campaign": campaign_id,
                "adset": adset_id,
                "creative": creative_id,
                "ad": ad_id,
            },
            notes=notes,
        )

    def _resolve_ad_placements(
        self, row: ContentRow, ig_user_id: str, notes: list[str]
    ) -> list[str]:
        if row.ad_placements:
            return [p.lower() for p in row.ad_placements]
        if row.platform == Platform.FACEBOOK:
            return ["facebook"]
        if row.platform == Platform.INSTAGRAM:
            return ["instagram"]
        if ig_user_id:
            return ["facebook", "instagram"]
        notes.append("No META_IG_USER_ID found; targeting Facebook placement only.")
        return ["facebook"]

    def _upload_ad_image(self, acct_base: str, source: str, access_token: str) -> str:
        if is_local_file(source):
            path = Path(source).expanduser()
            file_bytes = path.read_bytes()
            filename = path.name
        else:
            dl = self.session.get(source, timeout=self.settings.http_timeout_seconds)
            if not dl.ok:
                raise PlatformError(f"Failed to download image '{source}' (HTTP {dl.status_code})")
            file_bytes = dl.content
            filename = Path(source.split("?", 1)[0]).name or "creative.jpg"

        resp = self._post(
            f"{acct_base}/adimages",
            data={"access_token": access_token},
            files={"filename": (filename, file_bytes)},
        )
        images = resp.get("images") or {}
        for info in images.values():
            if isinstance(info, dict) and info.get("hash"):
                return str(info["hash"])
        raise PlatformError(f"Meta /adimages did not return an image hash: {resp}")

    def _upload_ad_video(self, acct_base: str, source: str, access_token: str) -> str:
        if is_local_file(source):
            with Path(source).expanduser().open("rb") as fh:
                resp = self._post(
                    f"{acct_base}/advideos",
                    data={"access_token": access_token},
                    files={"source": fh},
                )
        else:
            resp = self._post(
                f"{acct_base}/advideos",
                data={"file_url": source, "access_token": access_token},
            )
        if not resp.get("id"):
            raise PlatformError(f"Meta /advideos did not return a video id: {resp}")
        return str(resp["id"])

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _post(
        self,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        resp = self.session.post(
            url,
            data=data,
            files=files,
            timeout=self.settings.http_timeout_seconds,
        )
        return self._check_response(resp, f"POST {url}")

    def _check_response(self, resp: requests.Response, context: str) -> dict[str, Any]:
        body = safe_json(resp)
        if not resp.ok or "error" in body:
            err = body.get("error", {}) if isinstance(body.get("error"), dict) else {}
            msg = err.get("message") or body.get("raw") or resp.text
            code = err.get("code", resp.status_code)
            subcode = err.get("error_subcode")
            detail = f"{msg} (code={code}" + (f", subcode={subcode})" if subcode else ")")
            raise PlatformError(f"Meta API error during {context}: {detail}")
        return body


def _compose_caption(title: str, caption: str) -> str:
    if title and caption:
        return f"{title}\n\n{caption}"
    return caption or title
