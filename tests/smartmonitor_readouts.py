"""What a captured theme and its panel picture print for the same telemetry.

``python3 smartmonitor_readouts.py THEME [SECONDS [HARDWARE...]]`` captures THEME (with a
track of SECONDS playing, on a computer that differs in the named ways of ``HARDWARE``), then
draws it for a series of samples covering the range of every value. ``numbers`` has, for each
number the panel keeps live, ``{"cand", "theme", "panel", "text"}``: the number in the theme's
own drawing and the one decoded from the compiled ``img.dat``, both with their unit letter;
``live`` names every value the picture follows, ``texts`` is what the theme wrote and
``crossed`` the widgets whose channel carries the value of another one. The capture rewrites
process-wide state, so :mod:`test_smartmonitor` runs this in a process of its own.
"""

import datetime
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.environ.get("BSMD_APP_DIR") or os.path.join(os.path.dirname(os.path.abspath(
    __file__)), "..", "usr", "share", "big-screen-monitor-display"))

from bsmd import gkrellm
from bsmd import settings as settings_mod
from bsmd.displays.smartmonitor import capture, fields, imgdat

LETTER = re.compile(r"\s?([kKMG])")
STEPS = 11
PERCENT = (0, 9, 10, 99, 100, 1, 50, 100, 9, 10, 99)
CELSIUS = (9, 10, 99, 100, 45, 104, 7, 38, 61, 99, 100)
MEMORY = (0, 9, 10, 99, 100, 999, 1000, 10239, 10240, 47513, 102400)
RATES = (0, 0.009, 0.1, 0.999, 1.0, 1.3, 9.99, 12.0, 99.9, 896.0, 940.0)
WHOLE = (0, 9, 10, 99, 100, 999, 1000, 2210, 5100, 512, 64)
LOADS = (0.0, 0.95, 1.95, 9.99, 10.0, 17.95, 0.07, 1.0, 64.09, 8.95, 0.5)
HOURS = ((0, 1, 7), (9, 5, 9), (10, 10, 11), (11, 59, 59), (12, 0, 1), (13, 9, 5), (19, 45, 9), (20, 0, 59),
         (21, 21, 21), (22, 9, 1), (23, 59, 59))
UPTIME = (0, 540, 3600, 9 * 3600 + 59 * 60, 86400, 10 * 86400 + 36000, 99 * 86400 + 86340, 300 * 86400, 60, 600,
          23 * 3600)


def _card(stats, **changes):
    return dict(stats, gpus=[dict(stats["gpus"][0], **changes)])


# How a computer differs from ``telemetry``: what it lacks, or what it has more of.
HARDWARE = {
    "performance": lambda s: dict(s, power_profile="performance"),
    "power-saver": lambda s: dict(s, power_profile="power-saver"),
    "bare card": lambda s: _card(s, percent=0.0, usage_known=False, temp_value=None, temp="?°C", mem_used_mb=0,
                                 mem_total_mb=0, enc_percent=None, video_engine=None),
    "two networks": lambda s: dict(s, net_ifaces=dict(s["net_ifaces"], wlan0={
        "rx": 0.7, "tx": 0.4, "rx_history": [1, 2], "tx_history": [1, 2]})),
    "no cpu power": lambda s: dict(s, cpu_power_w=None),
    "still fan": lambda s: dict(s, fans=[dict(s["fans"][0], rpm=0)]),
    "fan without PWM": lambda s: dict(s, fans=[dict(s["fans"][0], percent=None)]),
    "no swap": lambda s: dict(s, swap_total_mb=0, swap_used_mb=0, swap_percent=0.0),
}


def built(stats, hardware):
    for name in hardware:
        stats = HARDWARE[name](stats)
    return stats


