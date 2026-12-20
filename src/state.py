"""Persistent state: which Telegram messages were seen / uploaded / failed.

The state file (data/state.json) is committed back to the repository by the
workflow. It only contains public information: Telegram message IDs, Telegram
file IDs and public YouTube video IDs. It never contains credentials.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("state")

HEARTBEAT_DAYS = 14  # refresh the file now and then so GitHub keeps the schedule alive


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _empty() -> dict[str, Any]:
    return {
        "version": 1,
        "telegram_channel": None,
        "last_seen_id": None,   # highest Telegram message ID already scanned
        "pending": {},          # message_id -> {"document_id", "attempts", "first_seen"}
        "uploaded": {},         # message_id -> {"youtube_id", "document_id", "uploaded_at"}
        "failed": {},           # message_id -> {"document_id", "attempts", "last_error", "failed_at"}
        "heartbeat": None,
    }


class State:
    def __init__(self, path: str, dry_run: bool = False) -> None:
        self.path = Path(path)
        self.dry_run = dry_run
        self.data: dict[str, Any] = _empty()

    # ------------------------------------------------------------------ io
    @classmethod
    def load(cls, path: str, dry_run: bool = False) -> "State":
        st = cls(path, dry_run)
        if st.path.exists():
            try:
                loaded = json.loads(st.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                # Never guess: a corrupt state could cause duplicate uploads.
                raise RuntimeError(
                    f"{path} is not valid JSON ({exc}). Fix or restore it from Git history."
                ) from exc
            base = _empty()
            base.update(loaded)
            st.data = base
        return st

    def save(self) -> None:
        if self.dry_run:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)  # atomic on POSIX
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def persist(self, reason: str) -> None:
        """Save the file and, when running in GitHub Actions, commit + push it."""
        if self.dry_run:
            return
        self.save()
        if os.environ.get("GITHUB_ACTIONS") != "true":
            return
        try:
            _git(["add", str(self.path)])
            if _git(["diff", "--cached", "--quiet"], check=False) == 0:
                return  # nothing changed
            _git(
                [
                    "-c", "user.name=github-actions[bot]",
                    "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                    "commit", "-m", f"state: {reason} [skip ci]",
                ]
            )
            for attempt in range(1, 4):
                if _git(["push"], check=False) == 0:
                    return
                log.warning("git push failed (attempt %d/3); rebasing and retrying", attempt)
                _git(["pull", "--rebase", "--autostash"], check=False)
            log.error("Could not push state to GitHub. It will be retried at the end of the run.")
        except Exception as exc:  # never crash the run because of bookkeeping
            log.error("State persistence problem: %s", exc)

    # ------------------------------------------------------------- queries
    @property
    def last_seen_id(self) -> int | None:
        return self.data["last_seen_id"]

    def uploaded_document_ids(self) -> set[int]:
        return {int(v["document_id"]) for v in self.data["uploaded"].values() if v.get("document_id")}

    def is_known(self, message_id: int, document_id: int | None) -> bool:
        key = str(message_id)
        if key in self.data["uploaded"] or key in self.data["failed"] or key in self.data["pending"]:
            return True
        if document_id is not None:
            if document_id in self.uploaded_document_ids():
                return True
            if any(int(p.get("document_id") or 0) == document_id for p in self.data["pending"].values()):
                return True
        return False

    def pending_ids(self) -> list[int]:
        return sorted(int(k) for k in self.data["pending"])

    # ----------------------------------------------------------- mutations
    def set_baseline(self, channel: str, last_seen_id: int) -> None:
        self.data["telegram_channel"] = channel
        self.data["last_seen_id"] = int(last_seen_id)
        self.data["heartbeat"] = utcnow()

    def advance(self, last_seen_id: int) -> None:
        if self.data["last_seen_id"] is None or last_seen_id > self.data["last_seen_id"]:
            self.data["last_seen_id"] = int(last_seen_id)

    def add_pending(self, message_id: int, document_id: int | None) -> None:
        self.data["pending"][str(message_id)] = {
            "document_id": document_id,
            "attempts": 0,
            "first_seen": utcnow(),
        }

    def drop_pending(self, message_id: int) -> None:
        self.data["pending"].pop(str(message_id), None)

    def mark_uploaded(self, message_id: int, youtube_id: str, recovered: bool = False) -> None:
        entry = self.data["pending"].pop(str(message_id), {})
        record = {
            "youtube_id": youtube_id,
            "document_id": entry.get("document_id"),
            "uploaded_at": utcnow(),
        }
        if recovered:
            record["recovered_from_youtube"] = True
        self.data["uploaded"][str(message_id)] = record

    def record_failure(self, message_id: int, error: str, max_attempts: int) -> bool:
        """Returns True if the item was moved to 'failed' (no more retries)."""
        entry = self.data["pending"].get(str(message_id))
        if entry is None:
            return False
        entry["attempts"] = int(entry.get("attempts", 0)) + 1
        entry["last_error"] = error[:300]
        if entry["attempts"] >= max_attempts:
            self.data["pending"].pop(str(message_id), None)
            self.data["failed"][str(message_id)] = {
                "document_id": entry.get("document_id"),
                "attempts": entry["attempts"],
                "last_error": entry["last_error"],
                "failed_at": utcnow(),
            }
            return True
        return False

    def requeue_failed(self) -> int:
        """Move every permanently failed item back to the queue (manual 'retry failed')."""
        moved = 0
        for key, entry in list(self.data["failed"].items()):
            self.data["pending"][key] = {
                "document_id": entry.get("document_id"),
                "attempts": 0,
                "first_seen": utcnow(),
            }
            del self.data["failed"][key]
            moved += 1
        return moved

    def heartbeat_due(self) -> bool:
        hb = self.data.get("heartbeat")
        if not hb:
            return True
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(hb)
        except ValueError:
            return True
        return age.days >= HEARTBEAT_DAYS

    def touch_heartbeat(self) -> None:
        self.data["heartbeat"] = utcnow()


def _git(args: list[str], check: bool = True) -> int:
    """Run a fixed git command (no shell, no user-controlled input)."""
    result = subprocess.run(
        ["git", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {result.stdout.strip()[:300]}")
    return result.returncode
