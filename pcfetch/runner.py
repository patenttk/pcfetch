"""One run: plan, fetch, check, publish, prune, report.

The browser is behind `session_factory` so that everything else is testable
without one. Each export is fetched, checked and published on its own: a bad
applications download does not cost the correspondence window, and vice versa.
A sign-in failure costs both, and is reported as the run's failure.
"""

from __future__ import annotations

import getpass
import logging
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import exports, manifest, naming, publish, retention, secrets, status, totp, windows
from .config import Config, is_placeholder_username
from .manifest import Entry, Manifest

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
LOCK_NAME = "run.lock"
#: The TOTP step the last code came from, so the next run never replays it.
TOTP_STEP_NAME = "totp_step"
#: A lock older than this was left by a run that died; nothing legitimate runs
#: for hours (two downloads, each capped by browser.download_timeout_seconds).
STALE_LOCK_SECONDS = 6 * 3600


@dataclass(frozen=True)
class Fetched:
    """One downloaded file, as the browser left it in staging."""

    path: Path
    suggested_name: str
    #: The image-date window the page's download request carried, if it could be read.
    observed_window: tuple[date, date] | None = None


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str
    next_code: Callable[[], str]


@dataclass
class RunResult:
    ok: bool = True
    published: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    window: windows.Window | None = None
    prune_plan: retention.PrunePlan | None = None

    def fail(self, message: str) -> None:
        self.ok = False
        self.problems.append(message)
        logger.error("%s", message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        logger.warning("%s", message)


def prompt_for_code() -> str:
    if not sys.stdin.isatty():
        raise secrets.SecretError(
            'account.mfa = "prompt" needs someone at a terminal; an unattended run needs "totp"'
        )
    # Okta refuses a code it has already accepted, from this run or any other,
    # including one typed into the browser by hand.
    return getpass.getpass(
        "Patent Center verification code (one not yet entered here or in a browser): "
    ).strip()


def check_username(config: Config) -> None:
    """Refuse a sample address before any secret is read or any page is opened."""
    if is_placeholder_username(config.account.username):
        domain = config.account.username.strip().rpartition("@")[2]
        raise secrets.SecretError(
            f"account.username is at {domain}, a reserved example domain no USPTO.gov account "
            "can use; set the account's real sign-in email"
        )


def _read_step(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_step(path: Path, step: int) -> None:
    try:
        _private_dir(path.parent)
        path.write_text(f"{step}\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("could not record the TOTP step in %s: %s", path, exc.strerror or exc)


def load_credentials(
    config: Config,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> Credentials:
    check_username(config)
    base = config.source.parent
    password = secrets.resolve(config.account.password, base_dir=base)
    if config.account.mfa == "totp":
        assert config.account.totp_secret is not None
        seed = secrets.resolve(config.account.totp_secret, base_dir=base)
        step_file = config.state_dir / TOTP_STEP_NAME
        try:
            source = totp.CodeSource(
                seed,
                clock=clock,
                sleep=sleep,
                last_step=_read_step(step_file),
                on_issue=lambda step: _write_step(step_file, step),
            )
        except ValueError as exc:
            raise secrets.SecretError(f"account.totp_secret: {exc}") from None
        return Credentials(config.account.username, password, source.next)
    return Credentials(config.account.username, password, prompt_for_code)


class RunLock:
    """One run at a time, so an overrunning job and the next one never interleave."""

    def __init__(self, path: Path, clock: Callable[[], float]):
        self.path = path
        self.clock = clock
        self.held = False

    def acquire(self) -> bool:
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    age = self.clock() - self.path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age < STALE_LOCK_SECONDS:
                    return False
                logger.warning("Taking over a run lock left %.0f hours ago", age / 3600)
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(fd, "w") as handle:
                handle.write(str(os.getpid()))
            self.held = True
            return True
        return False

    def release(self) -> None:
        if self.held:
            self.path.unlink(missing_ok=True)
            self.held = False


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)
    return path


def plan_correspondence(config: Config, m: Manifest, today: date) -> windows.Window | None:
    if not config.correspondence.enabled:
        return None
    c = config.correspondence
    return windows.plan_window(
        today,
        m.correspondence_windows(),
        overlap_days=c.overlap_days,
        lookback_days=c.lookback_days,
        initial_days=c.initial_days,
        rollup=c.rollup,
    )


def _in_folder(config: Config, entry: Entry) -> Path | None:
    # A hand-edited manifest must not be able to aim a deletion outside the folder.
    if not entry.file or Path(entry.file).name != entry.file:
        return None
    return config.folder / entry.file


def plan_prune(config: Config, m: Manifest, today: date, protect: set[str]) -> retention.PrunePlan:
    def exists(entry: Entry) -> bool:
        path = _in_folder(config, entry)
        return path is not None and path.is_file()

    def document_ids(entry: Entry) -> frozenset[str]:
        path = _in_folder(config, entry)
        if path is None:
            raise FileNotFoundError(entry.file)
        return exports.document_ids(path)

    return retention.plan_prune(
        m.entries,
        today=today,
        retention_months=config.correspondence.retention_months,
        keep_applications=config.applications.keep,
        document_ids=document_ids,
        exists=exists,
        protect=protect,
    )


def apply_prune(config: Config, m: Manifest, plan: retention.PrunePlan, result: RunResult) -> None:
    for deletion in plan.delete:
        path = _in_folder(config, deletion.entry)
        if path is None:
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            result.warn(f"could not prune {path.name}: {exc.strerror or exc}")
            continue
        logger.info("Pruned %s: %s", path.name, deletion.reason)
        result.pruned.append(path.name)
        m.entries.remove(deletion.entry)
    for entry in plan.forget:
        if entry in m.entries:
            m.entries.remove(entry)
    for warning in plan.warnings:
        result.warn(warning)


def _accept_applications(
    config: Config, m: Manifest, fetched: Fetched, at: datetime, result: RunResult
) -> None:
    info = exports.inspect_export(fetched.path, exports.APPLICATIONS)
    name = naming.applications_name(fetched.suggested_name, at)
    if name != fetched.suggested_name:
        # The app reads the vintage from this name, so a change in Patent
        # Center's naming is worth a line: the synthesized name carries OUR
        # download time rather than Patent Center's export time.
        logger.warning(
            "Patent Center named the applications export %r; publishing it as %s",
            fetched.suggested_name,
            name,
        )
    final = publish.publish(fetched.path, config.folder, name, at)
    m.entries.append(
        Entry(
            kind=exports.APPLICATIONS,
            file=final.name,
            downloaded_at=at.isoformat(),
            rows=info.rows,
            customer_numbers=sorted(info.customer_numbers),
            sha256=publish.sha256(final),
            size=final.stat().st_size,
        )
    )
    result.published.append(final.name)
    logger.info(
        "Published %s: %d applications across %d customer number(s)",
        final.name,
        info.rows,
        len(info.customer_numbers),
    )


def _accept_correspondence(
    config: Config,
    m: Manifest,
    fetched: Fetched,
    window: windows.Window,
    at: datetime,
    result: RunResult,
) -> None:
    info = exports.inspect_export(fetched.path, exports.CORRESPONDENCE)
    requested = (window.start, window.end)
    if fetched.observed_window is None:
        result.warn(
            "could not confirm the date window Patent Center applied (its download request "
            "has changed shape); relying on the dates inside the file"
        )
    elif fetched.observed_window != requested:
        seen = fetched.observed_window
        raise exports.ExportRejected(
            f"Patent Center asked for image dates {seen[0]} to {seen[1]}, not the requested "
            f"window {window.start} to {window.end}"
        )
    exports.check_window(info, window)

    entry = Entry(
        kind=exports.CORRESPONDENCE,
        file=None,
        downloaded_at=at.isoformat(),
        window_start=window.start.isoformat(),
        window_end=window.end.isoformat(),
        purpose=window.purpose,
        rows=info.rows,
        customer_numbers=sorted(info.customer_numbers),
    )
    if info.rows == 0:
        # The app records no coverage for an empty file, so publishing one only
        # adds a row to every seat's import list. The window is still recorded:
        # Patent Center WAS asked about those days.
        logger.info(
            "Correspondence for %s to %s lists nothing; not published", window.start, window.end
        )
    else:
        final = publish.publish(fetched.path, config.folder, naming.correspondence_name(at), at)
        entry.file = final.name
        entry.sha256 = publish.sha256(final)
        entry.size = final.stat().st_size
        result.published.append(final.name)
        logger.info(
            "Published %s: %d document(s), image dates %s to %s (%s window)",
            final.name,
            info.rows,
            window.start,
            window.end,
            window.purpose,
        )
    m.entries.append(entry)


def _describe(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def run(
    config: Config,
    *,
    session_factory: Callable | None = None,
    credentials_loader: Callable[[Config], Credentials] = load_credentials,
    heartbeat: Callable[[str], None] = status.ping,
    now: datetime | None = None,
    clock: Callable[[], float] = time.time,
    dry_run: bool = False,
) -> RunResult:
    result = RunResult()

    def at() -> datetime:
        return now or datetime.now().astimezone()

    today = at().date()
    manifest_path = config.state_dir / MANIFEST_NAME

    if dry_run:
        m = manifest.load(manifest_path)
        result.window = plan_correspondence(config, m, today)
        result.prune_plan = plan_prune(config, m, today, protect=set())
        return result

    _private_dir(config.state_dir)
    lock = RunLock(config.state_dir / LOCK_NAME, clock)
    if not lock.acquire():
        result.fail(f"another run holds {lock.path}; not starting a second")
        return result

    try:
        _run_locked(config, result, session_factory, credentials_loader, at, today)
    finally:
        lock.release()

    payload = {
        "ok": result.ok,
        "last_run_at": at().isoformat(),
        "last_success_at": at().isoformat() if result.ok else previous_or_none(config),
        "published": result.published,
        "pruned": result.pruned,
        "problems": result.problems,
        "warnings": result.warnings,
        "window": (
            {
                "start": result.window.start.isoformat(),
                "end": result.window.end.isoformat(),
                "purpose": result.window.purpose,
            }
            if result.window
            else None
        ),
    }
    status.write_status(config.state_dir, config.folder, payload)
    target = config.heartbeat_url if result.ok else config.fail_url
    if target:
        heartbeat(target)
    logger.info(
        "Run %s: published %d, pruned %d, %d problem(s), %d warning(s)",
        "succeeded" if result.ok else "FAILED",
        len(result.published),
        len(result.pruned),
        len(result.problems),
        len(result.warnings),
    )
    return result


def previous_or_none(config: Config) -> str | None:
    return status.previous_success(config.state_dir)


def _run_locked(config, result, session_factory, credentials_loader, at, today) -> None:
    # Before the browser: a folder that is not there is an unmounted share, and
    # signing in to Patent Center to download into nowhere is a wasted sign-in.
    if not config.folder.is_dir():
        result.fail(f"the output folder {config.folder} is not reachable; nothing fetched")
        return

    manifest_path = config.state_dir / MANIFEST_NAME
    m = manifest.load(manifest_path)
    m.folder = str(config.folder)
    window = plan_correspondence(config, m, today)
    result.window = window
    if window is not None and window.gap is not None:
        result.warn(
            f"image dates {window.gap[0]} to {window.gap[1]} were never fetched and Patent "
            "Center no longer serves them; the folder has a permanent hole there"
        )

    staging = _private_dir(config.state_dir / "staging")
    for leftover in staging.iterdir():
        leftover.unlink(missing_ok=True)

    try:
        credentials = credentials_loader(config)
    except secrets.SecretError as exc:
        result.fail(f"credentials: {exc}")
        return

    if session_factory is None:
        from .driver import PatentCenterSession

        session_factory = PatentCenterSession

    try:
        with session_factory(config, credentials, config.state_dir / "failures") as session:
            session.sign_in()
            if config.applications.enabled:
                try:
                    fetched = session.download_applications(staging)
                    _accept_applications(config, m, fetched, at(), result)
                except Exception as exc:  # noqa: BLE001 - one export's failure must not cost the other
                    result.fail(f"applications export: {_describe(exc)}")
                finally:
                    manifest.save(manifest_path, m)
            if window is not None:
                try:
                    fetched = session.download_correspondence(window, staging)
                    _accept_correspondence(config, m, fetched, window, at(), result)
                except Exception as exc:  # noqa: BLE001
                    result.fail(f"correspondence export: {_describe(exc)}")
                finally:
                    manifest.save(manifest_path, m)
    except Exception as exc:  # noqa: BLE001 - sign-in, browser launch, sign-out
        result.fail(f"Patent Center session: {_describe(exc)}")
    finally:
        for leftover in staging.iterdir():
            leftover.unlink(missing_ok=True)

    plan = plan_prune(config, m, today, protect=set(result.published))
    result.prune_plan = plan
    apply_prune(config, m, plan, result)
    manifest.save(manifest_path, m)
