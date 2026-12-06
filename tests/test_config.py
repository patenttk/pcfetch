import textwrap
from pathlib import Path

import pytest

from pcfetch import config

MINIMAL = """
[output]
folder = "exports"

[account]
username = "docketing@firm.example"
password = "env:PCFETCH_PASSWORD"  # pragma: allowlist secret
totp_secret = "env:PCFETCH_TOTP"  # pragma: allowlist secret
"""


def load(tmp_path, text):
    path = tmp_path / "pcfetch.toml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return config.load_config(path)


class TestDefaults:
    def test_a_minimal_config_loads_with_the_documented_defaults(self, tmp_path):
        cfg = load(tmp_path, MINIMAL)

        assert cfg.folder == tmp_path / "exports"
        assert cfg.state_dir == tmp_path / "state"
        assert cfg.account.mfa == "totp"
        assert cfg.correspondence.retention_months == 18
        assert cfg.correspondence.lookback_days == 90
        assert cfg.correspondence.initial_days == 90
        assert cfg.correspondence.overlap_days == 1
        assert cfg.correspondence.rollup is True
        assert cfg.applications.keep == 1
        # Patent Center refuses its scripts to a headless browser (seen 2026-12-06).
        assert cfg.browser.headless is False
        assert cfg.heartbeat_url is None

    def test_an_absolute_folder_is_kept(self, tmp_path):
        target = tmp_path / "elsewhere"
        cfg = load(tmp_path, MINIMAL.replace('"exports"', f'"{target.as_posix()}"'))
        assert cfg.folder == target


class TestRefusals:
    def test_an_unknown_key_is_named(self, tmp_path):
        """A typo silently ignored is a retention policy nobody set."""
        with pytest.raises(config.ConfigError, match="retension_months"):
            load(tmp_path, MINIMAL + "\n[correspondence]\nretension_months = 24\n")

    def test_a_literal_password_is_refused(self, tmp_path):
        with pytest.raises(config.ConfigError, match="account.password"):
            load(tmp_path, MINIMAL.replace('"env:PCFETCH_PASSWORD"', '"hunter2"'))

    def test_totp_mfa_needs_a_totp_secret(self, tmp_path):
        with pytest.raises(config.ConfigError, match="totp_secret"):
            line = 'totp_secret = "env:PCFETCH_TOTP"'  # pragma: allowlist secret
            load(tmp_path, MINIMAL.replace(line, ""))

    def test_prompt_mfa_needs_none(self, tmp_path):
        text = MINIMAL.replace('totp_secret = "env:PCFETCH_TOTP"', 'mfa = "prompt"')
        assert load(tmp_path, text).account.totp_secret is None

    def test_lookback_cannot_exceed_what_patent_center_serves(self, tmp_path):
        with pytest.raises(config.ConfigError, match="lookback_days"):
            load(tmp_path, MINIMAL + "\n[correspondence]\nlookback_days = 120\n")

    def test_the_first_window_cannot_reach_past_the_lookback(self, tmp_path):
        with pytest.raises(config.ConfigError, match="initial_days"):
            load(tmp_path, MINIMAL + "\n[correspondence]\nlookback_days = 30\ninitial_days = 60\n")

    def test_the_state_dir_may_not_live_inside_the_shared_folder(self, tmp_path):
        """It holds failure screenshots of client matters and the run's bookkeeping."""
        with pytest.raises(config.ConfigError, match="state_dir"):
            load(
                tmp_path,
                MINIMAL.replace(
                    'folder = "exports"', 'folder = "exports"\nstate_dir = "exports/state"'
                ),
            )

    def test_every_problem_is_reported_at_once(self, tmp_path):
        text = (
            MINIMAL.replace('"env:PCFETCH_PASSWORD"', '"hunter2"') + "\n[applications]\nkeep = 0\n"
        )
        with pytest.raises(config.ConfigError) as caught:
            load(tmp_path, text)
        assert "account.password" in str(caught.value)
        assert "applications.keep" in str(caught.value)

    def test_a_missing_file_is_a_config_error(self, tmp_path):
        with pytest.raises(config.ConfigError, match="not found"):
            config.load_config(tmp_path / "absent.toml")

    def test_invalid_toml_is_a_config_error(self, tmp_path):
        with pytest.raises(config.ConfigError, match="TOML"):
            load(tmp_path, "[output\nfolder = 1")


class TestTheExample:
    def test_the_shipped_example_loads(self):
        """pcfetch.example.toml is the reference for every key; it must stay loadable."""
        example = Path(__file__).resolve().parents[1] / "pcfetch.example.toml"
        cfg = config.load_config(example)
        assert cfg.account.mfa == "totp"
        assert cfg.correspondence.retention_months == 18


class TestPlaceholderUsernames:
    """A reserved domain cannot hold anyone's USPTO.gov account.

    Okta accepts any username at its first step and refuses only after the
    password, so an unedited placeholder spends a real sign-in attempt and reads
    as a wrong password (seen on the first live probe, 2026-12-05).
    """

    @pytest.mark.parametrize(
        "username",
        [
            "you@example.com",
            "kirk@EXAMPLE.COM",
            "a@example.org",
            "a@example.net",
            "a@mail.example.com",
            "docketing@firm.example",
            "a@firm.test",
            "a@host.invalid",
            "a@localhost",
            " a@example.com ",
        ],
    )
    def test_a_reserved_domain_is_a_placeholder(self, username):
        assert config.is_placeholder_username(username)

    @pytest.mark.parametrize(
        "username",
        ["docketing@firm-fixture.com", "a@myexample.com", "a@example.co", "a@examples.com"],
    )
    def test_a_real_looking_domain_is_not(self, username):
        assert not config.is_placeholder_username(username)

    def test_loading_still_accepts_one(self, tmp_path):
        """The shipped example must stay loadable; the refusal is at sign-in and `check`."""
        assert load(tmp_path, MINIMAL).account.username == "docketing@firm.example"
