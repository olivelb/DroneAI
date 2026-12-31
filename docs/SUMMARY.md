# DroneAI — Executive Summary

Platform version: `0.1.0` · Normative anchor: `7ba5dda4e089` ·
Full LLM context: [`llm/index.json`](llm/index.json) (bootstrap) /
[`llm/context.json`](llm/context.json) (complete)

DroneAI converts drone imagery into **aerial maps** (orthomosaic, height map,
tiles and GeoJSON/PostGIS detections) or **HD facade products** (local-frame
facade orthophoto, depth raster and selection reports) using photogrammetry,
DroneGS 3D Gaussian Splatting, rasterization, optional AI inference and a web
Mission Studio.

## Runtime v2 Stage DAG

Each stage runs as a bounded Kubernetes Job publishing a checksum-addressed S3
artifact before dependants start. `gaussian_viewer` is non-blocking.

```mermaid
flowchart LR
    R["reconstruction (gpu-geometry)"] --> T["gaussian_training (gpu-high-memory)"]
    T --> F["gaussian_filtering (gpu-high-memory)"]
    F --> M["rasterization (gpu-standard*)"]
    M --> D["detection (gpu-standard)"]
    F --> V["gaussian_viewer (cpu-high-memory, non-blocking)"]
```

`*` Rasterization upgrades to `gpu-high-memory` at `3,000,000`+ Gaussians; SAM3 requires >= `12` GiB VRAM.

## Service and Component Map

| Path | Role |
| --- | --- |
| `app1-colmap/` | COLMAP reconstruction, Sim3 alignment, `gaussian_ortho/` (30 modules) |
| `app1-colmap/dronegs/` | Native C++23/CUDA Gaussian Splatting trainer and LPIPS tool |
| `app1-colmap/gaussian_tiles/` | GSTile V4 LOD producer and pack builder |
| `app2-ia/` | Bounded YOLO/SAM3 detection and sharded receipt executor |
| `app4-dashboard/api/` | FastAPI control plane, PostgreSQL RLS API, stage orchestrator, WebSocket hub |
| `app4-dashboard/frontend/` | Next.js Mission Studio, map workspace and PlayCanvas viewer |
| `native-viewer/` | Windows C++ GSTile viewer with single-flight pack caching |
| `shared/` | 80 shared Python modules (DAG, contracts, lease fencing, geometry, S3, DB) |

## Quality Profiles

| Profile | Default | Features / MVS | GS iterations | Capacity / mode | Init policy |
| --- | --- | --- | ---: | --- | --- |
| `fast-v2` | — | `1600` px / `2048` | `7,500` | `1.5M` fixed | `projected-knn` |
| `normal-v3` | Yes | `2400` px / `4096` | `15,000` | `3M–8M` adaptive resident | `local-knn` |
| `high-quality-v4` | — | `4096` px / `16384` | `30,000` | `5M–6M` adaptive resident | `projected-knn` |

HD facade workflow uses `FACADE_HD_V4` with DroneGS profile
`DRONEGS_FACADE_HD_V3` (local metric wall frame, no RTK/GCP/aerial detection).

## Key Commands

| Goal | Command |
| --- | --- |
| Test dependencies (no compute) | `docker compose -f compose.test.yaml up -d` |
| Distributed K3s deploy | `./deploy.sh distributed --stage-jobs <git-sha>` |
| Local infra-free pipeline | `./tools/run_local_pipeline.sh` |
| Full static & doc gates | `make static` (or `make docs-check`) |
| CPU unit test suite | `make test` (`pytest -m "not gpu and not integration"`) |
| Python duplication check | `jscpd shared app1-colmap app2-ia app4-dashboard/api tools --format python --config .jscpd.json` |

## Security, Durability and CI Gates

- **Multi-tenant isolation**: Organization-scoped auth, S3 prefix isolation and
  PostgreSQL row-level security with separated API/control/stage roles.
  Federation (OIDC) and self-service signup remain outside current scope.
- **Durability**: Authoritative execution leases in `run.provenance`,
  terminal-state controller fencing, ownership-checked upload abort cleanup and
  sequenced WebSocket replay (`DRONEAI_WS_PENDING_QUEUE_SIZE`, default `512`).
- **Required merge checks**: `CI gate, CUDA validation gate, CodeQL gate, GPU qualification gate, Native viewer gate`.
- **Scoped CI**: Docs/contract changes trigger only `docs`, `python` and
  `duplication` — no container, CUDA, GPU or Windows viewer rebuilds.
- **CVE hygiene** includes [22 verified API OpenVEX statements](../security/API_RUNTIME.md)
  and three temporary waivers audited by
  `verify_unfixed_cves.py --warn-within-days 14` and weekly
  `.github/workflows/cve-waiver-check.yml`.

## Recent Audit Status

See [`audits/2026-12-20-audit-remediation.md`](audits/2026-12-20-audit-remediation.md).

- **`AUDIT-2026-12-20-01` (PR #409, merged)**: `DAI-23`, `DAI-24`, `DAI-01`,
  `DAI-21`, `DAI-07`, `DAI-22`, `DAI-08`, `DAI-16`, `DAI-10`, `DAI-25`, `DAI-18`.
- **`AUDIT-2026-12-20-02` (PR #410, merged)**: 15 algorithmic/geometric/runtime
  fixes (`DAI-40`, `DAI-26`–`DAI-32`, `DAI-34`–`DAI-39`, `DAI-22` residual) plus
  verified optimizations `OPT-01`–`OPT-05` (up to `48.6×` subsetting, `5.67×` SH3,
  `23.04×` diameter, `4.70×` GSTile, `2.31×` lower mosaic RAM).
- **Open / deferred**: `DAI-04` (per-org OVH S3 IAM), `DAI-13` (`accelerate`
  CVE waiver), `DAI-17` (S3 quota reconciliation), `DAI-20` (release viewer
  artifact), `DAI-33` (CUDA `rasterization.cu`), `DAI-12` (enforcing CSP),
  `OPT-06` (batched viewer URL signing).

## Deep-Dive Docs

- Index & policy: [`README.md`](README.md) · [`DOCUMENTATION_POLICY.md`](DOCUMENTATION_POLICY.md)
- Architecture & operations: [`../DOCUMENTATION.md`](../DOCUMENTATION.md) · [`../DEPLOYMENT.md`](../DEPLOYMENT.md) · [`OPERATIONS.md`](OPERATIONS.md) · [`PRODUCTION_READINESS.md`](PRODUCTION_READINESS.md)
- Workflows: [`FACADE_ORTHOPHOTO.md`](FACADE_ORTHOPHOTO.md) · [`FAST_ALIGNMENT.md`](FAST_ALIGNMENT.md) · [`GEOSPATIAL_WORKSPACE.md`](GEOSPATIAL_WORKSPACE.md)
- Contracts: [`contracts/versioned-stage-dag-v1.md`](contracts/versioned-stage-dag-v1.md) · [`contracts/quality-profiles-v3.md`](contracts/quality-profiles-v3.md) · [`contracts/postgres-tenant-rls-v1.md`](contracts/postgres-tenant-rls-v1.md)
- Developer & releases: [`../DEVELOPMENT.md`](../DEVELOPMENT.md) · [`RELEASES.md`](RELEASES.md) · [`REQUIRED_CHECKS.md`](REQUIRED_CHECKS.md)
