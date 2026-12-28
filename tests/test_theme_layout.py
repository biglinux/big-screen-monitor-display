"""Texts of the information themes: inside the panel, one beside the other."""

import itertools
import re
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from PIL import ImageDraw

from bsmd import dashboard, gkrellm, legacy_themes, settings, telemetry, themes

SIZES = [(320, 240), (480, 320), (320, 480), (240, 320), (800, 480), (1920, 480)]
GPU = {"path": "/x", "name": "NVIDIA GeForce RTX 4090 Laptop GPU", "usage_known": True, "percent": 100.0,
       "temp": "108 °C", "temp_value": 108.0, "mem_used_mb": 24000, "mem_total_mb": 24576, "power_w": 450.0,
       "clock_mhz": 2900, "usage_history": [100.0] * 30, "mem_history": [97.0] * 30}
FULL = {"valid": True, "cpu_percent": 100.0, "cpu_user": 70.0, "cpu_system": 30.0, "disk_io_kbs": 900000.0,
        "cpu_temp": "108 °C", "cpu_temp_value": 108.0, "cpu_power_w": 253.0,
        "cpu_freq_mhz": 5800.0, "ram_total_mb": 128000, "ram_used_mb": 125400, "ram_percent": 100.0,
        "swap_total_mb": 64000, "swap_used_mb": 62000, "swap_percent": 100.0, "disk_used_gb": 1890.0,
        "disk_total_gb": 1906.0, "disk_percent": 100.0, "net_rx_mbps": 7992.0, "net_tx_mbps": 7992.0,
        "load_avg": (100.25, 100.25, 100.25), "proc_count": 1800, "hostname": "workstation-desktop",
        "kernel": "6.18.68-1-generic", "gpus": [GPU], "active_gpu_idx": 0, "power_profile": "performance",
        "cpu_cores_percent": [100.0] * 16, "procs": [], "procs_mem": [],
        "net_ifaces": {name: {"rx": 7992.0, "tx": 7992.0} for name in ("enp7s0", "tailscale0")}}
MACHINES = {"full": {}, "no_gpu": {"gpus": []}, "no_gpu_no_swap": {"gpus": [], "swap_total_mb": 0},
            "intel": {"gpus": [dict(GPU, usage_known=False, percent=0.0, mem_used_mb=0, mem_total_mb=0)]},
            "starting": dict.fromkeys(FULL, 0) | {"valid": False, "gpus": [], "load_avg": (0, 0, 0),
                                                  "cpu_temp_value": None, "hostname": "", "kernel": ""}}


