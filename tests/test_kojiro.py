"""Kojiro: model, layout, data, rendering, alerts, wallpapers and the managed store."""

import io
import itertools
import json
import os
import struct
import tracemalloc
import types
import zipfile
import zlib

import pytest
from PIL import Image, ImageChops, ImageStat

from bsmd import settings, telemetry, themes
from bsmd.kojiro import assets, data, engine, layout, model, presets, store, wallpaper, widgets
from bsmd.themes import REGISTRY


@pytest.fixture(scope="module", autouse=True)
def stats():
    collector = telemetry.Collector()
    collector.prime()
    collector.sample_once()


def theme():
    return engine.KojiroTheme(REGISTRY["kojiro"])


class DemoCtx:
    demo = True
    target_fps = 8.0


# ------------------------------------------------------------------ model

def test_presets_are_valid_and_complete():
    for name in presets.names():
        config = presets.build(name)
        clean, problems = model.validate(config)
        assert problems == [], (name, problems)
        assert clean["layouts"]["landscape"], name


def test_cyberpunk_has_every_required_widget():
    types = {w["type"] for w in presets.build("cyberpunk")["layouts"]["landscape"]}
    assert {"ram", "swap", "cpu", "gpu", "fan", "encdec", "disk", "net_down", "net_up", "clock", "distro"} <= types


def test_validation_repairs_damaged_config():
    config = presets.build("cyberpunk")
    config["wallpaper"]["source"] = "../../etc/shadow"
    config["wallpaper"]["zoom"] = 9000
    config["theme"]["speed"] = "fast"
    widget = config["layouts"]["landscape"][0]
    widget["color"] = "red; rm -rf /"
    widget["style"] = "nonexistent"
    widget["opts"]["show_values"] = "yes"
    config["layouts"]["landscape"].append({"id": "x", "type": "virus"})
    config["layouts"]["landscape"].append({"id": "../bad", "type": "cpu"})
    clean, problems = model.validate(config)
    assert clean["wallpaper"]["source"] == "builtin:cyberpunk"
    assert clean["wallpaper"]["zoom"] == 400
    assert clean["theme"]["speed"] == 100
    first = clean["layouts"]["landscape"][0]
    assert first["color"] == model.COMMON["color"][2] and first["style"] == "bar_segmented"
    assert first["opts"]["show_values"] is True
    assert all(w["id"] != "../bad" and w["type"] != "virus" for w in clean["layouts"]["landscape"])
    assert len(problems) >= 6


@pytest.mark.parametrize("key,bad,repaired", [
    ("x", float("nan"), 0.1), ("x", 9, 1.5), ("x", True, 0.1), ("y", "top", 0.1), ("w", 0, 0.01), ("h", -3, 0.01),
    ("rotation", float("nan"), 0), ("rotation", 900, 180), ("glow", 10 ** 400, 100), ("align", "middle", "left"),
    ("font", "../x", "default"), ("font", "Sans\n", "default"), ("label", "x" * 25, ""), ("label", "a\x1b[2J", ""),
    ("color", "#12345", model.COMMON["color"][2]), ("color", "#123456\n", model.COMMON["color"][2]),
    ("visible", 1, True),
])
def test_bad_widget_value_is_repaired(key, bad, repaired):
    config = {"layouts": {"landscape": [dict(model.new_widget("cpu", "cpu-1"), **{key: bad})]}}
    widget = model.validate(config)[0]["layouts"]["landscape"][0]
    assert widget[key] == repaired and type(widget[key]) is type(repaired)


@pytest.mark.parametrize("bad", [{"id": "a\n"}, {"id": ""}, {"id": 7}, {"type": "virus"}, {"type": ["cpu"]}])
def test_unusable_widget_is_left_out(bad):
    good = model.new_widget("cpu", "cpu-1")
    clean, problems = model.validate({"layouts": {"landscape": [dict(good, **bad), "text", good]}})
    assert [w["id"] for w in clean["layouts"]["landscape"]] == ["cpu-1"] and len(problems) == 2


@pytest.mark.parametrize("source", ["builtin:none", "user:" + "g" * 32, "user:" + "a" * 32 + "\n", "/etc/passwd", 5])
def test_unknown_wallpaper_becomes_the_default(source):
    clean, problems = model.validate({"wallpaper": {"source": source}})
    assert clean["wallpaper"]["source"] == "builtin:cyberpunk" and problems


@pytest.mark.parametrize("ref", [[800], [0, 480], [800, 99999], [800.5, 480], "800x480", [True, 480]])
def test_bad_reference_size_becomes_the_default(ref):
    assert model.validate({"ref": ref})[0]["ref"] == [800, 480]


@pytest.mark.parametrize("name", ["x" * 41, "a\n", 5])
def test_bad_preset_name_becomes_custom(name):
    assert model.validate({"preset": name})[0]["preset"] == "custom"


def test_clock_and_logo_are_centered_by_default():
    for kind in ("clock", "distro"):
        assert model.new_widget(kind, "w")["align"] == "center"
        saved = {"type": kind, "id": "w-1"}
        clean = model.validate({"layouts": {"landscape": [saved, dict(saved, id="w-2", align="left")]}})[0]
        assert [w["align"] for w in clean["layouts"]["landscape"]] == ["center", "left"]


def test_repeated_widget_id_is_left_out():
    twins = [model.new_widget("cpu", "a"), model.new_widget("gpu", "a"), model.new_widget("ram", "b")]
    clean, _problems = model.validate({"layouts": {"landscape": twins}})
    assert [w["type"] for w in clean["layouts"]["landscape"]] == ["cpu", "ram"]


def test_widget_limit():
    widgets_ = [model.new_widget("cpu", f"cpu-{i}") for i in range(model.MAX_WIDGETS + 10)]
    clean, problems = model.validate({"layouts": {"landscape": widgets_}})
    assert len(clean["layouts"]["landscape"]) == model.MAX_WIDGETS
    assert problems


def test_settings_carry_kojiro_and_per_display_override():
    clean, problems = settings.validate({"theme": "kojiro", "kojiro": presets.build("matrix"),
                                         "displays": {"usb-1-1": {"kojiro": presets.build("glass")}}})
    assert not problems
    assert clean["kojiro"]["preset"] == "matrix"
    merged = settings.merged(clean, "usb-1-1")
    assert merged["kojiro"]["preset"] == "glass"
    assert settings.merged(clean, "usb-9-9")["kojiro"]["preset"] == "matrix"


