"""What a downloaded file actually is, checked before anything is published.

Every failure mode of a browser download produces a file. An expired session
saves Okta's sign-in page; an error page saves itself; a filter that did not
apply saves a perfectly good export of the wrong thing. Publishing any of them
puts a failed import in front of every seat in the firm, so each is caught here.

The root tags and element names below are Patent Center's, and they are also
what the folder's readers parse. Change one only for a change Patent Center
made.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeET

if TYPE_CHECKING:
    from .windows import Window

APPLICATIONS = "applications"
CORRESPONDENCE = "correspondence"

#: The root element of each export.
ROOT_TAGS = {
    APPLICATIONS: "PairCustomerList",
    CORRESPONDENCE: "Outgoing_Correspondence_List",
}

#: One element per application / per mailed document, and the children read.
APPLICATION_ROW = "PairCustomer"
APPLICATION_ID = "applId"
APPLICATION_CUSTOMER = "customerNo"
CORRESPONDENCE_ROW = "OutgoingCorrespondence"
CORRESPONDENCE_DOCUMENT = "documentIdentifier"
CORRESPONDENCE_CUSTOMER = "customerNumber"
CORRESPONDENCE_IMAGE_DATE = "imageUploadDate"

#: Rows dated this far outside the requested window are still accepted: the
#: page filters in one time zone and the export may write dates in another.
WINDOW_TOLERANCE_DAYS = 1


class ExportRejected(Exception):
    """The file is not a publishable export. The message says what it is instead."""


@dataclass(frozen=True)
class ExportInfo:
    kind: str
    rows: int
    customer_numbers: frozenset[str] = field(default_factory=frozenset)
    document_ids: frozenset[str] = field(default_factory=frozenset)
    earliest_image: date | None = None
    latest_image: date | None = None


def _text(element, tag: str) -> str:
    child = element.find(tag)
    return child.text.strip() if child is not None and child.text else ""


def _date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _looks_like_a_web_page(head: bytes) -> bool:
    lowered = head.lstrip().lower()
    return lowered.startswith((b"<!doctype html", b"<html")) or b"<html" in lowered[:512]


def inspect_export(path: Path, expected_kind: str) -> ExportInfo:
    """Parse the file and describe it, or raise `ExportRejected` saying why not."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            head = handle.read(2048)
    except OSError as exc:
        raise ExportRejected(f"the download could not be read: {exc.strerror}") from None
    if size == 0:
        raise ExportRejected("the download is empty")
    if _looks_like_a_web_page(head):
        raise ExportRejected(
            "the download is a web page, not an export — most often a sign-in or error page "
            "served in place of the file"
        )

    try:
        root = SafeET.parse(str(path)).getroot()
    except DefusedXmlException:
        raise ExportRejected("the download declares XML entities, which no export does") from None
    except SafeET.ParseError as exc:
        raise ExportRejected(f"the download is not well-formed XML ({exc})") from None

    expected = ROOT_TAGS[expected_kind]
    if root.tag != expected:
        raise ExportRejected(f"expected a <{expected}> export, got <{root.tag}>")

    if expected_kind == APPLICATIONS:
        customers: set[str] = set()
        rows = 0
        for row in root.iter(APPLICATION_ROW):
            if not _text(row, APPLICATION_ID):
                continue
            rows += 1
            customer = _text(row, APPLICATION_CUSTOMER)
            if customer:
                customers.add(customer)
        if rows == 0:
            raise ExportRejected(
                "the applications export lists no applications — the account's view is "
                "filtered, or no customer number is linked to it"
            )
        return ExportInfo(kind=APPLICATIONS, rows=rows, customer_numbers=frozenset(customers))

    customers = set()
    documents: set[str] = set()
    imaged: list[date] = []
    rows = 0
    for row in root.iter(CORRESPONDENCE_ROW):
        rows += 1
        document = _text(row, CORRESPONDENCE_DOCUMENT)
        if document:
            documents.add(document)
        customer = _text(row, CORRESPONDENCE_CUSTOMER)
        if customer:
            customers.add(customer)
        day = _date(_text(row, CORRESPONDENCE_IMAGE_DATE))
        if day is not None:
            imaged.append(day)
    return ExportInfo(
        kind=CORRESPONDENCE,
        rows=rows,
        customer_numbers=frozenset(customers),
        document_ids=frozenset(documents),
        earliest_image=min(imaged) if imaged else None,
        latest_image=max(imaged) if imaged else None,
    )


def check_window(info: ExportInfo, window: Window) -> None:
    """Refuse a correspondence export holding documents the window excludes.

    That can only mean Patent Center did not apply the filter the URL asked for
    — and then the file's coverage is whatever the page defaulted to, which the
    app would record as the window we THINK we asked for.
    """
    if info.earliest_image is None or info.latest_image is None:
        return
    slack = timedelta(days=WINDOW_TOLERANCE_DAYS)
    if info.earliest_image < window.start - slack or info.latest_image > window.end + slack:
        raise ExportRejected(
            f"the export holds image dates {info.earliest_image} to {info.latest_image}, "
            f"outside the requested window {window.start} to {window.end}; the date filter "
            "did not apply"
        )


def document_ids(path: Path) -> frozenset[str]:
    """The document identifiers a published correspondence file lists."""
    return inspect_export(path, CORRESPONDENCE).document_ids
