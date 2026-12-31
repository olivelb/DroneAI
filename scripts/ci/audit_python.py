"""Run pip-audit strictly, with one time-limited Pillow disposition."""

import json
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CVE = "CVE-2026-137940"
START = date(2026, 12, 31)
END = date(2027, 1, 7)  # Exclusive, seven calendar days in UTC.


def check_sources(root: Path) -> None:
    """Reject even literal references to ImageMath in tracked Python sources."""
    listing = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "*.py", "*.pyi", "*.ipynb"], cwd=root
    ).decode()
    paths = set(listing.split("\0")) - {"", "scripts/ci/audit_python.py", "tests/test_audit_python.py"}
    if not paths:
        raise ValueError("No tracked Python sources to check")
    for path in paths:
        if b"imagemath" in (root / path).read_bytes().lower():
            raise ValueError(f"ImageMath reference in {path} invalidates the Pillow exception")


def findings(report: dict) -> list[tuple[str, str, str, list[str]]]:
    packages = report["dependencies"]
    if not isinstance(packages, list) or not packages or report["fixes"] != []:
        raise ValueError("Expected a non-empty audit without automatic fixes")
    seen = set()
    issues = []
    for package in packages:
        if "skip_reason" in package:
            raise ValueError("Skipped dependency in strict audit")
        name, version, vulns = package["name"], package["version"], package["vulns"]
        if not all(isinstance(s, str) and s for s in (name, version)) or not isinstance(vulns, list):
            raise ValueError("Invalid pip-audit dependency")
        if name in seen:
            raise ValueError(f"Duplicate dependency {name}")
        seen.add(name)
        for vuln in vulns:
            issues.append((name, version, vuln["id"], vuln["fix_versions"]))
    return issues


def check_audit(result: subprocess.CompletedProcess, today: date, root: Path) -> None:
    issues = findings(json.loads(result.stdout))
    if result.returncode == 0 and not issues:
        return
    for name, version, advisory, fixes in issues:
        print(f"{name} {version} {advisory} fix_versions={fixes}", file=sys.stderr)
    if result.returncode != 1 or issues != [("pillow", "13.0.0", CVE, [])]:
        raise ValueError(f"Strict pip-audit failed (exit {result.returncode}). Review the full audit.")
    if not START <= today < END:
        raise ValueError(f"Pillow exception outside its UTC window [{START}, {END})")
    check_sources(root)
    print(f"::warning::Temporary exception for Pillow 13.0.0 {CVE} expires {END} 00:00 UTC")


def main() -> int:
    # Fetch current advisories so a newly listed fix ends the exception immediately.
    with tempfile.TemporaryDirectory() as cache:
        result = subprocess.run(
            [sys.executable, "-m", "pip_audit", "--strict", "--format=json", "--cache-dir", cache],
            stdout=subprocess.PIPE,
            check=False,
        )
    try:
        check_audit(result, datetime.now(UTC).date(), ROOT)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Python audit rejected: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