def test_settings_store_keeps_last_valid_file(tmp_path):
    path = tmp_path / "settings.json"
    settings.save({"theme": "kojiro", "brightness": 33}, str(path))
    store_ = settings.SettingsStore(str(path))
    path.write_text('{"theme": "kojiro", "brightn')        # truncated by hand / disk full
    os.utime(path, (1, 1))
    store_.refresh()
    assert store_.get()["brightness"] == 33 and "kept the last valid settings" in store_.problems
    settings.save({"theme": "kojiro", "brightness": 33}, str(path))
    settings.save({"theme": "kojiro", "brightness": 44}, str(path))   # .bak = 33
    path.write_text("{broken")
    settings.save({"theme": "planet"}, str(path))                    # broken file never replaces a good .bak
    assert settings.read_backup(str(path))["brightness"] == 33


def test_nested_preset_file_is_refused(tmp_path):
    path = tmp_path / "preset.json"
    path.write_text('{"config": ' + "[" * 100_000)
    with pytest.raises(store.StoreError):
        store.load_preset_file(str(path))


def test_migrate_handles_future_and_missing_versions():
    assert model.migrate({"version": 99})["version"] == model.VERSION
    assert model.migrate(None)["version"] == model.VERSION


# ------------------------------------------------------------------ layout

@pytest.mark.parametrize("anchor", list(layout.ANCHOR_PARTS) + ["auto"])
@pytest.mark.parametrize("target", [(800, 480), (480, 320), (1920, 480), (480, 800), (160, 80)])
def test_pixels_roundtrip(anchor, target):
    widget = dict(model.new_widget("cpu", "cpu-1"), x=0.6, y=0.2, anchor=anchor)
    box = layout.to_pixels(widget, target, (800, 480))
    back = layout.from_pixels(widget, box, target, (800, 480))
    for key in ("x", "y", "w", "h"):
        assert back[key] == pytest.approx(widget[key], abs=1e-9)


def test_anchors_keep_corners_on_ultrawide():
    tr = dict(model.new_widget("disk", "disk-1"), x=0.72, y=0.04, anchor="tr")
    x, y, w, h = layout.to_pixels(tr, (1920, 480), (800, 480))
    assert x + w == pytest.approx(1920 - 0.04 * 800 * 1.0 - (1 - 0.72 - tr["w"] - 0.04) * 800, abs=1)
    assert w == pytest.approx(tr["w"] * 800)          # uniform scale: circles stay round
    centre = dict(tr, anchor="c", x=0.5 - tr["w"] / 2)
    cx = layout.to_pixels(centre, (1920, 480), (800, 480))
    assert cx[0] + cx[2] / 2 == pytest.approx(960)


def test_same_aspect_scales_proportionally():
    widget = dict(model.new_widget("cpu", "cpu-1"), x=0.3, y=0.3, anchor="br")
    small = layout.to_pixels(widget, (400, 240), (800, 480))
    big = layout.to_pixels(widget, (800, 480), (800, 480))
    assert small == pytest.approx(tuple(v / 2 for v in big))


def test_portrait_reflow_fits_and_keeps_order():
    landscape = presets.build("cyberpunk")["layouts"]["landscape"]
    portrait = layout.reflow_portrait(landscape, (800, 480), (480, 800))
    assert [w["id"] for w in portrait] == [w["id"] for w in landscape]
    for widget in portrait:
        assert -0.01 <= widget["x"] and widget["x"] + widget["w"] <= 1.01
        assert widget["y"] + widget["h"] <= 1.01


def test_align_distribute_snap():
    boxes = {"a": (10, 10, 50, 20), "b": (100, 40, 30, 30), "c": (300, 5, 40, 40)}
    left = layout.align(boxes, "left")
    assert {b[0] for b in left.values()} == {10}
    spread = layout.distribute(boxes, "h")
    gaps = sorted(spread.values())
    assert gaps[1][0] - (gaps[0][0] + gaps[0][2]) == pytest.approx(gaps[2][0] - (gaps[1][0] + gaps[1][2]))
    snapped, guides = layout.snap_box((397, 100, 20, 20), [], (800, 480), threshold=6)
    assert snapped[0] == 400 and ("v", 400) in guides     # left edge 3 px from the canvas centre line
    assert layout.overlaps((0, 0, 10, 10), [(5, 5, 10, 10), (20, 20, 5, 5)]) == [0]


# ------------------------------------------------------------------ data

def test_missing_hardware_is_unavailable_not_invented():
    widget = model.new_widget("fan", "fan-1")
    assert data.metric(widget, {"fans": []}).available is False
    assert data.metric(model.new_widget("encdec", "e"), {"gpus": [{"path": "x", "name": "Intel"}]}).available is False
    swap = data.metric(model.new_widget("swap", "s"), {"swap_total_mb": 0})
    assert swap.available is False and swap.extra.get("no_swap")
    assert data.metric(model.new_widget("gpu", "g"), {"gpus": []}).available is False
    disk = data.metric(dict(model.new_widget("disk", "d"), opts={"mount": "/nope"}), {"disks": {}})
    assert disk.available is False


def test_fan_percent_only_from_pwm():
    fan = data.metric(model.new_widget("fan", "f"), {"fans": [{"id": "c/fan1", "label": "fan1", "rpm": 1200,
                                                               "percent": None}]})
    assert fan.available and fan.big == "1200" and fan.extra["pwm"] is False


def test_gpu_auto_prefers_dedicated_card():
    stats = {"gpus": [{"path": "a", "name": "iGPU", "mem_total_mb": 512, "percent": 1},
                      {"path": "b", "name": "dGPU", "mem_total_mb": 16000, "percent": 50}]}
    metric = data.metric(dict(model.new_widget("gpu", "g"), opts={"index": -1, "show_name": True}), stats)
    assert ("name", "dGPU") in metric.lines
    metric = data.metric(dict(model.new_widget("gpu", "g"), opts={"index": 0, "show_name": True}), stats)
    assert ("name", "iGPU") in metric.lines


def test_temperature_limits_come_from_hardware():
    widget = model.new_widget("cpu", "c")
    metric = data.metric(widget, {"cpu_percent": 10, "cpu_temp_value": 60, "cpu_temp_crit": 100})
    assert metric.crit == 100 and metric.warn == 85
    metric = data.metric(widget, {"cpu_percent": 10, "cpu_temp_value": 60, "cpu_temp_crit": None})
    assert metric.crit == data.DEFAULT_TEMP_CRIT["cpu"]
    custom = data.metric(dict(widget, warn=70, crit=80), {"cpu_percent": 1, "cpu_temp_value": 60})
    assert (custom.warn, custom.crit) == (70, 80)


@pytest.mark.parametrize("unit,expected", [("Mbps", "8.0 Mbps"), ("Gbps", "0.01 Gbps"), ("MB/s", "1.0 MB/s"),
                                           ("KB/s", "977 KB/s"), ("auto_bytes", "977 KB/s")])
def test_rates_never_mix_bits_and_bytes(unit, expected):
    assert data.rate_text(8.0, unit) == expected


