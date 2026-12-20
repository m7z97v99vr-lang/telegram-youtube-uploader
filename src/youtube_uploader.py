"""Upload videos with the official YouTube Data API v3 (google-api-python-client).

Safety properties:
  * Only `videos.insert` (upload), `channels.list` and `playlistItems.list` (read)
    are ever called. There is no code that deletes or edits existing videos.
  * Before any upload the authorised channel is compared with the expected
    channel ID; on mismatch nothing is uploaded.
"""

from __future__ import annotations

import json
import logging
import random
import re
import socket
import time
from pathlib import Path
from typing import Any

import httplib2
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .config import (
    VIDEO_TITLE,
    YOUTUBE_CATEGORY_ID,
    YOUTUBE_LANGUAGE,
    Settings,
)

log = logging.getLogger("youtube")

TOKEN_URI = "https://oauth2.googleapis.com/token"
CHUNK_SIZE = 16 * 1024 * 1024  # 16 MiB (must be a multiple of 256 KiB)
MAX_CHUNK_RETRIES = 10
RETRIABLE_STATUS = {500, 502, 503, 504}
RETRIABLE_EXCEPTIONS = (
    httplib2.HttpLib2Error,
    ConnectionError,
    TimeoutError,
    socket.timeout,
    OSError,
)
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "uploadLimitExceeded"}
AUTH_REASONS = {"authError", "insufficientPermissions", "youtubeSignupRequired", "unauthorized"}


class YouTubeAuthError(Exception):
    """Token revoked/expired or lacks permission. Needs the owner's attention."""


class ChannelMismatchError(Exception):
    """The authorised Google account/channel is not the expected channel."""


class QuotaExceededError(Exception):
    """Daily quota or channel upload limit reached. Retry later without penalty."""


class UploadError(Exception):
    """Any other failure for a single video."""


def _reasons(err: HttpError) -> set[str]:
    try:
        data = json.loads(err.content.decode("utf-8", "replace"))
        return {e.get("reason", "") for e in data.get("error", {}).get("errors", [])}
    except (ValueError, AttributeError):
        return set()


def _translate(err: HttpError) -> Exception:
    reasons = _reasons(err)
    status = getattr(err.resp, "status", 0)
    if reasons & QUOTA_REASONS:
        return QuotaExceededError(f"YouTube quota/limit reached ({', '.join(sorted(reasons))})")
    if status == 401 or reasons & AUTH_REASONS:
        return YouTubeAuthError(f"YouTube rejected the credentials (HTTP {status}: {', '.join(sorted(reasons))})")
    return UploadError(f"YouTube API error HTTP {status}: {', '.join(sorted(reasons)) or 'unknown reason'}")


def build_service(settings: Settings) -> Any:
    creds = Credentials(
        token=None,
        refresh_token=settings.yt_refresh_token,
        client_id=settings.yt_client_id,
        client_secret=settings.yt_client_secret,
        token_uri=TOKEN_URI,
    )
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise YouTubeAuthError(
            "Google refused the refresh token (revoked, expired, or the OAuth app is still in "
            "'Testing' mode, where tokens last only 7 days). Create a new YOUTUBE_REFRESH_TOKEN. "
            f"Detail: {str(exc)[:120]}"
        ) from exc
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def verify_channel(youtube: Any, expected_channel_id: str) -> str:
    """Confirm the token belongs to the expected channel. Returns its uploads playlist ID."""
    try:
        resp = youtube.channels().list(part="id,snippet,contentDetails", mine=True).execute()
    except HttpError as exc:
        raise _translate(exc) from exc
    items = resp.get("items", [])
    for item in items:
        if item.get("id") == expected_channel_id:
            title = item.get("snippet", {}).get("title", "")
            log.info("Authorised YouTube channel verified: %s (%s)", title, expected_channel_id)
            return item["contentDetails"]["relatedPlaylists"]["uploads"]
    found = ", ".join(i.get("id", "?") for i in items) or "none"
    raise ChannelMismatchError(
        f"The authorised account controls channel(s) [{found}] but not {expected_channel_id}. "
        "Nothing will be uploaded. Re-do the Google authorisation and choose the right channel."
    )


