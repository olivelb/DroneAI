# Documentation index

This index separates the current operational documentation from dated evidence.
The README remains the short project overview; the documents below describe the
implemented system as it exists now.

## Current documentation

| Area | Source of truth |
|---|---|
| Short human overview (1-page system brief) | [`SUMMARY.md`](SUMMARY.md) |
| LLM JSON bootstrap and full machine-readable context | [`llm/index.json`](llm/index.json), [`llm/context.json`](llm/context.json) |
| Documentation authority and maintenance policy | [`DOCUMENTATION_POLICY.md`](DOCUMENTATION_POLICY.md) |
| System architecture, events, states and artifacts | [`../DOCUMENTATION.md`](../DOCUMENTATION.md) |
| Installation and distributed deployment | [`../DEPLOYMENT.md`](../DEPLOYMENT.md) |
| Generic self-managed K3s cloud alternative | [`../CLOUD_DEPLOYMENT_OVHCLOUD_K3S.md`](../CLOUD_DEPLOYMENT_OVHCLOUD_K3S.md) |
| OVHcloud MKS realistic preproduction | [`OVHCLOUD_PREPROD.md`](OVHCLOUD_PREPROD.md) |
| Qualification, recovery, retention and cost controls | [`OPERATIONS.md`](OPERATIONS.md) |
| Local workflow | [`../LOCAL_PIPELINE.md`](../LOCAL_PIPELINE.md) |
| Development, tests and dependency management | [`../DEVELOPMENT.md`](../DEVELOPMENT.md) |
| Platform versioning, signed image promotion and release procedure | [`RELEASES.md`](RELEASES.md) |
| HD facade workflow | [`FACADE_ORTHOPHOTO.md`](FACADE_ORTHOPHOTO.md) |
| Fast aerial alignment and RTK/GCP behavior | [`FAST_ALIGNMENT.md`](FAST_ALIGNMENT.md) |
| Geospatial workspace and AI results | [`GEOSPATIAL_WORKSPACE.md`](GEOSPATIAL_WORKSPACE.md) |
| GCP workspace implementation qualification | [`benchmarks/gcp-workspace-2026-08-10.md`](benchmarks/gcp-workspace-2026-08-10.md) |
| Current qualified quality-profile contract | [`contracts/quality-profiles-v3.md`](contracts/quality-profiles-v3.md) |
| Fast-v2 projected-initialization evidence | [`benchmarks/silo-projected-initialization-fast-2026-08-13.md`](benchmarks/silo-projected-initialization-fast-2026-08-13.md) |
| Normal-v4 8 GiB evidence | [`benchmarks/silo-normal-v4-8g-2026-08-14.md`](benchmarks/silo-normal-v4-8g-2026-08-14.md) |
| Mission ownership, catalogue and support scope | [`contracts/mission-ownership-v1.md`](contracts/mission-ownership-v1.md) |
| Organization isolation and versioned storage | [`contracts/organization-boundary-v1.md`](contracts/organization-boundary-v1.md) |
| Durable members, credentials and identity audit | [`contracts/identity-control-plane-v1.md`](contracts/identity-control-plane-v1.md) |
| Platform support, invitations and recovery boundary | [`contracts/platform-identity-boundary-v1.md`](contracts/platform-identity-boundary-v1.md) |
| PostgreSQL tenant RLS and database-role split | [`contracts/postgres-tenant-rls-v1.md`](contracts/postgres-tenant-rls-v1.md) |
| Commercial organization quotas, retention and usage ledger | [`contracts/organization-saas-policy-v1.md`](contracts/organization-saas-policy-v1.md) |
| Tenant-owned dataset catalogue and storage boundary | [`contracts/tenant-datasets-v1.md`](contracts/tenant-datasets-v1.md) |
| Versioned stage attempts and immutable artifact DAG | [`contracts/versioned-stage-dag-v1.md`](contracts/versioned-stage-dag-v1.md) |
| Incremental content-addressed artifact manifest | [`contracts/artifact-manifest-v3.md`](contracts/artifact-manifest-v3.md) |
| Tenant content-addressed storage | [`contracts/tenant-cas-v3.md`](contracts/tenant-cas-v3.md) |
| Machine-readable production drill evidence | [`contracts/production-qualification-evidence-v1.schema.json`](contracts/production-qualification-evidence-v1.schema.json) |
| Audited feature corrections and named raster styles | [`contracts/explorer-editing-styles-v1.md`](contracts/explorer-editing-styles-v1.md) |
| Browser runtime response validation | [`contracts/frontend-runtime-contracts-v1.md`](contracts/frontend-runtime-contracts-v1.md) |
| Production boundaries and release gates | [`PRODUCTION_READINESS.md`](PRODUCTION_READINESS.md) |
| DroneGS architecture and backend boundary | [`dronegs/ARCHITECTURE.md`](dronegs/ARCHITECTURE.md), [`dronegs/BACKENDS.md`](dronegs/BACKENDS.md) |
| GSTile tiler/renderer performance audit and implementation ledger | [`dronegs/TILER_RENDERER_PERFORMANCE_AUDIT_2026-08-24.md`](dronegs/TILER_RENDERER_PERFORMANCE_AUDIT_2026-08-24.md) |
| GSTile current production defaults and explicit rollbacks | [`contracts/gstile-production-defaults-v1.md`](contracts/gstile-production-defaults-v1.md) |
| GSTile bounded parallel pack preparation evidence | [`benchmarks/gstile-parallel-preparation-qualification.md`](benchmarks/gstile-parallel-preparation-qualification.md) |
| GSTile V4 exact pair-matching optimization | [`benchmarks/gstile-v4-pairs-qualification.md`](benchmarks/gstile-v4-pairs-qualification.md) |
| GSTile V4 exact blocked candidate distances | [`benchmarks/gstile-v4-blocked-costs-qualification.md`](benchmarks/gstile-v4-blocked-costs-qualification.md) |
| GSTile exact moment averaging in bounded columns | [`benchmarks/gstile-moment-columns-qualification.md`](benchmarks/gstile-moment-columns-qualification.md) |
| GSTile standalone CLI OpenBLAS idle-wait policy | [`benchmarks/gstile-blas-timeout-qualification.md`](benchmarks/gstile-blas-timeout-qualification.md) |
| Trainer command-line contract | [`dronegs/contracts/trainer-cli-v1.md`](dronegs/contracts/trainer-cli-v1.md) |
| Third-party and GPL provenance | [`../THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md), [`dronegs/GPL_COMPONENTS.md`](dronegs/GPL_COMPONENTS.md) |

Plans and roadmaps are proposals rather than descriptions of delivered behavior.
They must not override the current documents or executable contracts above.

## Cleanup status

The [December 2026 audit remediation ledger](audits/2026-12-20-audit-remediation.md)
records `AUDIT-2026-12-20-01` (PR #409), `AUDIT-2026-12-20-02` (PR #410) and
open/deferred items. The [2026-08-29 audit verification](audits/2026-08-29-audit-verification.md)
records the earlier structural verification baseline, and the
[2026-08-28 cleanup record](audits/2026-08-28-current-production-cleanup.md)
distinguishes completed removals from pending structural work.

## Historical evidence

The following files are immutable, dated engineering evidence. They can contain
old names, superseded measurements or conclusions tied to a particular commit,
dataset or machine. They are not operational instructions and do not describe
the current release status:

- [`benchmarks/`](benchmarks/) and [`dronegs/benchmarks/`](dronegs/benchmarks/)
- rejected V4 candidate-cost scratch optimization (runtime not delivered):
  [`benchmarks/gstile-v4-costs-qualification.md`](benchmarks/gstile-v4-costs-qualification.md)
- rejected directional-opacity refit scratch experiment (runtime not delivered):
  [`benchmarks/gstile-refit-scratch-qualification.md`](benchmarks/gstile-refit-scratch-qualification.md)
- machine-readable Helenenschacht sparse/RTK evidence:
  [`benchmarks/helenenschacht-sparse-precision-ab-2026-07-31.json`](benchmarks/helenenschacht-sparse-precision-ab-2026-07-31.json)
- local CUDA 12.9.2 runtime qualification:
  [`benchmarks/cuda-12.9.2-runtime-qualification-2026-08-06.md`](benchmarks/cuda-12.9.2-runtime-qualification-2026-08-06.md)
- BIGZEN Villesèque P4 high-quality full E2E, Metashape comparison and
  YOLO/SAM3 qualification:
  [`benchmarks/villeseque-p4-hq-e2e-2026-08-09.md`](benchmarks/villeseque-p4-hq-e2e-2026-08-09.md)
- BIGZEN native DroneGS 12–16 M Gaussian allocation probe:
  [`benchmarks/bigzen-gaussian-capacity-probe-2026-08-10.md`](benchmarks/bigzen-gaussian-capacity-probe-2026-08-10.md)
- BIGZEN full-scene `high-quality-v2` qualification at 12 M Gaussians and
  0.015 m/px:
  [`benchmarks/villeseque-p4-hq-v2-15mm-2026-08-11.md`](benchmarks/villeseque-p4-hq-v2-15mm-2026-08-11.md)
- BIGZEN aerial GCP high-quality K3s run, storage-failure recovery, final DEM
  checkpoints and Metashape raster comparison:
  [`benchmarks/aerial-gcp-hq-e2e-2026-08-12.md`](benchmarks/aerial-gcp-hq-e2e-2026-08-12.md)
- BIGZEN complete 444-camera Fast resident 3 x 3 aggregation, seam, density and
  coverage qualification:
  [`benchmarks/aerial-gcp-fast-resident-full-scene-2026-08-14.md`](benchmarks/aerial-gcp-fast-resident-full-scene-2026-08-14.md)
- BIGZEN Chapelle Banyuls P4 Fast local baseline plus the successful K3s
  five-Job/RTX 3090/SAM3 qualification addendum:
  [`benchmarks/chapelle-banyuls-p4-fast-e2e-2026-08-09.md`](benchmarks/chapelle-banyuls-p4-fast-e2e-2026-08-09.md)
- implementation plan derived from the BIGZEN E2E operator feedback:
  [`audits/2026-08-09-bigzen-e2e-feedback-plan.md`](audits/2026-08-09-bigzen-e2e-feedback-plan.md)
- 2026-08-06 audit-hardening changes and focused test results:
  [`audits/2026-08-06-audit-hardening-validation.md`](audits/2026-08-06-audit-hardening-validation.md)
- 2026-08-08 platform audit verification and first P1 implementation batch:
  [`audits/2026-08-08-platform-audit-follow-up.md`](audits/2026-08-08-platform-audit-follow-up.md)
- 2026-08-12 SaaS structural audit, implemented hardening and remaining
  non-scientific debt:
  [`audits/2026-08-12-saas-structural-audit.md`](audits/2026-08-12-saas-structural-audit.md)
- dated [`audits/`](audits/) and `AUDIT_*` / `CONTRE_AUDIT_*` reports, except
  the explicitly current verification record linked above
- [`GAJAN_R2S_VALIDATION.md`](GAJAN_R2S_VALIDATION.md)
- [`dronegs/CHANGELOG.md`](dronegs/CHANGELOG.md)

When historical evidence disagrees with current documentation or code, the
current executable contract and its tests take precedence.
