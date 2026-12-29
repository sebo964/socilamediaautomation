"""Google Sheets client for reading queued posts/ads and writing back draft status."""

from __future__ import annotations

from typing import Any

from .models import ContentRow, SHEET_COLUMNS, utc_now_iso


def column_index_to_letter(index: int) -> str:
    """Convert 0-based column index to A1 column letter (0 -> A, 25 -> Z, 26 -> AA)."""
    if index < 0:
        raise ValueError("Column index must be non-negative")
    result = []
    n = index + 1
    while n > 0:
        n, remainder = divmod(n - 1, 26)
        result.append(chr(ord("A") + remainder))
    return "".join(reversed(result))


class GoogleSheetsClient:
    """Reads content rows from Google Sheets and writes back draft IDs and statuses."""

    def __init__(self, spreadsheet_id: str, tab_name: str, credentials: Any) -> None:
        if not spreadsheet_id:
            raise ValueError("GOOGLE_SHEET_ID is required")
        self.spreadsheet_id = spreadsheet_id
        self.tab_name = tab_name
        self._credentials = credentials
        self._service: Any = None
        self._headers: list[str] = []

    @property
    def service(self) -> Any:
        if self._service is None:
            from googleapiclient.discovery import build

            self._service = build("sheets", "v4", credentials=self._credentials, cache_discovery=False)
        return self._service

    def ensure_headers(self) -> list[str]:
        """Write default headers to row 1 if the sheet tab is empty."""
        result = (
            self.service.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"{self.tab_name}!1:1")
            .execute()
        )
        values = result.get("values", [])
        if values and any(cell.strip() for cell in values[0]):
            self._headers = [cell.strip().lower() for cell in values[0]]
            return self._headers

        end_col = column_index_to_letter(len(SHEET_COLUMNS) - 1)
        self.service.spreadsheets().values().update(
            spreadsheetId=self.spreadsheet_id,
            range=f"{self.tab_name}!A1:{end_col}1",
            valueInputOption="RAW",
            body={"values": [SHEET_COLUMNS]},
        ).execute()
        self._headers = list(SHEET_COLUMNS)
        return self._headers

    def fetch_rows(
        self,
        status_filter: str | None = "READY",
        platform_filter: str | None = None,
    ) -> tuple[list[ContentRow], list[tuple[int, str]]]:
        """Read rows from the configured tab.

        Returns:
            (rows, parse_errors) where parse_errors is a list of (sheet_row_number, message).
        """
        result = (
            self.service.spreadsheets()
            .values()
            .get(spreadsheetId=self.spreadsheet_id, range=f"{self.tab_name}!A1:ZZ")
            .execute()
        )
        values: list[list[str]] = result.get("values", [])
        if not values:
            return [], []

        headers = [h.strip().lower() for h in values[0]]
        self._headers = headers

        rows: list[ContentRow] = []
        parse_errors: list[tuple[int, str]] = []

        for idx, raw_row in enumerate(values[1:], start=2):
            if not any(cell.strip() for cell in raw_row):
                continue

            row_dict = {
                headers[col_i]: raw_row[col_i] if col_i < len(raw_row) else ""
                for col_i in range(len(headers))
                if headers[col_i]
            }

            if status_filter:
                row_status = (row_dict.get("status") or "").strip().upper()
                if row_status != status_filter.upper():
                    continue

            if platform_filter:
                row_platform = (row_dict.get("platform") or "").strip().lower()
                if platform_filter.lower() == "meta":
                    if row_platform not in ("meta", "facebook", "instagram"):
                        continue
                elif row_platform != platform_filter.lower():
                    continue

            try:
                rows.append(ContentRow.from_sheet_dict(idx, row_dict))
            except ValueError as exc:
                parse_errors.append((idx, str(exc)))

        return rows, parse_errors

    def update_row_status(
        self,
        sheet_row_number: int,
        *,
        status: str,
        external_draft_id: str = "",
        last_error: str = "",
    ) -> None:
        """Write status, external_draft_id, last_error, and updated_at back to the row."""
        if not self._headers:
            self.ensure_headers()

        updates: dict[str, str] = {
            "status": status,
            "external_draft_id": external_draft_id,
            "last_error": last_error,
            "updated_at": utc_now_iso(),
        }

        data_batch = []
        for col_name, value in updates.items():
            if col_name not in self._headers:
                continue
            col_letter = column_index_to_letter(self._headers.index(col_name))
            data_batch.append(
                {
                    "range": f"{self.tab_name}!{col_letter}{sheet_row_number}",
                    "values": [[value]],
                }
            )

        if not data_batch:
            return

        self.service.spreadsheets().values().batchUpdate(
            spreadsheetId=self.spreadsheet_id,
            body={"valueInputOption": "RAW", "data": data_batch},
        ).execute()
