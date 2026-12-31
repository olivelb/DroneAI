"""Regression tests for the short-lived Python audit exception."""

import json
import subprocess
from datetime import date

import pytest

from scripts.ci import audit_python as audit


@pytest.fixture
def report():
    issue = {"id": "CVE-2026-137940", "fix_versions": []}
    return {
        "dependencies": [
            {"name": "pillow", "version": "13.0.0", "vulns": [issue]},
            {"name": "other", "version": "1", "vulns": []},
        ],
        "fixes": [],
    }


def result(report, code=1):
    return subprocess.CompletedProcess(["pip_audit"], code, json.dumps(report).encode())


@pytest.mark.parametrize("day", [date(2026, 12, 31), date(2027, 1, 6)])
def test_only_seven_days_inclusive(report, day, capsys):
    audit.check_audit(result(report), day, audit.ROOT)
    assert "Pillow 13.0.0 CVE-2026-137940 expires 2027-01-07 00:00 UTC" in capsys.readouterr().out


@pytest.mark.parametrize("day", [date(2026, 12, 30), date(2027, 1, 7)])
def test_closed_outside_window(report, day):
    with pytest.raises(ValueError, match="UTC window"):
        audit.check_audit(result(report), day, audit.ROOT)


def test_clean_audit_passes_without_exception_after_expiry(report, tmp_path, capsys):
    report["dependencies"][0].update(version="13.1.0", vulns=[])
    audit.check_audit(result(report, 0), date(2027, 1, 7), tmp_path)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("change", [
    {"name": "another-package"},
    {"version": "13.0.1"},
    {"skip_reason": "unknown package"},
    {"vulns": [{"id": "CVE-2026-137940", "fix_versions": ["13.1.0"]}]},
    {"vulns": [{"id": "another-id", "aliases": ["CVE-2026-137940"], "fix_versions": []}]},
    {"vulns": [{"id": "CVE-2026-137940"}]},
    {"vulns": []},
    {"vulns": None},
])
def test_no_relaxation_of_package_or_advisory(report, change):
    report["dependencies"][0].update(change)
    with pytest.raises((ValueError, KeyError)):
        audit.check_audit(result(report), audit.START, audit.ROOT)


def test_second_issue_blocks(report, capsys):
    report["dependencies"][1]["vulns"].append({"id": "another-id", "fix_versions": []})
    with pytest.raises(ValueError):
        audit.check_audit(result(report), audit.START, audit.ROOT)
    assert "another-id" in capsys.readouterr().err


def test_duplicate_dependency_blocks(report):
    report["dependencies"].append(report["dependencies"][0])
    with pytest.raises(ValueError, match="Duplicate"):
        audit.check_audit(result(report), audit.START, audit.ROOT)


@pytest.mark.parametrize("code", [-9, 0, 2])
def test_inconsistent_exit_blocks(report, code):
    with pytest.raises(ValueError):
        audit.check_audit(result(report, code), audit.START, audit.ROOT)


@pytest.mark.parametrize("source", [b"from PIL import ImageMath", b"import PIL.ImageMath", b"'PIL.ImageMath'"])
def test_tracked_reference_blocks(report, tmp_path, monkeypatch, source):
    (tmp_path / "app.py").write_bytes(source)
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: b"app.py\0")
    with pytest.raises(ValueError, match="ImageMath"):
        audit.check_audit(result(report), audit.START, tmp_path)


@pytest.mark.parametrize("output", [b"", b"{}", b'{"dependencies": [], "fixes": []}', b"invalid"])
def test_failed_or_incomplete_audit_is_not_waived(monkeypatch, output):
    def failed(command, **kwargs):
        assert command[1:5] == ["-m", "pip_audit", "--strict", "--format=json"]
        assert "--ignore-vuln" not in command
        return subprocess.CompletedProcess(command, 1, output)

    monkeypatch.setattr(subprocess, "run", failed)
    assert audit.main() == 1
