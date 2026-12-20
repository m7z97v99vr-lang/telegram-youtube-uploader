"""Entry point.  Run with:  python -m src.main [--check] [--dry-run]

Flow of a normal run
  1. Connect to Telegram with the stored user session.
  2. First ever run: remember the newest message ID as the starting point.
  3. Scan messages newer than the last scan; queue every video (albums = one
     queue entry per video).
  4. For each queued video: skip if already on YouTube, otherwise download,
     upload as PUBLIC with the fixed title, save state, delete the temp file.
  5. Failures are retried on later runs (up to MAX_ATTEMPTS) without duplicates.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from telethon import errors as tg_errors

from . import telegram_source as tg
from . import youtube_uploader as yt
from .config import STATE_FILE, ConfigError, Settings
from .state import State

log = logging.getLogger("main")


class RedactingFilter(logging.Filter):
    """Defence in depth: blank out any secret value that might reach a log line."""

    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s and len(s) >= 6]

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for secret in self._secrets:
            if secret in message:
                message = message.replace(secret, "***")
        record.msg, record.args = message, None
        return True


def setup_logging(secrets: list[str]) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))
    handler.addFilter(RedactingFilter(secrets))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("googleapiclient").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def write_summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path or not lines:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


async def run(settings: Settings) -> int:
    started = time.monotonic()
    state = State.load(STATE_FILE, dry_run=settings.dry_run)
    summary: list[str] = ["### Telegram → YouTube run", ""]
    exit_code = 0

    client = tg.make_client(settings)
    try:
        await tg.connect(client)
        entity = await tg.resolve_channel(client, settings.tg_channel)

        # ---------------------------------------------------------------- check mode
        if settings.check_only:
            youtube = yt.build_service(settings)
            yt.verify_channel(youtube, settings.yt_channel_id)
            total, videos = await tg.count_recent_videos(client, entity)
            log.info("Telegram readable: %d recent messages inspected, %d contain videos.", total, videos)
            log.info("CHECK PASSED: Telegram and YouTube are configured correctly. Nothing was uploaded.")
            write_summary(["**Check passed** – Telegram and YouTube are configured correctly."])
            return 0

        # ---------------------------------------------------------------- baseline
        if state.last_seen_id is None or state.data.get("telegram_channel") != settings.tg_channel:
            if state.last_seen_id is not None:
                log.warning("Telegram channel changed in settings; resetting the starting point.")
            base = await tg.baseline_id(client, entity, settings.initial_backfill)
            state.set_baseline(settings.tg_channel, base)
            state.persist("set starting point")
            log.info(
                "First run: starting point set at message %s (%s).",
                base,
                "only NEW videos will be uploaded" if settings.initial_backfill == 0
                else f"including the latest {settings.initial_backfill} messages",
            )

        # ---------------------------------------------------------------- scan
        videos, highest = await tg.scan_new(client, entity, int(state.last_seen_id))
        added = 0
        for info in videos:
            if state.is_known(info.message_id, info.document_id):
                log.info("Message %s already known/uploaded - skipping.", info.message_id)
                continue
            state.add_pending(info.message_id, info.document_id)
            added += 1
        state.advance(highest)
        if added:
            log.info("Found %d new video(s).", added)
            state.persist(f"queue {added} video(s)")
        else:
            state.save()

        if settings.retry_failed and state.data["failed"]:
            moved = state.requeue_failed()
            log.info("Re-queued %d previously failed video(s).", moved)
            state.persist("requeue failed")

        pending = state.pending_ids()
        if not pending:
            log.info("Nothing to upload.")
            if state.heartbeat_due() and not settings.dry_run:
                state.touch_heartbeat()
                state.persist("heartbeat")
            return 0

        log.info("%d video(s) waiting: %s", len(pending), pending)
        if settings.dry_run:
            log.info("DRY RUN: not downloading or uploading anything.")
            return 0

        # ---------------------------------------------------------------- YouTube
        youtube = yt.build_service(settings)
        uploads_playlist = yt.verify_channel(youtube, settings.yt_channel_id)

        # Duplicate guard: was any queued video already uploaded before a crash?
        already = yt.find_existing_uploads(youtube, uploads_playlist, settings.tg_channel)
        for mid in list(pending):
            if mid in already:
                log.info("Message %s is already on YouTube (%s) - recording it.", mid, already[mid])
                state.mark_uploaded(mid, already[mid], recovered=True)
                state.persist(f"recover message {mid}")
        pending = state.pending_ids()

        # ---------------------------------------------------------------- upload loop
        workdir = Path(tempfile.mkdtemp(prefix="tgyt_"))
        uploaded_now = 0
        try:
            for mid in pending:
                if uploaded_now >= settings.max_uploads_per_run:
                    log.info("Per-run limit (%d) reached; the rest continues next run.", settings.max_uploads_per_run)
                    break
                if time.monotonic() - started > settings.max_run_seconds:
                    log.info("Run time budget used up; the rest continues next run.")
                    break

                outcome = await process_one(client, entity, youtube, settings, state, mid, workdir)
                if outcome == "uploaded":
                    uploaded_now += 1
                    summary.append(f"- ✅ message {mid} uploaded ({state.data['uploaded'][str(mid)]['youtube_id']})")
                elif outcome == "stop":
                    summary.append("- ⏸️ stopped early (quota / rate limit); will resume next run")
                    break
                elif outcome == "fatal":
                    exit_code = 1
                    summary.append("- ❌ credentials problem; see log")
                    break
                elif outcome == "failed":
                    exit_code = 1
                    summary.append(f"- ⚠️ message {mid} failed; will retry later")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

        log.info("Run finished: %d uploaded, %d still pending, %d permanently failed.",
                 uploaded_now, len(state.data["pending"]), len(state.data["failed"]))
        if state.data["failed"]:
            exit_code = 1
            log.error("Permanently failed message IDs: %s", sorted(state.data["failed"], key=int))
        return exit_code

    except (tg.TelegramAuthError, tg.ProtectedChannelError, yt.YouTubeAuthError, yt.ChannelMismatchError) as exc:
        log.error("%s", exc)
        summary.append(f"**Stopped:** {exc}")
        return 1
    except tg_errors.FloodWaitError as exc:
        log.warning("Telegram asks us to wait %s seconds; stopping this run (no data lost).", exc.seconds)
        return 0
    except yt.QuotaExceededError as exc:
        log.warning("%s - nothing lost; the next scheduled run will continue.", exc)
        return 0
    except yt.UploadError as exc:
        log.error("%s", exc)
        return 1
    finally:
        if not settings.check_only and state.last_seen_id is not None:
            state.persist("end of run")
        write_summary(summary if len(summary) > 2 else [])
        if client.is_connected():
            await client.disconnect()


async def process_one(client, entity, youtube, settings: Settings, state: State, mid: int, workdir: Path) -> str:
    """Handle one queued message. Returns: uploaded | skipped | failed | stop | fatal."""
    message = await tg.fetch_message(client, entity, mid)
    info = tg.video_info(message) if message else None
    if not info:
        log.info("Message %s was deleted or is no longer a video - dropping it from the queue.", mid)
        state.drop_pending(mid)
        state.persist(f"drop message {mid}")
        return "skipped"
    if info.document_id in state.uploaded_document_ids():
        log.info("Message %s has the same video file as an earlier upload - skipping duplicate.", mid)
        state.drop_pending(mid)
        state.persist(f"duplicate message {mid}")
        return "skipped"

    path: Path | None = None
    try:
        path = await download_with_retries(client, message, info, workdir)
        video_id = await asyncio.to_thread(
            yt.upload_video, youtube, path, info.mime_type, settings.tg_channel, mid
        )
        state.mark_uploaded(mid, video_id)
        state.persist(f"uploaded message {mid}")
        return "uploaded"
    except yt.QuotaExceededError as exc:
        log.warning("%s - will resume automatically when the quota resets.", exc)
        return "stop"
    except tg_errors.FloodWaitError as exc:
        log.warning("Telegram flood wait of %s s; stopping this run.", exc.seconds)
        return "stop"
    except yt.YouTubeAuthError as exc:
        log.error("%s", exc)
        return "fatal"
    except Exception as exc:  # noqa: BLE001 - one bad video must not block the others
        error = f"{type(exc).__name__}: {str(exc)[:200]}"
        log.error("Message %s failed: %s", mid, error)
        gave_up = state.record_failure(mid, error, settings.max_attempts)
        if gave_up:
            log.error("Message %s failed %d times and will not be retried automatically.", mid, settings.max_attempts)
        state.persist(f"failure on message {mid}")
        return "failed"
    finally:
        if path is not None:
            path.unlink(missing_ok=True)  # free disk space immediately


async def download_with_retries(client, message, info, workdir: Path, attempts: int = 3) -> Path:
    for n in range(1, attempts + 1):
        try:
            return await tg.download_video(client, message, info, workdir)
        except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
            if n == attempts or "Not enough disk space" in str(exc):
                raise
            wait = 5 * n
            log.warning("Download problem (%s); retry %d/%d in %ds", type(exc).__name__, n, attempts - 1, wait)
            await asyncio.sleep(wait)
    raise RuntimeError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser(description="Telegram -> YouTube uploader")
    parser.add_argument("--check", action="store_true", help="verify setup only; upload nothing")
    parser.add_argument("--dry-run", action="store_true", help="scan only; no downloads/uploads/state changes")
    args = parser.parse_args()
    if args.dry_run:
        os.environ["DRY_RUN"] = "true"

    try:
        settings = Settings.from_env(check_only=args.check)
    except ConfigError as exc:
        print(f"CONFIGURATION ERROR: {exc}", file=sys.stderr)
        sys.exit(2)

    setup_logging(settings.secret_values)
    sys.exit(asyncio.run(run(settings)))


if __name__ == "__main__":
    main()
