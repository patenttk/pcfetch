"""The tool's record of what it fetched and published.

Kept in the private state directory, not the shared folder. It is what makes
pruning safe: **only a file this tool published is ever deleted**, so whatever
else somebody drops into the folder — a manual export, a file for a customer
the bot cannot see — is never touched. It is also the window history the next
correspondence download is planned from (`windows.plan_window`).
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

VERSION = 1


@dataclass
class Entry:
    kind: str  # "applications" | "correspondence"
    #: The published file's name inside the folder, or None for a fetch that
    #: published nothing (an empty correspondence window).
    file: str | None
    downloaded_at: str  # ISO 8601 with offset
    window_start: str | None = None  # ISO dates; correspondence only
    window_end: str | None = None
    purpose: str | None = None
    rows: int = 0
    customer_numbers: list[str] = field(default_factory=list)
    sha256: str | None = None
    size: int | None = None

    @property
    def window(self) -> tuple[date, date] | None:
        if not (self.window_start and self.window_end):
            return None
        return date.fromisoformat(self.window_start), date.fromisoformat(self.window_end)

    @property
    def downloaded(self) -> datetime:
        return datetime.fromisoformat(self.downloaded_at)


@dataclass
class Manifest:
    folder: str = ""
    entries: list[Entry] = field(default_factory=list)

    def correspondence_windows(self) -> list[tuple[date, date]]:
        """Every successful correspondence fetch's window, published or not."""
        return [
            entry.window
            for entry in self.entries
            if entry.kind == "correspondence" and entry.window is not None
        ]


_ENTRY_FIELDS = {f.name for f in fields(Entry)}


def load(path: Path) -> Manifest:
    """The manifest at `path`; an empty one if there is none.

    A corrupt file is moved aside and an empty manifest returned. That costs one
    wider correspondence window and leaves the files it listed unprunable until
    someone looks — where refusing to run would cost the firm its
    correspondence until someone looks.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Manifest()
    try:
        data = json.loads(raw)
        entries = [
            Entry(**{k: v for k, v in item.items() if k in _ENTRY_FIELDS})
            for item in data.get("entries", [])
        ]
        return Manifest(folder=data.get("folder", ""), entries=entries)
    except (ValueError, TypeError, AttributeError):
        aside = path.with_name(f"{path.name}.corrupt-{datetime.now():%Y%m%d%H%M%S}")
        os.replace(path, aside)
        logger.warning(
            "The manifest was unreadable and has been moved to %s; starting a new one. "
            "Files it listed will not be pruned until removed by hand.",
            aside.name,
        )
        return Manifest()


def save(path: Path, manifest: Manifest) -> None:
    """Write atomically: a crash leaves the old manifest or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": VERSION,
        "folder": manifest.folder,
        "entries": [asdict(entry) for entry in manifest.entries],
    }
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
