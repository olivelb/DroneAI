"""Version and runtime inventory contracts for the Linux API image."""

from pathlib import Path

import pytest

from scripts.ci import verify_api_runtime as runtime


@pytest.mark.parametrize(("owner", "version"), [("pyproj", "3.53.4"), ("rasterio", "3.50.4")])
def test_private_sqlite_requires_reviewed_version_and_both_features_absent(owner, version):
    runtime.check_sqlite_features(owner, version, False, False)
    with pytest.raises(RuntimeError, match="FTS5"):
        runtime.check_sqlite_features(owner, version, True, False)
    with pytest.raises(RuntimeError, match="SESSION"):
        runtime.check_sqlite_features(owner, version, False, True)
    with pytest.raises(RuntimeError, match="Unreviewed"):
        runtime.check_sqlite_features(owner, "3.55.0", False, False)


def test_system_sqlite_and_previous_pyproj_wheel_are_distinct():
    runtime.check_sqlite_features("sqlite", "3.55.0", True, True)
    with pytest.raises(RuntimeError, match="compile options"):
        runtime.check_sqlite_features("sqlite", "3.55.0", False, True)
    with pytest.raises(RuntimeError, match="Unreviewed"):
        runtime.check_sqlite_features("pyproj", "3.46.1", True, False)


def test_python_and_elementtree_versions_must_both_match_the_measured_parser():
    runtime.check_xml_versions("expat_2.11.0", "Expat 2.11.0")
    with pytest.raises(RuntimeError, match="pyexpat"):
        runtime.check_xml_versions("expat_2.9.0", "Expat 2.11.0")
    with pytest.raises(RuntimeError, match="ElementTree"):
        runtime.check_xml_versions("expat_2.11.0", "Expat 2.9.0")


@pytest.mark.parametrize("filename", ["libsqlite3-private.so.0", "libexpat.so.1", "pyexpat.abi3.so"])
def test_extra_installed_or_loaded_copies_block_the_image(filename):
    paths = {"pyproj": Path("/pyproj.libs/libsqlite3.so"), "expatw": Path("/lib/libexpatw.so.1")}
    installed = set(paths.values())
    loaded = {paths["pyproj"]}
    runtime.check_inventory(paths, installed, loaded)
    runtime.check_inventory(paths, installed, installed)
    other = Path("/opt/vendor") / filename
    assert runtime.is_native_copy(other)
    with pytest.raises(RuntimeError, match="installation"):
        runtime.check_inventory(paths, installed | {other}, loaded)
    with pytest.raises(RuntimeError, match="mappings"):
        runtime.check_inventory(paths, installed, loaded | {other})
    with pytest.raises(RuntimeError, match="mappings"):
        runtime.check_inventory(paths, installed, set())


def test_pinned_api_projection_reference(monkeypatch):
    import pyproj

    monkeypatch.setattr(pyproj.Transformer, "is_network_enabled", property(lambda self: False))
    projection = runtime.verify_projection()
    assert projection["pyproj"] == "3.8.0"
    monkeypatch.setattr(pyproj.Transformer, "is_network_enabled", property(lambda self: True))
    with pytest.raises(RuntimeError, match="network"):
        runtime.verify_projection()


@pytest.mark.parametrize(("name", "version"), [("libexpat1", "2.11.0-2"), ("libsqlite3-0", "3.55.0-1")])
def test_backport_requires_reviewed_revision_and_intact_package(monkeypatch, name, version):
    installed = version
    changes = f"missing     /usr/share/doc/{name}/changelog.gz"
    monkeypatch.setattr(runtime.subprocess, "check_output",
                        lambda cmd, **kwargs: installed if cmd[0] == "dpkg-query" else changes)
    with pytest.raises(RuntimeError, match="Unqualified"):
        runtime.verify_backport(name)
    installed += "+droneai1"
    assert runtime.verify_backport(name) == installed
    changes = "??5?????? /usr/lib/modified.so"
    with pytest.raises(RuntimeError, match="modified"):
        runtime.verify_backport(name)


def test_python_extension_must_use_the_reviewed_library(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    system = ctypes.CFUNCTYPE(ctypes.c_int)(lambda: 1)
    embedded = ctypes.CFUNCTYPE(ctypes.c_int)(lambda: 1)
    libs = {"pyexpat": SimpleNamespace(parser=system), "expat": SimpleNamespace(parser=system)}
    monkeypatch.setattr(runtime.ctypes, "CDLL", lambda name, **kwargs: libs[name])
    runtime.verify_binding(Path("pyexpat"), Path("expat"), "parser")
    del libs["pyexpat"].parser
    with pytest.raises(RuntimeError, match="Missing pyexpat binding"):
        runtime.verify_binding(Path("pyexpat"), Path("expat"), "parser")
    libs["pyexpat"].parser = embedded
    with pytest.raises(RuntimeError, match="binding"):
        runtime.verify_binding(Path("pyexpat"), Path("expat"), "parser")
