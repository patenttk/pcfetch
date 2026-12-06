"""The browser: sign in to Patent Center, press Download XML twice, sign out.

Playwright is imported only when a session opens (`load_playwright`), so the
tests, `check`, `plan`, `prune` and `totp` all run where no browser is
installed. tests/test_driver.py holds that.

WHAT IS KNOWN AND WHAT IS NOT
-----------------------------
Patent Center's side was read from its public JS bundles on 2026-12-05:

- sign-in is Okta at `auth.uspto.gov` (issuer `…/oauth2/aus4qv50b0BRaFZMp4h7`),
  reached by the workbench guard's own redirect; after the callback Patent
  Center lands on `/`, never back on the page that sent it (the guard passes
  no `originalUri`), so the workbench is navigated to again;
- both workbench pages carry a "Download XML" button opening a menu whose
  item "Download XML data for all pages" makes the download, a blob saved with
  the server's Content-Disposition name;
- the correspondence download is `…/outgoingcorrespondence/all`, carrying the
  dates as `outgoingStartDate` / `outgoingEndDate`.

The Okta pages were NOT seen — they need an account. USPTO runs the Okta
Sign-In Widget; the selectors below are that widget's documented attributes
with semantic fallbacks, and the loop recognizes each step by what is on the
page rather than assuming an order. Run `pcfetch probe --pause` once against
the real account before scheduling anything; every selector is in one block
below for exactly that reason.

Two rules the loop keeps no matter what the page does:

- **A password or a code is submitted at most once per run.** A refused one is
  read off the page and raised. Retrying is how an unattended job locks the
  account out, and a locked sponsored account is an afternoon on the phone
  with the USPTO Contact Center.
- **Only the list exports are downloaded, never a document.** The
  correspondence export records who first viewed each paper, and firms docket
  from the Unviewed filter; a bot opening papers would clear it.
"""

from __future__ import annotations

import logging
import re
import shutil
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .windows import (
    WORKBENCH_APPLICATIONS_URL,
    Window,
    correspondence_url,
    window_from_request,
)

logger = logging.getLogger(__name__)

PATENT_CENTER_HOST = "patentcenter.uspto.gov"
SIGN_IN_HOSTS = ("auth.uspto.gov",)

# ── Selectors ────────────────────────────────────────────────────────────────
# Okta Sign-In Widget (Identity Engine). Unverified against USPTO's tenant.
USERNAME_FIELD = 'input[name="identifier"], input[name="username"], input[autocomplete="username"]'
PASSWORD_FIELD = 'input[type="password"]'  # nosec B105 - a CSS selector
CODE_FIELD = (
    'input[autocomplete="one-time-code"], '
    'input[name="credentials.passcode"]:not([type="password"]), '
    'input[name="answer"]'
)
SUBMIT = 'input[type="submit"], button[type="submit"]'
AUTHENTICATOR_ROWS = '.authenticator-row, [data-se="authenticator-button"]'
ERROR_MESSAGE = (
    '.o-form-error-container [role="alert"], .okta-form-infobox-error, '
    '[data-se="o-form-error-container"], .o-form-input-error'
)
#: An email or SMS factor asks before it sends.
SEND_CODE = re.compile(r"send (me )?(an? )?(email|code|sms|text)|receive a code", re.IGNORECASE)
SELECT = re.compile(r"^\s*select\s*$", re.IGNORECASE)
#: A row's Select control, by its text ("Select") or its accessible name, which
#: Okta sets to "Select Mobile Authenticator." (seen live 2026-12-05).
SELECT_CONTROL = re.compile(r"^\s*select\b", re.IGNORECASE)
#: Never chosen, whatever account.authenticator says. FastPass and Okta Verify
#: are device-bound: choosing one hands the sign-in to an app on the machine the
#: browser runs on, which no unattended run can answer. Matched against a row's
#: label and its `data-se` keys (`okta_verify-signed_nonce`, `okta_verify-push`).
NEVER_CHOOSE = re.compile(r"fastpass|okta[ _-]?verify|signed_nonce", re.IGNORECASE)
#: How long the authenticator list may stay up after a Select was clicked.
AUTHENTICATOR_SETTLE_SECONDS = 10

