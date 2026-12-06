import dataclasses
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import applications_xml, correspondence_xml

from pcfetch import manifest, runner, secrets
from pcfetch.config import (
    AccountConfig,
    ApplicationsConfig,
    BrowserConfig,
    Config,
    CorrespondenceConfig,
)

NOW = datetime(2026, 12, 5, 6, 15, 2, tzinfo=timezone(timedelta(hours=-5)))
APPS_NAME = "ApplicationsByCustomer-12-05-2026_06_14_58.xml"


@pytest.fixture
def cfg(tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    return Config(
        source=tmp_path / "pcfetch.toml",
        folder=folder,
        state_dir=tmp_path / "state",
        account=AccountConfig(
            username="docketing@firm.example",
            password="env:PW",  # pragma: allowlist secret
            mfa="totp",
            totp_secret="env:TOTP",  # pragma: allowlist secret
            authenticator="Google Authenticator",
        ),
        correspondence=CorrespondenceConfig(),
        applications=ApplicationsConfig(),
        browser=BrowserConfig(),
        heartbeat_url="https://hc.example/ping/abc",
        heartbeat_fail_url=None,
    )


class FakeSession:
    """Stands in for the browser: writes whatever the test says Patent Center sent."""

    def __init__(self, *, apps=None, corr=None, observed="match", sign_in_error=None):
        self.apps = apps if apps is not None else applications_xml([("18000003", "47973")])
        self.corr = (
            corr if corr is not None else correspondence_xml([("DOC1", "47973", "2026-12-04")])
        )
        self.observed = observed
        self.sign_in_error = sign_in_error
        self.windows = []
        self.closed = False

    def __call__(self, config, credentials, artifacts_dir):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def sign_in(self):
        if self.sign_in_error:
            raise self.sign_in_error

    def download_applications(self, dest_dir: Path):
        path = dest_dir / "apps-download"
        path.write_text(self.apps, encoding="utf-8")
        return runner.Fetched(path=path, suggested_name=APPS_NAME)

    def download_correspondence(self, window, dest_dir: Path):
        self.windows.append(window)
        path = dest_dir / "corr-download"
        path.write_text(self.corr, encoding="utf-8")
        observed = (window.start, window.end) if self.observed == "match" else self.observed
        return runner.Fetched(
            path=path, suggested_name="outgoingCorrespondence.xml", observed_window=observed
        )


@pytest.fixture
def pings():
    return []


def go(cfg, session, pings, *, now=NOW, **kwargs):
    return runner.run(
        cfg,
        session_factory=session,
        credentials_loader=lambda config: runner.Credentials("u", "p", lambda: "000000"),
        heartbeat=pings.append,
        now=now,
        **kwargs,
    )


class TestHappyPath:
    def test_both_exports_are_published_and_recorded(self, cfg, pings):
        session = FakeSession()

        result = go(cfg, session, pings)

        assert result.ok, result.problems
        names = sorted(p.name for p in cfg.folder.iterdir() if p.suffix == ".xml")
        assert names == [APPS_NAME, "outgoingCorrespondence-2026-12-05_061502.xml"]
        recorded = manifest.load(cfg.state_dir / "manifest.json")
        assert sorted(e.kind for e in recorded.entries) == ["applications", "correspondence"]
        assert session.closed

    def test_the_first_window_reaches_back_ninety_days_and_ends_today(self, cfg, pings):
        session = FakeSession()
        go(cfg, session, pings)
        window = session.windows[0]
        assert (window.start.isoformat(), window.end.isoformat()) == ("2026-09-06", "2026-12-05")

    def test_the_next_run_starts_where_this_one_ended(self, cfg, pings):
        go(cfg, FakeSession(), pings)
        session = FakeSession()

        go(cfg, session, pings, now=NOW + timedelta(days=1))

        assert session.windows[0].start.isoformat() == "2026-12-04"

    def test_success_is_reported_to_the_heartbeat(self, cfg, pings):
        go(cfg, FakeSession(), pings)
        assert pings == ["https://hc.example/ping/abc"]

    def test_staging_is_emptied(self, cfg, pings):
        go(cfg, FakeSession(), pings)
        assert list((cfg.state_dir / "staging").iterdir()) == []

    def test_a_status_file_the_scan_will_never_read_is_left_in_the_folder(self, cfg, pings):
        go(cfg, FakeSession(), pings)
        status = json.loads((cfg.folder / ".pcfetch-status.json").read_text(encoding="utf-8"))
        assert status["ok"] is True
        assert status["last_success_at"] == NOW.isoformat()


class TestCorrespondenceEdges:
    def test_an_empty_log_is_recorded_but_not_published(self, cfg, pings):
        """An empty file vouches for no dates in the app, so it would only be noise."""
        result = go(cfg, FakeSession(corr=correspondence_xml([])), pings)

        assert result.ok
        assert not list(cfg.folder.glob("outgoingCorrespondence*"))
        entries = manifest.load(cfg.state_dir / "manifest.json").entries
        assert [(e.kind, e.file) for e in entries if e.kind == "correspondence"] == [
            ("correspondence", None)
        ]

    def test_a_window_patent_center_did_not_apply_is_refused(self, cfg, pings):
        """The request the page sent is the only proof of what it asked for."""
        session = FakeSession(observed=(NOW.date() - timedelta(days=7), NOW.date()))

        result = go(cfg, session, pings)

        assert not result.ok
        assert any("window" in problem for problem in result.problems)
        assert not list(cfg.folder.glob("outgoingCorrespondence*"))

    def test_an_unobserved_request_is_a_warning_not_a_refusal(self, cfg, pings):
        result = go(cfg, FakeSession(observed=None), pings)
        assert result.ok
        assert any("could not confirm" in warning for warning in result.warnings)


class TestFailures:
    def test_a_sign_in_page_instead_of_an_export_publishes_nothing_for_it(self, cfg, pings):
        result = go(cfg, FakeSession(apps="<!DOCTYPE html><html></html>"), pings)

        assert not result.ok
        assert not list(cfg.folder.glob("ApplicationsByCustomer*"))
        assert list(cfg.folder.glob("outgoingCorrespondence*")), (
            "one bad export must not cost the other"
        )
        assert pings == ["https://hc.example/ping/abc/fail"]

    def test_a_refused_sign_in_publishes_nothing(self, cfg, pings):
        result = go(cfg, FakeSession(sign_in_error=RuntimeError("Unable to sign in")), pings)

        assert not result.ok
        assert "Unable to sign in" in " ".join(result.problems)
        assert not list(cfg.folder.glob("*.xml"))

    def test_an_unreachable_folder_never_opens_the_browser(self, cfg, pings):
        cfg.folder.rmdir()

        def factory(*args):
            raise AssertionError("the browser was opened")

        result = go(cfg, factory, pings)

        assert not result.ok
        assert "not reachable" in " ".join(result.problems)

    def test_a_second_run_while_one_is_in_flight_is_refused(self, cfg, pings):
        cfg.state_dir.mkdir()
        (cfg.state_dir / "run.lock").write_text(str(os.getpid()), encoding="utf-8")

        result = go(cfg, FakeSession(), pings)

        assert not result.ok
        assert "another run" in " ".join(result.problems)

    def test_a_lock_left_by_a_crash_hours_ago_is_taken_over(self, cfg, pings):
        cfg.state_dir.mkdir()
        lock = cfg.state_dir / "run.lock"
        lock.write_text("99999", encoding="utf-8")
        stale = (NOW - timedelta(hours=7)).timestamp()
        os.utime(lock, (stale, stale))

        assert go(cfg, FakeSession(), pings, clock=lambda: NOW.timestamp()).ok


class TestPruning:
    def test_an_older_applications_export_goes_once_a_newer_one_lands(self, cfg, pings):
        old_name = "ApplicationsByCustomer-12-04-2026_06_14_58.xml"
        (cfg.folder / old_name).write_text(applications_xml([("1", "47973")]), encoding="utf-8")
        cfg.state_dir.mkdir()
        manifest.save(
            cfg.state_dir / "manifest.json",
            manifest.Manifest(
                folder=str(cfg.folder),
                entries=[
                    manifest.Entry(
                        kind="applications",
                        file=old_name,
                        downloaded_at="2026-12-04T06:15:00-05:00",
                        rows=1,
                        customer_numbers=["47973"],
                    )
                ],
            ),
        )

        result = go(cfg, FakeSession(), pings)

        assert result.pruned == [old_name]
        assert not (cfg.folder / old_name).exists()

    def test_a_file_the_tool_did_not_publish_is_never_touched(self, cfg, pings):
        manual = cfg.folder / "ApplicationsByCustomer-01-01-2026_00_00_00.xml"
        manual.write_text(applications_xml([("1", "47973")]), encoding="utf-8")
        go(cfg, FakeSession(), pings)
        assert manual.exists()


class TestDryRun:
    def test_plans_without_a_browser_or_a_write(self, cfg, pings):
        def factory(*args):
            raise AssertionError("the browser was opened")

        result = go(cfg, factory, pings, dry_run=True)

        assert result.ok
        assert result.window is not None and result.window.purpose == "initial"
        assert not cfg.state_dir.exists() or not (cfg.state_dir / "manifest.json").exists()
        assert pings == []


class TestCredentials:
    def test_a_placeholder_username_is_refused_before_any_secret_is_read(self, cfg, monkeypatch):
        """No keyring prompt, no `command:` run, for a config that cannot sign in."""
        monkeypatch.delenv("PCFETCH_NEVER_SET", raising=False)
        account = dataclasses.replace(cfg.account, password="env:PCFETCH_NEVER_SET")
        with pytest.raises(secrets.SecretError, match="account.username") as caught:
            runner.load_credentials(dataclasses.replace(cfg, account=account))
        assert "PCFETCH_NEVER_SET" not in str(caught.value)

    def test_a_real_username_loads(self, cfg, monkeypatch):
        monkeypatch.setenv("PW", "pw")
        monkeypatch.setenv("TOTP", "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")  # pragma: allowlist secret
        account = dataclasses.replace(cfg.account, username="docketing@firm-fixture.com")
        credentials = runner.load_credentials(dataclasses.replace(cfg, account=account))
        assert credentials.username == "docketing@firm-fixture.com"

    def test_a_run_with_a_placeholder_never_opens_the_browser(self, cfg, pings):
        session = FakeSession()
        result = runner.run(cfg, session_factory=session, heartbeat=pings.append, now=NOW)
        assert not result.ok
        assert any("account.username" in p for p in result.problems)
        assert session.windows == [] and not session.closed


class SteppingClock:
    def __init__(self, now: float):
        self.now = now
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class TestCodesAcrossRuns:
    """A `run` right after a `probe` (or two probes) must not replay a code.

    Seen on the live probe, 2026-12-05: a code entered in one session and then
    again in the next was refused ("Each code can only be used once").
    """

    @pytest.fixture
    def live(self, cfg, monkeypatch):
        monkeypatch.setenv("PW", "pw")
        monkeypatch.setenv("TOTP", "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")  # pragma: allowlist secret
        account = dataclasses.replace(cfg.account, username="docketing@firm-fixture.com")
        return dataclasses.replace(cfg, account=account)

    def test_a_second_run_in_the_same_step_waits_for_the_next(self, live):
        clock = SteppingClock(1_000_000_005.0)

        runner.load_credentials(live, clock=clock.time, sleep=clock.sleep).next_code()
        assert clock.slept == []
        runner.load_credentials(live, clock=clock.time, sleep=clock.sleep).next_code()

        assert clock.slept, "the second run replayed the first run's code"

    def test_the_step_is_kept_in_the_state_directory(self, live):
        clock = SteppingClock(1_000_000_005.0)

        runner.load_credentials(live, clock=clock.time, sleep=clock.sleep).next_code()

        stored = (live.state_dir / runner.TOTP_STEP_NAME).read_text().strip()
        assert stored == str(int(1_000_000_005.0 // 30))

    def test_an_unreadable_step_file_waits_for_nothing(self, live):
        live.state_dir.mkdir(parents=True, exist_ok=True)
        (live.state_dir / runner.TOTP_STEP_NAME).write_text("garbage")
        clock = SteppingClock(1_000_000_005.0)

        runner.load_credentials(live, clock=clock.time, sleep=clock.sleep).next_code()

        assert clock.slept == []


class TestThePrompt:
    def test_it_asks_for_a_code_not_used_anywhere_yet(self, monkeypatch):
        asked: list[str] = []
        monkeypatch.setattr(runner.sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(runner.getpass, "getpass", lambda prompt: asked.append(prompt) or "1")

        runner.prompt_for_code()

        assert "not" in asked[0] and "browser" in asked[0]