def test_needs_follow_visible_widgets():
    widgets_ = [model.new_widget("fan", "f"), dict(model.new_widget("disk", "d"), opts={"mount": "/home"}),
                dict(model.new_widget("processes", "p"), visible=False)]
    needs = data.needs(widgets_)
    assert needs["fans"] and needs["disks"] == {"/home"} and not needs["processes"]


def test_nothing_measured_yet_shows_no_zero():
    before = {"valid": False, "cpu_percent": 0.0, "net_rx_mbps": 0.0, "net_tx_mbps": 0.0}
    for kind in ("cpu", "net_down", "net_up"):
        assert data.metric(model.new_widget(kind, "w"), before).available is False
        assert data.metric(model.new_widget(kind, "w"), dict(before, valid=True)).available


def test_stopped_fan_is_not_a_missing_one():
    fans = [{"id": "a/fan1", "label": "Case", "chip": "nct", "rpm": 0, "percent": 0.0},
            {"id": "a/fan2", "label": "CPU fan", "chip": "nct", "rpm": 0, "percent": 0.0}]
    metric = data.metric(model.new_widget("fan", "f"), {"fans": fans})
    assert metric.available and metric.big == "0%" and metric.extra["label"] == "CPU fan"
    fans[0].update(rpm=700, percent=30.0)
    assert data.metric(model.new_widget("fan", "f"), {"fans": fans}).extra["label"] == "Case"


def test_process_load_is_a_share_of_the_processor():
    stats = {"cpu_cores_percent": [0.0] * 20, "procs": [{"name": "cc1", "cpu_percent": 1920.0}],
             "procs_mem": [{"name": "cc1", "memory_percent": 12.5}]}
    widget = model.new_widget("processes", "p")
    assert data.metric(widget, stats).extra["rows"] == (("cc1", "96.0%"),)
    widget["opts"]["sort"] = "memory"
    assert data.metric(widget, stats).extra["rows"] == (("cc1", "12.5%"),)


def test_every_core_shown_by_default():
    stats = {"cpu_cores_percent": [5.0] * 32}
    assert len(data.metric(model.new_widget("cores", "c"), stats).extra["cores"]) == 32


def test_power_profile_has_a_name():
    widget = model.new_widget("power", "p")
    for raw in ("low-power", "power-saver", "balanced", "performance"):
        assert data.metric(widget, {"power_profile": raw}).big not in ("", "—", raw)
    assert data.metric(widget, {"power_profile": "vendor-turbo"}).big == "vendor-turbo"
    assert data.metric(widget, {"power_profile": ""}).available is False


# ------------------------------------------------------------------ alerts

def test_alert_hysteresis_and_cooldown():
    alert = engine.AlertState()
    assert alert.update(70, 80, 90, 3, 5, now=0) == 0
    assert alert.update(91, 80, 90, 3, 5, now=1) == 2
    assert alert.update(89, 80, 90, 3, 5, now=10) == 2         # within hysteresis
    assert alert.update(85, 80, 90, 3, 5, now=11) == 1         # clearly below crit, cooldown elapsed
    assert alert.update(70, 80, 90, 3, 5, now=12) == 1         # cooldown: no flapping
    assert alert.update(70, 80, 90, 3, 5, now=20) == 0


def test_alert_colour_is_gradual():
    base = (0, 255, 0)
    assert widgets.alert_color(base, 0) == base
    assert widgets.alert_color(base, 1) == widgets.WARN_RGB
    assert widgets.alert_color(base, 2) == widgets.CRIT_RGB
    assert engine.continuous_level(65, 80, 90) == 0
    assert 0 < engine.continuous_level(75, 80, 90) < 1


# ------------------------------------------------------------------ rendering

SIZES = [(800, 480), (480, 320), (1920, 480), (480, 800), (480, 480), (1280, 720), (160, 80), (80, 160)]


@pytest.mark.parametrize("preset", presets.names())
@pytest.mark.parametrize("size", SIZES)
def test_presets_render_everywhere(preset, size):
    image = theme().render(size[0], size[1], {"kojiro": presets.build(preset)}, DemoCtx())
    assert image.size == size and image.mode == "RGB"
    assert len(image.resize((24, 24)).getcolors(4096)) > 8


def test_every_widget_type_and_style_renders():
    for widget_type, spec in model.WIDGET_TYPES.items():
        for style in spec[1]:
            widget = dict(model.new_widget(widget_type, "w-1"), style=style)
            metric = data.metric(widget, data.demo_stats(1000))
            layer, pad = widgets.render(widget, metric, (220, 120), {"font": "default"}, {})
            assert layer.mode == "RGBA" and layer.width >= 220 and pad[0] >= 0, (widget_type, style)
            assert layer.getbbox() is not None, (widget_type, style)


@pytest.fixture
def texts(monkeypatch):
    """[(text asked for, box it was drawn in, text drawn)] of the widgets rendered in the test."""
    drawn, cut = [], {}
    draw_text, ellipsize = widgets.d.draw_text, widgets.d.ellipsize

    def spy_ellipsize(draw, text, fnt, max_width):
        cut[text] = ellipsize(draw, text, fnt, max_width)
        return cut[text]

    def spy_draw_text(layer, xy, text, *args, **kwargs):
        cut.clear()
        blank = Image.new("RGBA", layer.size)
        draw_text(blank, xy, text, *args, **kwargs)
        if blank.getbbox():
            drawn.append((text, blank.getbbox(), cut.get(text, text)))
        return draw_text(layer, xy, text, *args, **kwargs)
    monkeypatch.setattr(widgets.d, "ellipsize", spy_ellipsize)
    monkeypatch.setattr(widgets.d, "draw_text", spy_draw_text)
    return drawn


def _render_alone(widget, stats, factor=1.0):
    width, height = model.WIDGET_TYPES[widget["type"]][3]
    return widgets.render(widget, data.metric(widget, stats, 1000), (round(width * factor), round(height * factor)),
                          {"font": "default"}, {})


@pytest.mark.parametrize("label", ["", "A label of 24 characters"])
@pytest.mark.parametrize("factor", [1.0, 0.6, 0.4], ids=["800x480", "480x320", "320x240"])
def test_texts_are_whole_and_apart(texts, label, factor):
    stats = data.demo_stats(1000)
    for kind, spec in model.WIDGET_TYPES.items():
        for style in spec[1]:
            widget = dict(model.new_widget(kind, "w-1"), style=style, label=label)
            widget["opts"].update({key: True for key in widget["opts"] if key.startswith("show_")})
            texts.clear()
            _render_alone(widget, stats, factor)
            metric, case = data.metric(widget, stats, 1000), (kind, style)
            names = {metric.title, *(value for name, value in metric.lines if name in ("name", "model"))}
            assert [(text, shown) for text, _box, shown in texts if shown != text and text not in names] == [], case
            if metric.big and kind != "cores" and style != "logo":
                assert metric.big in [text.replace(";", ":") for text, _box, _shown in texts], case
            if metric.title and not label and factor >= 0.6:
                assert metric.title in [text for text, _box, _shown in texts], case
            for (first, a, _), (second, b, _) in itertools.combinations(texts, 2):
                across = min(a[2], b[2]) - max(a[0], b[0])
                down = min(a[3], b[3]) - max(a[1], b[1])
                assert across <= 2 or down <= 3, (case, first, second)


