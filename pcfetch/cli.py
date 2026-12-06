"""`pcfetch <command>` (or `python -m pcfetch <command>`).

    run      fetch, check, publish, prune, report — what the scheduler calls
    plan     what the next run would ask for and prune; no browser, no writes
    prune    apply the retention policy now (--dry-run to list only)
    check    validate the config, resolve every secret, test the folders, start the browser
    probe    a headed browser through every step, publishing nothing
    totp     print the current code, to compare with the authenticator app

Exit status: 0 success, 1 the run failed, 2 the config or a secret is unusable.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import __version__, exports, runner, secrets, totp
from .config import Config, ConfigError, load_config

logger = logging.getLogger("pcfetch")

EXIT_OK, EXIT_FAILED, EXIT_CONFIG = 0, 1, 2
DEFAULT_CONFIG = "pcfetch.toml"


def _configure_logging(config: Config | None, *, to_file: bool, verbose: bool) -> None:
    root = logging.getLogger()
    # Only our own handlers are replaced: a host process (or pytest) may have its own.
    for handler in [h for h in root.handlers if getattr(h, "_pcfetch", False)]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if to_file and config is not None:
        runner._private_dir(config.state_dir)
        handlers.append(
            logging.handlers.TimedRotatingFileHandler(
                config.state_dir / "pcfetch.log", when="midnight", backupCount=30, encoding="utf-8"
            )
        )
    for handler in handlers:
        handler.setFormatter(formatter)
        handler._pcfetch = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    # Playwright and urllib are chatty at DEBUG and say nothing an admin needs.
    logging.getLogger("asyncio").setLevel(logging.WARNING)


def _describe_window(window) -> str:
    text = f"{window.purpose} window, image dates {window.start} → {window.end}"
    if window.month:
        text += f" (contains all of {window.month[0]}-{window.month[1]:02d})"
    return text


def cmd_plan(config: Config, args) -> int:
    result = runner.run(config, dry_run=True)
    if result.window is None:
        print("Correspondence: disabled")
    else:
        print(f"Correspondence: {_describe_window(result.window)}")
        if result.window.gap:
            print(f"  Unrecoverable gap: {result.window.gap[0]} → {result.window.gap[1]}")
    print(f"Applications: {'the full export' if config.applications.enabled else 'disabled'}")
    plan = result.prune_plan
    if plan is None or not plan.delete:
        print("Prune: nothing")
    else:
        print(f"Prune: {len(plan.delete)} file(s)")
        for deletion in plan.delete:
            print(f"  {deletion.entry.file} — {deletion.reason}")
    for warning in plan.warnings if plan else []:
        print(f"Warning: {warning}")
    return EXIT_OK


def cmd_prune(config: Config, args) -> int:
    from . import manifest

    path = config.state_dir / runner.MANIFEST_NAME
    m = manifest.load(path)
    today = datetime.now().astimezone().date()
    plan = runner.plan_prune(config, m, today, protect=set())
    if args.dry_run:
        for deletion in plan.delete:
            print(f"would delete {deletion.entry.file} — {deletion.reason}")
        if not plan.delete:
            print("nothing to prune")
        return EXIT_OK
    result = runner.RunResult()
    runner.apply_prune(config, m, plan, result)
    manifest.save(path, m)
    for name in result.pruned:
        print(f"deleted {name}")
    return EXIT_OK if result.ok else EXIT_FAILED


def _writable(folder: Path) -> str | None:
    if not folder.is_dir():
        return "not reachable"
    try:
        fd, probe = tempfile.mkstemp(prefix=".pcfetch-write-test-", dir=folder)
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        return f"not writable ({exc.strerror or exc})"
    return None


def cmd_check(config: Config, args) -> int:
    ok = True
    try:
        runner.check_username(config)
    except secrets.SecretError as exc:
        print(f"account.username: FAILED — {exc}", file=sys.stderr)
        ok = False
    else:
        print("account.username: not a placeholder")
    references = [("account.password", config.account.password)]
    if config.account.totp_secret:
        references.append(("account.totp_secret", config.account.totp_secret))
    for label, reference in references:
        scheme = reference.partition(":")[0]
        try:
            value = secrets.resolve(reference, base_dir=config.source.parent)
            if label == "account.totp_secret":
                totp.decode_secret(value)
        except (secrets.SecretError, ValueError) as exc:
            print(f"{label}: FAILED — {exc}", file=sys.stderr)
            ok = False
        else:
            print(f"{label}: resolved ({scheme}:)")
    folder_problem = _writable(config.folder)
    print(f"output.folder {config.folder}: {folder_problem or 'writable'}")
    try:
        runner._private_dir(config.state_dir)
        state_problem = _writable(config.state_dir)
    except OSError as exc:
        state_problem = f"cannot be created ({exc.strerror or exc})"
    print(f"output.state_dir {config.state_dir}: {state_problem or 'writable'}")
    if folder_problem or state_problem:
        ok = False
    from . import driver

    try:
        started = driver.check_browser(config)
    except driver.PatentCenterProblem as exc:
        # The browser started; installing one is not the fix.
        print(f"patent center: FAILED — {exc}", file=sys.stderr)
        ok = False
    except Exception as exc:  # noqa: BLE001 - a diagnostic reports whatever stopped it
        print(f"browser: FAILED — {exc}", file=sys.stderr)
        channel = config.browser.channel
        if channel:
            advice = (
                f"Install {channel} on this machine, or remove [browser] channel to use "
                "Playwright's Chromium (`playwright install chromium`, as the account the "
                "scheduler runs as)."
            )
        else:
            advice = (
                "Run `playwright install chromium` as the account the scheduler runs as, "
                'or set [browser] channel = "msedge" or "chrome" to use an installed browser.'
            )
        print(f"  {advice}", file=sys.stderr)
        ok = False
    else:
        print(f"browser: started {started}")
    return EXIT_OK if ok else EXIT_CONFIG


def cmd_totp(config: Config, args) -> int:
    if not config.account.totp_secret:
        print('account.mfa is "prompt"; there is no TOTP secret to read', file=sys.stderr)
        return EXIT_CONFIG
    try:
        seed = secrets.resolve(config.account.totp_secret, base_dir=config.source.parent)
        now = time.time()
        print(f"{totp.code(seed, now)}  ({totp.seconds_remaining(now):.0f}s left)")
    except (secrets.SecretError, ValueError) as exc:
        print(f"account.totp_secret: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    return EXIT_OK


def cmd_probe(config: Config, args) -> int:
    """Every step in a visible browser; downloads land in the state dir, not the folder."""
    from .driver import PatentCenterSession

    try:
        credentials = runner.load_credentials(config)
    except secrets.SecretError as exc:
        print(f"credentials: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    target = runner._private_dir(config.state_dir / "probe")
    result = runner.run(config, dry_run=True)
    with PatentCenterSession(
        config, credentials, config.state_dir / "failures", headless=False, pause=args.pause
    ) as session:
        session.sign_in()
        print("Signed in.")
        if config.applications.enabled:
            fetched = session.download_applications(target)
            info = exports.inspect_export(fetched.path, exports.APPLICATIONS)
            print(
                f"Applications: {fetched.suggested_name} — {info.rows} rows, customers {sorted(info.customer_numbers)}"
            )
        if result.window is not None:
            fetched = session.download_correspondence(result.window, target)
            info = exports.inspect_export(fetched.path, exports.CORRESPONDENCE)
            asked = (result.window.start, result.window.end)
            seen = fetched.observed_window
            print(f"Correspondence: {fetched.suggested_name} — {info.rows} rows")
            print(
                f"  requested {asked[0]} → {asked[1]}; the page asked the server for "
                + (f"{seen[0]} → {seen[1]}" if seen else "(request not captured)")
                + ("" if seen is None or seen == asked else "  ← MISMATCH: a run would refuse it")
            )
            exports.check_window(info, result.window)
            print("  every row's image date is inside the requested window")
    print(
        f"Probe downloads are in {target} (not published). Delete them when done: they hold client data."
    )
    return EXIT_OK


COMMANDS = {
    "run": None,
    "plan": cmd_plan,
    "prune": cmd_prune,
    "check": cmd_check,
    "probe": cmd_probe,
    "totp": cmd_totp,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pcfetch", description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config",
        default=os.environ.get("PCFETCH_CONFIG", DEFAULT_CONFIG),
        help=f"path to the TOML config (default: $PCFETCH_CONFIG or ./{DEFAULT_CONFIG})",
    )
    parser.add_argument("--verbose", action="store_true", help="log at DEBUG")
    parser.add_argument("--version", action="version", version=f"pcfetch {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="fetch, check, publish, prune and report")
    sub.add_parser("plan", help="show the next window and what would be pruned")
    prune = sub.add_parser("prune", help="apply the retention policy now")
    prune.add_argument("--dry-run", action="store_true")
    sub.add_parser("check", help="validate the config and resolve every secret")
    probe = sub.add_parser("probe", help="walk every step in a visible browser; publish nothing")
    probe.add_argument(
        "--pause", action="store_true", help="open the Playwright inspector at each step"
    )
    sub.add_parser("totp", help="print the current verification code")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = args.command or "run"
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"pcfetch: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    _configure_logging(config, to_file=command == "run", verbose=args.verbose)
    if command == "run":
        result = runner.run(config)
        if any(problem.startswith("credentials:") for problem in result.problems):
            return EXIT_CONFIG
        return EXIT_OK if result.ok else EXIT_FAILED
    return COMMANDS[command](config, args)
