from datetime import datetime

from conftest import d

from pcfetch import retention
from pcfetch.manifest import Entry

TODAY = d("2026-12-05")


def corr(name, start, end, downloaded=None, *, purpose="daily"):
    return Entry(
        kind="correspondence",
        file=name,
        downloaded_at=downloaded or f"{end}T06:00:00",
        window_start=start,
        window_end=end,
        purpose=purpose,
        rows=1,
        customer_numbers=["47973"],
    )


def apps(name, downloaded, customers=("47973",)):
    return Entry(
        kind="applications",
        file=name,
        downloaded_at=downloaded,
        rows=10,
        customer_numbers=list(customers),
    )


def prune(entries, *, docs=None, keep=1, retention_months=18, protect=(), exists=None):
    docs = docs or {}
    present = set(exists) if exists is not None else {e.file for e in entries}
    return retention.plan_prune(
        entries,
        today=TODAY,
        retention_months=retention_months,
        keep_applications=keep,
        document_ids=lambda entry: docs.get(entry.file, frozenset()),
        exists=lambda entry: entry.file in present,
        protect=set(protect),
    )


def deleted(plan):
    return sorted(item.entry.file for item in plan.delete)


class TestCorrespondenceAge:
    def test_a_file_whose_window_ended_before_the_cutoff_goes(self):
        old = corr("old.xml", "2025-05-01", "2025-06-04")
        assert deleted(prune([old])) == ["old.xml"]

    def test_a_file_ending_on_the_cutoff_stays(self):
        """Eighteen months back from 2026-12-05 is 2025-06-05."""
        edge = corr("edge.xml", "2025-06-01", "2025-06-05")
        assert deleted(prune([edge])) == []

    def test_the_month_arithmetic_survives_a_short_month(self):
        assert retention.months_before(d("2026-08-31"), 6) == d("2026-02-28")


class TestCorrespondenceCoverage:
    def test_a_daily_inside_a_later_rollup_with_every_document_goes(self):
        daily = corr("daily.xml", "2026-11-10", "2026-11-11")
        rollup = corr("rollup.xml", "2026-11-01", "2026-12-05", purpose="rollup")

        plan = prune([daily, rollup], docs={"daily.xml": {"A"}, "rollup.xml": {"A", "B"}})

        assert deleted(plan) == ["daily.xml"]
        assert "rollup.xml" in plan.delete[0].reason

    def test_a_covering_file_missing_a_document_keeps_the_daily_and_says_why(self):
        """Patent Center dropped something between the two downloads."""
        daily = corr("daily.xml", "2026-11-10", "2026-11-11")
        rollup = corr("rollup.xml", "2026-11-01", "2026-12-05", purpose="rollup")

        plan = prune([daily, rollup], docs={"daily.xml": {"A", "Z"}, "rollup.xml": {"A"}})

        assert deleted(plan) == []
        assert any("daily.xml" in warning for warning in plan.warnings)

    def test_of_two_identical_windows_the_older_download_goes(self):
        first = corr("first.xml", "2026-12-01", "2026-12-05", "2026-12-05T06:00:00")
        again = corr("again.xml", "2026-12-01", "2026-12-05", "2026-12-05T18:00:00")

        plan = prune([first, again], docs={"first.xml": {"A"}, "again.xml": {"A"}})

        assert deleted(plan) == ["first.xml"]

    def test_overlapping_windows_neither_containing_the_other_both_stay(self):
        a = corr("a.xml", "2026-11-01", "2026-11-20")
        b = corr("b.xml", "2026-11-15", "2026-12-05")
        assert deleted(prune([a, b], docs={"a.xml": {"A"}, "b.xml": {"A"}})) == []

    def test_an_unreadable_file_is_kept_never_guessed_about(self):
        daily = corr("daily.xml", "2026-11-10", "2026-11-11")
        rollup = corr("rollup.xml", "2026-11-01", "2026-12-05", purpose="rollup")

        def unreadable(entry):
            raise OSError("share went away")

        plan = retention.plan_prune(
            [daily, rollup],
            today=TODAY,
            retention_months=18,
            keep_applications=1,
            document_ids=unreadable,
            exists=lambda entry: True,
            protect=set(),
        )
        assert deleted(plan) == []


class TestApplications:
    def test_the_newest_all_customers_export_is_the_only_one_kept(self):
        older = apps(
            "ApplicationsByCustomer-12-03-2026_06_00_00.xml", "2026-12-03T06:00:00", ("1", "2")
        )
        newer = apps(
            "ApplicationsByCustomer-12-05-2026_06_00_00.xml", "2026-12-05T06:00:00", ("1", "2")
        )
        assert deleted(prune([older, newer])) == ["ApplicationsByCustomer-12-03-2026_06_00_00.xml"]

    def test_an_older_file_that_is_the_only_one_carrying_a_customer_stays(self):
        """Pruning by date alone would lose customer 2 for every new seat."""
        older = apps("old.xml", "2026-12-03T06:00:00", ("1", "2"))
        newer = apps("new.xml", "2026-12-05T06:00:00", ("1",))
        assert deleted(prune([older, newer])) == []

    def test_keep_two_keeps_two(self):
        files = [apps(f"{n}.xml", f"2026-12-0{n}T06:00:00") for n in (1, 2, 3)]
        assert deleted(prune(files, keep=2)) == ["1.xml"]


class TestBookkeeping:
    def test_this_runs_own_file_is_never_deleted(self):
        older = apps("old.xml", "2026-12-03T06:00:00")
        newer = apps("new.xml", "2026-12-05T06:00:00")
        assert deleted(prune([older, newer], protect={"old.xml"})) == []

    def test_an_entry_whose_file_is_gone_is_forgotten_not_deleted(self):
        gone = corr("gone.xml", "2026-12-01", "2026-12-05")
        plan = prune([gone], exists=set())
        assert deleted(plan) == []
        assert [e.file for e in plan.forget] == ["gone.xml"]

    def test_a_fetch_that_published_nothing_ages_out_of_the_manifest(self):
        empty = corr(None, "2025-01-01", "2025-01-02")
        recent = corr(None, "2026-12-01", "2026-12-05")
        plan = prune([empty, recent])
        assert plan.delete == []
        assert plan.forget == [empty]


def test_downloaded_at_parses_as_written():
    entry = apps("a.xml", "2026-12-05T06:00:00-05:00")
    assert retention.downloaded(entry) == datetime.fromisoformat("2026-12-05T06:00:00-05:00")