def test_small_boxes_are_drawn():
    """The editor and a package allow boxes a few pixels wide: one that fails would take the theme down."""
    stats = data.demo_stats(1000)
    for kind, spec in model.WIDGET_TYPES.items():
        for style, font_scale in itertools.product(spec[1], (50, 100)):
            widget = dict(model.new_widget(kind, "w-1"), style=style, font_scale=font_scale)
            metric = data.metric(widget, stats, 1000)
            for size in itertools.product((2, 5, 12, 26, 46), repeat=2):
                layer, pad = widgets.render(widget, metric, size, {"font": "default"}, {})
                assert layer.size == (size[0] + 2 * pad[0], size[1] + 2 * pad[1]), (kind, style)


def test_widget_outside_the_panel_is_left_out():
    config = presets.build("minimal")
    config["layouts"]["landscape"] += [dict(model.new_widget("cpu", "out-1"), x=1.2, bg_opacity=0),
                                       dict(model.new_widget("ram", "out-2"), y=-0.5, h=0.1, bg_opacity=0, frost=8)]
    clean, _problems = model.validate(config)
    assert {"out-1", "out-2"} <= {widget["id"] for widget in clean["layouts"]["landscape"]}
    image = theme().render(480, 320, {"kojiro": clean}, DemoCtx())
    assert image.size == (480, 320)


def test_missing_value_says_so(texts):
    for kind, stats, expected in (("fan", {"fans": []}, "—"), ("encdec", {"gpus": []}, "—"),
                                  ("swap", {"swap_total_mb": 0}, data._("no swap"))):
        for style in model.WIDGET_TYPES[kind][1]:
            texts.clear()
            _render_alone(dict(model.new_widget(kind, "w-1"), style=style), stats, 0.6)
            assert expected in [text for text, _box, _shown in texts], (kind, style)


@pytest.mark.parametrize("h24", [True, False])
@pytest.mark.parametrize("text_style", ["normal", "mono"])
def test_only_the_colon_blinks(h24, text_style):
    widget = dict(model.new_widget("clock", "w-1"), style="plain", text_style=text_style, glow=0, shadow=False)
    widget["opts"].update(h24=h24, date=False, weekday=False)
    lit, faint = (widgets.render(widget, data.metric(widget, {}, second), (400, 100), {"font": "default"}, {})[0]
                  for second in (1_700_000_010, 1_700_000_011))
    x0, _y0, x1, _y1 = ImageChops.difference(lit.getchannel("A"), faint.getchannel("A")).getbbox()
    assert x1 - x0 < 30
    ink = lit.getchannel("A")
    assert all(ink.getpixel((x, y)) < 128 or faint.getpixel((x, y))[3] < ink.getpixel((x, y))
               for x in range(x0 + 2, x1 - 2) for y in range(ink.height))


def test_every_chosen_detail_is_drawn(texts):
    widget = model.new_widget("gpu", "w-1")
    widget["opts"].update(show_vram=True, show_power=True)
    wanted = [value for _name, value in data.metric(widget, data.demo_stats(1000), 1000).lines]
    for style in ("text", "bar", "graph_line"):
        texts.clear()
        widgets.render(dict(widget, style=style), data.metric(widget, data.demo_stats(1000), 1000), (760, 70),
                       {"font": "default"}, {})
        shown = " · ".join(text for text, _box, _shown in texts)
        assert all(value in shown for value in wanted), (style, shown)


def test_bold_off_changes_every_style():
    stats = data.demo_stats(1000)
    for style in model.WIDGET_TYPES["cpu"][1]:
        widget = dict(model.new_widget("cpu", "w-1"), style=style)
        assert _render_alone(widget, stats)[0].tobytes() != _render_alone(dict(widget, bold=False), stats)[0].tobytes()


def test_small_blocky_text_uses_whole_letters():
    small = Image.new("RGBA", (200, 40))
    plain = Image.new("RGBA", (200, 40))
    widgets.d.draw_text(small, (2, 2), "CPU 56", 16, (255, 255, 255, 255), "mono", True, "pixel")
    widgets.d.draw_text(plain, (2, 2), "CPU 56", 16, (255, 255, 255, 255), "mono", True, "mono")
    assert small.tobytes() == plain.tobytes()
    widgets.d.draw_text(small, (2, 2), "CPU 56", 30, (255, 255, 255, 255), "mono", True, "pixel")
    assert small.tobytes() != plain.tobytes()


class Panel:
    """A context with the telemetry of the test."""
    demo = False
    target_fps = 8.0

    def __init__(self, **stats):
        self.stats = {"valid": True, **stats}

    def telemetry(self):
        return dict(self.stats)


def _layout(*widgets_, **theme_):
    config = presets.build("minimal")
    config["layouts"]["landscape"] = list(widgets_)
    config["theme"].update(theme_)
    return {"kojiro": model.validate(config)[0]}


@pytest.fixture
def clocks(monkeypatch):
    """Wall and monotonic time the test moves."""
    now = types.SimpleNamespace(wall=1_700_000_010.0, monotonic=5000.0)
    monkeypatch.setattr(engine.time, "time", lambda: now.wall)
    monkeypatch.setattr(engine.time, "monotonic", lambda: now.monotonic)
    return now


def test_hidden_when_unavailable():
    base = theme().render(400, 240, _layout(), Panel())
    fan = model.new_widget("fan", "fan-1")
    assert theme().render(400, 240, _layout(dict(fan, hide_unavailable=True)), Panel()).tobytes() == base.tobytes()
    assert theme().render(400, 240, _layout(fan), Panel()).tobytes() != base.tobytes()


def test_values_follow_after_the_clock_goes_back(clocks):
    kt, panel = theme(), Panel(cpu_percent=37.0)
    settings_ = _layout(model.new_widget("cpu", "cpu-1"), animations=False)
    first = kt.render(400, 240, settings_, panel)
    panel.stats["cpu_percent"] = 99.0
    clocks.wall -= 3600
    clocks.monotonic += 2
    assert kt.render(400, 240, settings_, panel).tobytes() != first.tobytes()


