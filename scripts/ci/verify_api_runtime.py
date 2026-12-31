"""Qualify security-sensitive native consumers inside the actual API image.

Run as the service user. Promotion mounts this reviewed source over the image
rather than trusting an image-provided checker. Failure prevents signing.
"""
from __future__ import annotations

import ctypes
import hashlib
import importlib
import json
import locale
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_locale() -> dict[str, object]:
    """Keep CP1255/CP1258 locales unreachable while CVE-2026-146838 is open."""
    for key, expected in (("LANG", "C.UTF-8"), ("LC_ALL", "C.UTF-8"), ("PYTHONUTF8", "1")):
        require(os.environ.get(key) == expected, f"API requires {key}={expected}")
    for key in ("LOCPATH", "GCONV_PATH"):
        require(key not in os.environ, f"Unsupported API locale override: {key}")
    require(os.environ.get("LC_CTYPE", "C.UTF-8") == "C.UTF-8", "Unexpected LC_CTYPE override")
    ctype = locale.setlocale(locale.LC_CTYPE)
    codeset = locale.nl_langinfo(locale.CODESET)
    require(ctype == "C.UTF-8", f"Unexpected active LC_CTYPE: {ctype}")
    require(codeset == "UTF-8", f"Unexpected active codeset: {codeset}")
    available = sorted(subprocess.check_output(["/usr/bin/locale", "-a"], text=True).splitlines())
    require(available == ["C", "C.utf8", "POSIX"], f"Unqualified locale inventory: {available}")
    return {"ctype": ctype, "codeset": codeset, "available": available}


def require_safe_fts5(version: tuple[int, ...], enabled: bool, consumer: str) -> None:
    # CVE-2026-159452 affects SQLite before 3.55.0 with FTS5 compiled in.
    require(not enabled or version >= (3, 55, 0), f"Unqualified SQLite FTS5 in {consumer}: {version}")


# The reviewed Linux image contains two Python extensions and five native
# libraries. Check the filesystem and the API process independently. A new
# wheel, library or static Python parser needs an explicit review.
def native_paths() -> dict[str, Path]:
    system = Path("/usr/lib") / sysconfig.get_config_var("MULTIARCH")
    extensions = Path(sysconfig.get_config_var("DESTSHARED"))
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    paths = {
        "sqlite": system / "libsqlite3.so.0",
        "expat": system / "libexpat.so.1",
        "expatw": system / "libexpatw.so.1",
        "_sqlite3": extensions / f"_sqlite3{suffix}",
        "pyexpat": extensions / f"pyexpat{suffix}",
    }
    for owner in ("rasterio", "pyproj"):
        directory = Path(sysconfig.get_path("platlib")) / f"{owner}.libs"
        matches = list(directory.glob("libsqlite3*.so*"))
        require(len(matches) == 1 and not matches[0].is_symlink(), f"Unexpected {owner} SQLite layout: {matches}")
        paths[owner] = matches[0]
    resolved = {name: path.resolve(strict=True) for name, path in paths.items()}
    require(len(set(resolved.values())) == len(paths), "Unexpected native library alias")
    return resolved


def is_native_copy(path: Path) -> bool:
    name = path.name.lower()
    return ".so" in name and ("sqlite" in name or "expat" in name)


def check_inventory(paths: dict[str, Path], installed: set[Path], loaded: set[Path]) -> None:
    expected = set(paths.values())
    require(installed == expected, f"Unreviewed SQLite/Expat installation: {installed ^ expected}")
    # The Debian wide-character Expat library is checked separately using ctypes.
    required = expected - {paths["expatw"]}
    require(required <= loaded <= expected, f"Unreviewed SQLite/Expat mappings: {loaded ^ required}")


def verify_inventory() -> dict[str, Path]:
    paths = native_paths()
    installed = {
        path.resolve(strict=True)
        for root in ("/usr", "/app", "/opt")
        for path in Path(root).rglob("*.so*") if is_native_copy(path)
    }
    loaded = set()
    for row in Path("/proc/self/maps").read_text().splitlines():
        fields = row.split(maxsplit=5)
        if len(fields) == 6 and is_native_copy(Path(fields[5])):
            loaded.add(Path(fields[5]).resolve(strict=True))
    check_inventory(paths, installed, loaded)
    return paths


