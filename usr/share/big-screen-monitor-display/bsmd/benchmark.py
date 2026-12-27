"""Rendering and encoding benchmark (``main.py --benchmark``).

Measures, on this machine, what each panel family costs per frame: theme
rendering, pixel conversion (RGB565, BGRA, PNG/JPEG) and how much of a
frame changes from one drawing to the next, with live telemetry and each
theme's own interval between them. Link times are *estimates* derived from
throughput figures (docs/16-benchmarks.md); only real hardware can confirm
them, so the report labels them as such.
"""

import platform
import statistics
import time

from . import frames, telemetry, themes
from .displays import turing_usb
from .displays.turing_serial import TuringRevA

# Landscape sizes of the supported families (and the simulator extremes).
DEFAULT_SIZES = ((160, 80), (480, 320), (480, 480), (800, 480), (1024, 600), (1280, 720), (1920, 480))
DEFAULT_THEMES = ("standard", "gkrellm", "planet", "old_computer", "brother_away", "segmentcrew")
# Rough effective throughput (bytes/s) per link, for estimates only.
LINKS = {
    "serial (Turing A)": ("rgb565", 190_000),      # measured: 480x320 in ~1.6 s (README)
    "serial (WeAct / Kipye)": ("rgb565", 1_000_000),
    "serial (Turing C, BGRA)": ("bgra", 1_000_000),
    "usb (AX206)": ("rgb565", 6_700_000),          # measured: 768 KB in ~115 ms (docs/05)
    "usb (Turing USB, PNG/JPEG)": ("png", 8_000_000),
}


def _ms(samples):
    return round(statistics.median(samples) * 1000, 2) if samples else None


def _p95(samples):
    return round(sorted(samples)[int(len(samples) * 0.95)] * 1000, 2)


def _time(func, repeat=3):
    samples = []
    result = None
    for _ in range(repeat):
        start = time.perf_counter()
        result = func()
        samples.append(time.perf_counter() - start)
    return samples, result


def bench_theme(theme_id, sizes, frame_count):
    """The timings of one theme and its last image at each size, all drawn at the theme's pace."""
    from .runtime import RenderContext
    from .settings import defaults
    settings = dict(defaults(), theme=theme_id)
    panels = []
    for size in sizes:
        ctx = RenderContext(preview=True)
        theme = themes.create(theme_id, ctx)
        if theme_id == "segmentcrew":
            theme.replay(50.0)            # the crew at work: between two minutes only the clock is drawn
        panels.append({"size": size, "ctx": ctx, "theme": theme, "times": [],
                       "changed": [], "key": None, "image": None})
    for index in range(frame_count):
        if index:
            time.sleep(panels[0]["theme"].frame_interval(settings, panels[0]["ctx"]))
        for panel in panels:
            width, height = panel["size"]
            start = time.perf_counter()
            panel["image"] = themes.render_for_panel(panel["theme"], width, height, settings, panel["ctx"])
            panel["times"].append(time.perf_counter() - start)
            key = frames.image_key(panel["image"])
            if index:
                # Planned as for Turing rev. A, the slowest link.
                rects = frames.plan_rects(key, panel["key"], *TuringRevA.TILE, TuringRevA.MAX_RECTS, tight=True)
                area = width * height if rects is None else sum(map(frames.rect_area, rects))
                panel["changed"].append(area / (width * height))
            panel["key"] = key
    results = []
    for panel in panels:
        panel["theme"].close()
        times, changed = panel["times"], panel["changed"]
        results.append(({"render_ms": _ms(times[1:] or times), "render_p95_ms": _p95(times[1:] or times),
                         "first_frame_ms": round(times[0] * 1000, 1),
                         "changed_fraction": round(statistics.mean(changed), 3) if changed else None},
                        panel["image"]))
    return results


def bench_encoding(last):
    """Conversion costs of the frame ``last`` and the time each link would take to carry it."""
    encoding = {}
    samples, rgb565 = _time(lambda: frames.image_to_rgb565(last, "<").tobytes())
    encoding["rgb565_ms"], encoding["rgb565_bytes"] = _ms(samples), len(rgb565)
    samples, bgra = _time(lambda: frames.image_to_bgra(last))
    encoding["bgra_ms"], encoding["bgra_bytes"] = _ms(samples), len(bytes(bgra))
    samples, (_cmd, png) = _time(lambda: turing_usb.encode_frame(last), repeat=2)
    encoding["png_or_jpeg_ms"], encoding["png_or_jpeg_bytes"] = _ms(samples), len(png)
    samples, _ = _time(lambda: turing_usb.encrypt_header(turing_usb.command_header(102)))
    encoding["usb_header_ms"] = _ms(samples)
    estimates = {}
    for link, (kind, throughput) in LINKS.items():
        payload = {"rgb565": len(rgb565), "bgra": len(bytes(bgra)), "png": len(png)}[kind]
        seconds = payload / throughput
        estimates[link] = {"full_frame_ms_estimated": round(seconds * 1000, 1),
                           "max_full_fps_estimated": round(1 / seconds, 1) if seconds else None}
    return encoding, estimates


def run(sizes=None, theme_ids=None, frame_count=6):
    sizes = sizes or DEFAULT_SIZES
    results = [{"size": f"{width}x{height}", "themes": {}} for width, height in sizes]
    images = []
    collector = telemetry.Collector()
    collector.prime()
    collector.sample_once()
    collector.start()
    try:
        for theme_id in theme_ids or DEFAULT_THEMES:
            measured = bench_theme(theme_id, sizes, frame_count)
            for result, (timings, _image) in zip(results, measured, strict=True):
                result["themes"][theme_id] = timings
            images = [image for _timings, image in measured]
    finally:
        collector.stop()
    for result, image in zip(results, images, strict=True):
        result["encoding"], result["links"] = bench_encoding(image)
    return {"machine": {"python": platform.python_version(), "cpu": platform.processor() or platform.machine()},
            "frames_per_theme": frame_count,
            "results": results,
            "note": ("link times are estimates from throughput figures (panel-side decoding and firmware limits "
                     "not included); validate on real hardware")}


def format_report(report):
    lines = [f"Python {report['machine']['python']} on {report['machine']['cpu']}, "
             f"{report['frames_per_theme']} frames per theme", ""]
    for result in report["results"]:
        lines.append(f"== {result['size']}")
        for theme_id, data in result["themes"].items():
            changed = data["changed_fraction"]
            lines.append(f"   {theme_id:<16} render {data['render_ms']:>7} ms   p95 {data['render_p95_ms']:>7} ms"
                         f"   first {data['first_frame_ms']:>7} ms"
                         f"   changed/frame {'-' if changed is None else f'{changed:.0%}'}")
        enc = result["encoding"]
        lines.append(f"   encode: RGB565 {enc['rgb565_ms']} ms ({enc['rgb565_bytes']} B), "
                     f"BGRA {enc['bgra_ms']} ms ({enc['bgra_bytes']} B), "
                     f"PNG/JPEG {enc['png_or_jpeg_ms']} ms ({enc['png_or_jpeg_bytes']} B), "
                     f"USB header {enc['usb_header_ms']} ms")
        for link, estimate in result["links"].items():
            lines.append(f"   {link:<34} full frame ~{estimate['full_frame_ms_estimated']} ms "
                         f"(~{estimate['max_full_fps_estimated']} fps, estimated)")
        lines.append("")
    lines.append(report["note"])
    return "\n".join(lines)