def test_partial_redraw_equals_a_whole_one(clocks):
    kt, panel = theme(), Panel()
    config = presets.build("cyberpunk")
    config["theme"]["animations"] = False
    for widget in config["layouts"]["landscape"]:
        widget["refresh"] = 0.1
    config["layouts"]["landscape"].append(model.new_widget("cpu", "over-1", x=0.02, y=0.28))      # over the others
    settings_ = {"kojiro": model.validate(config)[0]}
    for step in range(5):
        clocks.wall += 1
        clocks.monotonic += 1
        panel.stats = dict(data.demo_stats(step * 3.0), valid=True)
        assert kt.render(480, 320, settings_, panel).tobytes() == \
            theme().render(480, 320, settings_, panel).tobytes(), step


def test_moved_widget_leaves_no_copy(clocks):
    kt = theme()
    for x in (0.1, 0.4):
        settings_ = _layout(dict(model.new_widget("cpu", "cpu-1"), x=x), animations=False)
        settings_["kojiro"]["theme"]["contrast_assist"] = "off"
        moved = kt.render(400, 240, settings_, Panel())
    assert moved.tobytes() == theme().render(400, 240, settings_, Panel()).tobytes()


def test_value_read_when_woken_a_little_early(clocks):
    kt, panel = theme(), Panel(cpu_percent=10.0)
    settings_ = _layout(model.new_widget("cpu", "cpu-1"), animations=False)
    first = kt.render(400, 240, settings_, panel)
    panel.stats["cpu_percent"] = 60.0
    clocks.monotonic += 0.99
    assert kt.render(400, 240, settings_, panel) is not first


def test_unchanged_frame_is_the_same_object(clocks):
    kt, panel = theme(), Panel(cpu_percent=10.0)
    settings_ = _layout(model.new_widget("cpu", "cpu-1"), animations=False)
    first = kt.render(400, 240, settings_, panel)
    before = first.tobytes()
    clocks.monotonic += 1
    assert kt.render(400, 240, settings_, panel) is first
    clocks.monotonic += 1
    panel.stats["cpu_percent"] = 60.0
    assert kt.render(400, 240, settings_, panel) is not first and first.tobytes() == before


def test_turning_fan_draws_no_text_again(clocks, monkeypatch):
    drawn = []
    render = widgets.render
    monkeypatch.setattr(widgets, "render", lambda *args: drawn.append(args[4]) or render(*args))
    kt = theme()
    panel = Panel(fans=[{"id": "a", "label": "CPU", "chip": "x", "rpm": 1200, "percent": 40.0}])
    settings_ = _layout(model.new_widget("fan", "fan-1"), animations=True)
    for _frame in range(80):
        clocks.monotonic += 0.13
        kt.render(400, 240, settings_, panel)
    assert kt.animating and len(drawn) <= 1 + 360 / widgets.d.FAN_BLADES / engine.FAN_STEP
    drawn.clear()
    panel.stats["fans"][0]["rpm"] = 1210
    clocks.monotonic += 3
    kt.render(400, 240, settings_, panel)
    assert len(drawn) == 1


@pytest.mark.parametrize("change", [{"style": "ring"}, {"show_icon": False}, {"opts": {"spin": False}}])
def test_fan_without_blades_does_not_animate(clocks, change):
    kt = theme()
    kt.render(400, 240, _layout(dict(model.new_widget("fan", "fan-1"), **change), animations=True),
              Panel(fans=[{"id": "a", "label": "CPU", "chip": "x", "rpm": 1200, "percent": 40.0}]))
    assert not kt.animating


def _clock_widget(**opts):
    widget = model.new_widget("clock", "clock-1")
    widget["opts"].update(opts)
    return widget


def test_render_waits_for_the_next_change(clocks):
    def rest(*widgets_):
        kt = theme()
        settings_ = _layout(*widgets_)
        kt.render(400, 240, settings_, Panel())
        return kt.frame_interval(settings_, Panel())
    clocks.wall = 1_700_000_010.25          # 20 s before the next minute
    assert rest(_clock_widget()) == pytest.approx(0.76, abs=0.02)
    assert rest(_clock_widget(blink=False, seconds=True)) <= 1.01
    assert rest(_clock_widget(blink=False)) == pytest.approx(engine.LONGEST_REST)
    clocks.wall = 1_700_000_035.0           # 5 s before it
    assert rest(_clock_widget(blink=False)) == pytest.approx(5.01, abs=0.02)
    assert rest(_clock_widget(blink=False), model.new_widget("cpu", "cpu-1")) <= 1.02


def test_digital_text_stays_in_its_width():
    layer = Image.new("RGBA", (300, 60))
    widgets.d.draw_text(layer, (0, 5), "12:34:56", 40, (255, 255, 255, 255), style="digital", max_width=100)
    assert 80 <= layer.getbbox()[2] <= 102


def test_zorder_later_widgets_on_top():
    red = dict(model.new_widget("frame", "a"), style="box", color="#FF0000", x=0.1, y=0.1, w=0.5, h=0.5, glow=0,
               shadow=False, bg="#FF0000", bg_opacity=100)
    blue = dict(red, id="b", color="#0000FF", bg="#0000FF")
    config = presets.build("minimal")
    config["layouts"]["landscape"] = [red, blue]
    config["theme"]["contrast_assist"] = "off"
    image = theme().render(800, 480, {"kojiro": config}, DemoCtx())
    assert image.getpixel((240, 160))[2] > 200            # blue drawn last
    config["layouts"]["landscape"] = [blue, red]
    image = theme().render(800, 480, {"kojiro": config}, DemoCtx())
    assert image.getpixel((240, 160))[0] > 200


def test_steady_frames_reuse_cached_layers():
    kt = theme()
    config = presets.build("cyberpunk")
    config["theme"]["animations"] = False
    kt.render(800, 480, {"kojiro": config}, DemoCtx())
    cached = len(kt.layers)
    kt.render(800, 480, {"kojiro": config}, DemoCtx())
    assert len(kt.layers) <= cached + 6        # only widgets whose values moved
    assert kt.render_ms < 500


def test_round_shape_and_micro_layout():
    micro = engine.micro_layout(presets.build("cyberpunk")["layouts"]["landscape"], (160, 80))
    assert 1 <= len(micro) <= 3 and micro[0]["type"] == "clock"


def test_kojiro_registered_and_selectable():
    assert "kojiro" in settings.THEME_IDS and "kojiro" in themes.REGISTRY
    created = themes.create("kojiro")
    assert isinstance(created, engine.KojiroTheme)


# ------------------------------------------------------------------ wallpapers

@pytest.mark.parametrize("name", model.BUILTIN_WALLPAPERS)
def test_builtin_wallpapers(name):
    image = wallpaper.render({"source": f"builtin:{name}"}, {}, (320, 200))
    assert image.size == (320, 200)