def telemetry(track):
    stats = {
        "valid": True, "hostname": "bench", "kernel": "6.18", "cpu_model": "Test CPU", "cpu_cores": (8, 16),
        "cpu_percent": 17.0, "cpu_user": 10.0, "cpu_system": 7.0, "cpu_temp_value": 53.0, "cpu_temp": "53°C",
        "cpu_freq_mhz": 3800.0, "cpu_power_w": 26.0, "cpu_cores_percent": [10.0] * 16, "ram_total_mb": 102400,
        "ram_used_mb": 11571, "ram_percent": 24.0, "swap_total_mb": 16384, "swap_used_mb": 612, "swap_percent": 3.0,
        "disk_total_gb": 1863.0, "disk_used_gb": 262.0, "disk_percent": 14.0, "disk_io_kbs": 100.0,
        "net_rx_mbps": 2.0, "net_tx_mbps": 0.5, "load_avg": (1.0, 1.1, 1.2), "proc_count": 500, "active_gpu_idx": 0,
        "gpus": [{"path": "/x", "name": "Test GPU", "vendor": "amd", "percent": 12.0, "usage_known": True,
                  "temp_value": 54.0, "temp": "54°C", "mem_used_mb": 1741, "mem_total_mb": 16368, "clock_mhz": 1768,
                  "power_w": 27.0, "ppt": "27.0W", "edge": "54°C", "enc_percent": 9.0, "video_engine": "VCN",
                  "usage_history": [5, 6], "mem_history": [5, 6]}],
        "fans": [{"id": "chip/fan2", "label": "fan2", "chip": "chip", "rpm": 1378, "percent": 62.7}],
        "net_ifaces": {"eth0": {"rx": 0.2, "tx": 2.9, "rx_history": [1, 2], "tx_history": [1, 2]}},
        "sensors": [("k10temp", "Tctl", 53.0, "°C"), ("chip", "fan1", 0, "RPM"), ("chip", "fan2", 1378, "RPM")],
        "procs": [], "procs_mem": [], "disks": {}, "boot_time": 1.0}
    if track:
        stats["media"] = {"present": True, "status": "Playing", "title": "Song", "artist": "Band", "album": "Record",
                          "length_us": track * 10 ** 6, "position_us": 83_000_000, "volume": 35, "muted": False,
                          "bands": [0.3] * 24}
    return stats


def sample(base, step):
    """Telemetry number ``step``: each value at another step of its own range, so that few
    texts are equal (a theme draws equal texts once)."""
    def at(values, offset):
        return values[(step + offset) % len(values)]
    cpu, gpu, watts = float(at(CELSIUS, 0)), float(at(CELSIUS, 3)), float(min(999, at(WHOLE, 9)))
    stats = dict(
        base, cpu_percent=float(at(PERCENT, 0)), ram_percent=float(at(PERCENT, 1)),
        disk_percent=float(at(PERCENT, 2)), swap_percent=float(at(PERCENT, 3)), cpu_user=float(at(PERCENT, 5)),
        cpu_system=float(at(PERCENT, 7)), cpu_temp_value=cpu, cpu_temp=f"{cpu:.0f}°C", ram_used_mb=at(MEMORY, 0),
        swap_used_mb=min(16384, at(MEMORY, 4)), disk_used_gb=float(min(1863, at(MEMORY, 2))),
        net_rx_mbps=at(RATES, 0), net_tx_mbps=at(RATES, 4), disk_io_kbs=at(RATES, 7) * 125,
        cpu_freq_mhz=float(at(WHOLE, 0) or 800), cpu_power_w=float(min(999, at(WHOLE, 3))),
        proc_count=at(WHOLE, 6) or 1, load_avg=(at(LOADS, 0), at(LOADS, 3), at(LOADS, 6)),
        boot_time=fields.T0.timestamp() - at(UPTIME, 0),
        fans=[dict(base["fans"][0], rpm=at(WHOLE, 2), percent=float(at(PERCENT, 4)))],
        net_ifaces={"eth0": dict(base["net_ifaces"]["eth0"], rx=at(RATES, 2), tx=at(RATES, 6))},
        gpus=[dict(base["gpus"][0], percent=float(at(PERCENT, 6)), temp_value=gpu, temp=f"{gpu:.0f}°C",
                   mem_used_mb=min(16368, at(MEMORY, 7)), clock_mhz=at(WHOLE, 8), power_w=watts, ppt=f"{watts:.1f}W",
                   enc_percent=float(at(PERCENT, 8)))])
    if (base.get("media") or {}).get("present"):
        length = (base["media"].get("length_us") or 0) / 1e6
        # Below an hour a theme may write minutes and seconds: the panel keeps "0:52".
        start = 3600 if length > 3600 else 0
        position = start + int((length - start) * step / STEPS)
        # Between two seconds, where rounding would run ahead of the player.
        stats["media"] = dict(base["media"], volume=at(PERCENT, 9), position_us=position * 10 ** 6 + 700_000)
    return stats


