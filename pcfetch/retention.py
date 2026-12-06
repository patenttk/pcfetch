"""What the shared folder no longer needs.

Deleting a file from the folder costs a seat that has already imported it
nothing; it costs a seat that HASN'T — a new hire, a reinstall — whatever the
file held that no other file does. So each rule below deletes a file only when
something else in the folder still carries what it held.

**Applications: keep the newest `keep` per customer number.** A file is kept
while it is among the newest `keep` for ANY customer number it lists. For the
all-customers export the tool downloads, that is simply "keep the newest". It
differs only when exports are narrower, and there it is the difference between
pruning and losing a customer: pruning by date alone discards a customer's
only file because another customer's export is newer.

**Correspondence: age out, and fold dailies into roll-ups.** A file whose window
ended before the retention cutoff goes. A file whose window lies inside another
file's window goes too — but only after the covering file is shown to list
every document the covered one does. Patent Center can drop a document between
two downloads; then the smaller file is kept and the run says why.

**Nothing is deleted on doubt.** An unreadable file, a file outside the
manifest, the file this run just published: all kept.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from .manifest import Entry


@dataclass(frozen=True)
class Deletion:
    entry: Entry
    reason: str


@dataclass
class PrunePlan:
    delete: list[Deletion] = field(default_factory=list)
    #: Manifest entries to drop without touching the folder: their file is
    #: already gone, or they are old fetches that published nothing.
    forget: list[Entry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def months_before(day: date, months: int) -> date:
    """`day` moved back `months` calendar months, clamped to the month's end."""
    index = day.year * 12 + (day.month - 1) - months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def downloaded(entry: Entry) -> datetime:
    return entry.downloaded


def _sort_key(entry: Entry) -> float:
    try:
        return entry.downloaded.timestamp()
    except ValueError:
        return 0.0


def plan_prune(
    entries: list[Entry],
    *,
    today: date,
    retention_months: int,
    keep_applications: int,
    document_ids: Callable[[Entry], frozenset[str]],
    exists: Callable[[Entry], bool],
    protect: set[str],
) -> PrunePlan:
    plan = PrunePlan()
    cutoff = months_before(today, retention_months)

    published: list[Entry] = []
    for entry in entries:
        if entry.file is None:
            window = entry.window
            if window is not None and window[1] < cutoff:
                plan.forget.append(entry)
            continue
        if not exists(entry):
            plan.forget.append(entry)
            continue
        published.append(entry)

    applications = [e for e in published if e.kind == "applications"]
    correspondence = [e for e in published if e.kind == "correspondence" and e.window is not None]

    # Applications: newest `keep` per customer number.
    kept: set[int] = set()
    by_customer: dict[str, list[Entry]] = {}
    for entry in applications:
        if not entry.customer_numbers:
            kept.add(id(entry))  # cannot tell what it covers; never prune it
        for customer in entry.customer_numbers:
            by_customer.setdefault(customer, []).append(entry)
    for group in by_customer.values():
        for entry in sorted(group, key=_sort_key, reverse=True)[:keep_applications]:
            kept.add(id(entry))
    for entry in applications:
        if id(entry) not in kept and entry.file not in protect:
            plan.delete.append(
                Deletion(
                    entry,
                    "superseded by newer applications exports for every customer number it lists",
                )
            )

    # Correspondence: age out first.
    survivors: list[Entry] = []
    for entry in correspondence:
        window = entry.window
        assert window is not None
        if window[1] < cutoff and entry.file not in protect:
            plan.delete.append(
                Deletion(
                    entry,
                    f"its window ended {window[1]}, before the {retention_months}-month cutoff {cutoff}",
                )
            )
        else:
            survivors.append(entry)

    # Then coverage: widest windows first, newest download first among equals,
    # so a file is only ever measured against one that is staying.
    def width_then_newest(entry: Entry):
        start, end = entry.window  # type: ignore[misc]
        return (-(end - start).days, -_sort_key(entry))

    staying: list[Entry] = []
    ids_cache: dict[str, frozenset[str] | None] = {}

    def ids(entry: Entry) -> frozenset[str] | None:
        assert entry.file is not None
        if entry.file not in ids_cache:
            try:
                ids_cache[entry.file] = frozenset(document_ids(entry))
            except Exception:  # noqa: BLE001 - unreadable means "keep", whatever the reason
                ids_cache[entry.file] = None
        return ids_cache[entry.file]

    for entry in sorted(survivors, key=width_then_newest):
        start, end = entry.window  # type: ignore[misc]
        covering = [
            other
            for other in staying
            if other.window[0] <= start and end <= other.window[1]  # type: ignore[index]
        ]
        if not covering or entry.file in protect:
            staying.append(entry)
            continue
        mine = ids(entry)
        cover = next(
            (
                other
                for other in covering
                if mine is not None and (theirs := ids(other)) is not None and mine <= theirs
            ),
            None,
        )
        if cover is None:
            staying.append(entry)
            if mine is not None:
                plan.warnings.append(
                    f"{entry.file} is inside the window of {covering[0].file}, which lacks some of "
                    "its documents; keeping it"
                )
            continue
        plan.delete.append(
            Deletion(
                entry, f"every document it lists is in {cover.file}, whose window contains its own"
            )
        )

    return plan
