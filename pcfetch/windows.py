"""Which image dates the next correspondence download asks for.

Two rules carry the design, both from how a reader must read the file:

**Every window ends today.** A correspondence file cannot say what window it
was asked for, so a reader takes it as covering its earliest image date
through the file's mtime — the download day. A window ending before the
download day would claim days it never asked about, and hide exactly the kind
of gap a docketing reader exists to report. Patent Center's own presets
("Last 7 Days") end today for the same reason.

**A missed run heals itself, up to what Patent Center still serves.** The next
window starts `overlap_days` before the last one ended, so a server that was
down for a week asks for the week. Patent Center's filter reaches back 90 days
(`config.PATENT_CENTER_MAX_LOOKBACK_DAYS`); anything older is reported as a gap
nobody can now fill.

Monthly roll-ups exist for the seat that has never read the folder: a reader
that takes a dozen files per pass needs ~46 passes to catch up on eighteen
months of dailies, against ~5 for one file per month.
When no single fetched window contains the whole of last month, the next
window starts on its first day instead; the dailies it then contains are
pruned (`retention.py`).

Query parameters read from Patent Center's workbench bundle on 2026-12-05
(`setFormControls` / `getDefaultDates` in the lazy workbench chunk): dates are
`yyyy-MM-dd`, `StatusDateRanges=custom` makes them apply, and the grid only
loads when `dateRange` names an upload date. NOT yet verified against a signed-in
session — `pcfetch probe` is how an administrator confirms it, and the runner
refuses a download whose request carried other dates (`window_from_request`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

WORKBENCH_CORRESPONDENCE_URL = "https://patentcenter.uspto.gov/workbench/correspondence"
WORKBENCH_APPLICATIONS_URL = "https://patentcenter.uspto.gov/workbench/applications"

#: A run this soon after the last window ended is a routine daily one.
_DAILY_DAYS = 3


@dataclass(frozen=True)
class Window:
    start: date
    end: date
    purpose: str  # "initial" | "daily" | "catch-up" | "rollup"
    #: The (year, month) a rollup window was widened to contain.
    month: tuple[int, int] | None = None
    #: Image dates that went unfetched and Patent Center no longer serves.
    gap: tuple[date, date] | None = None

    def contains(self, start: date, end: date) -> bool:
        return self.start <= start and end <= self.end


def _previous_month(today: date) -> tuple[date, date]:
    first_this = today.replace(day=1)
    last_prev = first_this - timedelta(days=1)
    return last_prev.replace(day=1), last_prev


def plan_window(
    today: date,
    history: list[tuple[date, date]],
    *,
    overlap_days: int,
    lookback_days: int,
    initial_days: int,
    rollup: bool,
    contained_windows: list[tuple[date, date]] | None = None,
) -> Window:
    """The next window, from the windows already fetched successfully.

    `history` is every successful fetch, published or not — an empty result
    still means Patent Center was asked about those days.
    """
    earliest = today - timedelta(days=lookback_days)
    gap = None
    if not history:
        start, purpose = today - timedelta(days=initial_days), "initial"
    else:
        last_end = max(end for _, end in history)
        start = min(last_end - timedelta(days=overlap_days), today)
        purpose = "daily" if (today - last_end).days <= _DAILY_DAYS else "catch-up"
        if start < earliest:
            if last_end + timedelta(days=1) <= earliest - timedelta(days=1):
                gap = (last_end + timedelta(days=1), earliest - timedelta(days=1))
            start = earliest

    month = None
    if rollup:
        first, last = _previous_month(today)
        windows = list(history) + list(contained_windows or [])
        already = any(s <= first and last <= e for s, e in windows)
        if not already and first >= earliest and first < start:
            start, purpose, month = first, "rollup", (first.year, first.month)

    return Window(start=max(start, earliest), end=today, purpose=purpose, month=month, gap=gap)


def correspondence_url(window: Window) -> str:
    """The View correspondence page, filtered to the window's image dates.

    No `customerNumbers`: the page's default is every number on the account,
    which includes one added next month.
    """
    start, end = window.start.isoformat(), window.end.isoformat()
    query = {
        "dateType": "image",
        "StatusDateRanges": "custom",
        "startDate": start,
        "endDate": end,
        "dateRange": json.dumps(
            {
                "enotificationEndDate": None,
                "enotificationStartDate": None,
                "mailDateEndDate": None,
                "mailDateStartDate": None,
                "uploadEndDate": end,
                "uploadStartDate": start,
            },
            separators=(",", ":"),
        ),
        "type": "all",
        "unviewedOnly": "false",
        "pageNumber": "1",
        "pageSize": "100",
    }
    return f"{WORKBENCH_CORRESPONDENCE_URL}?{urlencode(query)}"


def _as_date(value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def window_from_request(url: str, body: str | None) -> tuple[date, date] | None:
    """The image-date window the page actually asked the server for.

    The download is `GET …/v1/outgoingcorrespondence/all?outgoingStartDate=…`
    or, behind a server flag, `POST …/v2/outgoingcorrespondence/all` with the
    dates under `outgoingCorrespondence` (read from the bundle, 2026-12-05).
    Anything else answers None — an unknown shape is reported, never guessed at.
    """
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    start, end = _as_date(query.get("outgoingStartDate")), _as_date(query.get("outgoingEndDate"))
    if start and end:
        return start, end
    if not body:
        return None
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    nested = payload.get("outgoingCorrespondence")
    for source in (nested if isinstance(nested, dict) else {}, payload):
        start, end = (
            _as_date(source.get("outgoingStartDate")),
            _as_date(source.get("outgoingEndDate")),
        )
        if start and end:
            return start, end
    return None