def check_sqlite_features(owner: str, version: str, fts5: bool, session: bool) -> None:
    expected = {"sqlite": "3.55.0", "pyproj": "3.53.4", "rasterio": "3.50.4"}
    require(expected.get(owner) == version, f"Unreviewed SQLite in {owner}: {version}")
    require_safe_fts5(tuple(map(int, version.split("."))), fts5, owner)
    if owner != "sqlite":
        require(not fts5 and not session, f"Unexpected FTS5 or SESSION in {owner}")
    else:
        require(fts5 and session, "System SQLite compile options changed")


def inspect_sqlite(owner: str, path: Path) -> dict[str, object]:
    # RTLD_NOLOAD prevents the probe itself from introducing a missing dependency.
    library = ctypes.CDLL(str(path), mode=os.RTLD_NOLOAD)
    library.sqlite3_libversion.restype = ctypes.c_char_p
    version = library.sqlite3_libversion().decode()
    library.sqlite3_compileoption_used.argtypes = [ctypes.c_char_p]
    library.sqlite3_compileoption_used.restype = ctypes.c_int
    fts5 = bool(library.sqlite3_compileoption_used(b"ENABLE_FTS5"))
    session = bool(library.sqlite3_compileoption_used(b"ENABLE_SESSION"))
    require(session == hasattr(library, "sqlite3changeset_apply"), f"Inconsistent SESSION in {owner}")
    check_sqlite_features(owner, version, fts5, session)
    return {"library": path.name, "version": version, "fts5": fts5, "session": session}


def verify_projection() -> dict[str, object]:
    import pyproj

    require(pyproj.__version__ == "3.8.0", f"Unreviewed pyproj: {pyproj.__version__}")
    require(pyproj.proj_version_str == "9.8.1", f"Unreviewed PROJ: {pyproj.proj_version_str}")
    transformer = pyproj.Transformer.from_crs(4326, 2154, always_xy=True)
    require(not transformer.is_network_enabled, "PROJ network access must be disabled")
    x, y = transformer.transform(2.3522, 48.8566, errcheck=True)
    require(abs(x - 652469.023) < 0.01 and abs(y - 6862035.259) < 0.01, "Lambert-93 projection mismatch")
    return {"pyproj": pyproj.__version__, "proj": pyproj.proj_version_str,
            "network": transformer.is_network_enabled, "lambert93": [x, y]}


def verify_backport(package: str) -> str:
    expected = {"libsqlite3-0": "3.55.0-1+droneai1", "libexpat1": "2.11.0-2+droneai1"}
    label = "SQLite" if package == "libsqlite3-0" else "Expat"
    installed = subprocess.check_output(
        ["dpkg-query", "--show", "--showformat=${Version}", package], text=True
    ).strip()
    require(installed == expected[package], f"Unqualified {label} package: {installed}")
    changes = subprocess.check_output(["dpkg", "--verify", package], text=True)
    # Debian slim excludes documentation at unpack time. Never ignore a
    # changed file, a missing library or an unexpected diagnostic.
    problems = [line for line in changes.splitlines()
                if not line.startswith(f"missing     /usr/share/doc/{package}/")]
    require(not problems, f"{package} files missing or modified: {problems}")
    return installed


def verify_binding(extension: Path, system: Path, symbol: str) -> None:
    """The Python extension must resolve the symbol from this already mapped library."""
    consumer = ctypes.CDLL(str(extension), mode=os.RTLD_NOLOAD)
    library = ctypes.CDLL(str(system), mode=os.RTLD_NOLOAD)
    require(hasattr(consumer, symbol), f"Missing {extension.name} binding for {symbol}")
    actual = ctypes.cast(getattr(consumer, symbol), ctypes.c_void_p).value
    expected = ctypes.cast(getattr(library, symbol), ctypes.c_void_p).value
    require(actual is not None and actual == expected, f"Unexpected {extension.name} binding for {symbol}")