@pytest.mark.parametrize("fit", model.FITS)
def test_wallpaper_fits_and_adjustments(tmp_path, fit):
    png = _image_bytes((300, 100), (200, 50, 50))
    image_id = store.save_wallpaper(png, str(tmp_path))
    settings_ = {key: spec[2] for key, spec in model.WALLPAPER.items()}
    settings_.update({"source": f"user:{image_id}", "fit": fit, "brightness": 120, "blur": 2, "vignette": 40,
                      "protect": 50, "tint_strength": 20, "gamma": 120, "rotation": 90, "mirror": True})
    wallpaper.clear_cache()
    image = wallpaper.render(settings_, {"bg_effect": "scanlines"}, (200, 120), str(tmp_path))
    assert image.size == (200, 120)


@pytest.mark.parametrize("fit", model.FITS)
def test_zoomed_wallpaper_resizes_only_what_is_seen(tmp_path, monkeypatch, fit):
    image_id = store.save_wallpaper(_image_bytes((40, 600)), str(tmp_path))
    settings_ = {key: spec[2] for key, spec in model.WALLPAPER.items()}
    settings_.update(source=f"user:{image_id}", fit=fit, zoom=400, offset_x=30)
    largest, resize = [0], Image.Image.resize

    def spy(image, size, *args, **kwargs):
        largest[0] = max(largest[0], size[0] * size[1])
        return resize(image, size, *args, **kwargs)
    monkeypatch.setattr(Image.Image, "resize", spy)
    wallpaper.clear_cache()
    assert wallpaper.render(settings_, {}, (960, 240), str(tmp_path)).size == (960, 240)
    assert 0 < largest[0] <= 960 * 240


def test_zoom_enlarges_the_built_in_art():
    def art(zoom):
        return wallpaper.render({"source": "builtin:neon_grid", "zoom": zoom}, {}, (400, 240))
    middle = art(100).crop((100, 60, 300, 180)).resize((400, 240), Image.Resampling.LANCZOS)
    difference = ImageChops.difference(middle, art(200))
    assert ImageStat.Stat(difference).mean[0] < 4 < ImageStat.Stat(ImageChops.difference(art(100), art(200))).mean[0]


def test_missing_user_wallpaper_falls_back(tmp_path):
    wallpaper.clear_cache()
    image = wallpaper.render({"source": "user:" + "0" * 32}, {}, (100, 60), str(tmp_path))
    assert image.size == (100, 60)


@pytest.mark.parametrize("damage", ["text", "pixels", "profile"])
def test_unreadable_user_wallpaper_falls_back(tmp_path, damage):
    raw = {"text": _png_with_text(3 * 1024 * 1024),
           "pixels": store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr()) + _chunk(b"IDAT", b"junk") + _IEND,
           "profile": _image_bytes()[:-len(_IEND)] + _chunk(b"iCCP", b"") + _IEND}[damage]
    image_id = store.save_wallpaper(raw, str(tmp_path))
    wallpaper.clear_cache()
    assert wallpaper.render({"source": f"user:{image_id}"}, {}, (100, 60), str(tmp_path)).size == (100, 60)


# ------------------------------------------------------------------ store

def _image_bytes(size=(64, 32), color=(10, 20, 30), kind="PNG"):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=kind)
    return buffer.getvalue()


def _chunk(kind, payload, length=None, crc=None):
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF if crc is None else crc
    return struct.pack(">I", len(payload) if length is None else length) + kind + payload + struct.pack(">I", crc)


def _ihdr(width=64, height=32):
    return struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)


_IEND = _chunk(b"IEND", b"")


@pytest.mark.parametrize("raw", [
    pytest.param(b"\x89PNX\r\n\x1a\n" + _chunk(b"IHDR", _ihdr()) + _IEND, id="signature"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr(), crc=1) + _IEND, id="checksum"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr(), length=2 ** 31) + _IEND, id="chunk length"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr() + b"\0") + _IEND, id="IHDR length"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"tEXt", _ihdr()) + _IEND, id="IHDR not first"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr()), id="no IEND"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr(9000, 32)) + _IEND, id="too wide"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr(64, 9000)) + _IEND, id="too tall"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr(8, 32)) + _IEND, id="too narrow"),
    pytest.param(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr()) +
                 _chunk(b"IDAT", bytes(store.MAX_WALLPAPER_BYTES)) + _IEND, id="too many bytes"),
])
def test_damaged_png_refused(raw):
    with pytest.raises(store.StoreError):
        store.check_png(raw)


def test_plain_png_accepted():
    assert store.check_png(_image_bytes()) == (64, 32)
    assert store.check_png(store.PNG_SIGNATURE + _chunk(b"IHDR", _ihdr()) + _IEND) == (64, 32)


def test_symlinks_in_wallpaper_store_ignored(tmp_path):
    outside = tmp_path / "secret.png"
    outside.write_bytes(_image_bytes())
    folder = tmp_path / "walls"
    folder.mkdir()
    (folder / f"{'a' * 32}.png").symlink_to(outside)
    assert store.wallpaper_path("a" * 32, str(folder)) is None
    assert store.list_wallpapers(str(folder)) == []
    linked = tmp_path / "linked"
    linked.symlink_to(folder, target_is_directory=True)
    with pytest.raises(store.StoreError):
        store.save_wallpaper(_image_bytes(), str(linked))
    assert not [name for name in os.listdir(folder) if not name.startswith("a")]


def test_interrupted_save_does_not_block_the_image(tmp_path, monkeypatch):
    def killed(*_args):
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", killed)
        patch.setattr(os, "unlink", lambda _path: None)          # the process is gone: nobody cleans up
        with pytest.raises(KeyboardInterrupt):
            store.save_wallpaper(_image_bytes(), str(tmp_path))
    assert os.listdir(tmp_path)
    image_id = store.save_wallpaper(_image_bytes(), str(tmp_path))
    assert store.wallpaper_path(image_id, str(tmp_path))


def test_save_wallpaper_dedupes_and_limits(tmp_path, monkeypatch):
    png = _image_bytes()
    first = store.save_wallpaper(png, str(tmp_path))
    assert store.save_wallpaper(png, str(tmp_path)) == first
    assert oct(os.stat(store.wallpaper_path(first, str(tmp_path))).st_mode & 0o777) == "0o644"
    monkeypatch.setattr(store, "MAX_WALLPAPERS", 1)
    with pytest.raises(store.StoreError):
        store.save_wallpaper(_image_bytes(color=(1, 2, 3)), str(tmp_path))
    store.delete_wallpaper(first, str(tmp_path))
    assert store.list_wallpapers(str(tmp_path)) == []


@pytest.mark.parametrize("name", ["../secret", "../wallpapers/../secret", "{folder}/secret", "../" + "a" * 32,
                                  "a" * 32 + "\n", "A" * 32])
