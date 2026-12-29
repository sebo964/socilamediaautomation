"""Unit tests for Google Sheets parsing, validation, Meta drafting, and TikTok drafting."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from social_automation.cli import load_rows_from_csv, run_sync
from social_automation.config import Settings, TokenStore
from social_automation.models import ContentRow, MediaType, Platform, PostType
from social_automation.platforms.meta import MetaDrafter
from social_automation.platforms.tiktok import TikTokDrafter, resolve_tiktok_location_ids
from social_automation.sheets_client import column_index_to_letter


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status_code: int = 200, content: bytes = b"img") -> None:
        self._payload = payload
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.content = content
        self.text = json.dumps(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


def _make_settings(token_dir: Path) -> Settings:
    return Settings(
        token_dir=token_dir,
        google_sheet_id="sheet_123",
        google_sheet_tab="Queue",
        google_client_secrets_file="",
        google_service_account_file="",
        meta_app_id="meta_app",
        meta_app_secret="meta_secret",
        meta_redirect_uri="http://localhost:8765/callback/meta",
        meta_api_version="v25.0",
        meta_page_id="page_111",
        meta_ig_user_id="ig_222",
        meta_ad_account_id="999888",
        meta_special_ad_categories=[],
        tiktok_client_key="tt_key",
        tiktok_client_secret="tt_secret",
        tiktok_redirect_uri="http://localhost:8765/callback/tiktok",
        tiktok_ads_app_id="tt_ads_app",
        tiktok_ads_app_secret="tt_ads_secret",
        tiktok_ads_redirect_uri="http://localhost:8765/callback/tiktok-ads",
        tiktok_advertiser_id="adv_777",
        tiktok_identity_id="ident_555",
        tiktok_identity_type="CUSTOMIZED_USER",
        tiktok_ads_use_sandbox=False,
        oauth_callback_host="localhost",
        oauth_callback_port=8765,
        http_timeout_seconds=10,
    )


class SocialAutomationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.token_dir = Path(self.tmp.name)
        self.settings = _make_settings(self.token_dir)
        self.token_store = TokenStore(self.token_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_column_index_to_letter(self) -> None:
        self.assertEqual(column_index_to_letter(0), "A")
        self.assertEqual(column_index_to_letter(25), "Z")
        self.assertEqual(column_index_to_letter(26), "AA")
        self.assertEqual(column_index_to_letter(27), "AB")

    def test_token_store_roundtrip(self) -> None:
        self.token_store.save("meta", {"page_id": "123", "page_access_token": "tok"})
        loaded = self.token_store.load("meta")
        self.assertEqual(loaded, {"page_id": "123", "page_access_token": "tok"})

    def test_template_csv_parses_and_validates_all_rows(self) -> None:
        template_path = Path(__file__).resolve().parents[1] / "sheet_template.csv"
        rows, errors = load_rows_from_csv(template_path, status_filter="READY")
        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertEqual(row.validate(), [], f"Row {row.row_id} failed validation")

    def test_row_validation_catches_missing_ad_fields(self) -> None:
        row = ContentRow(
            sheet_row_number=2,
            row_id="BAD-AD",
            platform=Platform.META,
            post_type=PostType.AD,
            status="READY",
            media_type=MediaType.IMAGE,
            media_urls=["https://example.com/a.jpg"],
            daily_budget=None,
            link_url="",
        )
        errs = row.validate()
        self.assertTrue(any("daily_budget" in e for e in errs))
        self.assertTrue(any("link_url" in e for e in errs))

    def test_meta_organic_draft_posts_to_fb_and_stages_ig_container(self) -> None:
        self.token_store.save(
            "meta",
            {
                "user_access_token": "user_tok",
                "page_access_token": "page_tok",
                "page_id": "page_111",
                "ig_user_id": "ig_222",
                "ad_account_id": "999888",
                "expires_at": 9999999999,
            },
        )
        session = MagicMock()
        session.post.side_effect = [
            _FakeResponse({"id": "fb_photo_1", "post_id": "page_111_9001"}),  # FB /photos
            _FakeResponse({"id": "ig_container_5001"}),                       # IG /media
        ]
        session.get.return_value = _FakeResponse({"status_code": "FINISHED"})

        drafter = MetaDrafter(self.settings, self.token_store, session=session)
        row = ContentRow(
            sheet_row_number=2,
            row_id="META-ORG-1",
            platform=Platform.META,
            post_type=PostType.ORGANIC,
            status="READY",
            title="Hello",
            caption="Spring launch",
            media_type=MediaType.IMAGE,
            media_urls=["https://example.com/hero.jpg"],
        )
        res = drafter.draft(row, dry_run=False)
        self.assertTrue(res.success)
        self.assertEqual(res.external_ids["fb_draft"], "page_111_9001")
        self.assertEqual(res.external_ids["ig_container"], "ig_container_5001")

        # Verify Facebook was called with published=false & DRAFT, and IG never called media_publish
        fb_call = session.post.call_args_list[0]
        self.assertIn("/page_111/photos", fb_call.args[0])
        self.assertEqual(fb_call.kwargs["data"]["published"], "false")
        self.assertEqual(fb_call.kwargs["data"]["unpublished_content_type"], "DRAFT")
        for call in session.post.call_args_list:
            self.assertNotIn("media_publish", call.args[0])

    def test_meta_ad_draft_creates_all_paused_entities(self) -> None:
        self.token_store.save(
            "meta",
            {
                "user_access_token": "user_tok",
                "page_access_token": "page_tok",
                "page_id": "page_111",
                "ig_user_id": "ig_222",
                "ad_account_id": "999888",
                "expires_at": 9999999999,
            },
        )
        session = MagicMock()
        session.get.return_value = _FakeResponse({}, content=b"fake-jpg-bytes")
        session.post.side_effect = [
            _FakeResponse({"images": {"hero.jpg": {"hash": "img_hash_abc"}}}),  # /adimages
            _FakeResponse({"id": "camp_1"}),                                    # /campaigns
            _FakeResponse({"id": "adset_2"}),                                   # /adsets
            _FakeResponse({"id": "creative_3"}),                                # /adcreatives
            _FakeResponse({"id": "ad_4"}),                                      # /ads
        ]

        drafter = MetaDrafter(self.settings, self.token_store, session=session)
        row = ContentRow(
            sheet_row_number=3,
            row_id="META-AD-1",
            platform=Platform.META,
            post_type=PostType.AD,
            status="READY",
            title="Spring Promo",
            caption="20% off",
            media_type=MediaType.IMAGE,
            media_urls=["https://example.com/hero.jpg"],
            link_url="https://example.com/shop",
            call_to_action="SHOP_NOW",
            campaign_name="Spring Campaign",
            objective="OUTCOME_TRAFFIC",
            daily_budget=25.0,
            countries=["US", "CA"],
        )
        res = drafter.draft(row, dry_run=False)
        self.assertTrue(res.success)
        self.assertEqual(
            res.external_ids,
            {"campaign": "camp_1", "adset": "adset_2", "creative": "creative_3", "ad": "ad_4"},
        )

        # Ensure Campaign, Ad Set, and Ad all explicitly set status=PAUSED
        camp_data = session.post.call_args_list[1].kwargs["data"]
        adset_data = session.post.call_args_list[2].kwargs["data"]
        creative_data = session.post.call_args_list[3].kwargs["data"]
        ad_data = session.post.call_args_list[4].kwargs["data"]
        self.assertEqual(camp_data["status"], "PAUSED")
        self.assertEqual(adset_data["status"], "PAUSED")
        self.assertEqual(adset_data["daily_budget"], 2500)
        self.assertEqual(ad_data["status"], "PAUSED")
        spec = json.loads(creative_data["object_story_spec"])
        self.assertEqual(spec["page_id"], "page_111")
        self.assertEqual(spec["instagram_actor_id"], "ig_222")

    def test_tiktok_organic_video_inbox_draft(self) -> None:
        self.token_store.save(
            "tiktok_organic",
            {
                "access_token": "tt_org_tok",
                "refresh_token": "tt_ref_tok",
                "open_id": "open_1",
                "expires_at": 9999999999,
            },
        )
        session = MagicMock()
        session.post.side_effect = [
            _FakeResponse({"data": {"publish_id": "pub_123"}, "error": {"code": "ok"}}),
            _FakeResponse({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}),
        ]

        drafter = TikTokDrafter(self.settings, self.token_store, session=session)
        row = ContentRow(
            sheet_row_number=4,
            row_id="TT-ORG-1",
            platform=Platform.TIKTOK,
            post_type=PostType.ORGANIC,
            status="READY",
            title="Unboxing",
            caption="New drop",
            media_type=MediaType.VIDEO,
            media_urls=["https://verified.example.com/video.mp4"],
        )
        res = drafter.draft(row, dry_run=False)
        self.assertTrue(res.success)
        self.assertEqual(res.external_ids["tiktok_inbox_publish_id"], "pub_123")
        init_call = session.post.call_args_list[0]
        self.assertIn("/v2/post/publish/inbox/video/init/", init_call.args[0])
        self.assertEqual(init_call.kwargs["json"]["source_info"]["source"], "PULL_FROM_URL")

    def test_tiktok_ad_draft_creates_all_disabled_entities(self) -> None:
        self.token_store.save(
            "tiktok_ads",
            {"access_token": "tt_ads_tok", "advertiser_id": "adv_777"},
        )
        session = MagicMock()
        session.post.side_effect = [
            _FakeResponse({"code": 0, "data": {"video_id": "vid_99"}}),        # /file/video/ad/upload/
            _FakeResponse({"code": 0, "data": {"campaign_id": "tt_camp_1"}}),  # /campaign/create/
            _FakeResponse({"code": 0, "data": {"adgroup_id": "tt_ag_2"}}),     # /adgroup/create/
            _FakeResponse({"code": 0, "data": {"ad_ids": ["tt_ad_3"]}}),       # /ad/create/
        ]

        drafter = TikTokDrafter(self.settings, self.token_store, session=session)
        row = ContentRow(
            sheet_row_number=5,
            row_id="TT-AD-1",
            platform=Platform.TIKTOK,
            post_type=PostType.AD,
            status="READY",
            title="Spring TikTok Ad",
            caption="Shop now!",
            media_type=MediaType.VIDEO,
            media_urls=["https://example.com/tt.mp4"],
            link_url="https://example.com/shop",
            call_to_action="SHOP_NOW",
            campaign_name="TT Spring",
            objective="TRAFFIC",
            daily_budget=30.0,
            countries=["US", "GB"],
        )
        res = drafter.draft(row, dry_run=False)
        self.assertTrue(res.success)
        self.assertEqual(
            res.external_ids,
            {"campaign": "tt_camp_1", "adgroup": "tt_ag_2", "ad": "tt_ad_3"},
        )
        self.assertEqual(session.post.call_args_list[1].kwargs["json"]["operation_status"], "DISABLE")
        self.assertEqual(session.post.call_args_list[2].kwargs["json"]["operation_status"], "DISABLE")
        ad_payload = session.post.call_args_list[3].kwargs["json"]
        self.assertEqual(ad_payload["creatives"][0]["operation_status"], "DISABLE")
        self.assertEqual(ad_payload["creatives"][0]["identity_id"], "ident_555")

    def test_resolve_tiktok_location_ids(self) -> None:
        self.assertEqual(resolve_tiktok_location_ids(["US", "2635167"]), ["6252001", "2635167"])

    def test_end_to_end_dry_run_from_template_csv(self) -> None:
        template_path = Path(__file__).resolve().parents[1] / "sheet_template.csv"
        results = run_sync(
            self.settings,
            self.token_store,
            dry_run=True,
            csv_path=str(template_path),
        )
        self.assertEqual(len(results), 6)
        self.assertTrue(all(r.success and r.dry_run for r in results))


if __name__ == "__main__":
    unittest.main()