def verify_sqlite() -> dict[str, object]:
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    installed = verify_backport("libsqlite3-0")
    require_safe_fts5(sqlite3.sqlite_version_info, True, "Python")
    with sqlite3.connect(":memory:") as database:
        database.execute("CREATE VIRTUAL TABLE pages USING fts5(body)")
        database.execute("INSERT INTO pages VALUES (?)", ("drone mapping",))
        result = database.execute("SELECT body FROM pages WHERE pages MATCH 'drone'").fetchall()
        require(result == [("drone mapping",)], "SQLite FTS5 roundtrip failed")
        database.execute("UPDATE pages SET body = 'drone aerial survey'")
        database.execute("INSERT INTO pages VALUES ('survey')")
        database.execute("DELETE FROM pages WHERE body = 'survey'")
        nearby = database.execute("SELECT body FROM pages WHERE pages MATCH 'NEAR(drone survey, 2)'").fetchall()
        require(nearby == [("drone aerial survey",)], "SQLite FTS5 proximity query failed")
        database.execute("INSERT INTO pages(pages) VALUES ('integrity-check')")

    # Exercise a real GDAL SQLite consumer, not just dlopen/import success.
    with tempfile.TemporaryDirectory(prefix="api-sqlite-") as directory:
        path = Path(directory) / "roundtrip.gpkg"
        pixels = np.arange(256, dtype=np.uint8).reshape(16, 16)
        with rasterio.open(path, "w", driver="GPKG", width=16, height=16,
                           count=1, dtype="uint8", crs="EPSG:4326",
                           transform=from_origin(2, 46, 0.001, 0.001),
                           TILE_FORMAT="PNG") as dataset:
            dataset.write(pixels, 1)
        with rasterio.open(path) as dataset:
            require(np.array_equal(dataset.read(1), pixels), "GDAL GeoPackage pixel roundtrip failed")
            require(dataset.crs.to_epsg() == 4326, "GDAL GeoPackage CRS roundtrip failed")
    return {"package": installed, "python": sqlite3.sqlite_version,
            "fts5_roundtrip": True, "geopackage_roundtrip": True}


def verify_acl() -> dict[str, object]:
    expected = {"libacl1": "2.4.0-1", "tar": "1.35+dfsg-7"}
    for package, version in expected.items():
        installed = subprocess.check_output(
            ["dpkg-query", "--show", "--showformat=${Version}", package], text=True
        )
        require(installed == version, f"Unqualified {package}: {installed}")
    library = ctypes.CDLL("libacl.so.1", use_errno=True)
    library.acl_from_text.argtypes = [ctypes.c_char_p]
    library.acl_from_text.restype = ctypes.c_void_p
    library.acl_free.argtypes = [ctypes.c_void_p]
    library.acl_free.restype = ctypes.c_int
    library.acl_get_file_at.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    library.acl_get_file_at.restype = ctypes.c_void_p
    library.acl_set_file_at.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_void_p]
    library.acl_set_file_at.restype = ctypes.c_int
    # Linux constants from fcntl.h and the signed ACL 2.4.0 source headers.
    access, nofollow, empty_path = 0x8000, 0x100, 0x1000
    acl = library.acl_from_text(b"user::rw-,user:10002:r--,group::r--,mask::r--,other::---")
    require(bool(acl), "Cannot construct extended ACL")
    try:
        with tempfile.TemporaryDirectory(prefix="api-acl-") as directory:
            root = Path(directory)
            source = root / "source"
            source.write_text("original")
            with source.open("rb") as held:
                result = library.acl_set_file_at(held.fileno(), b"", empty_path, access, acl)
                require(result == 0, f"ACL fd write failed: errno {ctypes.get_errno()}")
            expected_xattr = os.getxattr(source, "system.posix_acl_access")
            directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                read_acl = library.acl_get_file_at(directory_fd, b"source", nofollow, access)
                require(bool(read_acl), "ACL directory-relative read failed")
                library.acl_free(read_acl)
                (root / "link").symlink_to("source")
                read_link = library.acl_get_file_at(directory_fd, b"link", nofollow, access)
                if read_link:
                    library.acl_free(read_link)
                require(not read_link, "ACL nofollow unexpectedly read the symlink target")
                result = library.acl_set_file_at(directory_fd, b"link", nofollow, access, acl)
                require(result == -1, "ACL nofollow unexpectedly wrote the symlink target")
                require(os.getxattr(source, "system.posix_acl_access") == expected_xattr,
                        "Symlink target ACL changed")
            finally:
                os.close(directory_fd)
            # Existing consumers must retain ACLs with the new library. tar is
            # upgraded together because Debian #1141146 fixes its symbol clash.
            subprocess.run(["cp", "--preserve=all", "source", "copy"], cwd=root, check=True)
            subprocess.run(["sed", "-i", "s/original/edited/", "copy"], cwd=root, check=True)
            require((root / "copy").read_text() == "edited", "sed roundtrip failed")
            require(os.getxattr(root / "copy", "system.posix_acl_access") == expected_xattr,
                    "cp/sed lost extended ACL")
            subprocess.run(["tar", "--acls", "-cf", "archive.tar", "source"], cwd=root, check=True)
            (root / "extracted").mkdir()
            subprocess.run(["tar", "--acls", "-xf", "archive.tar", "-C", "extracted"],
                           cwd=root, check=True)
            extracted = root / "extracted/source"
            require(extracted.read_text() == "original", "tar content roundtrip failed")
            require(os.getxattr(extracted, "system.posix_acl_access") == expected_xattr,
                    "tar lost extended ACL")
    finally:
        library.acl_free(acl)
    return {"packages": expected, "fd_and_nofollow": True, "cp_sed_tar_roundtrip": True}