# Patent Center. Read from the workbench bundle, 2026-12-05.
#: The button's text carries a Material icon ligature, AFTER the label on the
#: applications page ("Download XML &nbsp; arrow_drop_down") and BEFORE it on the
#: correspondence page ("download &nbsp; Download XML"), both seen live
#: 2026-12-05. So one ligature word is allowed in front, anything after, and the
#: menu items ("Download XML data for ...") are excluded.
DOWNLOAD_BUTTON = re.compile(r"^\s*(?:[a-z_]+\s+)?Download XML\b(?!\s+data\b)", re.IGNORECASE)
DOWNLOAD_ALL = re.compile(r"Download XML data for all pages", re.IGNORECASE)
#: "Download XML data for all pages" asks first: "Are you sure you want to
#: download all? 40213 applications will be downloaded and this may take an
#: extended amount of time." with Close and Confirm (seen live 2026-12-05).
DOWNLOAD_ALL_WARNING = re.compile(r"download all", re.IGNORECASE)
CONFIRM = re.compile(r"^\s*Confirm\b", re.IGNORECASE)
#: How long to look for that question before assuming the download started.
CONFIRM_WAIT_SECONDS = 15
SIGN_OUT = re.compile(r"^\s*(sign|log)\s*out\s*$", re.IGNORECASE)
#: USPTO's shared header (seen live 2026-12-05): the account menu is a dropdown
#: labeled with the user's NAME, and Sign out is a link inside it.
ACCOUNT_MENU_BUTTON = "#btn_uspto_dropdown_username"
SIGN_OUT_LINK = "#btn_myuspto_signout"
ACCOUNT_MENU = re.compile(r"my ?uspto|my account|account|profile", re.IGNORECASE)

#: Failure artifacts kept in the state directory. They show client matters.
KEEP_ARTIFACTS = 10

#: How long a code page may stay up after our code went in before the loop
#: concludes Okta wants something it will not be given.
CODE_SETTLE_SECONDS = 20


#: Patent Center sometimes stops on a blank page: the app never renders, and a
#: reload fixes it (seen live 2026-12-05). How long a workbench page may show
#: nothing useful before it is reloaded, and how many reloads one step gets.
STALL_RELOAD_SECONDS = 30
MAX_RELOADS = 2


class DriverError(Exception):
    """The browser could not do its job. The message says which step."""


class SignInRefused(DriverError):
    """Okta said no. Never retried in the same run."""


class PatentCenterProblem(DriverError):
    """The browser started, but Patent Center would not serve it."""


def count_script(statuses: Counter, response) -> None:
    """Count one response if it is one of Patent Center's own scripts.

    The page address is no evidence either way: Patent Center is an S3-hosted
    app, and a deep link such as /workbench/applications answers HTTP 403 even
    when everything works. Its scripts are what a working load gets back.
    """
    parts = urlsplit(response.url)
    if parts.hostname == PATENT_CENTER_HOST and parts.path.endswith(".js"):
        statuses[response.status] += 1


def script_refusal(statuses: Counter, *, headless: bool) -> str | None:
    """Why the page cannot start, if Patent Center refused every script it asked for.

    Measured 2026-12-06, the same minute on the same machine: a headless
    Chromium got its 13 scripts back as HTTP 403 and stayed blank, while a
    headed one got 21 x 200 and went on to sign-in.
    """
    refused = sum(n for status, n in statuses.items() if status >= 400)
    served = sum(n for status, n in statuses.items() if status < 400)
    if not refused or served:
        return None
    if headless:
        return (
            "Patent Center refused its scripts to the headless browser (HTTP 403); "
            "set [browser] headless = false"
        )
    codes = ", ".join(str(status) for status in sorted(statuses))
    return f"Patent Center is not serving its own scripts (HTTP {codes}); the problem is on USPTO's side"


def is_patent_center(url: str) -> bool:
    return urlsplit(url).hostname == PATENT_CENTER_HOST


def is_sign_in(url: str) -> bool:
    return urlsplit(url).hostname in SIGN_IN_HOSTS


