"""Exact reviewed API findings; new versions/CVEs cannot inherit a waiver."""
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


def test_new_waivers_only_match_reviewed_api_packages_for_30_calendar_days():
    entries = json.loads((ROOT / "security/unfixed-cve-waivers.json").read_text())["waivers"]
    scoped = {"waivers": entries}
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


def test_sqlite_fts5_version_guard():
    verify_api_runtime.require_safe_fts5((3, 55, 0), True, "Python")
    verify_api_runtime.require_safe_fts5((3, 50, 4), False, "Rasterio")
    with pytest.raises(RuntimeError, match="FTS5"):
        verify_api_runtime.require_safe_fts5((3, 54, 9), True, "Rasterio")


def test_sqlite_package_must_match_reviewed_build(monkeypatch):
    monkeypatch.setattr(verify_api_runtime.subprocess, "check_output", lambda *args, **kwargs: "3.55.0-2")
    with pytest.raises(RuntimeError, match="Unqualified SQLite package"):
        verify_api_runtime.verify_sqlite()
