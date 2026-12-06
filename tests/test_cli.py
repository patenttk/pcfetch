import textwrap

from pcfetch import cli

CONFIG = """
[output]
folder = "shared"

[account]
username = "docketing@firm-fixture.com"
password = "env:PCFETCH_TEST_PW"  # pragma: allowlist secret
totp_secret = "env:PCFETCH_TEST_TOTP"  # pragma: allowlist secret
"""

PASSWORD = "correct-horse-battery"  # pragma: allowlist secret
TOTP = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # pragma: allowlist secret


def setup(tmp_path, monkeypatch, text=CONFIG):
    (tmp_path / "shared").mkdir()
    path = tmp_path / "pcfetch.toml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    monkeypatch.setenv("PCFETCH_TEST_PW", PASSWORD)
    monkeypatch.setenv("PCFETCH_TEST_TOTP", TOTP)
    # `check` starts a real browser; the suite has none (see test_driver.py).
    from pcfetch import driver

    monkeypatch.setattr(driver, "check_browser", lambda config: "Chromium 141.0 (fake)")
    return path


class TestCheck:
    def test_resolves_every_secret_and_prints_none_of_them(self, tmp_path, monkeypatch, capsys):
        path = setup(tmp_path, monkeypatch)

        code = cli.main(["--config", str(path), "check"])

        out = capsys.readouterr().out
        assert code == 0
        assert "account.password" in out and "account.totp_secret" in out
        assert PASSWORD not in out and TOTP not in out

    def test_an_unresolvable_secret_exits_2(self, tmp_path, monkeypatch, capsys):
        path = setup(tmp_path, monkeypatch)
        monkeypatch.delenv("PCFETCH_TEST_PW")

        assert cli.main(["--config", str(path), "check"]) == 2
        assert "PCFETCH_TEST_PW" in capsys.readouterr().err

    def test_a_placeholder_username_exits_2(self, tmp_path, monkeypatch, capsys):
        """The unedited example config, caught here instead of by Okta."""
        path = setup(
            tmp_path,
            monkeypatch,
            CONFIG.replace("docketing@firm-fixture.com", "kirk@example.com"),
        )

        assert cli.main(["--config", str(path), "check"]) == 2
        assert "account.username" in capsys.readouterr().err

    def test_names_the_browser_it_started(self, tmp_path, monkeypatch, capsys):
        path = setup(tmp_path, monkeypatch)

        assert cli.main(["--config", str(path), "check"]) == 0
        assert "browser: started Chromium 141.0 (fake)" in capsys.readouterr().out

    def test_a_browser_that_will_not_start_exits_2(self, tmp_path, monkeypatch, capsys):
        """The per-user browser install, caught at setup instead of at 6 a.m."""
        from pcfetch import driver

        path = setup(tmp_path, monkeypatch)

        def refuse(config):
            raise driver.DriverError("Executable doesn't exist at /x/chrome-headless-shell")

        monkeypatch.setattr(driver, "check_browser", refuse)

        assert cli.main(["--config", str(path), "check"]) == 2
        err = capsys.readouterr().err
        assert "Executable doesn't exist" in err
        assert "as the account the scheduler runs as" in err

    def test_a_missing_installed_browser_is_named_as_the_thing_to_fix(
        self, tmp_path, monkeypatch, capsys
    ):
        """With a channel set, the advice is to install it, not to set it."""
        from pcfetch import driver

        path = setup(tmp_path, monkeypatch, CONFIG + '\n[browser]\nchannel = "msedge"\n')

        def refuse(config):
            raise driver.DriverError("msedge did not start: distribution 'msedge' is not found")

        monkeypatch.setattr(driver, "check_browser", refuse)

        assert cli.main(["--config", str(path), "check"]) == 2
        err = capsys.readouterr().err
        assert "Install msedge" in err
        assert 'set [browser] channel = "msedge"' not in err

    def test_a_patent_center_refusal_is_not_reported_as_a_browser_to_install(
        self, tmp_path, monkeypatch, capsys
    ):
        from pcfetch import driver

        path = setup(tmp_path, monkeypatch)

        def refuse(config):
            raise driver.PatentCenterProblem(
                "Patent Center refused its scripts to the headless browser (HTTP 403); "
                "set [browser] headless = false"
            )

        monkeypatch.setattr(driver, "check_browser", refuse)

        assert cli.main(["--config", str(path), "check"]) == 2
        err = capsys.readouterr().err
        assert "patent center: FAILED" in err and "headless = false" in err
        assert "playwright install" not in err


class TestConfigErrors:
    def test_exit_2_with_the_reason(self, tmp_path, monkeypatch, capsys):
        path = setup(tmp_path, monkeypatch, CONFIG.replace('"env:PCFETCH_TEST_PW"', '"hunter2"'))

        assert cli.main(["--config", str(path), "plan"]) == 2
        assert "account.password" in capsys.readouterr().err


class TestPlan:
    def test_names_the_window_without_opening_a_browser(self, tmp_path, monkeypatch, capsys):
        path = setup(tmp_path, monkeypatch)

        assert cli.main(["--config", str(path), "plan"]) == 0

        out = capsys.readouterr().out
        assert "initial" in out
        assert "→" in out or "to" in out


class TestTotp:
    def test_prints_the_current_code(self, tmp_path, monkeypatch, capsys):
        path = setup(tmp_path, monkeypatch)

        assert cli.main(["--config", str(path), "totp"]) == 0

        code = capsys.readouterr().out.strip().split()[0]
        assert len(code) == 6 and code.isdigit()
