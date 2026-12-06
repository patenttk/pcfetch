"""The package installs as the README says, and declares everything it imports.

A dependency the code imports but `pyproject.toml` does not declare works in
every development venv and fails on the first server after `pip install`.
"""

import ast
import importlib
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PROJECT = PYPROJECT["project"]


def _name(requirement: str) -> str:
    """The distribution name at the front of a requirement string."""
    match = re.match(r"[A-Za-z0-9_.-]+", requirement.strip())
    return match.group(0).lower().replace("_", "-") if match else ""


def _required() -> set[str]:
    return {_name(r) for r in PROJECT["dependencies"]}


def _optional() -> dict[str, set[str]]:
    extras = PROJECT.get("optional-dependencies", {})
    return {extra: {_name(r) for r in reqs} for extra, reqs in extras.items()}


def _third_party_imports() -> dict[str, set[str]]:
    """Top-level module → the package files importing it, lazily or not."""
    found: dict[str, set[str]] = {}
    for path in sorted((ROOT / "pcfetch").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                top = name.partition(".")[0]
                if top != "pcfetch" and top not in sys.stdlib_module_names:
                    found.setdefault(top, set()).add(path.name)
    return found


class TestTheCommand:
    def test_the_console_script_is_the_cli(self):
        module, _, function = PROJECT["scripts"]["pcfetch"].partition(":")
        assert callable(getattr(importlib.import_module(module), function))

    def test_the_version_is_read_from_the_package(self):
        import pcfetch

        assert "version" in PROJECT["dynamic"]
        assert PYPROJECT["tool"]["hatch"]["version"]["path"] == "pcfetch/__init__.py"
        assert re.fullmatch(r"\d+\.\d+\.\d+", pcfetch.__version__)


class TestDependencies:
    def test_every_import_is_declared(self):
        """Import names equal distribution names for everything used here."""
        declared = _required().union(*_optional().values())
        undeclared = {
            module: files
            for module, files in _third_party_imports().items()
            if module.lower() not in declared
        }
        assert undeclared == {}

    def test_the_scan_sees_the_imports_it_must(self):
        """Guard the guard: lazy imports inside functions are found too."""
        assert {"defusedxml", "playwright", "keyring"} <= set(_third_party_imports())

    def test_keyring_is_an_extra(self):
        """Headless Linux has no keyring backend; requiring it breaks those installs."""
        assert "keyring" not in _required()
        assert "keyring" in _optional()["keyring"]

    def test_the_test_requirements_carry_no_playwright(self):
        """The suite starts no browser, so CI installs no browser toolchain."""
        lines = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()
        names = {_name(line) for line in lines if line.strip() and not line.startswith("#")}
        assert "playwright" not in names
        assert "pytest" in names


class TestTheLicense:
    def test_the_license_is_declared_and_ships(self):
        """MIT, as an SPDX expression, with the text carried in every build."""
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        assert text.startswith("MIT License")
        assert PROJECT["license"] == "MIT"
        assert PROJECT["license-files"] == ["LICENSE"]
