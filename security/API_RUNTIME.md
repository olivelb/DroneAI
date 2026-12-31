# API runtime supply-chain audit

## Current OpenVEX policy (2026-12-31)

The dashboard API uses [22 OpenVEX statements](api.openvex.json). They replace
the entries formerly expiring on 2027-01-19. The historical sections below
record earlier scans and acceptance windows. The [temporary registry](unfixed-cve-waivers.json)
retains only CVE-2026-146838 for libc6 and libc-bin, and CVE-2026-159452 for
libsqlite3-0. All three expire after 2027-01-29 UTC. The Pillow development
audit has a separate deadline.

| Status | Occurrences | Evidence required on each API build and before signing |
|---|---:|---|
| fixed | 5 | Expat narrow and wide libraries, Debian versions, reviewed SHA-256, Python binding and XML checks |
| fixed | 6 | SQLite build, SHA-256, Python binding, FTS5 tests, private SQLite feature checks and GeoPackage roundtrip |
| fixed | 1 | ACL version, SHA-256, descriptor, symlink and consumer checks |
| not_affected | 10 | The vulnerable tools or libraries are absent. Three ncurses, two systemd, four util-linux and one dpkg finding share source packages with retained components. |

The [image checks](../scripts/ci/verify_api_runtime.py) run as UID 10001
on a read-only filesystem without network access. The amd64 library hashes
come from the reviewed #419 image. Reproduce them from the signed sources
and checked patches when updating the image. A compiler or package change
may require requalification. Never copy a new hash into the verifier solely
because the build failed.

The [shared API check](../scripts/ci/check_api_vex.sh) uses the same image
reference and cached Trivy database as the raw scan. Promotion uses the
immutable registry digest. Only the repository-owned policy is mounted.
No external VEX discovery is enabled. The [reconciliation step](../scripts/ci/verify_api_vex.py)
checks both image identities, the Debian inventory and every finding. Each
VEX statement requires one exact package URL including version, architecture
and distribution. Unknown suppressions, changed severity, missing checks,
fixable findings and missing raw rows fail qualification. A claim may become
unused when Trivy stops reporting an advisory. Remove it during the next
evidence review. The Trivy VEX options are experimental. Retest the JSON
contract before changing the scanner version.

Both CI and promotion keep the following evidence with the image prefix.

- `.trivy.json` contains the original HIGH and CRITICAL scan and remains
  the vulnerability report referenced by the release manifest.
- `.vex.trivy.json` includes the remaining findings and
  `ExperimentalModifiedFindings` with each applied status.
- `.native-runtime.json` records the mounted checker results and hashes.
- `.cdx.json` records the CycloneDX inventory.

The unchanged expiry check runs against the residual findings. The independent
fixable HIGH/CRITICAL gate still scans without VEX. Other images continue
to use their full raw reports. To revoke a claim, remove it and its expected
mapping together. The corresponding finding blocks promotion until corrected
or separately reviewed. To roll back VEX, restore the raw validation path and
requalify every outstanding finding before signing.

## Initial image (2026-09-08)

The API image keeps Python 3.12 and its pinned Debian base. It removes unused
`bsdutils`, `login`, `mount`, `util-linux`, `perl-base`, `gzip`, and `ncurses-bin` through apt, followed
by autoremove. These packages are Essential for a general-purpose Debian system;
the explicit removal is limited to this immutable service image, never a host.
Installed-package metadata remains intact for Trivy and SBOM tooling. The build
checks that the removed gzip and infocmp executables are absent.

OpenSSL CLI remains required by the CA-certificate package. The legacy provider
is a dependency of `libssl3t64`; removing it directly breaks the dependency graph.
Python runtime libraries such as UUID and SQLite are preserved.

## Qualification

- `pip check`: passed during the image build.
- All 66 API modules imported as UID 10001 on a read-only root filesystem.
- OpenAPI exposes 75 paths; the default TLS context has trusted CA certificates.
- The CI image smoke test now imports every API module and checks TLS trust.
- Trivy 0.73.0 and CycloneDX SBOM generated from the actual final image.
- Reference CI run 34108173960: **51 HIGH + 3 CRITICAL**, all unfixed.
- First reduced runtime scan: **14 HIGH + 0 CRITICAL**, all unfixed.
- Removing gzip and ncurses-bin: **12 HIGH + 0 CRITICAL**, all unfixed.
- Actual Uvicorn `/live` and `/openapi.json` passed in a non-root read-only
  container with no external network; Rasterio imports and TLS trust passed.

