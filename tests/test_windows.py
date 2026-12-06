import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import d

from pcfetch import windows

TODAY = d("2026-12-05")
DEFAULTS = {"overlap_days": 1, "lookback_days": 90, "initial_days": 90, "rollup": True}


def plan(history, *, today=TODAY, contained=(), **overrides):
    options = {**DEFAULTS, **overrides}
    return windows.plan_window(today, history, contained_windows=list(contained), **options)


# A window containing November, so a rollup is not due unless a test wants one.
NOVEMBER = (d("2026-11-01"), d("2026-12-01"))


class TestFirstRun:
    def test_reaches_back_as_far_as_configured(self):
        window = plan([], contained=[NOVEMBER])
        assert (window.start, window.end, window.purpose) == (
            TODAY - timedelta(days=90),
            TODAY,
            "initial",
        )


class TestFollowingRuns:
    def test_a_daily_run_starts_the_overlap_before_the_last_window_ended(self):
        window = plan([(d("2026-12-01"), d("2026-12-04"))], contained=[NOVEMBER])
        assert (window.start, window.end, window.purpose) == (d("2026-12-03"), TODAY, "daily")

    def test_a_missed_week_is_caught_up_in_one_window(self):
        window = plan([(d("2026-11-20"), d("2026-11-25"))], contained=[NOVEMBER])
        assert (window.start, window.purpose, window.gap) == (d("2026-11-24"), "catch-up", None)

    def test_what_patent_center_no_longer_serves_is_reported_as_a_gap(self):
        last_end = d("2026-08-01")
        window = plan([(d("2026-07-25"), last_end)], contained=[NOVEMBER])

        earliest = TODAY - timedelta(days=90)
        assert window.start == earliest
        assert window.gap == (last_end + timedelta(days=1), earliest - timedelta(days=1))

    def test_the_newest_window_decides_however_the_history_is_ordered(self):
        window = plan(
            [(d("2026-12-01"), d("2026-12-04")), (d("2026-11-01"), d("2026-11-03"))],
            contained=[NOVEMBER],
        )
        assert window.start == d("2026-12-03")


class TestRollup:
    def test_a_month_no_single_window_contains_is_fetched_whole(self):
        window = plan([(d("2026-12-01"), d("2026-12-04"))])
        assert (window.start, window.end, window.purpose) == (d("2026-11-01"), TODAY, "rollup")
        assert window.month == (2026, 11)

    def test_a_contained_month_is_not_fetched_again(self):
        window = plan(
            [(d("2026-12-01"), d("2026-12-04"))], contained=[(d("2026-10-31"), d("2026-12-02"))]
        )
        assert window.purpose == "daily"

    def test_can_be_turned_off(self):
        assert plan([(d("2026-12-01"), d("2026-12-04"))], rollup=False).purpose == "daily"

    def test_a_month_already_beyond_reach_is_skipped(self):
        window = plan([(d("2026-12-01"), d("2026-12-04"))], lookback_days=30, initial_days=30)
        assert window.purpose == "daily"

    def test_january_rolls_up_december(self):
        window = plan([(d("2027-01-01"), d("2027-01-02"))], today=d("2027-01-03"))
        assert (window.start, window.month) == (d("2026-12-01"), (2026, 12))


class TestEveryWindowEndsToday:
    """The app dates a file's coverage up to its mtime: a window ending earlier
    claims days it never asked about (correspondence.py, coverage spans).
    """

    @pytest.mark.parametrize("days_since", [0, 1, 2, 9, 45, 89, 200])
    @pytest.mark.parametrize("rollup", [True, False])
    def test_whatever_the_history(self, days_since, rollup):
        last_end = TODAY - timedelta(days=days_since)
        window = plan([(last_end - timedelta(days=3), last_end)], rollup=rollup)
        assert window.end == TODAY
        assert window.start <= TODAY
        assert window.start >= TODAY - timedelta(days=90)


class TestUrl:
    def test_asks_for_a_custom_image_date_range_over_every_customer(self):
        url = windows.correspondence_url(windows.Window(d("2026-11-01"), TODAY, "rollup"))
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}

        assert parts.netloc == "patentcenter.uspto.gov"
        assert parts.path == "/workbench/correspondence"
        assert query["StatusDateRanges"] == "custom"
        assert query["dateType"] == "image"
        assert (query["startDate"], query["endDate"]) == ("2026-11-01", "2026-12-05")
        assert query["unviewedOnly"] == "false"
        assert "customerNumbers" not in query
        upload = json.loads(query["dateRange"])
        assert (upload["uploadStartDate"], upload["uploadEndDate"]) == ("2026-11-01", "2026-12-05")


class TestWindowFromRequest:
    def test_reads_the_get_form(self):
        url = (
            "https://ppubs.example/retrieval/private/v1/outgoingcorrespondence/all"
            "?outgoingStartDate=2026-11-01&outgoingEndDate=2026-12-05&type=image"
        )
        assert windows.window_from_request(url, None) == (d("2026-11-01"), TODAY)

    def test_reads_the_post_form(self):
        body = json.dumps(
            {
                "outgoingCorrespondence": {
                    "outgoingStartDate": "2026-11-01",
                    "outgoingEndDate": "2026-12-05",
                }
            }
        )
        assert windows.window_from_request("https://x/v2/outgoingcorrespondence/all", body) == (
            d("2026-11-01"),
            TODAY,
        )

    def test_an_unrecognized_shape_answers_none_rather_than_guessing(self):
        assert (
            windows.window_from_request("https://x/v3/outgoingcorrespondence/all?q=1", "{}") is None
        )
        assert windows.window_from_request("https://x/all", "not json") is None
