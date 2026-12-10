"""RAM detection and pool-size recommendation for Manual solve."""
import sys
import types

import pytest

from zcode_gateway import manual_solve

GIB = 1024 ** 3


def _no_psutil(monkeypatch):
    # None in sys.modules makes `import psutil` raise ImportError.
    monkeypatch.setitem(sys.modules, "psutil", None)


def test_detect_memory_prefers_psutil(monkeypatch):
    fake = types.SimpleNamespace(
        virtual_memory=lambda: types.SimpleNamespace(total=16 * GIB, available=8 * GIB))
    monkeypatch.setitem(sys.modules, "psutil", fake)
    assert manual_solve.detect_memory() == {"total_gb": 16.0, "available_gb": 8.0}


def test_detect_memory_linux_meminfo_fallback(tmp_path, monkeypatch):
    _no_psutil(monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16777216 kB\n"
                       "MemFree:         1048576 kB\n"
                       "MemAvailable:    8388608 kB\n")
    monkeypatch.setattr(manual_solve, "MEMINFO", str(meminfo))
    assert manual_solve.detect_memory() == {"total_gb": 16.0, "available_gb": 8.0}


def test_detect_memory_macos_sysconf_fallback(monkeypatch):
    _no_psutil(monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    pages = {"SC_PHYS_PAGES": 4 * 1024 * 1024, "SC_PAGE_SIZE": 4096}   # 16 GiB
    monkeypatch.setattr(manual_solve.os, "sysconf", lambda name: pages[name])
    assert manual_solve.detect_memory() == {"total_gb": 16.0, "available_gb": None}


def test_detect_memory_unknown_platform_returns_zero(monkeypatch):
    _no_psutil(monkeypatch)
    monkeypatch.setattr(sys, "platform", "someunknown")
    monkeypatch.setattr(manual_solve.os, "sysconf",
                        lambda name: (_ for _ in ()).throw(ValueError(name)))
    assert manual_solve.detect_memory() == {"total_gb": 0.0, "available_gb": None}
    rec = manual_solve.recommend_pool_cap()
    assert rec["cap"] == 1
    assert "could not be detected" in rec["warning"]


@pytest.mark.parametrize("total_gb,expected", [
    (2, 1), (4, 1), (8, 4), (12, 7), (16, 10), (32, 16), (64, 16)])
def test_recommend_pool_cap_table(total_gb, expected):
    assert manual_solve.recommend_pool_cap(total_gb)["cap"] == expected


@pytest.mark.parametrize("total_gb,available_gb,expected", [
    (16, 2.73, 2),     # busy host: what is free right now wins over the total
    (16, 8.0, 10),     # 8 GB free still fits the total-based answer
    (16, 0.5, 1),      # almost nothing free -> minimum, never zero
    (32, 40.0, 16),    # plenty free: the total-based cap and hard cap win
])
def test_recommend_uses_free_ram_at_call_time(total_gb, available_gb, expected):
    assert manual_solve.recommend_pool_cap(
        total_gb, available_gb=available_gb)["cap"] == expected


def test_recommend_pool_cap_is_clamped_to_hard_cap():
    assert manual_solve.recommend_pool_cap(4096)["cap"] == manual_solve.MAX_CAP


def test_recommend_pool_cap_is_clamped_to_minimum():
    assert manual_solve.recommend_pool_cap(1)["cap"] == manual_solve.MIN_CAP


def test_recommend_warns_when_available_is_low():
    rec = manual_solve.recommend_pool_cap(16, available_gb=1.0)
    assert "free right now" in rec["warning"]


def test_recommend_warns_when_exits_are_fewer_than_cap():
    rec = manual_solve.recommend_pool_cap(16, exits=3)
    assert rec["cap"] == 10
    assert "Only 3 exits" in rec["warning"]


def test_recommend_does_not_warn_when_exits_cover_the_cap():
    assert manual_solve.recommend_pool_cap(16, exits=10)["warning"] == ""
