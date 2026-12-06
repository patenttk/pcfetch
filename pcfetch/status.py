"""Positive evidence that the tool ran — the only kind a scheduled job can give.

A fetcher that has stopped running looks exactly like a quiet week from every
seat: no new files, no errors, nothing amiss until somebody notices a week
with no correspondence. So every run leaves three things behind:

- a heartbeat ping (`[notify] heartbeat_url`) on success, and the fail URL on
  failure — a dead-man's switch alerts when the pings STOP, which is the case
  nothing else can see;
- `.pcfetch-status.json` in the shared folder, where whoever looks at the folder
  looks (dot-prefixed and not `.xml`, so no reader mistakes it for an export);
- `last_run.json` in the private state directory, which keeps the last success
  across failed runs.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import urllib.request
from pathlib import Path

from . import __version__

logger = logging.getLogger(__name__)

FOLDER_STATUS_NAME = ".pcfetch-status.json"
STATE_STATUS_NAME = "last_run.json"
HEARTBEAT_TIMEOUT_SECONDS = 10


def previous_success(state_dir: Path) -> str | None:
    try:
        data = json.loads((state_dir / STATE_STATUS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("last_success_at") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def _write_atomic(path: Path, payload: dict) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_status(state_dir: Path, folder: Path, payload: dict) -> None:
    """Write the status to both places. Best effort: a status file never fails a run."""
    payload = {"tool": "pcfetch", "version": __version__, **payload}
    for target in (state_dir / STATE_STATUS_NAME, folder / FOLDER_STATUS_NAME):
        try:
            if target.parent.is_dir():
                _write_atomic(target, payload)
        except OSError as exc:
            logger.warning("Could not write %s: %s", target, exc.strerror or exc)


def ping(url: str) -> None:
    """GET the heartbeat URL. Never raises: monitoring must not fail the run it reports."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": f"pcfetch/{__version__}"})
        with urllib.request.urlopen(request, timeout=HEARTBEAT_TIMEOUT_SECONDS):  # nosec B310 - https only, enforced in config
            pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("Heartbeat ping failed: %s", type(exc).__name__)
