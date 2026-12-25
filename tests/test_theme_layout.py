"""Texts of the information themes: inside the panel, one beside the other."""

import itertools
import time
from types import SimpleNamespace

import pytest
from PIL import ImageDraw

from bsmd import dashboard, settings, telemetry, themes

SIZES = [(320, 240), (480, 320), (320, 480), (240, 320), (800, 480), (1920, 480)]
GPU = {"path": "/x", "name": "NVIDIA GeForce RTX 4090 Laptop GPU", "usage_known": True, "percent": 100.0,
       "temp": "108 °C", "temp_value": 108.0, "mem_used_mb": 24000, "mem_total_mb": 24576, "power_w": 450.0,
       "clock_mhz": 2900, "usage_history": [100.0] * 30, "mem_history": [97.0] * 30}
FULL = {"valid": True, "cpu_percent": 100.0, "cpu_temp": "108 °C", "cpu_temp_value": 108.0, "cpu_power_w": 253.0,
        "cpu_freq_mhz": 5800.0, "ram_total_mb": 128000, "ram_used_mb": 125400, "ram_percent": 100.0,
        "swap_total_mb": 64000, "swap_used_mb": 62000, "swap_percent": 100.0, "disk_used_gb": 1890.0,
        "disk_total_gb": 1906.0, "disk_percent": 100.0, "net_rx_mbps": 7992.0, "net_tx_mbps": 7992.0,
        "load_avg": (100.25, 100.25, 100.25), "proc_count": 1800, "hostname": "workstation-desktop",
        "kernel": "6.18.68-1-generic", "gpus": [GPU], "active_gpu_idx": 0, "power_profile": "performance",
        "cpu_cores_percent": [100.0] * 16}
MACHINES = {"full": {}, "no_gpu": {"gpus": []}, "no_gpu_no_swap": {"gpus": [], "swap_total_mb": 0}}


@pytest.fixture
def written(monkeypatch):
    """Every text drawn, as (text, ink box, canvas size)."""
    texts = []
    draw_text = ImageDraw.ImageDraw.text

    def spy(self, xy, text, fill=None, font=None, anchor=None, *args, **kwargs):
        if str(text).strip() and not kwargs.get("stroke_width"):
            texts.append((text, self.textbbox(xy, text, font=font, anchor=anchor), self.im.size))
        return draw_text(self, xy, text, fill, font, anchor, *args, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy)
    return texts


def draw(monkeypatch, theme, size, machine="full", shape="rect", **overrides):
    for key, value in dict(FULL, boot_time=time.time() - 86400 * 120, **MACHINES[machine]).items():
        monkeypatch.setitem(telemetry.SYSTEM_STATS, key, value)
    values = dict(settings.defaults(), theme=theme, **overrides)
    return themes.render_for_panel(themes.create(theme), *size, values, SimpleNamespace(shape=shape))


def assert_readable(texts, where):
    assert texts, where
    for text, box, (width, height) in texts:
        assert box[0] >= 0 and box[1] >= 0 and box[2] <= width + 1 and box[3] <= height + 1, (where, text, box)
    for (one, a, _size), (other, b, _size) in itertools.combinations(texts, 2):
        shared = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        assert one == other or min(shared) <= 1, (where, one, other, shared)


@pytest.mark.parametrize("machine", MACHINES)
@pytest.mark.parametrize("theme", ["standard"])
def test_texts_stay_apart(monkeypatch, written, theme, machine):
    for size in SIZES:
        written.clear()
        draw(monkeypatch, theme, size, machine, std_text_size="large")
        assert_readable(written, (theme, size))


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
