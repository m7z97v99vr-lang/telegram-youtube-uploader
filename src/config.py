"""Configuration for the Telegram -> YouTube uploader.

Secrets are read ONLY from environment variables (GitHub Actions Secrets).
Nothing in this file is private: the title, channel names and channel ID are public.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Fixed values requested by the channel owner
# ---------------------------------------------------------------------------

# Exact title for EVERY upload. Do not edit unless you want a different title.
VIDEO_TITLE = "تلاوات الشيخ ياسر الدوسري | #قرآن #ياسر_الدوسري #الحرم_المكي"

DEFAULT_TELEGRAM_CHANNEL = "Alharam29"
DEFAULT_YOUTUBE_CHANNEL_ID = "UCg83onlv1P0FKMQwX6ql37g"

# YouTube limits titles to 100 characters and forbids leading/trailing blanks.
assert VIDEO_TITLE == VIDEO_TITLE.strip(), "Title must not start/end with spaces"
assert len(VIDEO_TITLE) <= 100, "YouTube titles are limited to 100 characters"

# Minimum OAuth scopes:
#  - youtube.upload   : upload videos (cannot delete or edit existing ones)
#  - youtube.readonly : only used to verify WHICH channel the token belongs to
YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)

YOUTUBE_CATEGORY_ID = "22"  # "People & Blogs"
YOUTUBE_LANGUAGE = "ar"

STATE_FILE = "data/state.json"


class ConfigError(Exception):
    """Raised when a required setting is missing or invalid."""


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Missing required setting {name}. Add it under "
            "Settings > Secrets and variables > Actions."
        )
    return value


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number") from exc


def _bool_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # secrets
    tg_api_id: int
    tg_api_hash: str
    tg_session: str
    yt_client_id: str
    yt_client_secret: str
    yt_refresh_token: str
    # public settings
    tg_channel: str
    yt_channel_id: str
    # behaviour
    initial_backfill: int
    max_uploads_per_run: int
    max_attempts: int
    max_run_seconds: int
    dry_run: bool
    check_only: bool
    retry_failed: bool

    @property
    def secret_values(self) -> list[str]:
        return [
            str(self.tg_api_id),
            self.tg_api_hash,
            self.tg_session,
            self.yt_client_id,
            self.yt_client_secret,
            self.yt_refresh_token,
        ]

    @staticmethod
    def from_env(check_only: bool = False) -> "Settings":
        try:
            api_id = int(_require("TELEGRAM_API_ID"))
        except ValueError as exc:
            raise ConfigError("TELEGRAM_API_ID must be a number") from exc

        channel = os.environ.get("TELEGRAM_CHANNEL", "").strip() or DEFAULT_TELEGRAM_CHANNEL
        channel = channel.replace("https://t.me/", "").lstrip("@").strip("/")

        yt_channel = os.environ.get("YOUTUBE_CHANNEL_ID", "").strip() or DEFAULT_YOUTUBE_CHANNEL_ID
        if not (yt_channel.startswith("UC") and len(yt_channel) == 24):
            raise ConfigError("YOUTUBE_CHANNEL_ID must look like UCxxxxxxxxxxxxxxxxxxxxxx")

        return Settings(
            tg_api_id=api_id,
            tg_api_hash=_require("TELEGRAM_API_HASH"),
            tg_session=_require("TELEGRAM_SESSION"),
            yt_client_id=_require("YOUTUBE_CLIENT_ID"),
            yt_client_secret=_require("YOUTUBE_CLIENT_SECRET"),
            yt_refresh_token=_require("YOUTUBE_REFRESH_TOKEN"),
            tg_channel=channel,
            yt_channel_id=yt_channel,
            initial_backfill=max(0, _int_env("INITIAL_BACKFILL", 0)),
            max_uploads_per_run=max(1, _int_env("MAX_UPLOADS_PER_RUN", 10)),
            max_attempts=max(1, _int_env("MAX_ATTEMPTS", 5)),
            max_run_seconds=max(600, _int_env("MAX_RUN_SECONDS", 17000)),
            dry_run=_bool_env("DRY_RUN"),
            check_only=check_only,
            retry_failed=_bool_env("RETRY_FAILED"),
        )


def fatal(message: str) -> "None":
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(2)
