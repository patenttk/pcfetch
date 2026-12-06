"""Putting one checked file into the shared folder, atomically.

The bytes are written under a partial name the folder scan cannot see
(`naming.partial_name`), stamped with the download time, then renamed onto the
final name — so a seat scanning mid-copy sees nothing, and then the whole file.
The mtime is set BEFORE the rename: a seat that reads the file the instant it
appears must already see the download time, because that is what the app
records as the end of a correspondence file's coverage.

A name that is taken is never overwritten; the new file gets a counter.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path

from . import naming

logger = logging.getLogger(__name__)


class PublishError(Exception):
    """The file could not be put into the folder. Nothing partial is left there."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def publish(staged: Path, folder: Path, name: str, downloaded_at: datetime) -> Path:
    """Copy `staged` into `folder` as `name` (or a free variant). Returns the final path."""
    # Never create the folder: a missing share is an unmounted share, and making
    # the directory would publish onto the server's own disk where no seat looks.
    if not folder.is_dir():
        raise PublishError(f"the output folder {folder} is not reachable")

    final = folder / naming.unique_name(folder, name)
    partial = folder / naming.partial_name(final.name)
    stamp = downloaded_at.timestamp()
    try:
        shutil.copyfile(staged, partial)
        with open(partial, "rb+") as handle:
            os.fsync(handle.fileno())
        os.utime(partial, (stamp, stamp))
        os.replace(partial, final)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise PublishError(
            f"could not write {final.name} into {folder}: {exc.strerror or exc}"
        ) from None

    # Some file servers restamp on rename. Put it back; a seat that stat'ed it in
    # between re-reads it once, and re-reading an export changes nothing.
    if abs(final.stat().st_mtime - stamp) > 2:
        logger.warning("The file server changed %s's mtime on rename; setting it again", final.name)
        os.utime(final, (stamp, stamp))
    return final
