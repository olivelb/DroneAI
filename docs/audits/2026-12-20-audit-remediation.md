# December 2026 audit remediation ledger

This ledger assigns canonical audit identifiers to the two December 2026
remediation pull requests merged into `main`, replacing informal external
report labels in tracked documentation and pull-request metadata.

> Historical note: original Git commit messages and the merged branch name of
> PR #409 (`849492e`, `6b3a8af`) remain untouched to avoid rewriting shared
> `main` history. All current documentation and GitHub PR #409 metadata use
> `AUDIT-2026-12-20-01`.

## Audit index

| Audit ID | Pull request | Merge commit | Baseline | Merged (UTC) | Scope |
| --- | --- | --- | --- | --- | --- |
| `AUDIT-2026-12-20-01` | PR #409 | `6b3a8affcb80185f6c5ec9170c55c16e3efc8d71` | `7725d42ab8a36c37dc322318080bbe085aefde2b` | `2026-12-20T03:55:16Z` | Control-plane durability, WebSocket ordering, C++ viewer safety, CVE waiver warning, docs |
| `AUDIT-2026-12-20-02` | PR #410 | `7ba5dda4e08963d11b6ed78afbe4a1964bbe41a8` | `6b3a8affcb80185f6c5ec9170c55c16e3efc8d71` | `2026-12-20T11:13:34Z` | Algorithmic, geometric and concurrency fixes plus benchmark-verified optimizations |

Earlier structural baselines remain preserved at
[`2026-08-29-audit-verification.md`](2026-08-29-audit-verification.md),
[`2026-08-28-current-production-cleanup.md`](2026-08-28-current-production-cleanup.md)
and [`../audit-2026-09-05.md`](../audit-2026-09-05.md).

## `AUDIT-2026-12-20-01` (PR #409)

Remediated without triggering CUDA or physical GPU rebuilds (`cuda_build_reason=None`,
`gpu_validation_reason=None`; Windows native viewer CI validated `bundle.cpp`).

| Finding | Priority | Resolution | Primary files |
| --- | --- | --- | --- |
| `DAI-23` | P1 | Isolated legacy `work_drive` resolution per row; documented per-pod `ephemeral-workspace` (`emptyDir: { sizeLimit: 100Gi }`) migration and read-only SQL inventory | `app4-dashboard/api/stage_orchestrator.py`, `CLOUD_DEPLOYMENT_OVHCLOUD_K3S.md`, `DEPLOYMENT.md` |
| `DAI-24` | P1 | Added terminal-state fencing in controller dispatch errors, job status application and cleanup confirmation | `app4-dashboard/api/stage_orchestrator.py` |
| `DAI-01` | P1 | Authoritative single-owner execution lease (`execution_token`, `execution_generation`, `execution_lease_until`) stored in `run.provenance` and renewed by `heartbeat()`, keeping indexed subtasks concurrent | `shared/stage_execution.py` |
| `DAI-21` | P2 | Immediate deletion of owned objects on rejected uploads (422) and ownership-checked abort cleanup blocking quota release until S3 delete succeeds (502) | `app4-dashboard/api/dataset_upload_storage.py` |
| `DAI-07` | P2 | Released WebSocket reserved quota on `BaseException`, including `asyncio.CancelledError` | `app4-dashboard/api/realtime.py` |
| `DAI-22` | P2 | Separated `accepting` / `replaying` / `ready` phases with sequence deduplication, bounded pending queue (`DRONEAI_WS_PENDING_QUEUE_SIZE`, close `1008`) and per-socket `send_lock` | `app4-dashboard/api/realtime.py` |
| `DAI-08` | P2 | Bounded control-loop shutdown returning surviving threads, refusing duplicate starts, releasing leadership and raising on surviving threads for clean restart | `app4-dashboard/api/control_runtime.py`, `app4-dashboard/api/control_worker.py` |
| `DAI-16` | P2 | Released SQL session before viewer manifest fetch and presigning, captured `expiresAt` before signing the first URL, and added optional `artifact_id` pinning | `app4-dashboard/api/gaussian_viewer.py`, `app4-dashboard/api/routers/mission_gaussians.py` |
| `DAI-10` | P2 | Rejected null loader results and wrapped cache insertion in `try/catch` to prevent poisoning `cachedBytes` or deadlocking concurrent waiters | `native-viewer/src/bundle.cpp`, `native-viewer/tests/tests.cpp` |
| `DAI-25` | P3 | Added `--warn-within-days 14` to CVE waiver checker, wired into `make docs-check`, CI and weekly `.github/workflows/cve-waiver-check.yml` | `scripts/ci/verify_unfixed_cves.py`, `scripts/ci/select_ci_jobs.py`, `.github/workflows/cve-waiver-check.yml`, `Makefile` |
| `DAI-18` | P3 | Updated structural verification metadata, HA restart notes and optional `helm`/`plyfile` test notes | `docs/PRODUCTION_READINESS.md` |

