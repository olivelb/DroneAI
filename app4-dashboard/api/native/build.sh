#!/bin/sh
# Run offline in the API builder. Keep Debian's patch series, build flags,
# symbol checks and package metadata for both native libraries.
set -eu
export DEB_BUILD_OPTIONS="parallel=4 noautodbgsym"
export DEB_BUILD_MAINT_OPTIONS=hardening=+all
export SOURCE_DATE_EPOCH=1798675200

package() {
    name=$1
    dh_install -p"$name" --sourcedir=debian/tmp
    dh_installdocs -p"$name"
    dh_installchangelogs -p"$name"
    dh_strip -p"$name"
    dh_compress -p"$name"
    dh_fixperms -p"$name"
    dh_makeshlibs -p"$name"
    dh_installdeb -p"$name"
    dh_shlibdeps -p"$name"
    dh_gencontrol -p"$name"
    dh_md5sums -p"$name"
    dh_builddeb -p"$name" --destdir=/packages
}

revision() {
    {
        printf '%s (%s+droneai1) UNRELEASED; urgency=high\n\n' "$1" "$(dpkg-parsechangelog -S Version)"
        printf '  * API security backport: %s.\n\n' "$2"
        printf ' -- DroneAI <noreply@localhost>  Thu, 31 Dec 2026 00:00:00 +0000\n\n'
        cat debian/changelog
    } >debian/changelog.new
    mv debian/changelog.new debian/changelog
}

sha256sum -c /native/sources.sha256
dpkg-source -x expat_2.11.0-2.dsc expat
dpkg-source -x sqlite3_3.55.0-1.dsc sqlite3
patch --batch --fuzz=0 -d expat/expat -p1 </native/CVE-2026-137992.patch
# Apply the parent SQLite commit first. Both modify fts5_index.c.
patch --batch --fuzz=0 -d sqlite3 -p1 </native/CVE-2026-154740.patch
patch --batch --fuzz=0 -d sqlite3 -p1 </native/CVE-2026-154739.patch
sha256sum -c /native/patched.sha256

(
    cd expat
    revision expat CVE-2026-137992
    DEB_BUILD_PROFILES="stage1 noudeb" debian/rules install
    make -C build/tests check
    package libexpat1
)
(
    cd sqlite3
    revision sqlite3 "CVE-2026-154740, CVE-2026-154739"
    # Build only the shared library with Debian's primary Tcl generator.
    # Including the rules keeps their exported feature flags and hardening.
    make -f - TCLV_SECONDARY= api-library <<'MAKE'
include debian/rules
api-library: configure
	$(MAKE) -C debian/$(TCLV_PRIMARY) -j4 install-dll DESTDIR=$(DESTDIR)
MAKE
    package libsqlite3-0
)
sha256sum /packages/*.deb
