# Social Automation: Google Sheets -> Meta & TikTok Drafter

Reads queued posts and ads from a Google Sheet (`status = READY`) and creates **unpublished drafts** (for organic posts) and **PAUSED / DISABLED ad hierarchies** (for ads) on:

- **Meta**: Facebook Page + Instagram Business Account + Meta Ads Manager (Graph / Marketing API)
- **TikTok**: TikTok Creator Inbox (Content Posting API v2) + TikTok Ads Manager (Marketing API v1.3)

Nothing is published live or starts spending ad budget automatically — every item lands in draft/paused state for your final review, and the script writes the created draft IDs (or any error) back into your Google Sheet.

---

## Folder Structure

```text
social_automation/
├── cli.py                # CLI entry point (auth, status, init-sheet, validate, sync, publish-ig)
├── config.py             # .env settings + local 0600 JSON TokenStore
├── models.py             # ContentRow parser & validator
├── sheets_client.py      # Google Sheets reader & status/ID writer
├── sheet_template.csv    # Import directly into Google Sheets to get started
├── auth/
│   ├── oauth_server.py   # Local OAuth callback server + PKCE + HTTPS fallback prompt
│   ├── google_auth.py    # Google OAuth2 desktop flow (or Service Account)
│   ├── meta_auth.py      # Meta OAuth2 -> 60-day token -> Page Token + IG ID + Ad Account
│   └── tiktok_auth.py    # TikTok v2 (PKCE + auto-refresh) & TikTok Marketing API v1.3 OAuth
├── platforms/
│   ├── meta.py           # FB unpublished drafts, IG staged containers, PAUSED Meta ads
│   └── tiktok.py         # TikTok inbox drafts (video/photo) & DISABLED TikTok ads
└── tests/
    └── test_automation.py
```

---

## 1. Install Dependencies

From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r social_automation/requirements.txt
cp social_automation/.env.example social_automation/.env
```

---

## 2. Configure Your Apps & Credentials

Fill in `social_automation/.env` for the platforms you use:

### A. Google Sheets
1. Create a Google Sheet and import `social_automation/sheet_template.csv` into a tab named `Queue` (or run `init-sheet` later).
2. Copy the Spreadsheet ID from the URL into `GOOGLE_SHEET_ID`.
3. Choose one authentication method:
   - **Desktop OAuth (easiest)**: In Google Cloud Console, enable the **Google Sheets API**, create an **OAuth Client ID (Desktop App)**, download the JSON as `social_automation/google_client_secrets.json`, and run `auth google`.
   - **Service Account (headless/cron)**: Create a Service Account key JSON, set `GOOGLE_SERVICE_ACCOUNT_FILE`, and share your Google Sheet (Editor access) with the service account's email.

### B. Meta (Facebook Business Page + Instagram Business + Ads)
1. In [Meta for Developers](https://developers.facebook.com/), create a **Business** app and add **Facebook Login for Business** + **Marketing API**.
2. Add your `META_REDIRECT_URI` (default `http://localhost:8765/callback/meta`, or an HTTPS URL if required by your app settings) to **Valid OAuth Redirect URIs**.
3. Ensure your Instagram Business Account is linked to your Facebook Page, and you have Admin access to both the Page and Ad Account.
4. Set `META_APP_ID` and `META_APP_SECRET` in `.env`, then run:
   ```bash
   python -m social_automation.cli auth meta
   ```
   The auth command automatically exchanges for a 60-day long-lived user token, fetches your **Page Access Token**, discovers your linked **Instagram Business Account ID**, and lists your **Ad Accounts**.

### C. TikTok Organic Drafts (Content Posting API v2)
1. In [TikTok for Developers](https://developers.tiktok.com/), create an app, add **Login Kit** and **Content Posting API** (scope: `video.upload`).
2. Add your `TIKTOK_REDIRECT_URI` to Redirect URIs.
   - Note: If using `PULL_FROM_URL` (remote URLs in your sheet), verify the media hosting domain in your TikTok app settings. Local file paths automatically use `FILE_UPLOAD` chunked upload instead!
3. Set `TIKTOK_CLIENT_KEY` and `TIKTOK_CLIENT_SECRET`, then run:
   ```bash
   python -m social_automation.cli auth tiktok-organic
   ```
   Access tokens automatically refresh using the stored `refresh_token`.

### D. TikTok Ads Drafts (TikTok for Business Marketing API v1.3)
1. In [TikTok for Business Developer Portal](https://business-api.tiktok.com/), create a Marketing API app with **Ad Account Management** and **Ads Management** permissions.
2. Set `TIKTOK_ADS_APP_ID`, `TIKTOK_ADS_APP_SECRET`, `TIKTOK_ADS_REDIRECT_URI`, and your `TIKTOK_IDENTITY_ID` / `TIKTOK_IDENTITY_TYPE` (required by v1.3 `/ad/create/`).
3. Run:
   ```bash
   python -m social_automation.cli auth tiktok-ads
   ```

> **HTTPS Redirect URI Tip:** If Meta or TikTok requires an `https://` redirect URI for your app, set `META_REDIRECT_URI` / `TIKTOK_REDIRECT_URI` to your registered HTTPS URL. The CLI automatically detects non-localhost URLs and lets you paste the redirected URL from your browser address bar to complete token exchange.

---

## 3. Usage

```bash
# Check auth & account configuration status
python -m social_automation.cli status

# Authenticate one or all providers
python -m social_automation.cli auth google
python -m social_automation.cli auth meta
python -m social_automation.cli auth tiktok-organic
python -m social_automation.cli auth tiktok-ads

# Initialize headers on an empty Google Sheet tab
python -m social_automation.cli init-sheet

# Validate rows before syncing
python -m social_automation.cli validate

# Dry-run (prints exact API payloads without creating anything or editing the sheet)
python -m social_automation.cli sync --dry-run

# Dry-run directly against the sample CSV (no credentials required!)
python -m social_automation.cli sync --csv social_automation/sheet_template.csv --dry-run

# Draft READY rows to all platforms (or filter to --platform meta / --platform tiktok)
python -m social_automation.cli sync
python -m social_automation.cli sync --platform meta
python -m social_automation.cli sync --platform tiktok
```

---

## 4. Platform Drafting Behavior & API Notes

| Platform & Type | How Drafts Are Created | Where to Review & Publish |
|---|---|---|
| **Facebook Organic** | `published=false`, `unpublished_content_type=DRAFT` (or `SCHEDULED` if `scheduled_time` is set) | Meta Business Suite -> Planner / Drafts |
| **Instagram Organic** | Creates a staged IG Media Container (`/{ig_user_id}/media`) and polls until `FINISHED`, **without** calling `/media_publish` (Instagram's Graph API has no native inbox draft folder) | Publish within 24h via `python -m social_automation.cli publish-ig <container_id>` |
| **Meta Ads (FB + IG)** | Uploads media -> creates Campaign, Ad Set (`publisher_platforms`), Ad Creative (`page_id` + `instagram_actor_id`), and Ad — **all `status=PAUSED`** | Meta Ads Manager |
| **TikTok Organic** | Uploads video via `/v2/post/publish/inbox/video/init/` or photos via `/v2/post/publish/content/init/` (`post_mode=MEDIA_UPLOAD`) | TikTok mobile app -> Inbox notification -> add final edits & post (max 5 pending drafts per 24h) |
| **TikTok Ads** | Uploads media -> creates Campaign, Ad Group, and Ad via Marketing API v1.3 — **all `operation_status=DISABLE`** | TikTok Ads Manager |

---

## 5. Run Unit Tests

```bash
python3 -m unittest discover -s social_automation/tests -v
```