def test_wallpaper_outside_its_folder_is_refused(tmp_path, name):
    """Guards: security refusal: the helper deletes these files as root."""
    folder = tmp_path / "wallpapers"
    folder.mkdir()
    name = name.format(folder=tmp_path)
    target = folder / f"{name}.png"
    target.write_bytes(_image_bytes())
    assert store.wallpaper_path(name, str(folder)) is None
    with pytest.raises(store.StoreError):
        store.delete_wallpaper(name, str(folder))
    assert target.exists()


def test_normalize_image_formats_and_limits(tmp_path):
    for fmt, mode in (("JPEG", "RGB"), ("WEBP", "RGB"), ("BMP", "RGB"), ("GIF", "P"), ("PNG", "RGBA")):
        path = tmp_path / f"image.{fmt.lower()}"
        Image.new(mode, (3000, 1000)).save(path, format=fmt)
        data_ = store.normalize_image(str(path))
        width, height = store.check_png(data_)
        assert max(width, height) <= store.MAX_LONG_SIDE
    fake = tmp_path / "fake.png"
    fake.write_bytes(b"\x89PNG not really")
    with pytest.raises(store.StoreError):
        store.normalize_image(str(fake))
    text = tmp_path / "notes.jpg"
    text.write_text("hello")
    with pytest.raises(store.StoreError) as refusal:
        store.normalize_image(str(text))
    assert str(text) not in str(refusal.value) and "<" not in str(refusal.value)
    other = tmp_path / "image.ppm"
    Image.new("RGB", (64, 64)).save(other)
    with pytest.raises(store.StoreError):
        store.normalize_image(str(other))
    with pytest.raises(store.StoreError):
        store.normalize_image(str(tmp_path / "gone.png"))


def test_oversized_images_refused_before_decoding(tmp_path, monkeypatch):
    path = tmp_path / "big.png"
    path.write_bytes(_image_bytes((200, 100)))
    monkeypatch.setattr(store, "MAX_SOURCE_PIXELS", 19_999)
    monkeypatch.setattr(Image.Image, "load", lambda _self: pytest.fail("decoded"))
    with pytest.raises(store.StoreError):
        store.normalize_image(str(path))
    monkeypatch.setattr(store, "MAX_SOURCE_PIXELS", 10 ** 9)
    monkeypatch.setattr(store, "MAX_SOURCE_BYTES", 10)
    with pytest.raises(store.StoreError):
        store.normalize_image(str(path))


def test_user_presets_and_json_export(tmp_path):
    path = store.save_user_preset("Meu Layout", presets.build("glass"), str(tmp_path))
    listed = store.read_user_presets(str(tmp_path))[0]
    assert listed and listed[0][0] == "Meu Layout"
    config = presets.build("glass")
    config["wallpaper"]["source"] = "user:" + "a" * 32
    out = tmp_path / "export.json"
    store.export_json(config, str(out), "Shared")
    name, clean, problems = store.load_preset_file(str(out))
    assert name == "Shared" and not problems
    assert clean["wallpaper"]["source"] == "builtin:cyberpunk"     # personal image not referenced
    store.delete_user_preset(path, str(tmp_path))
    with pytest.raises(store.StoreError):
        store.delete_user_preset("/etc/passwd", str(tmp_path))


def test_presets_with_equal_file_names_are_kept_apart(tmp_path):
    names = ["Ночь", "День", "夜", "Ação!", "a-o"]
    for name in names:
        store.save_user_preset(name, presets.build("glass"), str(tmp_path))
    assert sorted(name for name, _path in store.read_user_presets(str(tmp_path))[0]) == sorted(names)
    first = store.find_user_preset("День", str(tmp_path))
    assert store.save_user_preset("День", presets.build("retro"), str(tmp_path)) == first
    assert len(store.read_user_presets(str(tmp_path))[0]) == len(names)
    assert store.load_preset_file(first)[1]["layouts"] == model.validate(presets.build("retro"))[0]["layouts"]
    assert store.find_user_preset("Other", str(tmp_path)) is None


def test_oversized_preset_file_refused(tmp_path):
    path = tmp_path / "preset.json"
    path.write_text(json.dumps({"config": presets.build("glass"), "name": "x" * store.MAX_PRESET_BYTES}))
    with pytest.raises(store.StoreError):
        store.load_preset_file(str(path))


def test_package_roundtrip_and_hostile_archives(tmp_path):
    wall_dir = tmp_path / "walls"
    image_id = store.save_wallpaper(_image_bytes(), str(wall_dir))
    config = presets.build("cyberpunk")
    config["wallpaper"]["source"] = f"user:{image_id}"
    package = tmp_path / "share.kojiro.zip"
    store.export_package(config, str(package), "Neon", _image_bytes((40, 24)), include_wallpaper=True,
                         store_dir=str(wall_dir))
    loaded = store.read_package(str(package))
    assert loaded["name"] == "Neon" and loaded["wallpaper"] and not loaded["problems"]
    no_wall = tmp_path / "private.kojiro.zip"
    store.export_package(config, str(no_wall), "Private", store_dir=str(wall_dir))
    assert store.read_package(str(no_wall))["wallpaper"] is None
    for name, payload in (("../../evil.sh", b"x"), ("config.json/../x", b"{}")):
        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad, "w") as archive:
            archive.writestr("config.json", json.dumps(presets.build("minimal")))
            archive.writestr(name, payload)
        with pytest.raises(store.StoreError):
            store.read_package(str(bad))


def test_failed_export_keeps_the_package_that_was_there(tmp_path, monkeypatch):
    package = tmp_path / "share.kojiro.zip"
    store.export_package(presets.build("glass"), str(package), "Mine")
    before = package.read_bytes()

    def disk_full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(settings.os, "replace", disk_full)
    with pytest.raises(OSError, match="No space"):
        store.export_package(presets.build("retro"), str(package), "Other")
    assert package.read_bytes() == before and list(tmp_path.iterdir()) == [package]


def _package(path, compression=zipfile.ZIP_STORED, **entries):
    contents = {"config.json": json.dumps(presets.build("minimal")), "metadata.json": "{}",
                **{name.replace("_", "."): value for name, value in entries.items()}}
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, value in contents.items():
            archive.writestr(name, value)
    return str(path)


def _png_with_text(size):
    raw = _image_bytes()
    text = b"Comment\0\0" + zlib.compress(bytes(size))
    return raw[:33] + _chunk(b"zTXt", text) + raw[33:]