def reloadable(url: str) -> bool:
    """A workbench page may be reloaded; `/login` carries Okta's one-time code."""
    return is_patent_center(url) and urlsplit(url).path.startswith("/workbench")


class StallWatch:
    """When a page that is not progressing gets reloaded, and when to give up."""

    def __init__(self, what: str, *, after: float = STALL_RELOAD_SECONDS, limit: int = MAX_RELOADS):
        self.what = what
        self.after = after
        self.limit = limit
        self.reloads = 0
        self._url: str | None = None
        self._since = 0.0

    def forget(self) -> None:
        self._url = None

    def due(self, url: str, now: float) -> bool:
        """True when `url` has sat unchanged for `after` seconds: reload it now.

        Raises once the reloads are spent, rather than waiting on a page that
        the last reload did not fix.
        """
        if url != self._url:
            self._url, self._since = url, now
            return False
        if now - self._since < self.after:
            return False
        if self.reloads >= self.limit:
            raise DriverError(
                f"Patent Center never rendered {self.what}, even after {self.limit} reloads; "
                "it may be down"
            )
        self.reloads += 1
        self._since = now
        return True


def row_label(text: str) -> str:
    """The authenticator's name: the first non-blank line of its row."""
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def choose_authenticator_row(rows: list[tuple[str, str]], pattern: re.Pattern) -> int | None:
    """The index of the first row (text, data-se keys) the pattern picks, or None.

    A device-bound method is never picked, even when the pattern names it.
    """
    for index, (text, keys) in enumerate(rows):
        if NEVER_CHOOSE.search(text) or NEVER_CHOOSE.search(keys):
            continue
        if pattern.search(text):
            return index
    return None


def load_playwright():
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise DriverError(
            "Playwright is not installed: pip install pcfetch (it is a dependency), "
            "then playwright install chromium"
        ) from None
    return sync_playwright, PlaywrightError


def launch_options(browser) -> dict:
    """What `chromium.launch` is given, by a run and by `check` alike."""
    launch: dict = {"headless": browser.headless}
    if browser.channel:
        launch["channel"] = browser.channel
    return launch


def context_options() -> dict:
    """The browser context a run signs in from, and `check` loads Patent Center in."""
    return {
        "accept_downloads": True,
        "locale": "en-US",
        "viewport": {"width": 1440, "height": 1000},
    }


def _first_line(exc: Exception) -> str:
    # Playwright appends a boxed banner or a call log; the first line is the fact.
    return (str(exc).strip().splitlines() or ["no reason given"])[0]


def check_browser(config) -> str:
    """Start the configured browser, load Patent Center in it, and say what happened.

    Playwright's own Chromium is downloaded per user, so one an administrator
    installed is absent for the account the scheduler runs as; `check`, run as
    that account, is where that should surface rather than the first 6 a.m. run.
    Loading the workbench anonymously (it only redirects to sign-in) catches a
    browser Patent Center will not serve its app to, such as a headless one.
    """
    sync_playwright, PlaywrightError = load_playwright()
    name = config.browser.channel or "Playwright's Chromium"
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(**launch_options(config.browser))
        except PlaywrightError as exc:
            raise DriverError(f"{name} did not start: {_first_line(exc)}") from None
        try:
            page = browser.new_context(**context_options()).new_page()
            statuses: Counter = Counter()
            page.on("response", lambda response: count_script(statuses, response))
            try:
                page.goto(
                    WORKBENCH_APPLICATIONS_URL,
                    wait_until="load",
                    timeout=config.browser.timeout_seconds * 1000,
                )
            except PlaywrightError as exc:
                raise PatentCenterProblem(
                    f"Patent Center did not answer: {_first_line(exc)}"
                ) from None
            reason = script_refusal(statuses, headless=config.browser.headless)
            if reason:
                raise PatentCenterProblem(reason)
            mode = "headless" if config.browser.headless else "headed"
            served = sum(n for status, n in statuses.items() if status < 400)
            return f"{name} {browser.version} ({mode}); Patent Center served its app ({served} scripts)"
        finally:
            browser.close()