## `AUDIT-2026-12-20-02` (PR #410)

Remediated on `main` @ `6b3a8af` without modifying CUDA/GPU build inputs
(`cuda_build_reason=None`, `gpu_validation_reason=None`). All 1,942 CPU tests
passed with 0 Python `jscpd` clones and strict `mypy`/`ruff` checks clean.

| Finding | Priority | Resolution | Primary files |
| --- | --- | --- | --- |
| `DAI-40` | P1 | Decoupled scene depth from camera trajectory diameter via `robust_camera_distance_limit` with explicit per-filter empty-cloud diagnostics | `shared/geometry_metrics.py`, `app1-colmap/gaussian_ortho/colmap_loader.py`, `app1-colmap/gaussian_ortho/model_filtering.py` |
| `DAI-26` | P1 | Single NW-anchored `snap_ortho_grid` shared across single-tile, chunked, mosaic and GeoTIFF outputs | `app1-colmap/gaussian_ortho/ortho_grid.py`, `ortho_renderer.py`, `generate_gaussian_orthophoto.py` |
| `DAI-31` | P1 | SVD rank/collinearity check (`s[1]/s[0] <= 1e-6`) on source and target points, recording `conditioning_ratio` and `near_collinear` | `shared/geo_alignment.py` |
| `DAI-34` | P1 | Shared `resolve_detection_tiling` preserving numeric `0` and `"0"` | `shared/detection_tile_planning.py`, `app4-dashboard/api/stage_orchestrator.py`, `app2-ia/detection_stage.py`, `app2-ia/detection_shard_stage.py` |
| `DAI-27` | P2 | `conservative_culling_margin_world` accounting for Mip `eps2d` variance and `ceil` pixel radius | `app1-colmap/gaussian_ortho/ortho_grid.py`, `ortho_renderer.py` |
| `DAI-28` | P2 | Logit-space opacity filtering honoring `opacity_sh` (exact view direction or sphere upper bound) | `app1-colmap/gaussian_ortho/model_filtering.py` |
| `DAI-29` | P2 | Fibonacci-sphere optical-depth refit reusing `evaluate_sh_basis_direction` (max error reduced from ~0.10–0.13 to `0.00852`, p95 `0.00599`) | `app1-colmap/gaussian_ortho/ply_stream.py` |
| `DAI-30` | P2 | Bit-exact singleton copy with finiteness checks and scale-invariant covariance floor `max(1e-18, 1e-12 * trace)` | `app1-colmap/gaussian_tiles/tiler.py` |
| `DAI-32` | P2 | 3-view pairwise consensus (`ambiguous_three_view_observations`), pairwise seeding for `n >= 4` and post-weighting reprojection check | `shared/gcp_control.py` |
| `DAI-35` | P2 | Preserved schema-v1 target-overlap shard plans while explicitly exposing `effective_min_overlap_x` and `effective_min_overlap_y` | `shared/detection_tile_planning.py`, `detection_sharding.py`, `detection_geometry.py`, `app2-ia/detection_products.py`, `detection_stage.py` |
| `DAI-36` | P2 | True polygon intersection area (`cv2.intersectConvexConvex` / concave mask), strict interior centroid test, zero-area contact rejection, deterministic sort key | `shared/detection_geometry.py` |
| `DAI-37` | P2 | Fencing token check and lease renewal in `report_progress`, plus early exit before `handler` when `not context.authoritative_claim` | `shared/stage_execution.py` |
| `DAI-22` (residual) | P2 | Carried `last_sent_seq` into the `ready` phase and added backward-compatible `remember_sequenced` | `app4-dashboard/api/realtime.py` |
| `DAI-38` | P3 | Relative denominator guard and finiteness checks on `FULL_OPENCV` returning `None` to skip only singular views | `shared/camera_projection.py` |
| `DAI-39` | P3 | Bounded duplicate-safe chunked `_knn_excluding_self` (`min(16, N - 1)`), skipping `N < 2` | `app1-colmap/gaussian_ortho/model_filtering.py` |

