import builtins
import importlib
import sys

import pytest


class TestPlaywrightIsOptionalUntilABrowserOpens:
    def test_importing_the_driver_imports_no_playwright(self, monkeypatch):
        """The suite, `check`, `plan` and `prune` must run where no browser is installed.

        A finder that RECORDS the attempt, rather than a look at sys.modules
        afterwards: where playwright is not installed the module never appears
        whatever the driver does, and the assertion would pass for nothing.
        """

        class Recorder:
            attempts: list[str] = []

            def find_spec(self, name, path=None, target=None):
                if name == "playwright" or name.startswith("playwright."):
                    self.attempts.append(name)
                return None

        recorder = Recorder()
        for name in [m for m in sys.modules if m == "playwright" or m.startswith("playwright.")]:
            monkeypatch.delitem(sys.modules, name)
        monkeypatch.delitem(sys.modules, "pcfetch.driver", raising=False)
        monkeypatch.setattr(sys, "meta_path", [recorder, *sys.meta_path])

        importlib.import_module("pcfetch.driver")

        assert recorder.attempts == []

    def test_the_recorder_would_see_an_import(self, monkeypatch):
        """Guard the guard: the same finder does see a playwright import."""
        seen = []

        class Recorder:
            def find_spec(self, name, path=None, target=None):
                if name.startswith("playwright"):
                    seen.append(name)
                return None

        monkeypatch.setattr(sys, "meta_path", [Recorder(), *sys.meta_path])
        monkeypatch.delitem(sys.modules, "playwright", raising=False)
        try:
            importlib.import_module("playwright")
        except ImportError:
            pass
        assert seen == ["playwright"]

    def test_a_missing_playwright_says_how_to_install_it(self, monkeypatch, tmp_path):
        from pcfetch import driver

        real_import = builtins.__import__

        def refuse(name, *args, **kwargs):
            if name == "playwright" or name.startswith("playwright."):
                raise ModuleNotFoundError(name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", refuse)
        with pytest.raises(driver.DriverError, match="playwright install chromium"):
            driver.load_playwright()


class _FakePlaywrightError(Exception):
    pass


class _FakeBrowser:
    version = "141.0.7390.37"

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _fake_playwright(monkeypatch, launch):
    """Stand in for `sync_playwright`, recording what was asked of it."""
    from pcfetch import driver

    calls: dict = {}

    class Chromium:
        def launch(self, **kwargs):
            calls["launch"] = kwargs
            return launch()

    class Manager:
        chromium = Chromium()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            calls["stopped"] = True
            return False

    monkeypatch.setattr(driver, "load_playwright", lambda: (Manager, _FakePlaywrightError))
    return calls


class TestCheckingTheBrowser:
    """`check` starts the browser a run would, as the account running `check`.

    Playwright's own Chromium is downloaded per user, so one an administrator
    installed is absent for the account the scheduler runs as. Only starting it
    finds that out before the first scheduled run does.
    """

    def _config(self, **browser):
        from types import SimpleNamespace

        from pcfetch.config import BrowserConfig

        return SimpleNamespace(browser=BrowserConfig(**browser))

    def test_starts_the_configured_browser_and_closes_it(self, monkeypatch):
        from pcfetch import driver

        browser = _FakeBrowser()
        calls = _fake_playwright(monkeypatch, lambda: browser)

        started = driver.check_browser(self._config(channel="msedge"))

        assert calls["launch"] == {"headless": True, "channel": "msedge"}
        assert browser.closed and calls["stopped"]
        assert "msedge" in started and browser.version in started

    def test_playwrights_own_chromium_when_no_channel_is_set(self, monkeypatch):
        from pcfetch import driver

        calls = _fake_playwright(monkeypatch, _FakeBrowser)

        started = driver.check_browser(self._config(headless=False))

        assert calls["launch"] == {"headless": False}
        assert "Chromium" in started

    def test_a_browser_that_will_not_start_is_named_in_one_line(self, monkeypatch):
        """Playwright's own message is a boxed banner; the first line is the fact."""
        from pcfetch import driver

        def refuse():
            raise _FakePlaywrightError(
                "BrowserType.launch: Executable doesn't exist at /x/chrome-headless-shell\n"
                "╔════════════════╗\n"
                "║ Looks like Playwright was just installed ║"
            )

        _fake_playwright(monkeypatch, refuse)

        with pytest.raises(driver.DriverError) as caught:
            driver.check_browser(self._config())

        assert "Executable doesn't exist" in str(caught.value)
        assert "╔" not in str(caught.value)

    def test_a_session_launches_with_the_same_options(self):
        """One definition of the launch, so `check` proves what `run` will do."""
        from pcfetch import driver
        from pcfetch.config import BrowserConfig

        assert driver.launch_options(BrowserConfig()) == {"headless": True}
        assert driver.launch_options(BrowserConfig(channel="chrome", headless=False)) == {
            "headless": False,
            "channel": "chrome",
        }


class TestSignInPages:
    """The page classifier is pure, so the Okta steps are testable without Okta."""

    def test_patent_center_hosts(self):
        from pcfetch import driver

        assert driver.is_patent_center("https://patentcenter.uspto.gov/workbench/applications")
        assert not driver.is_patent_center("https://auth.uspto.gov/oauth2/x/v1/authorize")
        assert not driver.is_patent_center("https://patentcenter.uspto.gov.evil.example/")

    def test_sign_in_hosts(self):
        from pcfetch import driver

        assert driver.is_sign_in("https://auth.uspto.gov/signin/verify/google/otp")
        assert not driver.is_sign_in("https://patentcenter.uspto.gov/login/callback")


#: The list USPTO's Okta showed on the first live probe, 2026-12-05: row text as
#: the page renders it, and the `data-se` keys Okta's widget gives each row.
USPTO_ROWS = [
    ("Mobile Authenticator\nSelect", "google_otp"),
    ("Use Okta FastPass\nOkta Verify\nSelect", "okta_verify-signed_nonce"),
]


class TestChoosingTheAuthenticator:
    """Pure, so the choice is tested here; the click itself only on the live page."""

    def test_the_default_picks_uspto_s_mobile_authenticator(self):
        import re

        from pcfetch import driver
        from pcfetch.config import AccountConfig

        pattern = re.compile(AccountConfig.authenticator, re.IGNORECASE)
        assert driver.choose_authenticator_row(USPTO_ROWS, pattern) == 0

    def test_fastpass_is_never_chosen_even_when_the_pattern_names_it(self):
        """The first probe's default matched "Okta Verify" on the FastPass row.

        FastPass is a device-bound push: choosing it hands the sign-in to an app
        on whatever machine the browser runs on, which no unattended run can
        answer.
        """
        import re

        from pcfetch import driver

        old_default = re.compile("Google Authenticator|Authenticator app|Okta Verify", re.I)
        assert driver.choose_authenticator_row(USPTO_ROWS, old_default) is None
        anything = re.compile(".", re.I)
        assert driver.choose_authenticator_row(USPTO_ROWS, anything) == 0
        assert driver.choose_authenticator_row(USPTO_ROWS[1:], anything) is None

    def test_a_row_is_refused_by_its_key_as_well_as_its_label(self):
        import re

        from pcfetch import driver

        relabeled = [("Phone app\nSelect", "okta_verify-push")]
        assert driver.choose_authenticator_row(relabeled, re.compile("Phone app")) is None

    def test_the_label_is_the_rows_first_line(self):
        from pcfetch import driver

        assert driver.row_label("Use Okta FastPass\nOkta Verify\nSelect") == "Use Okta FastPass"
        assert driver.row_label("  \nMobile Authenticator\n") == "Mobile Authenticator"

    @pytest.mark.parametrize(
        "name", ["Select", " select ", "Select Mobile Authenticator.", "SELECT Okta Verify"]
    )
    def test_the_select_control_is_found_by_its_aria_label_too(self, name):
        """Okta names the link "Select Mobile Authenticator."; an exact `Select` missed it."""
        from pcfetch import driver

        assert driver.SELECT_CONTROL.search(name)

    @pytest.mark.parametrize("name", ["Selected", "Deselect", "Back to sign in"])
    def test_other_controls_are_not_select(self, name):
        from pcfetch import driver

        assert not driver.SELECT_CONTROL.search(name)


class TestTheDownloadButton:
    """Patent Center's button carries a Material icon ligature in its text.

    Seen live 2026-12-05: `<button data-bs-toggle="dropdown">` reading
    "Download XML &nbsp; arrow_drop_down", whose menu holds two
    `<a class="dropdown-item">` with no href. An exact "Download XML" never
    matched, so the probe waited out its deadline on a ready page.
    """

    @pytest.mark.parametrize(
        "name",
        [
            "Download XML arrow_drop_down",
            "Download XML  arrow_drop_down",
            "Download XML",
            "  download xml  ",
            # The correspondence page puts the icon first: "download &nbsp; Download XML".
            "download Download XML",
            "download\u00a0 Download XML",
            "file_download Download XML arrow_drop_down",
        ],
    )
    def test_the_button_is_recognized_with_or_without_its_icon(self, name):
        from pcfetch import driver

        assert driver.DOWNLOAD_BUTTON.search(name)

    @pytest.mark.parametrize(
        "name",
        [
            "Download XML data for this page",
            "Download XML data for all pages",
            "download Download XML data for all pages",
            "Print",
            "XML",
        ],
    )
    def test_the_menu_items_are_not_the_button(self, name):
        from pcfetch import driver

        assert not driver.DOWNLOAD_BUTTON.search(name)

    def test_the_all_pages_item_is_recognized(self):
        from pcfetch import driver

        assert driver.DOWNLOAD_ALL.search("Download XML data for all pages")
        assert not driver.DOWNLOAD_ALL.search("Download XML data for this page")


class TestTheDownloadAllWarning:
    """Patent Center asks before exporting every page (seen live 2026-12-05).

    "Are you sure you want to download all? 40213 applications will be
    downloaded and this may take an extended amount of time." with Close and
    Confirm. Unanswered, the probe waited for a download that never started.
    """

    LIVE = (
        "Are you sure you want to download all? 40213 applications will be downloaded "
        "and this may take an extended amount of time."
    )

    def test_the_live_warning_is_recognized(self):
        from pcfetch import driver

        assert driver.DOWNLOAD_ALL_WARNING.search(self.LIVE)

    def test_only_confirm_is_the_confirm_button(self):
        from pcfetch import driver

        assert driver.CONFIRM.search("Confirm")
        assert driver.CONFIRM.search(" Confirm check ")
        assert not driver.CONFIRM.search("Close")
        assert not driver.CONFIRM.search("Confirmed")


class TestReloadingAStalledPage:
    """Patent Center sometimes stops on a blank workbench page; a reload fixes it.

    Seen live 2026-12-05: a white page at /workbench/applications titled only
    "Patent Center", the app never rendered. Waiting cannot fix that.
    """

    def test_a_page_gets_time_before_it_is_reloaded(self):
        from pcfetch import driver

        watch = driver.StallWatch("the workbench", after=30, limit=2)
        assert not watch.due("https://patentcenter.uspto.gov/workbench/applications", 0)
        assert not watch.due("https://patentcenter.uspto.gov/workbench/applications", 29)
        assert watch.due("https://patentcenter.uspto.gov/workbench/applications", 31)

    def test_a_new_page_restarts_the_clock(self):
        from pcfetch import driver

        watch = driver.StallWatch("the workbench", after=30, limit=2)
        watch.due("https://patentcenter.uspto.gov/", 0)
        assert not watch.due("https://patentcenter.uspto.gov/workbench/applications", 40)
        assert not watch.due("https://patentcenter.uspto.gov/workbench/applications", 69)
        assert watch.due("https://patentcenter.uspto.gov/workbench/applications", 71)

    def test_each_reload_gets_its_own_wait_and_the_last_gives_up(self):
        from pcfetch import driver

        url = "https://patentcenter.uspto.gov/workbench/applications"
        watch = driver.StallWatch("the workbench", after=30, limit=2)
        watch.due(url, 0)
        assert watch.due(url, 30)
        assert not watch.due(url, 45)
        assert watch.due(url, 60)
        with pytest.raises(driver.DriverError, match="the workbench.*2 reloads"):
            watch.due(url, 90)

    def test_leaving_the_page_forgets_it(self):
        from pcfetch import driver

        url = "https://patentcenter.uspto.gov/workbench/applications"
        watch = driver.StallWatch("the workbench", after=30, limit=2)
        watch.due(url, 0)
        watch.forget()
        assert not watch.due(url, 100)

    def test_only_workbench_pages_are_reloaded(self):
        """/login carries Okta's one-time code; reloading it replays the code."""
        from pcfetch import driver

        assert driver.reloadable("https://patentcenter.uspto.gov/workbench/correspondence?x=1")
        assert not driver.reloadable("https://patentcenter.uspto.gov/login/callback?code=abc")
        assert not driver.reloadable("https://auth.uspto.gov/oauth2/x/v1/authorize")
        assert not driver.reloadable("https://patentcenter.uspto.gov/")
