"""Exact reviewed API findings; new versions/CVEs cannot inherit a waiver."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from scripts.ci import verify_api_runtime
from scripts.ci.verify_unfixed_cves import verify_unfixed_cves

ROOT = Path(__file__).resolve().parents[1]

# Additional Trivy findings relative to the original December 19 fixture.
REVIEWED_20261231 = {
    ("CVE-2026-146838", "libc6", "2.41-12+deb13u6"),
    ("CVE-2026-146838", "libc-bin", "2.41-12+deb13u6"),
    ("CVE-2026-159452", "libsqlite3-0", "3.55.0-1+droneai1"),
}


def test_api_dispositions_are_complete_and_expire():
    report = json.loads((ROOT / "tests/fixtures/api_runtime_findings_20261219.json").read_text())
    waivers = json.loads((ROOT / "security/unfixed-cve-waivers.json").read_text())
    # Replay the historical findings against the new, exact Debian revisions.
    for finding in report["Results"][0]["Vulnerabilities"]:
        if finding["PkgName"] in {"libexpat1", "libsqlite3-0"}:
            finding["InstalledVersion"] += "+droneai1"
    report["Results"].append({"Vulnerabilities": [
        {"VulnerabilityID": cve, "PkgName": package, "InstalledVersion": version, "Severity": "HIGH"}
        for cve, package, version in REVIEWED_20261231
    ]})
    arguments = {"image": "drone-dashboard-api", "today": dt.date(2026, 12, 31)}
    assert len(verify_unfixed_cves(report, waivers, **arguments)) == 25
    for index in range(len(waivers["waivers"])):
        missing = copy.deepcopy(waivers)
        missing["waivers"].pop(index)
        with pytest.raises(ValueError, match="unwaived"):
            verify_unfixed_cves(report, missing, **arguments)
    changed = copy.deepcopy(report)
    changed["Results"][0]["Vulnerabilities"][0]["InstalledVersion"] += "+unreviewed"
    with pytest.raises(ValueError, match="unwaived"):
        verify_unfixed_cves(changed, waivers, **arguments)
    with pytest.raises(ValueError, match="expired"):
        verify_unfixed_cves(report, waivers, image=arguments["image"], today=dt.date(2027, 1, 20))
    with pytest.raises(ValueError, match="unwaived"):
        verify_unfixed_cves(report, waivers, image="drone-ia", today=arguments["today"])


def test_new_waivers_only_match_reviewed_api_packages_for_30_calendar_days():
    entries = json.loads((ROOT / "security/unfixed-cve-waivers.json").read_text())["waivers"]
    cves = {finding[0] for finding in REVIEWED_20261231}
    scoped = {"waivers": [w for w in entries if w["id"] in cves]}
    assert {(w["id"], w["package"], w["installed_version"]) for w in scoped["waivers"]} == REVIEWED_20261231
    first_day = dt.date(2026, 12, 31)
    last_day = first_day + dt.timedelta(days=29)  # Registry expiry is inclusive (UTC).
    for entry in scoped["waivers"]:
        assert entry["expires"] == last_day.isoformat()
        assert entry["image"] == "drone-dashboard-api"
        finding = {"VulnerabilityID": entry["id"], "PkgName": entry["package"],
                   "InstalledVersion": entry["installed_version"], "Severity": "HIGH"}
        report = {"Results": [{"Vulnerabilities": [finding]}]}
        assert verify_unfixed_cves(report, scoped, image=entry["image"], today=last_day)
        with pytest.raises(ValueError, match="expired"):
            verify_unfixed_cves(report, scoped, image=entry["image"], today=last_day + dt.timedelta(days=1))
        for key in ("PkgName", "InstalledVersion", "VulnerabilityID"):
            other = {"Results": [{"Vulnerabilities": [dict(finding, **{key: "unreviewed"})]}]}
            with pytest.raises(ValueError, match="unwaived"):
                verify_unfixed_cves(other, scoped, image=entry["image"], today=first_day)
        with pytest.raises(ValueError, match="unwaived"):
            verify_unfixed_cves(report, scoped, image="drone-ia", today=first_day)


def test_backports_cannot_authorize_previous_packages_or_extend_expiry():
    registry = json.loads((ROOT / "security/unfixed-cve-waivers.json").read_text())
    entries = [w for w in registry["waivers"] if w["package"] in {"libexpat1", "libsqlite3-0"}]
    assert len(entries) == 12
    for entry in entries:
        assert entry["expires"] == ("2027-01-29" if entry["id"] == "CVE-2026-159452" else "2027-01-19")
        old = {"VulnerabilityID": entry["id"], "PkgName": entry["package"], "Severity": "HIGH",
               "InstalledVersion": entry["installed_version"].removesuffix("+droneai1")}
        with pytest.raises(ValueError, match="unwaived"):
            verify_unfixed_cves({"Results": [{"Vulnerabilities": [old]}]}, registry,
                                image="drone-dashboard-api", today=dt.date(2026, 12, 31))


def test_sqlite_fts5_version_guard():
    verify_api_runtime.require_safe_fts5((3, 55, 0), True, "Python")
    verify_api_runtime.require_safe_fts5((3, 50, 4), False, "Rasterio")
    with pytest.raises(RuntimeError, match="FTS5"):
        verify_api_runtime.require_safe_fts5((3, 54, 9), True, "Rasterio")


def test_sqlite_package_must_match_reviewed_build(monkeypatch):
    monkeypatch.setattr(verify_api_runtime.subprocess, "check_output", lambda *args, **kwargs: "3.55.0-2")
    with pytest.raises(RuntimeError, match="Unqualified SQLite package"):
        verify_api_runtime.verify_sqlite()
