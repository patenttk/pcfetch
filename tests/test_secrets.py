import subprocess

import pytest

from pcfetch import secrets

SENTINEL = "s3cr3t-value-that-must-never-be-printed"  # pragma: allowlist secret


class TestIsReference:
    @pytest.mark.parametrize(
        "value",
        ["env:PCFETCH_PASSWORD", "file:/etc/pcfetch/pw", "keyring:pcfetch/me", "command:op read x"],
    )
    def test_the_four_schemes(self, value):
        assert secrets.is_reference(value)

    @pytest.mark.parametrize("value", ["hunter2", "vault:secret/x", "env:", ""])
    def test_anything_else_is_a_literal(self, value):
        assert not secrets.is_reference(value)


class TestEnv:
    def test_resolves(self):
        assert secrets.resolve("env:PW", environ={"PW": SENTINEL}) == SENTINEL

    def test_a_missing_variable_names_the_variable(self):
        with pytest.raises(secrets.SecretError, match="PW"):
            secrets.resolve("env:PW", environ={})


class TestFile:
    def test_resolves_and_drops_one_trailing_newline(self, tmp_path):
        (tmp_path / "pw").write_text(SENTINEL + "\n", encoding="utf-8")
        assert secrets.resolve(f"file:{tmp_path / 'pw'}") == SENTINEL

    def test_a_relative_path_is_read_from_the_config_folder(self, tmp_path):
        (tmp_path / "pw").write_text(SENTINEL, encoding="utf-8")
        assert secrets.resolve("file:pw", base_dir=tmp_path) == SENTINEL

    def test_a_missing_file_is_an_error(self, tmp_path):
        with pytest.raises(secrets.SecretError, match="not readable"):
            secrets.resolve(f"file:{tmp_path / 'absent'}")

    def test_an_empty_file_is_an_error(self, tmp_path):
        (tmp_path / "pw").write_text("\n", encoding="utf-8")
        with pytest.raises(secrets.SecretError, match="empty"):
            secrets.resolve(f"file:{tmp_path / 'pw'}")


class FakeKeyring:
    def __init__(self, store):
        self.store = store

    def get_password(self, service, username):
        return self.store.get((service, username))


class TestKeyring:
    def test_resolves_service_and_username(self):
        ring = FakeKeyring({("pcfetch", "docketing@firm.example"): SENTINEL})
        assert (
            secrets.resolve("keyring:pcfetch/docketing@firm.example", keyring_module=ring)
            == SENTINEL
        )

    def test_a_missing_entry_is_an_error(self):
        with pytest.raises(secrets.SecretError, match="no keyring entry"):
            secrets.resolve("keyring:pcfetch/me", keyring_module=FakeKeyring({}))

    def test_without_the_package_it_says_how_to_get_it(self, monkeypatch):
        monkeypatch.setattr(secrets, "_import_keyring", lambda: None)
        with pytest.raises(secrets.SecretError, match="pip install keyring"):
            secrets.resolve("keyring:pcfetch/me")


class TestCommand:
    def test_runs_an_argv_without_a_shell(self):
        seen = {}

        def runner(argv, **kwargs):
            seen["argv"], seen["kwargs"] = argv, kwargs
            return subprocess.CompletedProcess(argv, 0, stdout=SENTINEL + "\n", stderr="")

        assert (
            secrets.resolve("command:op read 'op://Firm/USPTO/password'", runner=runner) == SENTINEL
        )
        assert seen["argv"] == ["op", "read", "op://Firm/USPTO/password"]
        assert not seen["kwargs"].get("shell")


class TestSplittingACommand:
    """One rule on every platform, so this runs on a Mac exactly as on Windows.

    Windows used to split with `shlex.split(posix=False)`, which keeps quote
    characters INSIDE the word: `op` was handed `"op://Firm/USPTO/password"`,
    quotes and all, and failed. POSIX splitting eats backslashes instead, which
    is what that branch was avoiding.
    """

    def _argv(self, command: str) -> list[str]:
        seen = {}

        def runner(argv, **kwargs):
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, stdout=SENTINEL, stderr="")

        secrets.resolve(f"command:{command}", runner=runner)
        return seen["argv"]

    @pytest.mark.parametrize(
        "command",
        [
            "op read 'op://Firm/USPTO Account/password'",
            'op read "op://Firm/USPTO Account/password"',
        ],
    )
    def test_quotes_group_a_word_and_are_removed(self, command):
        assert self._argv(command) == ["op", "read", "op://Firm/USPTO Account/password"]

    def test_a_windows_path_keeps_its_backslashes(self):
        assert self._argv(r"C:\tools\op.exe read x") == [r"C:\tools\op.exe", "read", "x"]

    def test_a_quoted_windows_path_with_spaces_is_one_word(self):
        assert self._argv(r'"C:\Program Files\1Password CLI\op.exe" read x') == [
            r"C:\Program Files\1Password CLI\op.exe",
            "read",
            "x",
        ]

    def test_a_hash_is_part_of_a_word_not_a_comment(self):
        assert self._argv("vault-cli get secret#password") == [
            "vault-cli",
            "get",
            "secret#password",
        ]

    def test_an_unclosed_quote_is_a_secret_error(self):
        def runner(argv, **kwargs):  # pragma: no cover - must not be reached
            raise AssertionError("ran a command that could not be split")

        with pytest.raises(secrets.SecretError, match="quote"):
            secrets.resolve("command:op read 'op://Firm/USPTO/password", runner=runner)

    def test_a_failing_command_reports_its_status_and_never_its_output(self):
        def runner(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 3, stdout=SENTINEL, stderr="denied")

        with pytest.raises(secrets.SecretError) as caught:
            secrets.resolve("command:op read x", runner=runner)
        assert "3" in str(caught.value)
        assert SENTINEL not in str(caught.value)


class TestLiterals:
    def test_a_literal_is_refused_rather_than_used(self):
        """The config must not BE the secret — that is the shared account the terms forbid."""
        with pytest.raises(secrets.SecretError, match="reference"):
            secrets.resolve(SENTINEL)

    def test_the_refusal_does_not_repeat_the_literal(self):
        with pytest.raises(secrets.SecretError) as caught:
            secrets.resolve(SENTINEL)
        assert SENTINEL not in str(caught.value)