class PatentCenterSession:
    """A signed-in Patent Center, for the length of one `with` block.

    `__exit__` signs out — USPTO's Terms of Use require logging off at the end
    of each session — and, if the block failed, saves a screenshot and the page
    HTML to `artifacts_dir` first.
    """

    def __init__(
        self,
        config,
        credentials,
        artifacts_dir: Path,
        *,
        headless: bool | None = None,
        pause: bool = False,
    ):
        self.config = config
        self.credentials = credentials
        self.artifacts_dir = artifacts_dir
        self.headless = config.browser.headless if headless is None else headless
        self.pause = pause
        self.timeout_ms = config.browser.timeout_seconds * 1000
        self.download_timeout_ms = config.browser.download_timeout_seconds * 1000
        self._playwright = None
        self._scripts: Counter = Counter()
        self._browser = None
        self._context = None
        self.page = None
        self.signed_in = False

    # ── lifecycle ────────────────────────────────────────────────────────────
    def __enter__(self) -> PatentCenterSession:
        sync_playwright, _ = load_playwright()
        self._playwright = sync_playwright().start()
        try:
            launch = launch_options(self.config.browser)
            launch["headless"] = self.headless  # `probe` always shows the browser
            self._browser = self._playwright.chromium.launch(**launch)
            # A fresh context every run: no saved session. The terms require a
            # log-off at the end of each one, so there is nothing to resume.
            self._context = self._browser.new_context(**context_options())
            self._context.set_default_timeout(self.timeout_ms)
            self.page = self._context.new_page()
            self.watch_scripts()
        except Exception:
            self._close()
            raise
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is not None:
            self.capture("failure")
        try:
            if self.signed_in:
                self.sign_out()
        finally:
            self._close()
        return False

    def _close(self) -> None:
        for closer in (self._context, self._browser):
            try:
                if closer is not None:
                    closer.close()
            except Exception:  # noqa: BLE001 - closing must not mask the real error
                logger.debug("Closing the browser failed", exc_info=True)
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:  # noqa: BLE001
                logger.debug("Stopping Playwright failed", exc_info=True)
        self._context = self._browser = self._playwright = self.page = None

    def _step(self, name: str) -> None:
        logger.info("Patent Center: %s", name)
        if self.pause and self.page is not None:
            self.page.pause()  # opens the Playwright inspector in a headed run

    # ── sign-in ──────────────────────────────────────────────────────────────
    def _visible(self, selector: str):
        locator = self.page.locator(selector)
        try:
            count = locator.count()
        except Exception:  # noqa: BLE001 - the page navigated mid-query
            return None
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if candidate.is_visible():
                    return candidate
            except Exception:  # noqa: BLE001
                continue
        return None

    def _okta_error(self) -> str | None:
        found = self._visible(ERROR_MESSAGE)
        if found is None:
            return None
        try:
            text = " ".join(found.inner_text().split())
        except Exception:  # noqa: BLE001
            return None
        return text or None

    def _submit(self) -> None:
        button = self._visible(SUBMIT)
        if button is not None:
            button.click()
        else:
            self.page.keyboard.press("Enter")

    def _workbench_ready(self) -> bool:
        if not is_patent_center(self.page.url):
            return False
        button = self.page.get_by_role("button", name=DOWNLOAD_BUTTON)
        try:
            return button.count() > 0 and button.first.is_visible()
        except Exception:  # noqa: BLE001
            return False

    def sign_in(self) -> None:
        self._step("opening the workbench")
        page = self.page
        page.goto(WORKBENCH_APPLICATIONS_URL, wait_until="domcontentloaded")
        sent = {"username": False, "password": False, "code": False, "send": False, "choice": False}  # nosec B105 - step flags
        code_sent_at = 0.0
        chose_at = 0.0
        chosen = ""
        returns = 0
        stall = StallWatch("the workbench")
        deadline = datetime.now().timestamp() + max(120, self.timeout_ms / 1000 * 3)
        authenticator = re.compile(self.config.account.authenticator, re.IGNORECASE)

        while datetime.now().timestamp() < deadline:
            url = page.url
            if self._workbench_ready():
                self.signed_in = True
                self._step("signed in")
                return

            if is_patent_center(url):
                path = urlsplit(url).path
                if sent["password"] and not path.startswith(("/workbench", "/login")):
                    # Okta's callback lands on "/"; go back to where the export is.
                    returns += 1
                    if returns > 3:
                        raise DriverError(f"signed in, but the workbench never loaded (at {path})")
                    page.goto(WORKBENCH_APPLICATIONS_URL, wait_until="domcontentloaded")
                    continue
                if reloadable(url) and stall.due(url, datetime.now().timestamp()):
                    self._reload("the workbench", stall)
                    continue
            elif is_sign_in(url):
                stall.forget()
                error = self._okta_error()
                if error and (sent["password"] or sent["code"] or sent["username"]):
                    raise SignInRefused(f"Okta refused the sign-in: {error}")

                code_field = self._visible(CODE_FIELD)
                if code_field is not None and not sent["code"]:
                    self._step("entering the verification code")
                    code_field.fill(self.credentials.next_code())
                    self._submit()
                    sent["code"] = True
                    code_sent_at = datetime.now().timestamp()
                    page.wait_for_timeout(1500)
                    continue
                if (
                    code_field is not None
                    and sent["code"]
                    and datetime.now().timestamp() - code_sent_at > CODE_SETTLE_SECONDS
                ):
                    # Still on a code page long after ours went in, with no error
                    # shown: a second factor, or a page we do not understand.
                    raise SignInRefused(
                        "Okta is still asking for a verification code after one was submitted; "
                        "refusing to submit another"
                    )

                password_field = self._visible(PASSWORD_FIELD)
                if password_field is not None and not sent["password"]:
                    username_field = self._visible(USERNAME_FIELD)
                    if username_field is not None and not username_field.input_value():
                        username_field.fill(self.credentials.username)
                    self._step("entering the password")
                    password_field.fill(self.credentials.password)
                    self._submit()
                    sent["password"] = True
                    page.wait_for_timeout(1500)
                    continue

                username_field = self._visible(USERNAME_FIELD)
                if username_field is not None and not sent["username"]:
                    self._step("entering the username")
                    username_field.fill(self.credentials.username)
                    self._submit()
                    sent["username"] = True
                    page.wait_for_timeout(1500)
                    continue

                send = page.get_by_role("button", name=SEND_CODE)
                if not sent["send"] and send.count() and send.first.is_visible():
                    self._step("asking Okta to send a code")
                    send.first.click()
                    sent["send"] = True
                    page.wait_for_timeout(1500)
                    continue

                if not sent["choice"]:
                    chosen = self._choose_authenticator(authenticator) or ""
                    if chosen:
                        sent["choice"] = True
                        chose_at = datetime.now().timestamp()
                        page.wait_for_timeout(1500)
                        continue
                elif (
                    code_field is None
                    and datetime.now().timestamp() - chose_at > AUTHENTICATOR_SETTLE_SECONDS
                    and self._authenticator_rows()
                ):
                    raise DriverError(
                        f"chose {chosen!r} on Okta's list of security methods, but the page "
                        "did not move on; run `probe --pause` to see it"
                    )

            page.wait_for_timeout(500)

        raise DriverError(
            f"sign-in did not finish within the time allowed (last page: {self._where()})"
        )

    def _authenticator_rows(self) -> list:
        rows = self.page.locator(AUTHENTICATOR_ROWS)
        try:
            return [rows.nth(i) for i in range(rows.count()) if rows.nth(i).is_visible()]
        except Exception:  # noqa: BLE001 - the page navigated mid-query
            return []

    def _choose_authenticator(self, pattern: re.Pattern) -> str | None:
        """Click Select on the configured method; its label, or None if no list is up.

        Raises when a list is up and nothing on it may be chosen, rather than
        waiting out the sign-in deadline on a page that will not change.
        """
        rows = self._authenticator_rows()
        if not rows:
            return None
        described = []
        for row in rows:
            try:
                text = row.inner_text()
                keys = row.evaluate(
                    "el => [el, ...el.querySelectorAll('[data-se]')]"
                    ".map(e => e.getAttribute('data-se') || '').join(' ')"
                )
            except Exception:  # noqa: BLE001
                return None  # the list is changing under us; look again next pass
            described.append((text, keys))
        index = choose_authenticator_row(described, pattern)
        labels = [row_label(text) for text, _ in described]
        if index is None:
            raise DriverError(
                f"Okta offers {labels}; none matches account.authenticator "
                f"({pattern.pattern!r}), and Okta Verify / FastPass are never chosen"
            )
        row = rows[index]
        self._step(f"choosing the authenticator ({labels[index]})")
        control = row.locator('a, button, [role="button"], [role="link"]').filter(has_text=SELECT)
        if not control.count():
            control = row.get_by_role("link", name=SELECT_CONTROL)
        if not control.count():
            control = row.get_by_role("button", name=SELECT_CONTROL)
        if not control.count():
            raise DriverError(f"found {labels[index]!r} on Okta's list but no Select control in it")
        control.first.click()
        return labels[index]

    def _where(self) -> str:
        if self.page is None:
            return "(no page)"
        parts = urlsplit(self.page.url)
        return f"{parts.hostname}{parts.path}"  # never the query: Okta's carries state tokens

    # ── downloads ────────────────────────────────────────────────────────────
    def _download(self, label: str, dest_dir: Path) -> tuple[Path, str]:
        page = self.page
        try:
            page.wait_for_load_state("networkidle", timeout=self.timeout_ms)
        except Exception:  # noqa: BLE001 - a page that never idles still has its button
            logger.debug("The %s page never went network-idle", label)
        button = page.get_by_role("button", name=DOWNLOAD_BUTTON).first
        stall = StallWatch(f"the {label} page's Download XML button")
        stall.due(page.url, datetime.now().timestamp())
        while True:
            try:
                button.wait_for(state="visible", timeout=stall.after * 1000)
                break
            except Exception:  # noqa: BLE001 - a timeout, or the page went away
                if stall.due(page.url, datetime.now().timestamp()):
                    self._reload(f"the {label} page", stall)
                else:
                    page.wait_for_timeout(500)  # raises, ending this, if the page is gone
        button.click()
        item = page.get_by_text(DOWNLOAD_ALL).first
        item.wait_for(state="visible")
        self._step(f"downloading the {label} export")
        with page.expect_download(timeout=self.download_timeout_ms) as pending:
            item.click()
            self._confirm_download_all(pending)
        download = pending.value
        failure = download.failure()
        if failure:
            raise DriverError(f"the {label} download failed: {failure}")
        target = dest_dir / f"{label}-{uuid.uuid4().hex}.download"
        download.save_as(target)
        return target, download.suggested_filename

    def watch_scripts(self) -> None:
        """Count how Patent Center answers its own scripts (`script_refusal`)."""
        self.page.on("response", lambda response: count_script(self._scripts, response))

    def _reload(self, what: str, stall: StallWatch) -> None:
        # A page whose scripts were all refused is not stalled; reloading it
        # asks again for what was just refused, so say what happened instead.
        reason = script_refusal(self._scripts, headless=self.headless)
        if reason:
            raise PatentCenterProblem(reason)
        self._scripts.clear()
        logger.warning(
            "Patent Center showed nothing on %s for %.0fs; reloading (%d of %d)",
            what,
            stall.after,
            stall.reloads,
            stall.limit,
        )
        self.page.reload(wait_until="domcontentloaded")

    def _confirm_download_all(self, pending) -> None:
        """Answer "Are you sure you want to download all?" with Confirm.

        Only that question: a visible Confirm with the download-all warning on
        the page. Stops looking as soon as a download starts on its own.
        """
        page = self.page
        deadline = datetime.now().timestamp() + CONFIRM_WAIT_SECONDS
        while datetime.now().timestamp() < deadline and not pending.is_done():
            warning = page.get_by_text(DOWNLOAD_ALL_WARNING)
            confirm = page.get_by_role("button", name=CONFIRM)
            try:
                shown = warning.count() and warning.first.is_visible()
                ready = confirm.count() and confirm.first.is_visible()
                if shown and ready:
                    text = " ".join(warning.first.inner_text().split())
                    self._step(f"confirming Patent Center's question: {text}")
                    confirm.first.click()
                    return
            except Exception:  # noqa: BLE001 - the dialog is animating in or out
                pass
            page.wait_for_timeout(250)

    def download_applications(self, dest_dir: Path):
        from .runner import Fetched

        self._step("opening View applications")
        # Bare on purpose: no customer-number filter, so a number added to the
        # account next month is in next month's export without anyone editing
        # anything. The account must not have a SAVED filtered view either.
        self.page.goto(WORKBENCH_APPLICATIONS_URL, wait_until="domcontentloaded")
        path, name = self._download("applications", dest_dir)
        return Fetched(path=path, suggested_name=name)

    def download_correspondence(self, window: Window, dest_dir: Path):
        from .runner import Fetched

        self._step(f"opening View correspondence for {window.start} to {window.end}")
        captured: list[tuple[str, str | None]] = []

        def on_request(request) -> None:
            if "outgoingcorrespondence/all" in request.url.lower():
                try:
                    body = request.post_data
                except Exception:  # noqa: BLE001 - a binary body is not the one we want
                    body = None
                captured.append((request.url, body))

        self.page.goto(correspondence_url(window), wait_until="domcontentloaded")
        self.page.on("request", on_request)
        try:
            path, name = self._download("correspondence", dest_dir)
        finally:
            self.page.remove_listener("request", on_request)

        observed = None
        for url, body in captured:
            observed = window_from_request(url, body) or observed
        return Fetched(path=path, suggested_name=name, observed_window=observed)

    # ── sign-out and evidence ────────────────────────────────────────────────
    def sign_out(self) -> None:
        page = self.page
        try:
            if self._click_sign_out_by_id() or self._click_sign_out_by_name():
                page.wait_for_timeout(2000)
                self.signed_in = False
                logger.info("Patent Center: signed out")
                return
        except Exception as exc:  # noqa: BLE001
            logger.warning("Signing out failed: %s", type(exc).__name__)
            return
        logger.warning(
            "Could not find Patent Center's Sign out control; the browser context is discarded, "
            "but the server-side session lives until it expires"
        )

    def _click_sign_out_by_id(self) -> bool:
        """USPTO's shared header: open the account menu, then its Sign out link."""
        page = self.page
        link = page.locator(SIGN_OUT_LINK)
        if not link.count():
            return False
        if not link.first.is_visible():
            menu = page.locator(ACCOUNT_MENU_BUTTON)
            if not (menu.count() and menu.first.is_visible()):
                return False
            menu.first.click()
            try:
                link.first.wait_for(state="visible", timeout=5000)
            except Exception:  # noqa: BLE001
                return False
        link.first.click()
        return True

    def _click_sign_out_by_name(self) -> bool:
        """Fallback for a header without those ids: any visible Sign out / Log out."""
        page = self.page
        for attempt in range(2):
            for role in ("link", "button", "menuitem"):
                target = page.get_by_role(role, name=SIGN_OUT)
                if target.count() and target.first.is_visible():
                    target.first.click()
                    return True
            if attempt == 0:
                menu = page.get_by_role("button", name=ACCOUNT_MENU)
                if menu.count() and menu.first.is_visible():
                    menu.first.click()
                    page.wait_for_timeout(500)
        return False

    def capture(self, reason: str) -> Path | None:
        """Save a screenshot and the HTML. They show client matters: the state dir is private."""
        if self.page is None:
            return None
        folder = self.artifacts_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{reason}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(folder / "page.png"), full_page=True)
            (folder / "page.html").write_text(self.page.content(), encoding="utf-8")
            (folder / "where.txt").write_text(self._where() + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001 - evidence is best effort
            logger.debug("Capturing failure artifacts failed", exc_info=True)
        else:
            logger.info("Saved the page at failure to %s", folder)
        runs = sorted(p for p in self.artifacts_dir.iterdir() if p.is_dir())
        for old in runs[:-KEEP_ARTIFACTS]:
            shutil.rmtree(old, ignore_errors=True)
        return folder
