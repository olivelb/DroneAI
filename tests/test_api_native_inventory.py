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
    runtime.check_xml_versions("expat_2.9.0", "Expat 2.9.0")
    with pytest.raises(RuntimeError, match="pyexpat"):
        runtime.check_xml_versions("expat_2.8.0", "Expat 2.9.0")
    with pytest.raises(RuntimeError, match="ElementTree"):
        runtime.check_xml_versions("expat_2.9.0", "Expat 2.11.0")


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
