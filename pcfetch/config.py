"""The TOML config, validated in full before anything runs.

Every problem is collected and reported together, and an unknown key is a
problem: a misspelled `retention_months` silently ignored is an 18-month
retention policy nobody chose. See `pcfetch.example.toml` for every key.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import secrets

#: How far back Patent Center's correspondence filter reaches. Read from its
#: workbench bundle on 2026-12-05: the custom-range picker's minimum date is
#: today minus 90 days, and the presets stop at "Last 90 Days".
PATENT_CENTER_MAX_LOOKBACK_DAYS = 90

#: Domains no mailbox can exist under (RFC 2606, RFC 6761), and so no USPTO.gov
#: account. The example config and README samples use them.
_RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
_RESERVED_TLDS = ("example", "test", "invalid", "localhost")


def is_placeholder_username(username: str) -> bool:
    """True for an address at a reserved domain: a sample nobody replaced.

    Okta accepts any username at its first step and refuses only after the
    password, so signing in with one spends a real attempt and reports a wrong
    password. Not a load-time error, because the shipped example must load.
    """
    domain = username.strip().rpartition("@")[2].lower().rstrip(".")
    labels = domain.split(".")
    if labels[-1] in _RESERVED_TLDS:
        return True
    return any(domain == d or domain.endswith("." + d) for d in _RESERVED_DOMAINS)


class ConfigError(Exception):
    """The config cannot be used. The message lists every problem found."""


@dataclass(frozen=True)
class AccountConfig:
    username: str
    password: str  # a secret reference
    mfa: str = "totp"  # "totp" or "prompt"
    totp_secret: str | None = None  # a secret reference
    #: Which entry to pick when Okta asks how to verify — matched against the
    #: authenticator's label as a case-insensitive regular expression.
    authenticator: str = "Mobile Authenticator|Google Authenticator|Authenticator app"


@dataclass(frozen=True)
class CorrespondenceConfig:
    enabled: bool = True
    retention_months: int = 18
    overlap_days: int = 1
    lookback_days: int = PATENT_CENTER_MAX_LOOKBACK_DAYS
    initial_days: int = PATENT_CENTER_MAX_LOOKBACK_DAYS
    rollup: bool = True


@dataclass(frozen=True)
class ApplicationsConfig:
    enabled: bool = True
    keep: int = 1


@dataclass(frozen=True)
class BrowserConfig:
    #: Off: Patent Center refuses its scripts to a headless browser (2026-12-06).
    headless: bool = False
    #: None for Playwright's bundled Chromium; "chrome" or "msedge" to drive an
    #: installed browser instead.
    channel: str | None = None
    timeout_seconds: int = 60
    #: The applications export of a large portfolio is tens of megabytes and is
    #: assembled server-side before the first byte arrives.
    download_timeout_seconds: int = 600


@dataclass(frozen=True)
class Config:
    source: Path
    folder: Path
    state_dir: Path
    account: AccountConfig
    correspondence: CorrespondenceConfig = field(default_factory=CorrespondenceConfig)
    applications: ApplicationsConfig = field(default_factory=ApplicationsConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    heartbeat_url: str | None = None
    heartbeat_fail_url: str | None = None

    @property
    def fail_url(self) -> str | None:
        """Where a failed run is reported. healthchecks.io's convention by default."""
        if self.heartbeat_fail_url:
            return self.heartbeat_fail_url
        if self.heartbeat_url:
            return self.heartbeat_url.rstrip("/") + "/fail"
        return None


_SECTIONS: dict[str, set[str]] = {
    "output": {"folder", "state_dir"},
    "account": {"username", "password", "mfa", "totp_secret", "authenticator"},
    "correspondence": {
        "enabled",
        "retention_months",
        "overlap_days",
        "lookback_days",
        "initial_days",
        "rollup",
    },
    "applications": {"enabled", "keep"},
    "browser": {"headless", "channel", "timeout_seconds", "download_timeout_seconds"},
    "notify": {"heartbeat_url", "heartbeat_fail_url"},
}


class _Reader:
    """Typed reads from one table, collecting problems rather than raising."""

    def __init__(self, data: dict[str, Any], problems: list[str]):
        self.data = data
        self.problems = problems

    def table(self, name: str) -> dict[str, Any]:
        value = self.data.get(name, {})
        if not isinstance(value, dict):
            self.problems.append(f"[{name}] must be a table")
            return {}
        for key in sorted(set(value) - _SECTIONS[name]):
            self.problems.append(f"unknown key {name}.{key}")
        return value

    def get(self, table: dict, section: str, key: str, kind: type, default=None, *, required=False):
        if key not in table:
            if required:
                self.problems.append(f"{section}.{key} is required")
            return default
        value = table[key]
        # bool is an int in Python; a `keep = true` is a typo, not a count.
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            self.problems.append(f"{section}.{key} must be {kind.__name__}")
            return default
        return value


