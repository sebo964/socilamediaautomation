"""Typed data models for Google Sheets rows and drafting results."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class Platform(str, Enum):
    META = "meta"              # Both Facebook Page and Instagram Business Account
    FACEBOOK = "facebook"      # Facebook Page only
    INSTAGRAM = "instagram"    # Instagram Business Account only
    TIKTOK = "tiktok"          # TikTok (organic inbox draft or Marketing API ad)


class PostType(str, Enum):
    ORGANIC = "organic"
    AD = "ad"


class MediaType(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    CAROUSEL = "carousel"


SHEET_COLUMNS: list[str] = [
    "row_id",
    "platform",
    "post_type",
    "status",
    "title",
    "caption",
    "media_type",
    "media_url",
    "thumbnail_url",
    "link_url",
    "call_to_action",
    "scheduled_time",
    "campaign_name",
    "campaign_id",
    "objective",
    "daily_budget",
    "countries",
    "ad_placements",
    "external_draft_id",
    "last_error",
    "updated_at",
]


@dataclass
class ContentRow:
    """Normalized representation of a single row in the Google Sheet queue."""

    sheet_row_number: int  # 1-based row number in Google Sheets (row 1 is header)
    row_id: str
    platform: Platform
    post_type: PostType
    status: str
    title: str = ""
    caption: str = ""
    media_type: MediaType = MediaType.TEXT
    media_urls: list[str] = field(default_factory=list)
    thumbnail_url: str = ""
    link_url: str = ""
    call_to_action: str = "LEARN_MORE"
    scheduled_time: str = ""
    campaign_name: str = ""
    campaign_id: str = ""
    objective: str = ""
    daily_budget: float | None = None
    countries: list[str] = field(default_factory=lambda: ["US"])
    ad_placements: list[str] = field(default_factory=list)
    external_draft_id: str = ""
    last_error: str = ""
    updated_at: str = ""

    @property
    def primary_media_url(self) -> str:
        return self.media_urls[0] if self.media_urls else ""

    def validate(self) -> list[str]:
        """Return a list of validation errors for this row (empty if valid)."""
        errors: list[str] = []

        if self.media_type in (MediaType.IMAGE, MediaType.VIDEO) and not self.media_urls:
            errors.append(f"media_url is required when media_type='{self.media_type.value}'")
        if self.media_type == MediaType.CAROUSEL and len(self.media_urls) < 2:
            errors.append("carousel requires at least 2 comma-separated URLs in media_url")

        if self.platform in (Platform.INSTAGRAM, Platform.META) and self.post_type == PostType.ORGANIC:
            if self.platform == Platform.INSTAGRAM and self.media_type == MediaType.TEXT:
                errors.append("Instagram organic posts require image, video, or carousel media")

        if self.platform == Platform.TIKTOK:
            if self.media_type == MediaType.TEXT:
                errors.append("TikTok posts and ads require video or image/carousel media")
            if self.post_type == PostType.AD and not self.media_urls:
                errors.append("TikTok ads require a media_url (video or image)")

        if self.post_type == PostType.AD:
            if not self.campaign_id and not (self.campaign_name or self.title):
                errors.append("Ads require campaign_id, campaign_name, or title")
            if self.daily_budget is None or self.daily_budget <= 0:
                errors.append("Ads require a positive daily_budget")
            if not self.link_url:
                errors.append("Ads require a destination link_url")

        if self.scheduled_time:
            try:
                parse_iso_timestamp(self.scheduled_time)
            except ValueError as exc:
                errors.append(f"Invalid scheduled_time '{self.scheduled_time}': {exc}")

        return errors

    @classmethod
    def from_sheet_dict(cls, row_number: int, data: dict[str, str]) -> "ContentRow":
        def get(key: str, default: str = "") -> str:
            return (data.get(key) or default).strip()

        raw_platform = get("platform").lower()
        try:
            platform = Platform(raw_platform)
        except ValueError as exc:
            valid = ", ".join(p.value for p in Platform)
            raise ValueError(
                f"Row {row_number}: invalid platform '{raw_platform}' (expected one of: {valid})"
            ) from exc

        raw_post_type = get("post_type", "organic").lower()
        try:
            post_type = PostType(raw_post_type)
        except ValueError as exc:
            raise ValueError(
                f"Row {row_number}: invalid post_type '{raw_post_type}' (expected 'organic' or 'ad')"
            ) from exc

        raw_media_type = get("media_type", "text").lower()
        try:
            media_type = MediaType(raw_media_type)
        except ValueError as exc:
            valid = ", ".join(m.value for m in MediaType)
            raise ValueError(
                f"Row {row_number}: invalid media_type '{raw_media_type}' (expected one of: {valid})"
            ) from exc

        raw_media_urls = get("media_url")
        media_urls = [u.strip() for u in raw_media_urls.split(",") if u.strip()] if raw_media_urls else []

        raw_budget = get("daily_budget")
        daily_budget: float | None = None
        if raw_budget:
            try:
                daily_budget = float(raw_budget.replace("$", "").replace(",", ""))
            except ValueError as exc:
                raise ValueError(
                    f"Row {row_number}: invalid daily_budget '{raw_budget}'"
                ) from exc

        raw_countries = get("countries", "US")
        countries = [c.strip().upper() for c in raw_countries.split(",") if c.strip()] or ["US"]

        raw_placements = get("ad_placements")
        ad_placements = (
            [p.strip() for p in raw_placements.split(",") if p.strip()]
            if raw_placements
            else []
        )

        return cls(
            sheet_row_number=row_number,
            row_id=get("row_id") or f"ROW-{row_number}",
            platform=platform,
            post_type=post_type,
            status=get("status", "DRAFT").upper(),
            title=get("title"),
            caption=get("caption"),
            media_type=media_type,
            media_urls=media_urls,
            thumbnail_url=get("thumbnail_url"),
            link_url=get("link_url"),
            call_to_action=(get("call_to_action", "LEARN_MORE") or "LEARN_MORE").upper(),
            scheduled_time=get("scheduled_time"),
            campaign_name=get("campaign_name"),
            campaign_id=get("campaign_id"),
            objective=get("objective").upper(),
            daily_budget=daily_budget,
            countries=countries,
            ad_placements=ad_placements,
            external_draft_id=get("external_draft_id"),
            last_error=get("last_error"),
            updated_at=get("updated_at"),
        )


@dataclass
class DraftResult:
    """Outcome of drafting a single row on a target platform."""

    row_id: str
    sheet_row_number: int
    platform: str
    post_type: str
    success: bool
    external_ids: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    error: str = ""
    dry_run: bool = False
    payload_preview: dict[str, Any] = field(default_factory=dict)

    def format_external_id(self) -> str:
        if not self.external_ids:
            return ""
        return " | ".join(f"{k}:{v}" for k, v in self.external_ids.items())


def parse_iso_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