def verify_absent_components() -> dict[str, object]:
    packages = (
        "gzip", "ncurses-bin", "systemd-homed", "systemd",
        "mount", "util-linux", "libmount1", "dpkg-dev", "sqlite3",
    )
    for package in packages:
        result = subprocess.run(
            ["dpkg-query", "--show", "--showformat=${db:Status-Status}", package],
            capture_output=True, text=True, check=False,
        )
        require(result.returncode in (0, 1), f"Cannot inspect package {package}: {result.stderr}")
        require(result.stdout.strip() != "installed", f"Vulnerable component returned: {package}")
    executables = (
        "gzip", "infocmp", "systemd-homed", "homectl",
        "mount", "umount", "nsenter", "dpkg-source", "sqlite3",
    )
    directories = ("/bin", "/sbin", "/usr/bin", "/usr/sbin", "/usr/local/bin",
                   "/usr/local/sbin", "/lib/systemd", "/usr/lib/systemd")
    for executable in executables:
        require(shutil.which(executable) is None, f"Vulnerable executable in PATH: {executable}")
        for directory in directories:
            path = Path(directory) / executable
            require(not path.exists() and not path.is_symlink(), f"Vulnerable executable returned: {path}")
    # Mount-hook defects live in libmount, not UUID. Check the library too,
    # including unpackaged copies in normal dynamic-loader directories.
    for directory in ("/lib", "/usr/lib", "/usr/local/lib"):
        require(not list(Path(directory).glob("**/libmount.so*")), "libmount returned to the runtime")
    return {"absent_packages": packages, "absent_executables": executables, "libmount_absent": True}


def verify_pcre2() -> dict[str, object]:
    installed = subprocess.check_output(
        ["dpkg-query", "--show", "--showformat=${Version}", "libpcre2-8-0"], text=True
    ).strip()
    minimum = "10.46-1~deb13u2"
    result = subprocess.run(
        ["dpkg", "--compare-versions", installed, "ge", minimum], check=False
    )
    require(result.returncode == 0, f"Vulnerable PCRE2 package: {installed}; need >= {minimum}")
    # Exercise grep's linked PCRE2 library, not Python's unrelated regex engine.
    matched = subprocess.check_output(
        ["grep", "-Po", "(?<=drone-)[0-9]+"], input="drone-42\n", text=True
    )
    require(matched == "42\n", "PCRE2 lookbehind consumer check failed")
    return {"package": installed, "minimum": minimum, "grep_pcre_roundtrip": True}