@pytest.mark.parametrize("compression,entries", [
    pytest.param(zipfile.ZIP_STORED, {"metadata_json": " " * 16 * 1024 + "{}"}, id="entry size"),
    pytest.param(zipfile.ZIP_DEFLATED, {"config_json": b" " * 400_000 + b"{}"}, id="compression ratio"),
    pytest.param(zipfile.ZIP_STORED, {"metadata_json": '{"format": "other"}'}, id="format"),
    pytest.param(zipfile.ZIP_STORED, {"wallpaper_png": _image_bytes(kind="JPEG")}, id="wallpaper not PNG"),
    pytest.param(zipfile.ZIP_STORED, {"wallpaper_png": _png_with_text(3 * 1024 * 1024)}, id="wallpaper not readable"),
    pytest.param(zipfile.ZIP_STORED, {"config_json": b'{"layouts": ' + b"[" * 100_000}, id="nesting"),
    pytest.param(zipfile.ZIP_STORED, {"config_json": b"\xff{}"}, id="encoding"),
])
def test_hostile_package_refused(tmp_path, compression, entries):
    with pytest.raises(store.StoreError):
        store.read_package(_package(tmp_path / "bad.zip", compression, **entries))


def test_package_total_size_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MAX_PACKAGE_BYTES", 1000)
    with pytest.raises(store.StoreError):
        store.read_package(_package(tmp_path / "bad.zip"))


@pytest.mark.parametrize("offset,value", [
    pytest.param(6, 1, id="encrypted"),                 # general purpose flags of the central directory
    pytest.param(8, 77, id="unknown compression"),
    pytest.param(4, 99, id="version of a newer zip"),
    pytest.param(14, 0x5A5A, id="checksum"),
])
def test_damaged_package_refused(tmp_path, offset, value):
    path = tmp_path / "bad.zip"
    _package(path)
    raw = bytearray(path.read_bytes())
    central = raw.index(b"PK\x01\x02")
    raw[central + offset + 2:central + offset + 4] = struct.pack("<H", value)
    if offset != 14:                                    # the entry's own header says the same
        raw[offset:offset + 2] = struct.pack("<H", value)
    path.write_bytes(raw)
    with pytest.raises(store.StoreError):
        store.read_package(str(path))


def test_package_that_lies_about_its_size_is_not_inflated(tmp_path):
    """The declared size and checksum are those of "{}"; behind them come 60 MB."""
    path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("config.json", b"{}" + bytes(60_000_000))
    raw = bytearray(path.read_bytes())
    central = raw.index(b"PK\x01\x02")
    for crc_at, size_at in ((central + 16, central + 24), (14, 22)):
        raw[crc_at:crc_at + 4] = struct.pack("<I", zlib.crc32(b"{}"))
        raw[size_at:size_at + 4] = struct.pack("<I", 2)
    path.write_bytes(raw)
    tracemalloc.start()
    try:
        store.read_package(str(path))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 5_000_000


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_package_of_another_compression_refused(tmp_path, compression):
    with pytest.raises(store.StoreError):
        store.read_package(_package(tmp_path / "bad.zip", compression))


@pytest.mark.parametrize("header", [b"PK\x01\x02", b"PK\x03\x04"], ids=["directory", "entry"])
def test_package_with_an_unreadable_name_refused(tmp_path, header):
    path = tmp_path / "bad.zip"
    _package(path)
    raw = bytearray(path.read_bytes())
    start = raw.index(header)
    flags, name = (start + 8, start + 46) if header == b"PK\x01\x02" else (start + 6, start + 30)
    raw[flags:flags + 2] = struct.pack("<H", 0x800)          # the name is said to be UTF-8
    raw[name] = 0xFF
    path.write_bytes(raw)
    with pytest.raises(store.StoreError):
        store.read_package(str(path))


def test_photo_of_50_megapixels_is_accepted(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("1", (8192, 6144)).save(path)
    with Image.open(io.BytesIO(store.normalize_image(str(path)))) as image:
        assert max(image.size) == store.MAX_LONG_SIDE


def test_package_layout_is_repaired(tmp_path):
    config = presets.build("minimal")
    config["wallpaper"]["zoom"] = 9000
    config["layouts"]["landscape"][0]["font_scale"] = -5
    loaded = store.read_package(_package(tmp_path / "ok.zip", config_json=json.dumps(config)))
    assert loaded["config"]["wallpaper"]["zoom"] == 400
    assert loaded["config"]["layouts"]["landscape"][0]["font_scale"] == 50 and len(loaded["problems"]) == 2


def test_runtime_collects_only_what_kojiro_needs(tmp_path):
    from bsmd import runtime
    store_ = settings.SettingsStore(str(tmp_path / "s.json"))
    app = runtime.Runtime(store_, simulate=None, status_file=str(tmp_path / "run" / "status.json"),
                          state_directory=str(tmp_path / "state"), scan=lambda: [])

    class FakeSession:
        theme = type("T", (), {"info": REGISTRY["kojiro"], "needs": data.needs([
            model.new_widget("fan", "f"), dict(model.new_widget("disk", "d"), opts={"mount": "/data"})])})()

        @staticmethod
        def settings():
            return {"performance_profile": "fluid"}
    app.sessions["usb-1-1"] = FakeSession()
    app.wake_collector_needs()
    assert app.collector.want_fans and app.collector.want_disks == {"/data"} and not app.collector.want_addrs
    assert app.collector.interval == 0.5


# ------------------------------------------------------------------ logos

def test_logo_names_stay_in_the_icon_folders():
    assert assets.logo_path("../../../../etc/logo") is None and assets.logo_path("") is None


@pytest.mark.parametrize("name,content", [("a.png", b"not a picture"), ("a.svg", b"<svg"), ("gone.png", None)])
def test_unusable_logo_gives_none(tmp_path, name, content):
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)
    assert assets.load_logo(str(path), 32) is None


def test_session_file_name_is_not_a_path(tmp_path):
    (tmp_path / "seats").mkdir()
    (tmp_path / "sessions").mkdir()
    (tmp_path / "other").write_text("DESKTOP=KDE\n")
    (tmp_path / "sessions" / "3").write_text("DESKTOP=GNOME\n")
    (tmp_path / "seats" / "seat0").write_text("ACTIVE=../other\n")
    assert assets.active_desktop(str(tmp_path)) == ()
    (tmp_path / "seats" / "seat0").write_text("ACTIVE=3\n")
    assert assets.active_desktop(str(tmp_path)) == ("GNOME",)


def test_wallpaper_cache_is_bounded():
    wallpaper.clear_cache()
    for darken in range(wallpaper.CACHE_SIZE + 3):
        wallpaper.render({"source": "color", "darken": darken}, {}, (32, 32))
    assert len(wallpaper._CACHE) == wallpaper.CACHE_SIZE


def test_layer_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(engine, "LAYER_CACHE_PIXELS", 20_000)
    kt = theme()
    for text in range(30):
        widget = model.new_widget("text", "text-1", opts={"text": f"line {text}"})
        kt.render(400, 240, _layout(widget), Panel())
    held = sum(image.width * image.height for image, *_rest in kt.layers.values())
    assert held == kt.layer_pixels <= 20_000 and kt.layers