def find_existing_uploads(youtube: Any, uploads_playlist_id: str, tg_channel: str, pages: int = 2) -> dict[int, str]:
    """Map Telegram message ID -> YouTube video ID for recent uploads (duplicate guard).

    Each upload's description contains 't.me/<channel>/<message_id>', so after a crash
    we can tell whether a video was already uploaded before the state was saved.
    """
    pattern = re.compile(rf"t\.me/{re.escape(tg_channel)}/(\d+)", re.IGNORECASE)
    found: dict[int, str] = {}
    token = None
    for _ in range(pages):
        try:
            resp = youtube.playlistItems().list(
                part="snippet", playlistId=uploads_playlist_id, maxResults=50, pageToken=token
            ).execute()
        except HttpError as exc:
            raise _translate(exc) from exc
        for item in resp.get("items", []):
            snippet = item.get("snippet", {})
            match = pattern.search(snippet.get("description", "") or "")
            if match:
                found[int(match.group(1))] = snippet.get("resourceId", {}).get("videoId", "")
        token = resp.get("nextPageToken")
        if not token:
            break
    return found


def description_for(tg_channel: str, message_id: int) -> str:
    # Also acts as the duplicate-detection marker (see find_existing_uploads).
    return f"Source: https://t.me/{tg_channel}/{message_id}"


def _insert_request(youtube: Any, path: Path, mime: str, description: str, include_ppp: bool) -> Any:
    body: dict[str, Any] = {
        "snippet": {
            "title": VIDEO_TITLE,  # exact title for every video
            "description": description,
            "categoryId": YOUTUBE_CATEGORY_ID,
            "defaultLanguage": YOUTUBE_LANGUAGE,
            "defaultAudioLanguage": YOUTUBE_LANGUAGE,
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }
    part = "snippet,status"
    if include_ppp:
        # Since Nov 2026 YouTube no longer assumes "no paid promotion"; declare it explicitly.
        body["paidProductPlacementDetails"] = {"hasPaidProductPlacement": False}
        part += ",paidProductPlacementDetails"
    media = MediaFileUpload(str(path), mimetype=mime, chunksize=CHUNK_SIZE, resumable=True)
    return youtube.videos().insert(part=part, body=body, media_body=media)


def _run_resumable(request: Any, label: str) -> dict[str, Any]:
    response = None
    retries = 0
    last_pct = -10
    while response is None:
        try:
            status, response = request.next_chunk()
            retries = 0
            if status:
                pct = int(status.progress() * 100)
                if pct >= last_pct + 10:
                    last_pct = pct - (pct % 10)
                    log.info("  uploading %s: %d%%", label, pct)
        except HttpError as exc:
            if exc.resp.status in RETRIABLE_STATUS and retries < MAX_CHUNK_RETRIES:
                retries += 1
                _backoff(retries, f"HTTP {exc.resp.status}")
                continue
            raise
        except RETRIABLE_EXCEPTIONS as exc:
            if retries >= MAX_CHUNK_RETRIES:
                raise UploadError(f"Network problem persisted: {type(exc).__name__}") from exc
            retries += 1
            _backoff(retries, type(exc).__name__)
    return response


def _backoff(attempt: int, why: str) -> None:
    delay = min(120, (2 ** attempt) + random.random())
    log.warning("  transient error (%s); retry %d in %.0fs", why, attempt, delay)
    time.sleep(delay)


def upload_video(youtube: Any, path: Path, mime: str, tg_channel: str, message_id: int) -> str:
    """Upload one file as a PUBLIC video with the fixed title. Returns the YouTube video ID."""
    description = description_for(tg_channel, message_id)
    mime = mime if mime.startswith("video/") else "application/octet-stream"
    include_ppp = True
    while True:
        request = _insert_request(youtube, path, mime, description, include_ppp)
        try:
            response = _run_resumable(request, f"message {message_id}")
            break
        except HttpError as exc:
            blob = (exc.content or b"").decode("utf-8", "replace").lower()
            if include_ppp and exc.resp.status == 400 and "paidproductplacement" in blob:
                log.warning("API rejected the paidProductPlacementDetails part; retrying without it.")
                include_ppp = False
                continue
            raise _translate(exc) from exc
    video_id = response.get("id")
    if not video_id:
        raise UploadError("Upload finished but YouTube returned no video ID")
    log.info("Uploaded message %s as YouTube video %s (public)", message_id, video_id)
    return video_id
