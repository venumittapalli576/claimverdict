"""Tests for configuration loading: the no_secrets gate and the `required` list."""

import sys

import pytest
from typer.testing import CliRunner

from claimverdict.cli import app
from claimverdict.config import load_config


def test_autodetect_gates_no_secrets(tmp_path):
    config, source = load_config(tmp_path)
    assert source is None
    assert config.checks["no_secrets"] is True
    assert "no_secrets" in config.required


def test_yaml_config_gates_no_secrets_even_when_not_listed(tmp_path):
    (tmp_path / ".claimverdict.yaml").write_text(
        "commands:\n  tests: 'true'\nrequired:\n  - tests\n", encoding="utf-8"
    )
    config, _ = load_config(tmp_path)
    assert config.required == ["tests", "no_secrets"]


def test_disabling_no_secrets_removes_the_gate(tmp_path):
    (tmp_path / ".claimverdict.yaml").write_text(
        "checks:\n  no_secrets: false\n", encoding="utf-8"
    )
    config, _ = load_config(tmp_path)
    assert config.checks["no_secrets"] is False
    assert "no_secrets" not in config.required


def test_no_secrets_not_double_listed(tmp_path):
    (tmp_path / ".claimverdict.yaml").write_text(
        "checks:\n  no_secrets: true\nrequired:\n  - no_secrets\n", encoding="utf-8"
    )
    config, _ = load_config(tmp_path)
    assert config.required.count("no_secrets") == 1


def test_legacy_veridict_config_is_still_read(tmp_path):
    (tmp_path / ".veridict.yaml").write_text("commands:\n  tests: 'true'\n", encoding="utf-8")
    config, source = load_config(tmp_path)
    assert source is not None and source.name == ".veridict.yaml"
    assert config.commands["tests"] == "true"


def test_new_config_name_wins_over_legacy(tmp_path):
    (tmp_path / ".veridict.yaml").write_text("commands:\n  tests: 'old'\n", encoding="utf-8")
    (tmp_path / ".claimverdict.yaml").write_text("commands:\n  tests: 'new'\n", encoding="utf-8")
    config, source = load_config(tmp_path)
    assert source.name == ".claimverdict.yaml"
    assert config.commands["tests"] == "new"


@pytest.mark.parametrize(
    "value, required, unmet",
    [
        ("tests", ["tests"], []),
        ("' tests ,   lint '", ["tests", "lint"], []),
        ("'tests,'", ["tests"], []),
        ("'tests, no_new_todos'", ["tests"], []),
        ("'tests, tsets'", ["tests"], ["tsets"]),
        ("''", [], []),
    ],
    ids=["one-word", "two-words", "trailing-comma", "switched-off", "unknown", "empty"],
)
def test_required_written_on_one_line(tmp_path, value, required, unmet):
    (tmp_path / ".claimverdict.yaml").write_text(
        "commands:\n  tests: 'true'\n  lint: 'true'\n"
        f"checks:\n  no_secrets: false\nrequired: {value}\n",
        encoding="utf-8",
    )
    config, _ = load_config(tmp_path)
    assert config.required == required
    assert config.unmet_required == unmet


@pytest.mark.parametrize("flags", [[], ["--strict"]], ids=["plain", "strict"])
def test_failing_tests_required_on_one_line_fail_the_run(tmp_path, flags):
    command = f'"{sys.executable}" -c "raise SystemExit(3)"'
    (tmp_path / ".claimverdict.yaml").write_text(
        # The scanner is off: without git it is skipped, which alone fails --strict.
        f"commands:\n  tests: '{command}'\nchecks:\n  no_secrets: false\nrequired: tests\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["run", "--path", str(tmp_path), "--json", *flags])
    assert result.exit_code == 1