Residual findings by package: libuuid1 (4), libsqlite3-0 (2), libacl1 (1),
libncursesw6 (1), libsystemd0 (1), libtinfo6 (1), libudev1 (1), ncurses-base (1). Counts are a dated scanner result, not an exploitability
assessment. The unchanged promotion policy still rejects these findings unless
they are fixed, removed, or individually justified in the waiver registry.
No waiver was created and this change does not qualify production promotion.

The PR's PostgreSQL/Kafka/S3 composition and supply-chain artifacts provide the
integration evidence for its exact candidate. Revert the Dockerfile change to
restore the prior runtime; no application schema or API contract changes here.

## SQLite correction (2026-09-08)

`libsqlite3-0=3.53.4-2` is fetched with APT signature verification from the
[Debian snapshot of 2026-09-08](https://snapshot.debian.org/archive/debian/20260908T000000Z/).
Only the download stage sees sid. The final runtime keeps its trixie sources,
glibc and package database; dpkg installs the exact package and apt checks the
dependency graph. The amd64 package SHA256 is
`bbf13c9326764d05e37e6590debdaa6f33af6bd822e3ca1204789d9d1dc23b11`.

Debian identifies this package as fixed for
[CVE-2026-11822](https://security-tracker.debian.org/tracker/CVE-2026-11822) and
[CVE-2026-11824](https://security-tracker.debian.org/tracker/CVE-2026-11824).
The image build now verifies Python's loaded SQLite version, an FTS5 search and
integrity check, every Rasterio-bundled SQLite's version/FTS5 compile option,
and an actual GDAL GeoPackage pixel/CRS roundtrip. The promotion script repeats
these checks as UID 10001 using repository-owned code on the immutable target
digest before applying any waiver or signing. The old SQLite package fails
this check. Current local runtime qualification is linux/amd64.

Trivy's trixie advisory can still report both CVEs on the corrected sid package;
raw counts must not be described as unresolved exploitability or hidden. No
SQLite waiver is introduced in this phase. Update this snapshot/version when a
qualified stable fix is available, and rerun the image checks. Revert this
Dockerfile and verifier change together to restore the prior package policy.

## ACL correction and consumers (2026-09-08)

The same signed snapshot now provides `libacl1=2.4.0-1`, which Debian marks
fixed for [CVE-2026-54369](https://security-tracker.debian.org/tracker/CVE-2026-54369).
It is installed together with `tar=1.35+dfsg-5`: that package's Debian changelog
records the fix for [the ACL symbol collision, bug 1141146](https://bugs.debian.org/1141146).
The amd64 SHA256 values are respectively
`e9da0e00387e31c1709b70497f1eda91389c962c3940e6d233d4c57f5ea6f635` and
`c1c24b21c27006e49d691d41c847ad09fbbd6516626a942f69e59c15fbecc81e`.

The image checker now tests fd-based extended ACL writes, directory-relative
reads, explicit rejection of symlink following, and real ACL preservation
through `cp`, in-place `sed` and `tar` archive/extract. This checks the loaded
ABI and consumers, not only package version strings. It runs as the service
UID, also on the exact digest before promotion. An image with the previous
ACL package is rejected. No ACL waiver is added in this phase.

The new `_at` APIs enable safer callers; legacy pathname APIs can still follow
symlinks by design. The package upgrade does not turn arbitrary privileged
legacy callers into safe code. The API runs as UID 10001 and qualification drops
all capabilities. Any future privileged ACL consumer needs its own path/fd audit.
Rollback must restore ACL, tar and the corresponding verifier together.

## Exact dispositions and expiry (2026-09-08)

The final image retains **12 raw HIGH, zero CRITICAL**, with no fixable findings
in this dated Trivy database. Three occurrences concern the corrected SQLite/ACL
packages above. Nine concern vulnerable components absent from the runtime:

| Finding | Remaining binary package(s) | Vulnerable component and proof |
|---|---|---|
| [CVE-2025-69720](https://security-tracker.debian.org/tracker/CVE-2025-69720) | libncursesw6, libtinfo6, ncurses-base | `infocmp` / ncurses-bin absent |
| [CVE-2026-16742](https://security-tracker.debian.org/tracker/CVE-2026-16742) | libsystemd0, libudev1 | systemd-homed service/package absent |
| [CVE-2026-76642](https://security-tracker.debian.org/tracker/CVE-2026-76642) | libuuid1 | mount post-hook code and libmount absent |
| [CVE-2026-78408](https://security-tracker.debian.org/tracker/CVE-2026-78408) | libuuid1 | nsenter absent |
| [CVE-2026-78409](https://security-tracker.debian.org/tracker/CVE-2026-78409) | libuuid1 | mount subdirectory code and libmount absent |
| [CVE-2026-78410](https://security-tracker.debian.org/tracker/CVE-2026-78410) | libuuid1 | mount bind/ownership code and libmount absent |

These are source-package mappings, not vulnerabilities in the retained UUID,
terminal-data, systemd-client or udev-client libraries for these exact CVEs.
The checker verifies the removed packages, executable paths and libmount files
at build time and on the immutable promotion digest. A deliberately reintroduced
`infocmp` path must fail. The corrected native versions and consumers are also
mandatory: a waiver cannot substitute for those checks.

[The registry](unfixed-cve-waivers.json) has twelve exact image/CVE/package/version
entries for `drone-dashboard-api`, owned by code owner `@olivelb`, expiring
**2026-10-08**. It accepts zero unexplained findings in the measured API image;
it does not claim zero raw findings. A changed package version, new CVE, another
image or expired entry is rejected. Review these dispositions before expiry and
replace snapshot packages with qualified stable fixes when available. Do not
extend dates without a fresh scan and applicability review.

The raw Trivy report, SBOM and native-runtime JSON remain promotion artifacts.
Fixable HIGH/CRITICAL still fail the separate Trivy gate. These dispositions do
not qualify other service images, a release tag, deployment or infrastructure.
Removing an entry immediately restores the promotion block for that finding;
reverting the native checker requires reverting its dependent dispositions too.

## PCRE2 refresh (2026-09-22)

The pinned base contains `libpcre2-8-0=10.46-1~deb13u1`. The September 21
Trivy artifact reports three fixable HIGH findings: CVE-2026-86145,
CVE-2026-89157 and CVE-2026-89161, fixed in `10.46-1~deb13u2`.
The existing stable APT refresh now explicitly upgrades PCRE2 alongside
Expat and OpenSSL. No sid source or vulnerability waiver is added.

The repository-owned native checker rejects older PCRE2 packages and exercises
the linked library through a `grep -P` lookbehind match. The image build and
promotion both run this check as UID 10001, together with the existing SQLite,
ACL and absent-component contracts. CI still rejects fixable HIGH/CRITICAL
findings using a scan of the actual image. Dated counts above remain historical.

## Integration MinIO source builds (2026-09-30)

The earlier Docker Hub to Quay workaround is no longer available: both pinned
Quay images return HTTP 401. Test Compose now builds the official MinIO server
and client sources at full immutable Git revisions. The Go builder and Debian
runtime bases are pinned by digest; module resolution is read-only and the Go
toolchain cannot silently download a different version. Revision and license
metadata are retained in the images.

`docker compose -f compose.test.yaml build minio minio-init` prepares the images;
Compose also builds them automatically when starting these services. A clean
build requires access to GitHub, Docker Hub and the Go module proxy. Updating
either source revision requires the real PostgreSQL/Kafka/S3 and HTTP integration
suite. These are test dependencies, not production image qualification.
See [the test image definition](../tests/integration/minio/Dockerfile) and
[upstream source-only distribution](https://github.com/minio/minio#source-only-distribution).

## Native library refresh & dispositions (2026-12-19)

The `native-packages` build stage now pulls signed amd64 packages from the
[Debian snapshot of 2026-12-19](https://snapshot.debian.org/archive/debian/20261219T000000Z/):

- `libacl1=2.4.0-1` — SHA256 `e9da0e00387e31c1709b70497f1eda91389c962c3940e6d233d4c57f5ea6f635`
- `libexpat1=2.11.0-2` — SHA256 `38a953472710e64f578ae2ed11ad62dba82544ac702e758113f858ec4028fe74`
- `libsqlite3-0=3.55.0-1` — SHA256 `ffc824ffcf0031d997987da0fcca9991bf0e58b650e96f7f1625bef18d1ebfb0`
- `tar=1.35+dfsg-7` — SHA256 `e4aae649b837198cf8bbe1e1e9c457882ccf18e4ba1b440021d916fe425619b7`

`scripts/ci/verify_api_runtime.py` enforces those exact versions, checks
`libexpat.so.1` runtime version and XML roundtrip, verifies Rasterio's bundled
SQLite disables FTS5 (`fts5: false`), checks `libpcre2-8-0` (`10.46-1~deb13u3`
in the rebuilt image), and additionally asserts that `dpkg-dev`, `dpkg-source`,
and the `sqlite3` CLI are absent as UID 10001 on a read-only root filesystem.

Pinned Trivy `0.73.0` scan results on the rebuilt `drone-dashboard-api` image:

- **0 fixable HIGH/CRITICAL** (`--ignore-unfixed --exit-code 1` exits 0).
- **0 Python package findings**.
- **22 raw unfixed HIGH, 0 CRITICAL** (trixie advisories):
  - **9 fixed in installed sid packages**: `CVE-2026-54369` (`libacl1`),
    `CVE-2026-119373`, `CVE-2026-119374`, `CVE-2026-119379`, `CVE-2026-119586`
    (`libsqlite3-0`), `CVE-2026-113351`, `CVE-2026-115506`, `CVE-2026-117610`,
    `CVE-2026-118370` (`libexpat1`).
  - **10 absent components verified at runtime**: `CVE-2025-69720`
    (`libncursesw6`, `libtinfo6`, `ncurses-base` — `infocmp` absent),
    `CVE-2026-16742` (`libsystemd0`, `libudev1` — `systemd-homed` absent),
    `CVE-2026-76642`, `CVE-2026-78408`, `CVE-2026-78409`, `CVE-2026-78410`
    (`libuuid1` — `mount`/`libmount`/`nsenter` absent), `CVE-2026-91094`
    (`dpkg` — `dpkg-dev`/`dpkg-source` absent).
  - **3 upstream-open residuals (30-day review window)**: `CVE-2026-154739` and
    `CVE-2026-154740` (`libsqlite3-0` FTS5 — PostgreSQL is primary DB, no
    untrusted SQLite/FTS5 input, `sqlite3` CLI absent, Rasterio SQLite built
    without FTS5); `CVE-2026-137992` (`libexpat1` `defineAttribute()` —
    `shared/gcp_import.py` and `shared/dji_metadata.py` reject `DOCTYPE`,
    `ENTITY`, and `ATTLIST` declarations before `ElementTree.fromstring`).

The 22 exact entries in [the registry](unfixed-cve-waivers.json) replace the
expired 2026-10-08 entries (removing obsolete `CVE-2026-11822` and
`CVE-2026-11824`) and expire **2027-01-19**.

## API locale mitigation (2026-12-31)

The Debian trixie tracker still lists [CVE-2026-146838](https://security-tracker.debian.org/tracker/CVE-2026-146838)
for glibc 2.41-12+deb13u6. The [glibc advisory](https://www.openwall.com/lists/oss-security/2026/12/08/8)
describes a conversion risk involving CP1255 and CP1258. The API keeps the
stable distribution packages. The following controls limit exposure while
the underlying library issue remains open.

- The image sets `LANG=C.UTF-8`, `LC_ALL=C.UTF-8` and `PYTHONUTF8=1`.
  The [verifier](../scripts/ci/verify_api_runtime.py) checks the active C
  character locale and codeset. It accepts exactly `C`, `C.utf8` and `POSIX`
  from `locale -a`. A conflicting `LC_CTYPE`, a custom `LOCPATH` or
  `GCONV_PATH`, or a failed inventory check stops qualification.
- The image build runs this check as UID 10001. Inside the image, importing
  the API package at `/app/app4-dashboard/api` repeats it before the HTTP
  API or control worker starts. Keep that path in sync with the Dockerfile.
  Host-based development does not require the image's locale inventory.
- [Promotion](../scripts/ci/promote_image.sh) mounts the reviewed verifier
  read-only and runs it against the exact candidate digest before evaluating
  waivers and signing. Inspect the `locale` field of the native runtime report.
  Neither a changed package version nor a fixable finding can use these waivers.

The [registry](unfixed-cve-waivers.json) adds two entries for
`drone-dashboard-api`, limited to `libc6` and `libc-bin` at
`2.41-12+deb13u6`. The 30 calendar days run from 2026-12-31 through
2027-01-29 inclusive (UTC). The 22 earlier entries retain their 2027-01-19
expiry. An expired entry blocks registry validation. Review each deadline
independently and do not extend it automatically.

When trixie ships the fix, rebuild from refreshed stable packages, repeat the
runtime checks and Trivy scan, and remove the two entries. To revoke this
acceptance early, remove both entries and their corresponding disposition
tests together. Keep the UTF-8 controls enabled. Reverting the locale checks
also requires revoking the two entries before any image can be signed.

## Separate SQLite FTS5 disposition (2026-12-31)

Trivy reports [CVE-2026-159452](https://security-tracker.debian.org/tracker/CVE-2026-159452)
against the trixie image. Debian lists the installed snapshot package
`libsqlite3-0=3.55.0-1` as fixed. The separate entry is restricted to that
version in `drone-dashboard-api` through 2027-01-29 inclusive (UTC). This
brings the registry to 25 entries. Review the scan and remove this entry
when it is no longer necessary.

Build and pre-signing checks require that exact Debian package, Python SQLite
at least 3.55.0, and an FTS5 roundtrip. Every Rasterio copy must either lack
FTS5 or meet the same version floor. The local image loaded Python SQLite
3.55.0 and Rasterio SQLite 3.50.4 with FTS5 disabled. The GeoPackage
roundtrip remains mandatory. Revoke the entry before relaxing any check.

## Python development audit (2026-12-31)

The [strict Python audit](../scripts/ci/audit_python.py) has a separate
seven-day exception for [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
on Pillow 13.0.0 only. It runs from 2026-12-31 through 2027-01-06 inclusive
(UTC). The advisory concerns ImageMath. No direct use was found in DroneAI.
A literal reference in tracked Python files, type stubs or notebooks stops
the exception. This static check cannot rule out dynamic or indirect use.

Run `make audit PYTHON=python` in the locked development environment. The
audit uses a fresh advisory cache and emits a warning on acceptance. A
second finding, a listed fix, a different affected version, an audit error
or expiry blocks acceptance. A clean audit passes independently. This
exception has no effect on image scanning or signing.

Once a fix is available, refresh the affected locks and hashes, rerun the
tests and audit, then restore direct `pip_audit --strict` in the Makefile
and remove the temporary wrapper and its tests. To revoke early, restore
the direct audit immediately.

## Native consumers and XML inputs before backporting (2026-12-31)

The API and development locks now use pyproj 3.8.0. The Linux API image
uses PROJ 9.8.1 with its packaged database and networking off. The
[verifier](../scripts/ci/verify_api_runtime.py) imports the HTTP application,
checks a WGS 84 to Lambert-93 reference point and exercises a GeoPackage.
It compares SQLite and Expat shared objects under /usr, /app and /opt with
the expected paths and Linux process mappings before probing the libraries.
The wide-character Expat library is checked explicitly even when unused.
A missing mapping, additional named copy, changed native version or unexpected
SQLite feature set fails the build and the read-only check before signing.

| Consumer | Reviewed Linux image | Checked behavior |
|---|---|---|
| Python sqlite3 | 3.55.0 | System FTS5 and SESSION enabled, integrity check and query |
| pyproj | 3.53.4 | FTS5 and SESSION absent |
| Rasterio | 3.50.4 | FTS5 and SESSION absent, GeoPackage roundtrip |
| Debian Expat | 2.11.0 | Narrow and wide libraries |
| Python pyexpat and ElementTree | 2.9.0 | Embedded version reported independently, DTD rejection required |

The [shared XML parser](../shared/safe_xml.py) rejects document types after
decoding and before processing declarations. The GCP and DJI XMP input
filters remain in place. The image checks normal XML and rejection of DTDs
in UTF-8 and UTF-16. The parser tests also cover multibyte JPEG metadata,
external document identifiers, internal declarations and ordinary escaping.

The initial inventory flagged the embedded parser as `embedded_update_pending`.
The backports below supersede this parser baseline. Repeat the inventory on
each target platform. Named shared objects and Python parser version queries
cannot identify arbitrary statically linked dependencies.

This change adds no waiver and changes no deadline. Retain the independent
Trivy and registry checks. To roll back pyproj, restore the corresponding
locks and review the old wheel's FTS5 exposure before any promotion. Keep
the XML protections in place.

## Expat and SQLite backports for the API (2026-12-31)

The API now builds two local Debian revisions. Upstream library versions stay
at 2.11.0 and 3.55.0, so checking those strings alone cannot qualify an image.

| Debian source | Local binary package | Upstream production changes, in application order |
|---|---|---|
| expat 2.11.0-2 | `libexpat1=2.11.0-2+droneai1` | [CVE-2026-137992](https://security-tracker.debian.org/tracker/CVE-2026-137992) via [Expat PR 1537](https://github.com/libexpat/libexpat/pull/1537), commit `ae1ada35c87169f48202ac37b007c27c92cc5a61` |
| sqlite3 3.55.0-1 | `libsqlite3-0=3.55.0-1+droneai1` | [CVE-2026-154740](https://security-tracker.debian.org/tracker/CVE-2026-154740) via [2e21a28e](https://github.com/sqlite/sqlite/commit/2e21a28e8d6f579abceae3e995797a866e83356e), then [CVE-2026-154739](https://security-tracker.debian.org/tracker/CVE-2026-154739) via [2f98790d](https://github.com/sqlite/sqlite/commit/2f98790dd224128726c92a5771334d50fbab5f3a) |

The [builder](../app4-dashboard/api/native/build.sh) gets its inputs from
the signed December 19 snapshot. It checks the source archives and descriptors
against `sources.sha256`, extracts Debian's complete patch series, applies the
three production diffs without fuzz and checks all six affected files against
`patched.sha256`. Compilation runs offline with trixie build tools. Keep both
Expat variants and the Debian SQLite flags. The runtime contains the two
library packages, their copyright notices and dpkg metadata. The compilers,
development headers for these libraries, source trees and SQLite CLI stay out.

[Python XML extensions](../app4-dashboard/api/native/python-xml.sh) use the
CPython release and SHA-256 from the pinned image. Rebuilding both `pyexpat`
and `_elementtree` replaces Python's private Expat 2.9.0. The checker requires
the new package revisions and verifies installed files against dpkg, allowing
only missing documentation excluded by Debian slim. It compares addresses
of the parser and SQLite entry points resolved from the loaded extensions
with the corresponding system libraries. Both `system_binding` fields must
be true. Keep DTD rejection for UTF-8 and UTF-16, the FTS5 write, proximity
and integrity checks, and the GeoPackage and offline projection roundtrips.
The SQLite libraries in pyproj and Rasterio still have FTS5 and SESSION off.

The trixie scan can still report findings for these local packages. The
[registry](unfixed-cve-waivers.json) matches only the new revisions for the
12 existing Expat and SQLite entries. Eleven expire on 2027-01-19 and the
separate CVE-2026-159452 entry expires on 2027-01-29, inclusive UTC. No
entry covers the previous binaries. A fixable HIGH or CRITICAL finding
still blocks the image. No other service inherits these decisions.

When Debian publishes suitable fixes, replace the backports with reviewed
packages, verify Python still links the corrected parser, and update the
verifier, tests and registry together. Repeat the read-only pre-signing
check, SBOM review and raw Trivy scan. Remove obsolete entries. If a
rollback is needed, stop promotion until all three fixes are requalified.
