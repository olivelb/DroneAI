"""Exercise the API-only OpenVEX partition without depending on a live Trivy DB."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from scripts.ci import verify_api_vex as vex
from scripts.ci.verify_unfixed_cves import verify_unfixed_cves

ROOT = Path(__file__).resolve().parents[1]
TARGET = "droneai-api:ci"


@pytest.fixture
def reports():
    policy = json.loads(vex.POLICY.read_text())
    fixture = ROOT / "tests/fixtures/api_runtime_findings_20261219.json"
    findings = json.loads(fixture.read_text())["Results"][0]["Vulnerabilities"]
    for f in findings:
        if f["PkgName"] in {"libexpat1", "libsqlite3-0"}:
            f["InstalledVersion"] += "+droneai1"
    registry = json.loads((ROOT / "security/unfixed-cve-waivers.json").read_text())
    findings.extend({"VulnerabilityID": w["id"], "PkgName": w["package"],
                     "InstalledVersion": w["installed_version"], "Severity": "HIGH"}
                    for w in registry["waivers"])
    for f in findings:
        f["PkgIdentifier"] = {"PURL": vex.purl(f["PkgName"], f["InstalledVersion"])}
    packages = [{"Name": n, "Identifier": {"PURL": vex.purl(n, version)}}
                for n, (version, _) in vex.REVIEWED.items()]
    raw = {"ArtifactName": TARGET, "ArtifactType": "container_image",
           "Metadata": {"ImageID": "sha256:" + "a" * 64, "ImageConfig": {"architecture": "amd64"},
                        "OS": {"Family": "debian", "Name": "13.8"}},
           "Results": [{"Type": "debian", "Class": "os-pkgs", "Packages": packages,
                        "Vulnerabilities": findings}]}
    filtered = copy.deepcopy(raw)
    result = filtered["Results"][0]
    changes = result["ExperimentalModifiedFindings"] = []
    for f in result["Vulnerabilities"][:22]:
        changes.append({"Finding": f, "Type": "vulnerability", "Source": "/policy/api.openvex.json",
                        "Status": "fixed" if f["PkgName"] in vex.FIXED else "not_affected"})
    result["Vulnerabilities"] = result["Vulnerabilities"][22:]
    runtime = json.loads((ROOT / "tests/fixtures/api_native_vex.json").read_text())
    return raw, filtered, runtime, policy, TARGET


def test_january_expiry_only_applies_to_three_residual_findings(reports):
    vex.reconcile(*reports)
    raw, filtered = reports[:2]
    registry = json.loads((ROOT / "security/unfixed-cve-waivers.json").read_text())
    options = {"image": "drone-dashboard-api", "today": dt.date(2027, 1, 20)}
    with pytest.raises(ValueError, match="unwaived"):
        verify_unfixed_cves(raw, registry, **options)
    assert len(verify_unfixed_cves(filtered, registry, **options)) == 3
    with pytest.raises(ValueError, match="expired"):
        verify_unfixed_cves(filtered, registry, image=options["image"], today=dt.date(2027, 1, 30))


@pytest.mark.parametrize("mutation", ["version", "duplicate", "missing", "status", "component", "id", "reason"])
def test_reject_changed_vex_claims(reports, mutation):
    statements = reports[3]["statements"]
    claim = statements[0]
    if mutation == "version":
        claim["products"][0]["@id"] = "pkg:deb/debian/dpkg"
    elif mutation == "duplicate":
        statements.append(claim)
    elif mutation == "missing":
        statements.pop()
    elif mutation == "status":
        claim["status"] = "fixed"
    elif mutation == "component":
        claim["products"].append({"@id": "pkg:deb/debian/libc6"})
    elif mutation == "id":
        claim["vulnerability"]["name"] = "CVE-2026-146838"
    else:
        claim["impact_statement"] = ""
    with pytest.raises(ValueError):
        vex.reconcile(*reports)


@pytest.mark.parametrize("mutation", ["id", "target", "package", "fix", "severity", "omitted", "extra",
                                     "forged", "changed", "pre-filtered", "new", "source", "old"])
def test_reject_inconsistent_reports(reports, mutation):
    raw, filtered = reports[:2]
    result = filtered["Results"][0]
    changes = result["ExperimentalModifiedFindings"]
    if mutation == "id":
        filtered["Metadata"]["ImageID"] = "sha256:" + "b" * 64
    elif mutation == "target":
        raw["ArtifactName"] = "other-api"
    elif mutation == "package":
        result["Packages"].pop()
    elif mutation == "fix":
        raw["Results"][0]["Vulnerabilities"][0]["FixedVersion"] = "9"
    elif mutation == "severity":
        changes[0]["Finding"]["Severity"] = "CRITICAL"
    elif mutation == "omitted":
        result["Vulnerabilities"].pop()
    elif mutation == "extra":
        changes.append(changes[0])
    elif mutation == "forged":
        changes.append(dict(changes[0], Finding=result["Vulnerabilities"].pop()))
    elif mutation == "changed":
        result["Vulnerabilities"][0]["Severity"] = "LOW"
    elif mutation == "pre-filtered":
        raw["Results"][0]["ExperimentalModifiedFindings"] = changes
    elif mutation == "new":
        raw["Results"][0]["Vulnerabilities"].append(dict(changes[0]["Finding"], VulnerabilityID="CVE-2026-99999"))
    elif mutation == "source":
        changes[0]["Source"] = "other.json"
    else:
        for change in changes:
            if change["Finding"]["PkgName"] == "libexpat1":
                change["Finding"]["InstalledVersion"] = "2.11.0-2"
    with pytest.raises(ValueError):
        vex.reconcile(*reports)


@pytest.mark.parametrize(("section", "field", "bad"), [
    ("components", "absent_packages", []), ("components", "absent_executables", ["infocmp"]),
    ("components", "libmount_absent", False), ("expat", "system_binding", False),
    ("sqlite", "package", "3.55.0-1"), ("acl", "fd_and_nofollow", False),
    ("sqlite", "pyproj", [{"fts5": True, "session": False}]), ("library_sha256", "sqlite", "0" * 64),
])
def test_reject_missing_native_proofs(reports, section, field, bad):
    reports[2][section][field] = bad
    with pytest.raises(ValueError):
        vex.reconcile(*reports)


def test_api_ci_uses_same_verifier_and_retains_independent_raw_gate():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    step = workflow.split("- name: Verify API OpenVEX", 1)[1].split("- name:", 1)[0]
    assert "matrix.artifact == 'dashboard-api'" in step
    assert "bash scripts/ci/check_api_vex.sh" in step
    assert "scripts.ci.verify_unfixed_cves" in step
    assert "--report supply-chain/dashboard-api.vex.trivy.json" in step
    gate = workflow.split("- name: Reject fixed HIGH and CRITICAL image vulnerabilities", 1)[1].split("- name:", 1)[0]
    assert "--ignore-unfixed" in gate and "--exit-code 1" in gate and "--vex" not in gate