@pytest.fixture
def written(monkeypatch):
    """Every text drawn, as (text, ink box, canvas size); a filled box painted over one fails."""
    texts = []
    draw_text, draw_box = ImageDraw.ImageDraw.text, ImageDraw.ImageDraw.rectangle

    def cover(self, xy, fill=None, *args, **kwargs):
        x0, y0, x1, y1 = xy
        for text, box, canvas in texts if fill else ():
            covered = min(box[2], x1) - max(box[0], x0), min(box[3], y1) - max(box[1], y0)
            assert canvas != self.im.size or min(covered) <= 0, (canvas, text, "is painted over", covered)
        return draw_box(self, xy, fill, *args, **kwargs)

    def spy(self, xy, text, fill=None, font=None, anchor=None, *args, **kwargs):
        if str(text).strip() and not kwargs.get("stroke_width"):
            texts.append((text, self.textbbox(xy, text, font=font, anchor=anchor), self.im.size))
        return draw_text(self, xy, text, fill, font, anchor, *args, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rectangle", cover)
    return texts


def draw(monkeypatch, theme, size, machine="full", shape="rect", **overrides):
    for key, value in dict(FULL, boot_time=time.time() - 86400 * 120, **MACHINES[machine]).items():
        monkeypatch.setitem(telemetry.SYSTEM_STATS, key, value)
    monkeypatch.setattr(gkrellm, "partitions", lambda: [("/home", 45.0, 900.0, 2000.0)])
    gkrellm._CACHE.pop("partitions", None)
    values = dict(settings.defaults(), theme=theme, **overrides)
    return themes.render_for_panel(themes.create(theme), *size, values, SimpleNamespace(shape=shape))


def assert_readable(texts, where):
    assert texts, where
    for text, box, (width, height) in texts:
        assert box[0] >= 0 and box[1] >= 0 and box[2] <= width + 1 and box[3] <= height + 1, (where, text, box)
    for (one, a, _size), (other, b, _size) in itertools.combinations(texts, 2):
        shared = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        assert one == other or min(shared) <= 1, (where, one, other, shared)


@pytest.mark.parametrize("machine", ["full", "no_gpu", "no_gpu_no_swap", "intel"])
@pytest.mark.parametrize("theme", ["standard", "planet", "old_computer", "gkrellm"])
def test_texts_stay_apart(monkeypatch, written, theme, machine):
    for size in SIZES:
        written.clear()
        draw(monkeypatch, theme, size, machine, std_text_size="large")
        assert_readable(written, (theme, size))
    if theme != "standard":
        written.clear()
        draw(monkeypatch, theme, (480, 480), machine, shape="round")
        assert_readable(written, (theme, "round"))


def test_graph_and_figure_show_the_same_card(monkeypatch):
    """The sampler rotates the cards: each keeps its own history."""
    charts = []
    monkeypatch.setattr(dashboard.Painter, "history",
                        lambda self, box, values, color, *args, **kwargs: charts.append(list(values)))
    cards = [dict(GPU, usage_known=False, usage_history=[0.0] * 30), dict(GPU, usage_history=[91.0] * 30)]
    monkeypatch.setitem(MACHINES, "two", {"gpus": cards, "active_gpu_idx": 1})
    monkeypatch.setattr(telemetry, "GPU_USAGE_HISTORY", [45.0] * 30)
    draw(monkeypatch, "standard", (800, 480), "two", std_side_panel="graphs", std_history=False)
    assert [91.0] * 30 in charts and [45.0] * 30 not in charts


@pytest.mark.parametrize("theme", ["standard", "planet", "old_computer", "gkrellm"])
def test_unknown_readings_are_dashes(monkeypatch, written, theme):
    """Before the first sample, and for a GPU that reports neither its use nor its memory."""
    draw(monkeypatch, theme, (800, 480), "starting")
    assert not [text for text, _box, _size in written if re.search(r"\b0(\.0)?(%|K| ?GB?| KB/s| kb/s)", text)]
    written.clear()
    draw(monkeypatch, theme, (800, 480), "intel")
    assert not [text for text, _box, _size in written if re.search(r"\b0%", text)]
    assert any("\u2014" in text for text, _box, _size in written)


def test_planet_is_painted_once_a_minute(monkeypatch):
    minutes = []
    sun = legacy_themes._planet_sun_position
    monkeypatch.setattr(legacy_themes, "_planet_sun_position", lambda when: minutes.append(when) or sun(when))
    legacy_themes._planet_sky.cache_clear()
    legacy_themes._planet_globe.cache_clear()
    for second in (5, 20, 59):
        monkeypatch.setattr(legacy_themes, "ASTRONOMY_TIME", datetime(2030, 5, 1, 12, 0, second))
        draw(monkeypatch, "planet", (480, 320))
    drawn = len(minutes)
    monkeypatch.setattr(legacy_themes, "ASTRONOMY_TIME", datetime(2030, 5, 1, 12, 1))
    draw(monkeypatch, "planet", (480, 320))
    assert len(minutes) == 2 * drawn


@pytest.mark.parametrize("size", [(160, 80), (80, 160), (120, 240)])
@pytest.mark.parametrize("machine", ["full", "no_gpu"])
def test_tiny_panel_texts_stay_apart(monkeypatch, written, machine, size):
    for unit in ("c", "f"):
        written.clear()
        draw(monkeypatch, "standard", size, machine, std_temp_unit=unit, std_clock_24h=False)
        assert_readable(written, (size, unit))


def test_tiny_panel_follows_the_theme_options(monkeypatch, written):
    def texts(machine="full", theme="standard", **options):
        written.clear()
        draw(monkeypatch, theme, (160, 80), machine, **options)
        return [text for text, _box, _size in written]
    assert "100% 226°F" in texts(std_temp_unit="f")
    # Many languages, pt_BR among them, have no %p.
    monkeypatch.setattr(time, "strftime",
                        lambda form, *at, real=time.strftime: real(form.replace("%p", ""), *at))
    assert texts(std_clock_24h=False)[0].endswith((" AM", " PM"))
    assert "CPU" not in texts(std_show_cpu=False) and "CPU" in texts(theme="planet", std_show_cpu=False)
    assert texts("starting").count("—") == 3
    monkeypatch.setitem(MACHINES, "two", {"active_gpu_idx": 1, "gpus": [
        dict(GPU, usage_known=False), dict(GPU, percent=91.0)]})
    assert "91%" in texts("two")
