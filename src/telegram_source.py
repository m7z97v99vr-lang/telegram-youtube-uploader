"""Read videos from a public Telegram channel with an authorised user session.

Uses Telethon (https://docs.telethon.dev), a well-known open-source client for
Telegram's official MTProto API. The session is supplied as a StringSession from
the TELEGRAM_SESSION secret; nothing is written to disk.

This module only READS: it never sends, edits, joins or deletes anything.
"""

from __future__ import annotations

import logging
import mimetypes
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import (
    DocumentAttributeAnimated,
    DocumentAttributeSticker,
    DocumentAttributeVideo,
    MessageMediaDocument,
)

from .config import Settings

log = logging.getLogger("telegram")


class TelegramAuthError(Exception):
    """The stored session is missing, expired or revoked."""


class ProtectedChannelError(Exception):
    """The channel owner enabled 'Restrict saving content'. We respect that."""


@dataclass(frozen=True)
class VideoInfo:
    message_id: int
    document_id: int
    size: int
    mime_type: str


def make_client(settings: Settings) -> TelegramClient:
    return TelegramClient(
        StringSession(settings.tg_session),
        settings.tg_api_id,
        settings.tg_api_hash,
        flood_sleep_threshold=300,  # transparently wait for flood limits up to 5 min
        connection_retries=5,
        retry_delay=3,
        request_retries=5,
        receive_updates=False,      # we only poll; no live update stream needed
    )


async def connect(client: TelegramClient) -> None:
    await client.connect()
    if not await client.is_user_authorized():
        raise TelegramAuthError(
            "The Telegram session is not authorised (expired or revoked). "
            "Create a new TELEGRAM_SESSION and update the GitHub secret."
        )
    log.info("Telegram session is valid.")


async def resolve_channel(client: TelegramClient, username: str) -> Any:
    entity = await client.get_entity(username)
    if getattr(entity, "noforwards", False):
        raise ProtectedChannelError(
            f"@{username} has 'Restrict saving content' enabled by its owner. "
            "This tool will not copy content from channels that forbid it."
        )
    title = getattr(entity, "title", username)
    log.info("Resolved Telegram channel: %s", title)
    return entity


def video_info(message: Any) -> VideoInfo | None:
    """Return details if the message carries a real video file, else None."""
    media = getattr(message, "media", None)
    if not isinstance(media, MessageMediaDocument):
        return None
    if getattr(media, "ttl_seconds", None):
        return None  # self-destructing media: skip
    doc = media.document
    attributes = getattr(doc, "attributes", None)
    if doc is None or attributes is None:
        return None

    has_video_attr = False
    for attr in attributes:
        if isinstance(attr, (DocumentAttributeAnimated, DocumentAttributeSticker)):
            return None  # GIFs and stickers are not videos for our purposes
        if isinstance(attr, DocumentAttributeVideo):
            if getattr(attr, "round_message", False):
                return None  # round "video notes"
            has_video_attr = True

    mime = getattr(doc, "mime_type", "") or ""
    if not (has_video_attr or mime.startswith("video/")):
        return None
    return VideoInfo(
        message_id=message.id,
        document_id=int(doc.id),
        size=int(getattr(doc, "size", 0) or 0),
        mime_type=mime,
    )


async def latest_message_id(client: TelegramClient, entity: Any) -> int:
    msgs = await client.get_messages(entity, limit=1)
    return int(msgs[0].id) if msgs else 0


async def baseline_id(client: TelegramClient, entity: Any, backfill: int) -> int:
    """ID such that only messages AFTER it will be processed.

    backfill == 0  -> start from "now" (only brand-new posts are uploaded)
    backfill == N  -> also include the N most recent messages
    """
    if backfill <= 0:
        return await latest_message_id(client, entity)
    msgs = await client.get_messages(entity, limit=backfill)
    if not msgs:
        return 0
    return max(0, min(int(m.id) for m in msgs) - 1)


async def scan_new(client: TelegramClient, entity: Any, after_id: int) -> tuple[list[VideoInfo], int]:
    """All video messages with ID > after_id (oldest first) and the highest ID seen."""
    found: list[VideoInfo] = []
    highest = after_id
    async for msg in client.iter_messages(entity, min_id=after_id, reverse=True):
        highest = max(highest, int(msg.id))
        info = video_info(msg)
        if info:
            found.append(info)
    return found, highest


async def count_recent_videos(client: TelegramClient, entity: Any, limit: int = 30) -> tuple[int, int]:
    """For the connectivity check: (messages inspected, videos among them)."""
    total = videos = 0
    async for msg in client.iter_messages(entity, limit=limit):
        total += 1
        if video_info(msg):
            videos += 1
    return total, videos


async def fetch_message(client: TelegramClient, entity: Any, message_id: int) -> Any | None:
    msg = await client.get_messages(entity, ids=message_id)
    if msg is None or getattr(msg, "empty", False):
        return None
    return msg


def _extension(info: VideoInfo) -> str:
    ext = mimetypes.guess_extension(info.mime_type or "") or ".mp4"
    return ".mp4" if ext in {".bin", ".jpe"} else ext


async def download_video(client: TelegramClient, message: Any, info: VideoInfo, workdir: Path) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(workdir).free
    if info.size and free < info.size * 1.05 + 200 * 1024 * 1024:
        raise OSError(
            f"Not enough disk space on the runner for this video "
            f"({info.size / 1e9:.2f} GB needed, {free / 1e9:.2f} GB free)."
        )

    target = workdir / f"tg_{info.message_id}{_extension(info)}"
    last_logged = {"pct": -10}

    def progress(done: int, total: int) -> None:
        if not total:
            return
        pct = int(done * 100 / total)
        if pct >= last_logged["pct"] + 10:
            last_logged["pct"] = pct - (pct % 10)
            log.info("  downloading message %s: %d%%", info.message_id, pct)

    log.info("Downloading video from message %s (%.1f MB)...", info.message_id, info.size / 1e6)
    result = await client.download_media(message, file=str(target), progress_callback=progress)
    if not result:
        raise OSError("Telegram returned no file")
    path = Path(result)
    actual = path.stat().st_size
    if info.size and actual != info.size:
        path.unlink(missing_ok=True)
        raise OSError(f"Incomplete download: got {actual} of {info.size} bytes")
    return path
