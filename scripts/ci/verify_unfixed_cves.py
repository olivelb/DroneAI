"""Reject unwaived HIGH/CRITICAL vulnerabilities without an upstream fix."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

VulnerabilityFinding = tuple[str, str, str]


def _unfixed_findings(report: Any) -> set[VulnerabilityFinding]:
    if not isinstance(report, dict):
        raise ValueError("Trivy report must be a JSON object")
    findings: set[VulnerabilityFinding] = set()
    results = report.get("Results") or []
    if not isinstance(results, list):
        raise ValueError("Trivy report Results must be an array")
    for result in results:
        vulnerabilities = result.get("Vulnerabilities") or [] if isinstance(result, dict) else []
        if not isinstance(vulnerabilities, list):
            raise ValueError("Trivy Vulnerabilities must be an array")
        for vulnerability in vulnerabilities:
            if not isinstance(vulnerability, dict):
                continue
            identifier = vulnerability.get("VulnerabilityID")
            severity = vulnerability.get("Severity")
            fixed_version = vulnerability.get("FixedVersion")
            if (
                isinstance(identifier, str)
                and severity in {"HIGH", "CRITICAL"}
                and not fixed_version
            ):
                package = vulnerability.get("PkgName")
                installed_version = vulnerability.get("InstalledVersion")
                if not isinstance(package, str) or not package.strip():
                    raise ValueError(f"{identifier}: Trivy finding is missing PkgName")
                if not isinstance(installed_version, str) or not installed_version.strip():
                    raise ValueError(
                        f"{identifier}: Trivy finding is missing InstalledVersion"
                    )
                findings.add((identifier, package, installed_version))
    return findings


def validate_waiver_registry(
    waiver_document: Any,
    *,
    today: dt.date,
) -> set[tuple[str, str, str, str]]:
    if not isinstance(waiver_document, dict) or not isinstance(
        waiver_document.get("waivers"), list
    ):
        raise ValueError("Waiver document must contain a waivers array")
    active: set[tuple[str, str, str, str]] = set()
    for index, waiver in enumerate(waiver_document["waivers"]):
        if not isinstance(waiver, dict):
            raise ValueError(f"waivers[{index}] must be an object")
        required = {"id", "image", "package", "installed_version", "owner", "reason", "expires"}
        if set(waiver) != required:
            raise ValueError(f"waivers[{index}] must contain exactly {sorted(required)}")
        if not all(isinstance(waiver[key], str) and waiver[key].strip() for key in required):
            raise ValueError(f"waivers[{index}] fields must be non-empty strings")
        if len(waiver["reason"].strip()) < 10:
            raise ValueError(f"waivers[{index}].reason must explain the acceptance")
        try:
            expires = dt.date.fromisoformat(waiver["expires"])
        except ValueError as error:
            raise ValueError(f"waivers[{index}].expires must be YYYY-MM-DD") from error
        if expires < today:
            raise ValueError(f"waiver {waiver['id']} for {waiver['image']} expired on {expires}")
        key = (waiver["id"], waiver["image"], waiver["package"], waiver["installed_version"])
        if key in active:
            raise ValueError(
                f"duplicate waiver for {waiver['id']} {waiver['package']}@{waiver['installed_version']} and {waiver['image']}"
            )
        active.add(key)
    return active


def expiring_waivers(
    waiver_document: Any,
    *,
    today: dt.date,
    within_days: int,
) -> list[tuple[str, str, str, str, dt.date]]:
    if within_days < 0:
        raise ValueError("within_days must be non-negative")
    validate_waiver_registry(waiver_document, today=today)
    deadline = today + dt.timedelta(days=within_days)
    expiring: list[tuple[str, str, str, str, dt.date]] = []
    for waiver in waiver_document["waivers"]:
        expires = dt.date.fromisoformat(waiver["expires"])
        if today <= expires <= deadline:
            expiring.append(
                (
                    waiver["id"],
                    waiver["image"],
                    waiver["package"],
                    waiver["installed_version"],
                    expires,
                )
            )
    expiring.sort(key=lambda item: (item[4], item[1], item[0]))
    return expiring


def verify_unfixed_cves(
    report: Any,
    waiver_document: Any,
    *,
    image: str,
    today: dt.date,
) -> set[VulnerabilityFinding]:
    active = validate_waiver_registry(waiver_document, today=today)
    findings = _unfixed_findings(report)
    unwaived = sorted(
        f"{identifier} {package}@{version}"
        for identifier, package, version in findings
        if (identifier, image, package, version) not in active
    )
    if unwaived:
        raise ValueError(
            f"{image}: unwaived unfixed HIGH/CRITICAL vulnerabilities: {', '.join(unwaived)}"
        )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--image")
    parser.add_argument("--waivers", type=Path, required=True)
    parser.add_argument("--check-registry", action="store_true")
    parser.add_argument("--today", type=dt.date.fromisoformat, default=dt.datetime.now(dt.UTC).date())
    parser.add_argument("--warn-within-days", type=int, default=0)
    args = parser.parse_args()

    if args.warn_within_days < 0:
        parser.error("--warn-within-days must be non-negative")
    waiver_document = json.loads(args.waivers.read_text(encoding="utf-8"))
    if args.check_registry:
        active = validate_waiver_registry(waiver_document, today=args.today)
        print(f"{args.waivers}: {len(active)} active waiver(s) as of {args.today}")
        if args.warn_within_days > 0:
            prefix = "::warning::" if os.getenv("GITHUB_ACTIONS") == "true" else "WARNING: "
            for identifier, image, package, version, expires in expiring_waivers(
                waiver_document,
                today=args.today,
                within_days=args.warn_within_days,
            ):
                days_left = (expires - args.today).days
                print(
                    f"{prefix}waiver {identifier} for {image} ({package}@{version}) "
                    f"expires on {expires} ({days_left} day(s) remaining)"
                )
        return 0
    if args.report is None or not args.image:
        parser.error("--report and --image are required unless --check-registry is set")

    findings = verify_unfixed_cves(
        json.loads(args.report.read_text(encoding="utf-8")),
        waiver_document,
        image=args.image,
        today=args.today,
    )
    print(f"{args.image}: {len(findings)} unfixed HIGH/CRITICAL finding(s), all waived")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
