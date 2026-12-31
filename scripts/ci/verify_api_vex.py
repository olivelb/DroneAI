"""Reconcile the two Trivy reports for the qualified Debian API image only."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from urllib.parse import quote

from scripts.ci.verify_api_runtime import LIBRARY_SHA256

POLICY = Path("security/api.openvex.json")
# Bind each advisory to a particular proof. A new CVE cannot inherit an
# existing package's clearance just by adding a statement to the VEX file.
FIXED = {
    "libacl1": ("2.4.0-1", (54369,)),
    "libexpat1": ("2.11.0-2+droneai1", (113351, 115506, 117610, 118370, 137992)),
    "libsqlite3-0": ("3.55.0-1+droneai1", (119373, 119374, 119379, 119586, 154739, 154740)),
}
ABSENT = {
    "dpkg": ("1.22.22", (91094,)),
    **dict.fromkeys(("libncursesw6", "libtinfo6", "ncurses-base"), ("6.5+20250216-2", (69720,))),
    **dict.fromkeys(("libsystemd0", "libudev1"), ("257.13-1~deb13u1", (16742,))),
    "libuuid1": ("2.41.5-0+deb13u1", (76642, 78408, 78409, 78410)),
}
REVIEWED = FIXED | ABSENT
Key = tuple[str, str, str, str]


def require(ok: bool, detail: str) -> None:
    if not ok:
        raise ValueError(detail)


def purl(package: str, version: str) -> str:
    arch = "all" if package == "ncurses-base" else "amd64"
    return f"pkg:deb/debian/{package}@{quote(version, safe='')}?arch={arch}&distro=debian-13.8"


def validate_policy(document: dict) -> dict[Key, str]:
    require(document["@context"] == "https://openvex.dev/ns/v0.2.0", "Invalid OpenVEX context")
    expected = {}
    for package, (version, numbers) in REVIEWED.items():
        for number in numbers:
            cve = f"CVE-{2025 if number == 69720 else 2026}-{number}"
            expected[cve, purl(package, version)] = (package, version)
    claims = {}
    for statement in document["statements"]:
        vulnerability = statement["vulnerability"]
        cve = vulnerability["name"]
        require(vulnerability == {"name": cve, "@id": "https://www.cve.org/CVERecord?id=" + cve},
                "Inconsistent CVE identifier")
        products = statement["products"]
        require(len(products) == 1 and set(products[0]) == {"@id"}, "Expected one exact API product")
        product = products[0]["@id"]
        require((cve, product) in expected, f"Unreviewed claim: {cve} {product}")
        package, version = expected[cve, product]
        key = cve, package, version, product
        require(key not in claims, f"Duplicate claim: {cve} {package}")
        status = "fixed" if package in FIXED else "not_affected"
        require(statement["status"] == status, f"Invalid disposition for {key}")
        note = statement.get("status_notes" if status == "fixed" else "impact_statement")
        require(isinstance(note, str) and bool(note.strip()), f"Missing evidence for {key}")
        if status == "not_affected":
            require(statement.get("justification") == "vulnerable_code_not_present", "Invalid absence claim")
        claims[key] = status
    require(len(claims) == len(expected), "Incomplete API VEX policy")
    return claims


def check_runtime(runtime: dict) -> None:
    require(runtime["library_sha256"] == LIBRARY_SHA256, "Unreviewed library fingerprints")
    xml, sql, acl = runtime["expat"], runtime["sqlite"], runtime["acl"]
    require(xml["package"] == FIXED["libexpat1"][0] and sql["package"] == FIXED["libsqlite3-0"][0]
            and acl["packages"]["libacl1"] == FIXED["libacl1"][0], "Runtime package mismatch")
    for section, tests in (
        (xml, ("system_binding", "xml_roundtrip", "dtd_rejected")),
        (sql, ("system_binding", "fts5_roundtrip", "geopackage_roundtrip")),
        (acl, ("fd_and_nofollow", "cp_sed_tar_roundtrip")),
    ):
        require(all(section[test] is True for test in tests), f"Missing native evidence: {tests}")
    for owner in ("pyproj", "rasterio"):
        copies = sql[owner]
        require(len(copies) == 1 and copies[0]["fts5"] is False and copies[0]["session"] is False,
                f"Unexpected SQLite features in {owner}")
    absent = runtime["components"]
    require({"ncurses-bin", "systemd-homed", "systemd", "mount", "util-linux", "libmount1", "dpkg-dev"}
            <= set(absent["absent_packages"]), "Incomplete absent-package checks")
    require({"infocmp", "systemd-homed", "homectl", "mount", "umount", "nsenter", "dpkg-source"}
            <= set(absent["absent_executables"]) and absent["libmount_absent"] is True,
            "Incomplete absent-component checks")


def finding_key(finding: dict) -> Key:
    return (finding["VulnerabilityID"], finding["PkgName"], finding["InstalledVersion"],
            finding["PkgIdentifier"]["PURL"])


def check_report(report: dict, target: str) -> str:
    meta = report["Metadata"]
    require(report["ArtifactType"] == "container_image" and report["ArtifactName"] == target,
            "Unexpected Trivy target")
    require(meta["OS"]["Family"] == "debian" and meta["OS"]["Name"] == "13.8"
            and meta["ImageConfig"]["architecture"] == "amd64", "Unreviewed API platform")
    require(bool(re.fullmatch(r"sha256:[a-f0-9]{64}", meta["ImageID"])), "Invalid Trivy image ID")
    operating_system = [r for r in report["Results"] if r["Class"] == "os-pkgs" and r["Type"] == "debian"]
    require(len(operating_system) == 1, "Missing Debian package inventory")
    installed = Counter(p["Identifier"]["PURL"] for p in operating_system[0]["Packages"]
                        if p["Name"] in REVIEWED)
    require(installed == Counter(purl(name, v) for name, (v, _) in REVIEWED.items()),
            "Changed API package inventory")
    return meta["ImageID"]


def reconcile(raw: dict, filtered: dict, runtime: dict, policy: dict, target: str) -> None:
    claims = validate_policy(policy)
    check_runtime(runtime)
    require(check_report(raw, target) == check_report(filtered, target), "Trivy image mismatch")
    expected = {}
    for result in raw["Results"]:
        require(not result.get("ExperimentalModifiedFindings"), "Raw report already filtered")
        for finding in result.get("Vulnerabilities", []):
            key = finding_key(finding)
            require(not finding.get("FixedVersion"), f"Fixable vulnerability: {key}")
            require(key not in expected, f"Duplicate raw finding: {key}")
            expected[key] = finding
    # Require an exact partition. Never authorize a missing finding, a changed
    # severity, an unexpected suppression or a claim against another package.
    suppressed = Counter()
    for result in filtered["Results"]:
        for change in result.get("ExperimentalModifiedFindings", []):
            finding = change["Finding"]
            key = finding_key(finding)
            require(result["Type"] == "debian" and change["Type"] == "vulnerability"
                    and change["Source"] == "/policy/api.openvex.json"
                    and key in claims and change["Status"] == claims[key]
                    and finding["Severity"] == "HIGH" and expected.pop(key, None) == finding,
                    f"Unproven VEX suppression: {key}")
            suppressed[change["Status"]] += 1
        for finding in result.get("Vulnerabilities", []):
            key = finding_key(finding)
            require(key not in claims and expected.pop(key, None) == finding, f"Unexpected finding: {key}")
    require(not expected, f"Unaccounted raw findings: {list(expected)}")
    print(f"API OpenVEX verified on {target}: {dict(suppressed)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--filtered", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    args = parser.parse_args()
    reconcile(json.loads(args.raw.read_text()), json.loads(args.filtered.read_text()),
              json.loads(args.runtime.read_text()), json.loads(POLICY.read_text()), args.target)


if __name__ == "__main__":
    main()