def shown(record, value):
    """The digits the panel draws for ``value``: those that fit the box."""
    text = str(value)
    widths = [record["widths"][imgdat.GLYPHS.index(char)] for char in text]
    x, width, total = record["box"][0], record["box"][2], sum(widths)
    cursor = x + {1: (width - total) // 2, 2: width - total}.get(record["align"], 0)
    result = ""
    for char, cell in zip(text, widths, strict=True):
        if x <= cursor and cursor + cell <= x + width:
            result += char
        cursor += cell
    return result


def spans(job, call):
    """Each number of a text the theme drew: (match, left, right, top, bottom) on the panel."""
    placed = job._layout(call)
    if placed is None:
        return []
    x, y, (sx, sy, ox, oy) = placed
    size = getattr(call.font, "size", 12) * sy
    top = y * sy + oy
    return [(token, (x + call.font.getlength(call.text[:token.start()])) * sx + ox,
             (x + call.font.getlength(call.text[:token.end()])) * sx + ox, top, top + size * 1.6)
            for token in capture.NUMBER.finditer(call.text)]


class Job(capture.Capture):
    """A capture that remembers the widgets it kept, each with its own binding."""

    def _theme(self, background, frames, candidates, kept, *rest):
        self.kept = kept
        return super()._theme(background, frames, candidates, kept, *rest)


def readouts(theme_id, track=0, hardware=()):
    fields.set_date(datetime.date(2026, 5, 4))
    gkrellm.partitions = lambda: [("/", 14.0, 262.0, 1863.0), ("/home", 14.0, 262.0, 1863.0),
                                  ("/mnt/data", 50.0, 100.0, 200.0)]
    gkrellm.removable_mounts = list
    values = dict(settings_mod.defaults(), theme=theme_id, std_clock_24h="12 h" not in hardware)
    hardware = [name for name in hardware if name != "12 h"]
    job = Job(theme_id, values, built(telemetry(track), hardware))
    theme, bindings, *_report = job.run()
    records = [r for r in imgdat.parse(imgdat.compile_theme(theme)) if r["type"] == imgdat.NUMBER]
    records = [r for r in records if bindings[str(r["channel"])].get("part") not in
               ("level", "state", "word", "word_chunk")]
    # Which records show each number of the theme's texts.
    numbers = []
    for index in sorted(job.deps):
        call = job.base_calls[index]
        if call.method != "text" or call.tf is None or not isinstance(call.text, str):
            continue
        found = spans(job, call)
        for position, (_token, left, right, top, bottom) in enumerate(found):
            limit = found[position + 1][1] if position + 1 < len(found) else right + 200
            mine, unit = [], None
            for record in records:
                x, y, w, h = record["box"]
                if not top - 3 <= y + h / 2 <= bottom + 3 or abs(y - top) > 4:
                    continue
                if bindings[str(record["channel"])].get("part") == "unit":
                    if right - 3 <= x < min(limit, right + 12):
                        unit = record
                elif left - 2 <= x + w / 2 <= right + 2 or (x < right + 2 and abs(x + w - right) < 2):
                    mine.append(record)
            if mine:
                numbers.append((index, position, sorted(mine, key=lambda r: r["box"][0]), unit))
    result, crossed = [], set()
    with job.recorder, tempfile.TemporaryDirectory() as job.scene.state_copy:
        for step in range(STEPS):
            stats = built(sample(job.scene.base, step), hardware)
            when = fields.T0.replace(hour=HOURS[step][0], minute=HOURS[step][1], second=HOURS[step][2])
            _image, calls = job.scene.render(job.recorder, stats, when)
            pairs = dict(capture._match(job.base_calls, calls)[0])
            live = {channel: fields.binding_value(binding, stats, when.timestamp())
                    for channel, binding in bindings.items()}
            for _priority, widget, own, _index in job.kept:
                shared = bindings[str(widget.channel)]
                value = fields.binding_value(dict(own, max=shared.get("max", 0xFFFF)), stats, when.timestamp())
                if value != live[str(widget.channel)]:
                    crossed.add(f"{own['cand']} {own.get('part')} on channel {widget.channel}")
            for index, position, mine, unit in numbers:
                drawn = calls[pairs[index]].text if index in pairs else ""
                tokens = list(capture.NUMBER.finditer(drawn))
                if len(tokens) != len(capture.NUMBER.findall(job.base_calls[index].text)):
                    continue
                panel = ""
                for record in mine:
                    if bindings[str(record["channel"])].get("part") in capture.FRAC_PARTS and "." not in panel:
                        panel += "."
                    panel += shown(record, live[str(record["channel"])])
                token = tokens[position]
                letter = LETTER.match(drawn, token.end())
                base = list(capture.NUMBER.finditer(job.base_calls[index].text))[position]
                painted = LETTER.match(job.base_calls[index].text, base.end())
                result.append({
                    "cand": bindings[str(mine[0]["channel"])]["cand"], "text": drawn,
                    "theme": token.group().replace(",", ".") + (letter.group(1) if letter else ""),
                    "panel": panel + ("kM"[live[str(unit["channel"])]] if unit else
                                      painted.group(1) if painted else "")})
    return {"numbers": result, "live": sorted({binding["cand"] for binding in bindings.values()}),
            "crossed": sorted(crossed),
            "texts": [call.text for call in job.base_calls if call.method == "text"]}


if __name__ == "__main__":
    json.dump(readouts(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 0, sys.argv[3:]), sys.stdout)