def check_xml_versions(py_version: str, parser_version: str) -> None:
    require(py_version == "expat_2.11.0", f"Unreviewed pyexpat: {py_version}")
    require(parser_version == "Expat 2.11.0", f"Unreviewed ElementTree parser: {parser_version}")


def verify_expat(paths: dict[str, Path]) -> dict[str, object]:
    import pyexpat
    from xml.etree import ElementTree

    from shared.safe_xml import parse_xml

    installed = verify_backport("libexpat1")
    verify_binding(paths["pyexpat"], paths["expat"], "XML_ParserCreate_MM")
    versions = {}
    for name in ("expat", "expatw"):
        library = ctypes.CDLL(str(paths[name]))
        library.XML_ExpatVersion.restype = ctypes.c_char_p
        versions[name] = library.XML_ExpatVersion().decode()
        require(versions[name] == "expat_2.11.0", f"Unreviewed {name}: {versions[name]}")
    parser_version = ElementTree.XMLParser().version
    check_xml_versions(pyexpat.EXPAT_VERSION, parser_version)
    root = parse_xml("<markers><marker id='1'/></markers>")
    marker = root.find("marker")
    require(marker is not None and marker.attrib.get("id") == "1", "Expat XML roundtrip failed")
    for encoding in ("utf-8", "utf-16"):
        try:
            parse_xml("<!DOCTYPE markers><markers/>".encode(encoding))
        except ValueError as exc:
            require("entity declarations" in str(exc), f"Unexpected XML failure: {exc}")
        else:
            raise RuntimeError(f"DTD accepted in {encoding}")
    return {"package": installed, "runtime": versions["expat"], "wide": versions["expatw"],
            "pyexpat": pyexpat.EXPAT_VERSION, "elementtree": parser_version,
            "xml_roundtrip": True, "dtd_rejected": True, "system_binding": True}


# SHA-256 of the reviewed linux/amd64 binaries in the API build. Compare
# actual bytes as well as the dpkg metadata before accepting any VEX claim.
LIBRARY_SHA256 = {
    "expat": "c1a0760e1915cfcb98420b007258e2e31a14d65e754d09f4bc398d110f075f65",
    "expatw": "52764fab2340bb70201c7f77534afb15bf68a2adb988732e858d4eebb6be0964",
    "sqlite": "55d93624df48bc18a9fe733ab6f8f924797fa2cf6d4fd8fddb6f4ee603adc426",
    "acl": "f8bae3fdb384de06c68660b7b67e7b76d23692a38a31b8da115178a921e3d18e",
}


def verify_library_hashes(paths: dict[str, Path]) -> dict[str, str]:
    system = Path("/usr/lib") / sysconfig.get_config_var("MULTIARCH")
    libraries = {**paths, "acl": system / "libacl.so.1"}
    hashes = {}
    for name, expected in LIBRARY_SHA256.items():
        with libraries[name].open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        require(hashes[name] == expected, f"Unreviewed API library bytes: {name}")
    return hashes


def main() -> None:
    require(os.getuid() == 10001, "Qualification must run as service UID 10001")
    # A mounted promotion check runs from /opt. Import the same API as Uvicorn
    # so the mapping check sees the actual process before any ctypes probes.
    sys.path.append("/app")
    locale_result = verify_locale()
    importlib.import_module("app4-dashboard.api.main")
    projection = verify_projection()
    sqlite = verify_sqlite()
    paths = verify_inventory()
    verify_binding(paths["_sqlite3"], paths["sqlite"], "sqlite3_open_v2")
    sqlite["system_binding"] = True
    sqlite["system"] = inspect_sqlite("sqlite", paths["sqlite"])
    for owner in ("rasterio", "pyproj"):
        sqlite[owner] = [inspect_sqlite(owner, paths[owner])]
    print(json.dumps({
        "locale": locale_result,
        "projection": projection,
        "native_paths": {key: str(path) for key, path in paths.items()},
        "library_sha256": verify_library_hashes(paths),
        "components": verify_absent_components(),
        "sqlite": sqlite,
        "acl": verify_acl(),
        "expat": verify_expat(paths),
        "pcre2": verify_pcre2(),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