### Verified optimizations (`AUDIT-2026-12-20-02`)

Measured locally on Python 3.12 with alternating before/after benchmarks:

| Optimization | Workload | Before | After | Measured gain / memory | Max error |
| --- | --- | ---: | ---: | --- | ---: |
| `OPT-01` | GSTile `17000 -> 16384` | 88.97 ms | 18.94 ms | **4.70×**, peak 35.9 -> 10.4 MiB | singletons exact |
| `OPT-01` | GSTile `24576 -> 16384` | 108.23 ms | 82.22 ms | **1.32×**, peak 40.6 -> 33.1 MiB | singletons exact |
| `OPT-01` | GSTile `32768 -> 16384` | 147.98 ms | 142.19 ms | **1.04×**, peak 50.5 -> 50.9 MiB | singletons exact |
| `OPT-02` | SH3 + `opacity_sh` 200k nadir / oblique | 90.31 / 92.05 ms | 15.93 / 17.23 ms | **5.67× / 5.34×**, 55.7 -> 41.2 MiB | `2.38e-7` / `1.19e-7` |
| `OPT-03` | Subset-before-activation 500k SH3 (1% / 10% / 100%) | 30.69 / 33.35 / 33.91 ms | 0.63 / 5.36 / 33.68 ms | **48.6× / 6.22× / 1.01×**, 108 -> 2.5 / 121 -> 25 MiB | `0.00` |
| `OPT-04` | `max_pairwise_distance` 5k (vol / plane / sphere) | 30.67 / 30.73 / 30.25 ms | 1.33 / 17.85 / 27.24 ms | **23.04× / 1.72× / 1.11×**, 95.3 -> 0.24–4.67 MiB | `0.00` |
| `OPT-05` | Memmap mosaic `2048x2048` 2x2 (threshold `16M` px) | 172.9 ms (140.9 MiB) | 259.9 ms (60.9 MiB) | **2.31× less Python RAM**, 0 temp leaks | exact |

## Open and deferred items

| ID | Priority | Status | Reason / next gate |
| --- | --- | --- | --- |
| `DAI-04` | P1 | Deferred | OVH Object Storage IAM scoping per organization (`infra/ovh/preprod/managed-services.tf`) requires an infrastructure IAM rollout |
| `DAI-13` | P2 | Tracked waiver | `accelerate==1.14.0` (`PYSEC-2026-3804` / `CVE-2026-69112`), awaiting upstream fix; monitored by weekly CVE waiver workflow |
| `DAI-17` | P2 | Deferred | Periodic logical-quota vs physical-S3 reconciliation job |
| `DAI-20` | P2 | Deferred | Attaching Windows native viewer qualification artifacts to distributed releases |
| `DAI-33` | P2 | Deferred | `app1-colmap/dronegs/cuda/rasterization.cu` — requires a dedicated CUDA/GPU PR (~90 min rebuild + physical GPU qualification) |
| `DAI-12` | P3 | Deferred | Promoting strict CSP from report-only to enforcing |
| `OPT-06` | P3 | Deferred | Batched viewer URL presigning (offline prototype hit 2.55× via private `botocore` internals); needs real first-frame latency data and a dedicated protocol PR |
