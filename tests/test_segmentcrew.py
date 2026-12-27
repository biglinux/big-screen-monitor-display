"""SegmentCrew clock: the plan of every turn of the day and the picture drawn from it."""

import types
import time

import numpy as np
import pytest
from bsmd import settings, telemetry, themes
from bsmd.bigmedia import skins, strip
from bsmd.segmentcrew import SHIFT_PATH, SegmentCrewTheme, scene
from bsmd.segmentcrew import plan as crew

STATS = {"valid": True, "cpu_percent": 37.0, "cpu_temp_value": 61.0, "ram_used_mb": 11571.0, "ram_percent": 36.0,
         "swap_total_mb": 8192.0, "swap_percent": 4.0, "disk_percent": 72.0, "gpus": []}
SIZES = [(80, 160), (160, 80), (240, 240), (320, 240), (240, 320), (480, 320), (320, 480), (800, 480), (1920, 515)]
DAY = [(m, (m + 1) % 1440) for m in range(1440)]


@pytest.fixture(autouse=True)
def fixed_telemetry(monkeypatch):
    monkeypatch.setattr(telemetry, "snapshot", lambda: STATS)


def face(minute, twelve=False):
    return crew.face(minute // 60, minute % 60, twelve)


def bars(masks):
    return sum(mask.bit_count() for mask in masks)


# ------------------------------------------------------------------ the plan

@pytest.mark.parametrize("twelve", [False, True])
@pytest.mark.parametrize("scale", [1, 9943])
def test_every_turn_of_the_day(twelve, scale):
    """The invariants the original checks for its 1440 turns, on the ported plan."""
    for minute, following in DAY:
        before, after = face(minute, twelve), face(following, twelve)
        plan = crew.Plan(before, after, minute * scale)
        where = f"{minute // 60:02d}:{minute % 60:02d}"
        assert plan.stationary(plan.first) == before and plan.stationary(crew.BOUNDARY) == after, where
        assert not plan.incomplete(plan.first) and not plan.incomplete(crew.BOUNDARY), where
        changed = [old ^ new for old, new in zip(before, after, strict=True)]
        assigned = [0, 0, 0, 0]
        for index, job in enumerate(plan.jobs):
            bit = 1 << job.bar
            assert not assigned[job.digit] & bit, where                    # one task per bar
            assigned[job.digit] |= bit
            assert job.install == bool(after[job.digit] & bit), where
            assert plan.first <= job.delay < job.arrival <= job.latest_arrival, where
            entering, leaving = crew.pose(plan, index, plan.first), crew.pose(plan, index, plan.finish)
            assert not 0 <= entering.x < 320 and not 0 <= leaving.x < 320, where
            assert entering.carrying == (job.install and job.mate < 0), where          # what is missing comes in
            assert leaving.carrying == (not job.install and job.mate < 0), where       # what is left over goes out
            if job.mate >= 0:
                assert plan.jobs[job.mate].mate == index and plan.jobs[job.mate].install != job.install, where
        assert assigned == changed, where                                 # bars in common have no task
        removed = sum(not job.install for job in plan.jobs)
        assert plan.pairs == min(removed, plan.additions), where
        stock = bars(before) + plan.additions - plan.pairs
        for t in (0, 3999, 4000, 5399, 5400, 6999, 7000, 9299, 9300, 9999, 10000, 12000, plan.finish - 1):
            carried = sum(crew.pose(plan, i, t).carrying for i in range(len(plan.jobs)))
            assert bars(plan.stationary(t)) + carried == stock, (where, t)


def test_hands_meet_at_the_exchange():
    for minute, following in DAY:
        plan = crew.Plan(face(minute), face(following), minute * 9943)
        for index, job in enumerate(plan.jobs):
            if job.mate < 0 or job.install:
                continue
            giver, taker = crew.pose(plan, index, crew.EXCHANGE), crew.pose(plan, job.mate, crew.EXCHANGE)
            assert giver.load == taker.load and (giver.carrying, taker.carrying) == (False, True)
            assert crew.pose(plan, index, crew.EXCHANGE - 1).carrying
            if job.pass_y:
                assert giver.feet == taker.feet < giver.ground and abs(giver.x - taker.x) == 24
                assert giver.ladder < giver.feet and giver.angle == 0


def test_workers_leave_in_line():
    for minute, following in DAY:
        plan = crew.Plan(face(minute), face(following), minute * 9943)
        for i, a in enumerate(plan.jobs):
            assert a.leave >= crew.FIRST_EXIT and a.clear_at <= plan.finish
            for b in plan.jobs[:i]:
                assert abs(a.leave - b.leave) >= (600 if a.exit_x == b.exit_x else 300)
                for t in range(max(a.leave, b.leave), min(a.clear_at, b.clear_at), 50):
                    assert abs(a.departure_x(t) - b.departure_x(t)) >= 16, (minute, t)


def test_busy_turns_start_early_and_do_not_crowd():
    busy = close = 0
    for minute, following in DAY:
        plan = crew.Plan(face(minute), face(following), minute * 9943)
        assert plan.first == (-crew.LEAD if len(plan.jobs) > 5 else 0)
        if len(plan.jobs) <= 5:
            continue
        busy += 1
        for i, a in enumerate(plan.jobs):
            for b in plan.jobs[:i]:
                for t in range(plan.first, min(a.arrival, b.arrival), 50):
                    x, y = a.walk_x(t), b.walk_x(t)
                    close += 0 <= x < 320 and 0 <= y < 320 and abs(x - y) < 16
    assert busy == 72 and close < busy


@pytest.mark.parametrize(("hour", "minute", "expected"), [
    (0, 0, (0x06, 0x5B, 0x3F, 0x3F)), (0, 5, (0x06, 0x5B, 0x3F, 0x6D)), (9, 59, (0, 0x6F, 0x6D, 0x6F)),
    (12, 0, (0x06, 0x5B, 0x3F, 0x3F)), (13, 7, (0, 0x06, 0x3F, 0x07))])
def test_twelve_hour_face(hour, minute, expected):
    assert crew.face(hour, minute, True) == expected


# ------------------------------------------------------------------ the picture

class Time:
    """A clock the test moves: the wall and the monotonic one together."""

    def __init__(self, hour=20, minute=59, second=0.0):
        self.start = time.mktime((2026, 9, 21, hour, minute, 0, 0, 0, -1))
        self.wall, self.mono = self.start + second, 1000.0

    def at(self, second):
        """Move on to ``second`` of the first minute (60 and up: the next one)."""
        self.mono += self.start + second - self.wall
        self.wall = self.start + second


def clock_theme(moment, **ctx):
    ctx = types.SimpleNamespace(**{"shape": "rect", "target_fps": 18, "display_id": None, **ctx})
    theme = SegmentCrewTheme(themes.REGISTRY["segmentcrew"], ctx, lambda: moment.wall, lambda: moment.mono)

    def draw(size, second, **chosen):
        """The frame of ``second``, after those a display would have drawn on the way."""
        values = {**settings.defaults(), "theme": "segmentcrew", **chosen}
        while theme._seen is not None and moment.start + second - moment.wall > 5:
            moment.at(moment.wall - moment.start + 5)
            themes.render_for_panel(theme, *size, values, ctx)
        moment.at(second)
        return themes.render_for_panel(theme, *size, values, ctx)
    return theme, draw


def shown(image, theme):
    """Masks read back from the picture: the center of each bar is lit or not."""
    masks = []
    for row in theme._rows:
        for origin in row.stage.origins:
            mask = 0
            for bar, (x, y) in enumerate(crew.CENTERS):
                pixel = image.getpixel((round(row.x + (origin + x) * row.scale), round(row.y + y * row.scale)))
                mask |= (min(pixel) > 200) << bar
            masks.append(mask)
    return tuple(masks)


@pytest.mark.parametrize("size", SIZES)
def test_time_is_readable_on_every_panel(size):
    moment = Time(second=40)
    theme, draw = clock_theme(moment)
    image = draw(size, 40, sc_burn_in=False)
    assert image.size == size and shown(image, theme) == face(20 * 60 + 59)
    # 20 s after the turn the crew is gone.
    assert shown(draw(size, 80, sc_burn_in=False), theme) == face(21 * 60)


@pytest.mark.parametrize("size", SIZES)
def test_crew_works_above_the_strip(size):
    moment = Time(second=40)
    _theme, draw = clock_theme(moment)
    still, working = np.asarray(draw(size, 48, sc_reduced_motion=True)), np.asarray(draw(size, 54))
    band = strip.TelemetryStrip().render(*size, {**settings.defaults()}, moment.wall).height
    assert (still != working).any(axis=2).sum() > 60
    busy = still[-band:] != working[-band:]
    if min(size) >= 128:                      # tiny panels show the time there while the digits are apart
        assert not busy.any()


@pytest.mark.parametrize("size", [(320, 240), (80, 160), (1920, 515)])
@pytest.mark.parametrize(("hour", "minute"), [(9, 59), (20, 59), (23, 59), (11, 59), (12, 59)])
@pytest.mark.parametrize("twelve", ["24", "12"])
def test_new_minute_is_complete_on_second_zero(size, hour, minute, twelve):
    moment = Time(hour, minute, 30)
    theme, draw = clock_theme(moment)
    draw(size, 30, sc_hours=twelve)
    due = (hour * 60 + minute + 1) % 1440
    draw(size, 59.99, sc_hours=twelve)
    assert theme._active
    draw(size, 60, sc_hours=twelve)
    plans = theme._shift.plans
    assert tuple(m for p in plans for m in p.stationary(crew.BOUNDARY)) == face(due, twelve == "12")
    # Bars to be taken away are already off the digits.
    for plan in plans:
        for index, job in enumerate(plan.jobs):
            if not job.install and job.mate < 0:
                x, y = crew.pose(plan, index, crew.BOUNDARY).load
                assert (x, y) != (job.x, job.y)


def test_opening_in_the_middle_of_a_shift_shows_the_time_at_once():
    moment = Time(second=55)
    theme, draw = clock_theme(moment)
    assert shown(draw((480, 320), 55, sc_burn_in=False), theme) == face(20 * 60 + 59)
    assert shown(draw((480, 320), 59.9, sc_burn_in=False), theme) == face(20 * 60 + 59)
    assert shown(draw((480, 320), 60, sc_burn_in=False), theme) == face(21 * 60) and not theme._active
    draw((480, 320), 112)
    assert theme._active                      # the following one is performed


@pytest.mark.parametrize("change", ["wall back", "wall ahead", "suspend"])
def test_clock_change_drops_the_shift_under_way(change):
    moment = Time(second=45)
    theme, draw = clock_theme(moment)
    draw((480, 320), 45)
    draw((480, 320), 54)
    assert theme._active
    if change == "suspend":
        moment.wall += 3600
    else:
        moment.wall += 7200 if change == "wall ahead" else -7200
    moment.start = moment.wall - 55
    image = draw((480, 320), 55, sc_burn_in=False)
    local = time.localtime(moment.wall)
    assert not theme._active and shown(image, theme) == crew.face(local.tm_hour, local.tm_min)


def test_time_zone_change_is_followed(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        moment = Time(12, 34, 10)
        theme, draw = clock_theme(moment)
        assert shown(draw((480, 320), 10, sc_burn_in=False), theme) == face(12 * 60 + 34)
        monkeypatch.setenv("TZ", "IST-5:30")
        assert shown(draw((480, 320), 11, sc_burn_in=False), theme) == face(18 * 60 + 4)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_late_frame_jumps_to_its_moment():
    moment = Time(second=40)
    _theme, draw = clock_theme(moment)
    for second in np.arange(40, 57, 0.25):
        steady = draw((480, 320), float(second))
    late = Time(second=40)
    _other, draw_late = clock_theme(late)
    for second in (40, 44, 49, 54, 56.75):
        jumped = draw_late((480, 320), second)
    assert np.array_equal(np.asarray(steady), np.asarray(jumped))


def test_reduced_motion_changes_only_the_digits():
    moment = Time(second=40)
    theme, draw = clock_theme(moment)
    before = np.asarray(draw((480, 320), 50, sc_reduced_motion=True, sc_footer=False))
    during = np.asarray(draw((480, 320), 56, sc_reduced_motion=True, sc_footer=False))
    assert np.array_equal(before, during) and not theme._active
    assert shown(draw((480, 320), 60, sc_reduced_motion=True, sc_burn_in=False), theme) == face(21 * 60)


@pytest.mark.parametrize(("second", "chosen", "shortest", "longest"), [
    (10, {}, 0, 1.02), (10, {"sc_colon": "fixed", "sc_footer": False}, 31.9, 32.1), (54, {}, 0.05, 0.06)])
def test_draws_only_when_something_changes(second, chosen, shortest, longest):
    moment = Time(second=0)
    theme, draw = clock_theme(moment)
    draw((320, 240), 0, **chosen)
    draw((320, 240), second, **chosen)
    assert shortest < theme.frame_interval({**settings.defaults(), **chosen}, theme.ctx) <= longest


def test_minute_turn_is_drawn_on_time():
    moment = Time(second=40)
    theme, draw = clock_theme(moment)
    draw((320, 240), 40)
    draw((320, 240), 59.98)
    assert theme.frame_interval(settings.defaults(), theme.ctx) == pytest.approx(0.022, abs=0.001)


@pytest.mark.parametrize("size", SIZES)
def test_burn_in_moves_do_not_cut_the_digits(size):
    moment = Time(second=0)
    theme, draw = clock_theme(moment)
    seen = set()
    for step in range(len(SHIFT_PATH)):
        image = np.asarray(draw(size, 10 + 300 * step, sc_footer=False))
        light = np.argwhere(image.min(axis=2) > 240)
        top, left = light.min(axis=0)
        bottom, right = light.max(axis=0)
        assert top > 0 and left > 0 and bottom < size[1] - 1 and right < size[0] - 1
        seen.add((top, left))
    assert len(seen) == len(SHIFT_PATH)


def test_android_client_already_moves_its_picture():
    values = settings.defaults()
    phone = types.SimpleNamespace(display_id="android-0123456789ab")
    assert SegmentCrewTheme._margin(480, 320, values, phone) == 0
    assert SegmentCrewTheme._margin(480, 320, {**values, "android_burn_in": False}, phone) > 0
    assert SegmentCrewTheme._margin(480, 320, values, types.SimpleNamespace(display_id="usb-1-1")) > 0


def test_round_panel_keeps_clock_and_strip_inside_the_disc():
    moment = Time(second=10)
    theme, draw = clock_theme(moment, shape="round")
    image = np.asarray(draw((480, 480), 10))
    ys, xs = np.nonzero(image.min(axis=2) > 240)
    assert len(xs) and np.hypot(xs - 240, ys - 240).max() < 238
    assert theme._rows[0].scale > 336 / 320                 # wider than the inner square


def test_replay_shows_the_turn_once_and_returns_to_the_time():
    moment = Time(8, 15, 0)
    theme, draw = clock_theme(moment)
    draw((320, 240), 1)
    theme.replay()
    for second in range(2, 11):
        moment.at(second)
        themes.render_for_panel(theme, 320, 240, {**settings.defaults(), "theme": "segmentcrew"}, theme.ctx)
    assert theme.replaying and theme._active and theme._shift.faces == (face(20 * 60 + 59), face(21 * 60))
    image = draw((320, 240), 50, sc_burn_in=False)
    assert not theme.replaying and shown(image, theme) == face(8 * 60 + 15)


def test_caches_stay_bounded():
    moment = Time(second=0)
    theme, draw = clock_theme(moment)
    for minute in range(12):
        draw((320, 240), minute * 60 + 59.5)
    assert len(theme._layers) <= 5 and len(theme.strip.chromes) <= 6


# ------------------------------------------------------------------ the strip

@pytest.mark.parametrize("skin", ["bigmatch", "bigative", "bigmediaplayer", "big_wave", "big_flow", "big_pure"])
@pytest.mark.parametrize("size", [(480, 320), (240, 320)])
def test_strip_is_the_player_s(monkeypatch, skin, size):
    """Same pixels as the idle player with its strip always at the bottom."""
    from bsmd import bigmedia
    monkeypatch.setattr(bigmedia.time, "time", lambda: Time().wall)
    values = {**settings.defaults(), "theme": "big_media_player", "bmp_skin": skin, "bmp_tele_mode": "always",
              "bmp_preview_demo": False}
    ctx = types.SimpleNamespace(media=lambda: None, preview=False, target_fps=8, shape="rect")
    player = np.asarray(bigmedia.BigMediaPlayerTheme(themes.REGISTRY["big_media_player"], ctx).render(
        *size, values, ctx))
    band = np.asarray(strip.TelemetryStrip().render(*size, values, Time().wall, "20:59"))
    assert np.array_equal(band[2:], player[-band.shape[0] + 2:])


def test_player_choices_do_not_hide_the_strip():
    values = settings.defaults()
    for chosen in ({"bmp_tele_mode": "hidden"}, {"bmp_tele_position": "top"}, {"bmp_layout": "cinema"},
                   {"bmp_layout": "party"}):
        for skin in skins.SKIN_IDS:
            band = strip.TelemetryStrip().render(480, 320, {**values, **chosen, "bmp_skin": skin}, Time().wall)
            plain = strip.TelemetryStrip().render(480, 320, {**values, "bmp_skin": skin}, Time().wall)
            assert band.size[0] == 480 and band.size == plain.size, (skin, chosen)


def test_strip_drawn_again_only_when_its_content_changes(monkeypatch):
    values, bar = settings.defaults(), strip.TelemetryStrip()
    first = bar.render(480, 320, values, Time().wall, "20:59")
    assert bar.render(480, 320, values, Time().wall + 5, "20:59") is first
    monkeypatch.setattr(telemetry, "snapshot", lambda: {**STATS, "cpu_percent": 95.0})
    hot = bar.render(480, 320, values, Time().wall + 6, "20:59")
    assert hot is not first and not np.array_equal(np.asarray(hot), np.asarray(first))


def test_colors_of_the_scene_are_legible():
    def luminance(color):
        parts = [(c / 255 / 12.92 if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4) for c in color]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    dark = luminance(scene.DARK) + 0.05
    assert (luminance(scene.BAR) + 0.05) / dark > 7 and (luminance(scene.QUIET) + 0.05) / dark > 4.5
