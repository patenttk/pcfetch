"""What a published file is called, which is part of what it says.

A reader of the folder learns two things about a file without opening it:
the applications export's VINTAGE from its name, and a correspondence export's
COVERAGE end from its mtime. So an applications file keeps Patent Center's own
name, and a correspondence file — always `outgoingCorrespondence.xml` from
Patent Center — gets a unique one, with the mtime left as the download time
(`publish.py`).

Readers take `*.xml` (case-insensitive) and skip names starting `.` or `~$`.
A partial file therefore starts with a dot and does not end `.xml`, so a seat
scanning mid-copy cannot see it.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

#: The name Patent Center gives the applications export, and the pattern the
#: app reads the vintage from (`parser._EXPORT_NAME`: MM-DD-YYYY_HH_MM_SS).
APPLICATIONS_NAME = re.compile(
    r"^ApplicationsByCustomer-(\d{2})-(\d{2})-(\d{4})_(\d{2})_(\d{2})_(\d{2})\.xml$",
    re.IGNORECASE,
)

CORRESPONDENCE_PREFIX = "outgoingCorrespondence"
PARTIAL_SUFFIX = ".part"


def _basename(suggested: str) -> str:
    # A server-suggested name is data from outside; never let it carry a path.
    return PureWindowsPath(PurePosixPath(suggested or "").name).name


def applications_name(suggested: str, downloaded_at: datetime) -> str:
    """Patent Center's name when it has the expected shape, else one that does.

    A synthesized name carries our download time, which is what the app would
    have fallen back to (the mtime) anyway — but in the form it reads first.
    """
    name = _basename(suggested)
    if APPLICATIONS_NAME.match(name):
        return name
    return downloaded_at.strftime("ApplicationsByCustomer-%m-%d-%Y_%H_%M_%S.xml")


def correspondence_name(downloaded_at: datetime) -> str:
    return downloaded_at.strftime(f"{CORRESPONDENCE_PREFIX}-%Y-%m-%d_%H%M%S.xml")


def unique_name(folder: Path, name: str) -> str:
    """`name`, or `name` with a counter before its suffix if that is taken.

    The counter goes AFTER the timestamp, so a reader searching an applications
    name for Patent Center's timestamp still finds it.
    """
    if not (folder / name).exists():
        return name
    stem, dot, suffix = name.rpartition(".")
    counter = 2
    while (folder / f"{stem}-{counter}{dot}{suffix}").exists():
        counter += 1
    return f"{stem}-{counter}{dot}{suffix}"


def partial_name(name: str) -> str:
    return f".{name}{PARTIAL_SUFFIX}"
