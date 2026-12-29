"""Base abstractions and shared helpers for social platform drafters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..models import ContentRow, DraftResult


class PlatformError(RuntimeError):
    """Raised when a platform API call fails or returns an error payload."""


class PlatformDrafter(ABC):
    """Interface implemented by each social platform drafter."""

    @abstractmethod
    def draft(self, row: ContentRow, *, dry_run: bool = False) -> DraftResult:
        """Create an organic draft or paused ad draft for the given row."""


def is_local_file(path_or_url: str) -> bool:
    if not path_or_url or path_or_url.startswith(("http://", "https://")):
        return False
    return Path(path_or_url).expanduser().is_file()


def guess_is_video_url(path_or_url: str) -> bool:
    clean = path_or_url.split("?", 1)[0].lower()
    return clean.endswith((".mp4", ".mov", ".m4v", ".webm", ".avi"))


def safe_json(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {"data": data}
    except ValueError:
        return {"raw": getattr(resp, "text", "")}