def load_config(path: Path | str) -> Config:
    path = Path(path).expanduser().resolve()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except OSError as exc:
        raise ConfigError(f"config file {path} is not readable: {exc.strerror}") from None
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from None

    problems: list[str] = [
        f"unknown section [{name}]" for name in sorted(set(data) - set(_SECTIONS))
    ]
    read = _Reader(data, problems)
    base = path.parent

    def located(value: str | None, fallback: Path) -> Path:
        if not value:
            return fallback
        candidate = Path(value).expanduser()
        return (candidate if candidate.is_absolute() else base / candidate).resolve()

    output = read.table("output")
    folder_raw = read.get(output, "output", "folder", str, required=True)
    folder = located(folder_raw, base / "exports")
    state_dir = located(read.get(output, "output", "state_dir", str), base / "state")
    if folder_raw and (state_dir == folder or folder in state_dir.parents):
        problems.append(
            "output.state_dir may not be inside output.folder: it holds failure screenshots "
            "of client matters and the run's bookkeeping, and every seat can read the folder"
        )

    acct = read.table("account")
    username = read.get(acct, "account", "username", str, "", required=True)
    password = read.get(acct, "account", "password", str, "", required=True)
    mfa = read.get(acct, "account", "mfa", str, "totp")
    totp_secret = read.get(acct, "account", "totp_secret", str)
    authenticator = read.get(acct, "account", "authenticator", str, AccountConfig.authenticator)
    if password and not secrets.is_reference(password):
        problems.append(
            "account.password must be a secret reference (env:, file:, keyring: or command:), "
            "not the password itself"
        )
    if mfa not in ("totp", "prompt"):
        problems.append('account.mfa must be "totp" or "prompt"')
    if mfa == "totp" and not totp_secret:
        problems.append('account.totp_secret is required when account.mfa = "totp"')
    if totp_secret and not secrets.is_reference(totp_secret):
        problems.append(
            "account.totp_secret must be a secret reference (env:, file:, keyring: or command:)"
        )

    corr = read.table("correspondence")
    c = CorrespondenceConfig(
        enabled=read.get(corr, "correspondence", "enabled", bool, True),
        retention_months=read.get(corr, "correspondence", "retention_months", int, 18),
        overlap_days=read.get(corr, "correspondence", "overlap_days", int, 1),
        lookback_days=read.get(
            corr, "correspondence", "lookback_days", int, PATENT_CENTER_MAX_LOOKBACK_DAYS
        ),
        initial_days=read.get(corr, "correspondence", "initial_days", int, -1),
        rollup=read.get(corr, "correspondence", "rollup", bool, True),
    )
    if c.initial_days == -1:  # defaults to however far back the lookback reaches
        c = CorrespondenceConfig(**{**c.__dict__, "initial_days": c.lookback_days})
    if c.retention_months < 1:
        problems.append("correspondence.retention_months must be at least 1")
    if not 1 <= c.lookback_days <= PATENT_CENTER_MAX_LOOKBACK_DAYS:
        problems.append(
            f"correspondence.lookback_days must be 1–{PATENT_CENTER_MAX_LOOKBACK_DAYS}: "
            "Patent Center's correspondence filter reaches no further back"
        )
    if not 1 <= c.initial_days <= c.lookback_days:
        problems.append("correspondence.initial_days must be between 1 and lookback_days")
    if not 0 <= c.overlap_days < c.lookback_days:
        problems.append("correspondence.overlap_days must be at least 0 and below lookback_days")

    apps = read.table("applications")
    a = ApplicationsConfig(
        enabled=read.get(apps, "applications", "enabled", bool, True),
        keep=read.get(apps, "applications", "keep", int, 1),
    )
    if a.keep < 1:
        problems.append("applications.keep must be at least 1")
    if not (a.enabled or c.enabled):
        problems.append("both exports are disabled; there is nothing to fetch")

    br = read.table("browser")
    b = BrowserConfig(
        headless=read.get(br, "browser", "headless", bool, False),
        channel=read.get(br, "browser", "channel", str),
        timeout_seconds=read.get(br, "browser", "timeout_seconds", int, 60),
        download_timeout_seconds=read.get(br, "browser", "download_timeout_seconds", int, 600),
    )
    if b.timeout_seconds < 5 or b.download_timeout_seconds < 30:
        problems.append("browser timeouts are too short (timeout_seconds ≥ 5, download ≥ 30)")

    notify = read.table("notify")
    heartbeat_url = read.get(notify, "notify", "heartbeat_url", str)
    heartbeat_fail_url = read.get(notify, "notify", "heartbeat_fail_url", str)
    for key, url in (("heartbeat_url", heartbeat_url), ("heartbeat_fail_url", heartbeat_fail_url)):
        if url and not url.startswith("https://"):
            problems.append(f"notify.{key} must be an https:// URL")

    if problems:
        raise ConfigError(f"{path}:\n  - " + "\n  - ".join(problems))

    return Config(
        source=path,
        folder=folder,
        state_dir=state_dir,
        account=AccountConfig(
            username=username,
            password=password,
            mfa=mfa,
            totp_secret=totp_secret,
            authenticator=authenticator,
        ),
        correspondence=c,
        applications=a,
        browser=b,
        heartbeat_url=heartbeat_url,
        heartbeat_fail_url=heartbeat_fail_url,
    )
