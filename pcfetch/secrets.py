"""Secret references: the config names where a secret lives, never the secret.

Four schemes:

    env:NAME                      an environment variable
    file:/path/to/file            a file's contents (one trailing newline dropped)
    keyring:SERVICE/USERNAME      the OS credential store (`pip install keyring`)
    command:op read op://v/i/f    a command's stdout — 1Password, `pass`, a vault CLI

A literal is refused. A config file holding the password and the TOTP seed is
the shared account USPTO's Terms of Use name as grounds for suspension, and the
point of the reference is that reading the config is not enough to sign in.

Nothing here ever puts a resolved value, or the literal it refused, into an
error message.
"""

from __future__ import annotations

import os
import shlex
import subprocess  # nosec B404 - `command:` runs an argv the administrator configured
from collections.abc import Callable, Mapping
from pathlib import Path

SCHEMES = ("env", "file", "keyring", "command")

COMMAND_TIMEOUT_SECONDS = 30


class SecretError(Exception):
    """A reference that could not be resolved. The message names the reference, never a value."""


def is_reference(value: str) -> bool:
    scheme, sep, rest = (value or "").partition(":")
    return bool(sep) and scheme in SCHEMES and bool(rest.strip())


def _import_keyring():
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError:
        return None
    return keyring


def resolve(
    reference: str,
    *,
    base_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    keyring_module=None,
) -> str:
    """The secret a reference points at. Raises `SecretError`."""
    if not is_reference(reference):
        raise SecretError(
            "expected a secret reference (env:, file:, keyring: or command:), not a literal value"
        )
    scheme, _, rest = reference.partition(":")
    rest = rest.strip()

    if scheme == "env":
        env = os.environ if environ is None else environ
        value = env.get(rest)
        if not value:
            raise SecretError(f"environment variable {rest} is not set")
        return value

    if scheme == "file":
        path = Path(rest).expanduser()
        if not path.is_absolute() and base_dir is not None:
            path = base_dir / path
        try:
            value = path.read_text(encoding="utf-8")
        except OSError:
            raise SecretError(f"secret file {path} is not readable") from None
        value = value[:-1] if value.endswith("\n") else value
        value = value[:-1] if value.endswith("\r") else value
        if not value:
            raise SecretError(f"secret file {path} is empty")
        return value

    if scheme == "keyring":
        service, sep, username = rest.rpartition("/")
        if not sep or not service or not username:
            raise SecretError("a keyring reference is keyring:SERVICE/USERNAME")
        module = keyring_module if keyring_module is not None else _import_keyring()
        if module is None:
            raise SecretError("keyring: references need the keyring package (pip install keyring)")
        try:
            value = module.get_password(service, username)
        except Exception as exc:  # noqa: BLE001 - a backend failure is reported, never raised raw
            raise SecretError(
                f"the keyring backend failed for {service}/{username}: {type(exc).__name__}"
            ) from None
        if not value:
            raise SecretError(f"no keyring entry for {service}/{username}")
        return value

    # command:
    argv = shlex.split(rest, posix=os.name != "nt")
    try:
        completed = runner(  # nosec B603 - an argv from the admin's config, never a shell
            argv,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SecretError(
            f"secret command {argv[0]!r} could not run: {type(exc).__name__}"
        ) from None
    if completed.returncode != 0:
        raise SecretError(f"secret command {argv[0]!r} exited with status {completed.returncode}")
    value = (completed.stdout or "").rstrip("\r\n")
    if not value:
        raise SecretError(f"secret command {argv[0]!r} printed nothing")
    return value
