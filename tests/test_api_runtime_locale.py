"""Exercise the locale policy without changing the test process locale."""
import locale
import subprocess

import pytest

from scripts.ci import verify_api_runtime as runtime


@pytest.fixture
def qualified_locale(monkeypatch):
    for key in ("LANG", "LC_ALL", "PYTHONUTF8"):
        monkeypatch.setenv(key, "1" if key == "PYTHONUTF8" else "C.UTF-8")
    for key in ("LC_CTYPE", "LOCPATH", "GCONV_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(locale, "setlocale", lambda category: "C.UTF-8")
    monkeypatch.setattr(locale, "nl_langinfo", lambda item: "UTF-8")
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: "C\nC.utf8\nPOSIX\n")


def test_api_locale_evidence(qualified_locale):
    result = runtime.verify_locale()
    assert result["available"] == ["C", "C.utf8", "POSIX"]
    assert result["codeset"] == "UTF-8"
    assert result["ctype"] == "C.UTF-8"


@pytest.mark.parametrize("key, value", [
    ("LANG", "yi_US"), ("LC_ALL", "C"), ("LC_CTYPE", "yi_US.CP1255"),
    ("PYTHONUTF8", "0"), ("LOCPATH", "/tmp"), ("GCONV_PATH", "/tmp"),
])
def test_api_rejects_locale_overrides(qualified_locale, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match=key):
        runtime.verify_locale()


@pytest.mark.parametrize("inventory", ["", "C\nPOSIX", "C\nC.utf8\nPOSIX\nyi_US",
                                       "C\nC.utf8\nPOSIX\ncustom.CP1258"])
def test_api_requires_minimal_locale_inventory(qualified_locale, monkeypatch, inventory):
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: inventory)
    with pytest.raises(RuntimeError, match="inventory"):
        runtime.verify_locale()


def test_api_checks_active_codeset_and_ctype(qualified_locale, monkeypatch):
    monkeypatch.setattr(locale, "nl_langinfo", lambda item: "CP1255")
    with pytest.raises(RuntimeError, match="codeset"):
        runtime.verify_locale()
    monkeypatch.setattr(locale, "nl_langinfo", lambda item: "UTF-8")
    monkeypatch.setattr(locale, "setlocale", lambda category: "yi_US")
    with pytest.raises(RuntimeError, match="LC_CTYPE"):
        runtime.verify_locale()


def test_api_rejects_missing_locale_tool(qualified_locale, monkeypatch):
    def unavailable(*args, **kwargs):
        raise FileNotFoundError("locale")

    monkeypatch.setattr(subprocess, "check_output", unavailable)
    with pytest.raises(FileNotFoundError):
        runtime.verify_locale()
