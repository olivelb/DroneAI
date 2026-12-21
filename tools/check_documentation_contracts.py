"""Keep normative documentation synchronized with executable contracts."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.ci.cuda_change_scope import BUILD_PREFIXES
from scripts.ci.select_ci_jobs import SCOPES
from shared.facade_process import FACADE_DRONEGS_PROFILE_ID, FACADE_PROCESS_PROFILE_ID
from shared.quality_profiles import DEFAULT_QUALITY_PROFILE_ID, QUALITY_PROFILES
from shared.stage_contracts import (
    DEFAULT_STAGE_RESOURCE_CLASSES,
    NON_BLOCKING_STAGES,
    RESOURCE_CLASSES,
    STAGE_ARTIFACT_KINDS,
    STAGE_DAG_VERSION,
    STAGE_DEPENDENCIES,
    STAGE_ORDER,
)

MAX_SUMMARY_LINES = 200
RETIRED_AUDIT_LABELS = ("fable 6.3",)
CANONICAL_AUDIT_DOCS = (
    "docs/PRODUCTION_READINESS.md",
    "docs/SUMMARY.md",
    "docs/audits/2026-12-20-audit-remediation.md",
    "docs/llm/index.json",
    "docs/llm/context.json",
)


@dataclass(frozen=True)
class DocumentationContractIssue:
    document: Path
    message: str


def _require(
    issues: list[DocumentationContractIssue],
    relative_path: str,
    tokens: tuple[str, ...],
) -> None:
    document = ROOT / relative_path
    content = document.read_text(encoding="utf-8")
    for token in tokens:
        if token not in content:
            issues.append(
                DocumentationContractIssue(
                    document=document,
                    message=f"missing source-contract token {token!r}",
                )
            )


def _reject(
    issues: list[DocumentationContractIssue],
    relative_path: str,
    phrases: tuple[str, ...],
) -> None:
    document = ROOT / relative_path
    content = document.read_text(encoding="utf-8")
    for phrase in phrases:
        if phrase in content:
            issues.append(
                DocumentationContractIssue(
                    document=document,
                    message=f"contains retired normative phrase {phrase!r}",
                )
            )


def _reject_case_insensitive(
    issues: list[DocumentationContractIssue],
    relative_path: str,
    phrases: tuple[str, ...],
) -> None:
    document = ROOT / relative_path
    lowered = document.read_text(encoding="utf-8").lower()
    for phrase in phrases:
        if phrase in lowered:
            issues.append(
                DocumentationContractIssue(
                    document=document,
                    message=f"contains retired label {phrase!r}",
                )
            )


def _load_json_object(
    issues: list[DocumentationContractIssue],
    relative_path: str,
) -> dict[str, Any] | None:
    document = ROOT / relative_path
    if not document.is_file():
        issues.append(DocumentationContractIssue(document=document, message="file is missing"))
        return None
    try:
        payload = json.loads(document.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        issues.append(DocumentationContractIssue(document=document, message=f"invalid JSON: {exc}"))
        return None
    if not isinstance(payload, dict):
        issues.append(DocumentationContractIssue(document=document, message="expected JSON object"))
        return None
    return payload


def _expect_equal(
    issues: list[DocumentationContractIssue],
    document: Path,
    field: str,
    actual: Any,
    expected: Any,
) -> None:
    if actual != expected:
        issues.append(
            DocumentationContractIssue(
                document=document,
                message=f"{field} out of sync: {actual!r} != {expected!r}",
            )
        )


def _check_paths_exist(
    issues: list[DocumentationContractIssue],
    document: Path,
    paths: list[str],
) -> None:
    for rel_path in paths:
        if not (ROOT / rel_path).is_file():
            issues.append(
                DocumentationContractIssue(
                    document=document,
                    message=f"references missing file {rel_path!r}",
                )
            )


def _validate_human_summary(issues: list[DocumentationContractIssue]) -> None:
    summary = ROOT / "docs/SUMMARY.md"
    if not summary.is_file():
        issues.append(DocumentationContractIssue(document=summary, message="file is missing"))
        return
    content = summary.read_text(encoding="utf-8")
    line_count = len(content.splitlines())
    if line_count > MAX_SUMMARY_LINES:
        issues.append(
            DocumentationContractIssue(
                document=summary,
                message=f"exceeds {MAX_SUMMARY_LINES} lines ({line_count})",
            )
        )
    _require(issues, "docs/SUMMARY.md", ("llm/index.json", "llm/context.json"))


def _validate_llm_index(
    issues: list[DocumentationContractIssue],
    platform_version: str,
    required_checks: Any,
) -> None:
    path = "docs/llm/index.json"
    doc = ROOT / path
    data = _load_json_object(issues, path)
    if data is None:
        return
    _expect_equal(issues, doc, "platform_version", data.get("platform_version"), platform_version)
    _expect_equal(issues, doc, "required_checks", data.get("required_checks"), required_checks)
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    _expect_equal(issues, doc, "project.runtime_dag_version", project.get("runtime_dag_version"), STAGE_DAG_VERSION)
    _expect_equal(issues, doc, "project.stage_order", project.get("stage_order"), list(STAGE_ORDER))
    _expect_equal(issues, doc, "project.non_blocking_stages", project.get("non_blocking_stages"), sorted(NON_BLOCKING_STAGES))
    _expect_equal(issues, doc, "project.default_quality_profile", project.get("default_quality_profile"), DEFAULT_QUALITY_PROFILE_ID)
    _expect_equal(issues, doc, "project.quality_profiles", project.get("quality_profiles"), [p.profile_id for p in QUALITY_PROFILES])
    _expect_equal(
        issues,
        doc,
        "project.facade_profiles",
        project.get("facade_profiles"),
        {"process": FACADE_PROCESS_PROFILE_ID, "dronegs": FACADE_DRONEGS_PROFILE_ID},
    )
    key_docs = data.get("key_docs") if isinstance(data.get("key_docs"), dict) else {}
    referenced = [
        p
        for p in (
            data.get("human_summary"),
            data.get("full_context"),
            data.get("doc_policy"),
            *key_docs.values(),
        )
        if isinstance(p, str)
    ]
    _check_paths_exist(issues, doc, referenced)


def _validate_llm_context(
    issues: list[DocumentationContractIssue],
    platform_version: str,
    required_checks: Any,
) -> None:
    path = "docs/llm/context.json"
    doc = ROOT / path
    data = _load_json_object(issues, path)
    if data is None:
        return
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    _expect_equal(issues, doc, "meta.platform_version", meta.get("platform_version"), platform_version)
    contracts = data.get("contracts") if isinstance(data.get("contracts"), dict) else {}
    dag = contracts.get("stage_dag") if isinstance(contracts.get("stage_dag"), dict) else {}
    _expect_equal(issues, doc, "contracts.stage_dag.version", dag.get("version"), STAGE_DAG_VERSION)
    _expect_equal(issues, doc, "contracts.stage_dag.stage_order", dag.get("stage_order"), list(STAGE_ORDER))
    _expect_equal(issues, doc, "contracts.stage_dag.non_blocking_stages", dag.get("non_blocking_stages"), sorted(NON_BLOCKING_STAGES))
    _expect_equal(issues, doc, "contracts.stage_dag.dependencies", dag.get("dependencies"), {k: list(v) for k, v in STAGE_DEPENDENCIES.items()})
    _expect_equal(issues, doc, "contracts.stage_dag.artifact_kinds", dag.get("artifact_kinds"), dict(STAGE_ARTIFACT_KINDS))
    _expect_equal(issues, doc, "contracts.stage_dag.default_resource_classes", dag.get("default_resource_classes"), dict(DEFAULT_STAGE_RESOURCE_CLASSES))
    _expect_equal(issues, doc, "contracts.stage_dag.resource_classes", dag.get("resource_classes"), dict(RESOURCE_CLASSES))
    profiles = contracts.get("quality_profiles") if isinstance(contracts.get("quality_profiles"), dict) else {}
    _expect_equal(issues, doc, "contracts.quality_profiles.default_profile_id", profiles.get("default_profile_id"), DEFAULT_QUALITY_PROFILE_ID)
    profile_entries = profiles.get("profiles") if isinstance(profiles.get("profiles"), list) else []
    _expect_equal(
        issues,
        doc,
        "contracts.quality_profiles.profiles",
        [e.get("profile_id") for e in profile_entries if isinstance(e, dict)],
        [p.profile_id for p in QUALITY_PROFILES],
    )
    _expect_equal(issues, doc, "contracts.quality_profiles.facade_process_profile_id", profiles.get("facade_process_profile_id"), FACADE_PROCESS_PROFILE_ID)
    _expect_equal(issues, doc, "contracts.quality_profiles.facade_dronegs_profile_id", profiles.get("facade_dronegs_profile_id"), FACADE_DRONEGS_PROFILE_ID)
    ci = data.get("ci_and_quality_gates") if isinstance(data.get("ci_and_quality_gates"), dict) else {}
    _expect_equal(issues, doc, "ci_and_quality_gates.required_checks", ci.get("required_checks"), required_checks)
    _expect_equal(issues, doc, "ci_and_quality_gates.scopes", ci.get("scopes"), list(SCOPES))
    _expect_equal(issues, doc, "ci_and_quality_gates.cuda_build_prefixes", ci.get("cuda_build_prefixes"), list(BUILD_PREFIXES))
    catalog = data.get("doc_catalog") if isinstance(data.get("doc_catalog"), list) else []
    _check_paths_exist(
        issues,
        doc,
        [e["path"] for e in catalog if isinstance(e, dict) and isinstance(e.get("path"), str)],
    )


def _validate_llm_docs(issues: list[DocumentationContractIssue]) -> None:
    platform_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    required_checks = json.loads((ROOT / ".github/required-checks.json").read_text(encoding="utf-8"))
    _validate_human_summary(issues)
    _validate_llm_index(issues, platform_version, required_checks)
    _validate_llm_context(issues, platform_version, required_checks)
    for rel_path in CANONICAL_AUDIT_DOCS:
        if (ROOT / rel_path).is_file():
            _reject_case_insensitive(issues, rel_path, RETIRED_AUDIT_LABELS)


def find_documentation_contract_issues() -> tuple[DocumentationContractIssue, ...]:
    issues: list[DocumentationContractIssue] = []
    stage_tokens = (
        f"runtime v{STAGE_DAG_VERSION}",
        *(f"`{stage}`" for stage in STAGE_ORDER),
        *(f"`{resource_class}`" for resource_class in RESOURCE_CLASSES),
        *(f"`{stage}`" for stage in NON_BLOCKING_STAGES),
    )
    _require(issues, "docs/contracts/versioned-stage-dag-v1.md", stage_tokens)

    profile_tokens = tuple(f"`{profile.profile_id}`" for profile in QUALITY_PROFILES)
    _require(
        issues,
        "docs/contracts/quality-profiles-v3.md",
        (*profile_tokens, f"`{DEFAULT_QUALITY_PROFILE_ID}`"),
    )
    _require(
        issues,
        "DOCUMENTATION.md",
        (
            *profile_tokens,
            f"`{FACADE_PROCESS_PROFILE_ID}`",
            f"`{FACADE_DRONEGS_PROFILE_ID}`",
            "`gaussian_viewer`",
        ),
    )
    _require(
        issues,
        "docs/README.md",
        (
            "`DOCUMENTATION_POLICY.md`",
            "audits/2026-08-29-audit-verification.md",
        ),
    )
    _reject(
        issues,
        "README.md",
        ("STAGE_JOBS_IMAGE_TAG=<git-sha>",),
    )
    _reject(
        issues,
        "docs/OPERATIONS.md",
        ("all five executor", "All five executor", "All five credential",
         "set `STAGE_JOBS_IMAGE_TAG`"),
    )
    _reject(
        issues,
        "docs/GEOSPATIAL_WORKSPACE.md",
        (
            "Kafka processing/IA worker",
            "the processing worker opens",
            "the IA worker runs",
            "Missing stale tiles are republished",
        ),
    )
    _reject(
        issues,
        "docs/PRODUCTION_READINESS.md",
        (
            "dashboard API and processing worker",
            "Forwarded headers are not trusted",
            "release that still embeds detections in Kafka",
        ),
    )
    _reject(
        issues,
        "docs/contracts/versioned-stage-dag-v1.md",
        ("declares four portable classes", "map for all five stages"),
    )
    _reject(
        issues,
        "CLOUD_DEPLOYMENT_OVHCLOUD_K3S.md",
        (
            "export STAGE_JOBS_IMAGE_TAG",
            "or an OCI digest",
            "requires OIDC and ownership isolation",
        ),
    )
    _validate_llm_docs(issues)
    return tuple(issues)


def main() -> int:
    issues = find_documentation_contract_issues()
    for issue in issues:
        print(f"{issue.document.relative_to(ROOT)}: {issue.message}")
    if issues:
        print(f"Found {len(issues)} documentation contract issue(s).")
        return 1
    print("Normative documentation matches executable contract identifiers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
