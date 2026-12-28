"""Screen rest: the state of one display, then whole displays under a clock moved by hand."""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from bsmd import health, rest, runtime, settings, telemetry, themes, touch
from bsmd.displays import ax206, base
from bsmd.displays.simulated import SimulatedDisplay
from bsmd.media import ipc
from bsmd.segmentcrew import SegmentCrewTheme
from test_runtime import FakeNotifier, FastRuntime, kinds, wait_for

STATS = {"valid": True, "cpu_percent": 37.0, "cpu_temp_value": 61.0, "ram_used_mb": 11571.0, "ram_percent": 36.0,
         "swap_total_mb": 8192.0, "swap_percent": 4.0, "disk_percent": 72.0, "gpus": []}
CHOSEN = {**settings.defaults(), "theme": "planet", "brightness": 70, "rest_enabled": True}
USER = 1000


class Clock:
    """Both clocks of the computer, moved by hand; ``wall`` starts at 20:54:30."""

    def __init__(self):
        self.now = self.start = 5000.0
        self.epoch = time.mktime((2026, 3, 10, 20, 54, 30, 0, 0, -1))

    def __call__(self):
        return self.now

    def wall(self):
        return self.epoch + self.now - self.start


# ------------------------------------------------------------------ the state of one display

@pytest.fixture
def alone():
    clock = Clock()
    returns = []
    return rest.Rest(clock, on_return=lambda: returns.append(clock.now)), clock, returns


def test_dimming_follows_the_time(alone):
    """70 % to 10 % in 30 s: 40 % half way."""
    state, clock, _returns = alone
    since = clock.now
    for elapsed, active, level in ((299.99, False, 70), (300, True, 70), (315, True, 40), (330, True, 10),
                                   (4000, True, 10)):
        clock.now = since + elapsed
        assert state.step(CHOSEN, since) is active, elapsed
        assert state.level(CHOSEN) == level, elapsed
    assert state.phase(CHOSEN) == rest.RESTING


def test_a_late_thread_does_not_delay_the_dimming(alone):
    state, clock, _returns = alone
    since = clock.now
    clock.now += 299
    state.step(CHOSEN, since)
    clock.now += 2
    assert state.step(CHOSEN, since) and state.entered == since + 300
    # A shorter delay chosen when it is long past starts the dimming at its beginning.
    other = rest.Rest(clock)
    other.step({**CHOSEN, "rest_after": 60}, since)
    clock.now += 1
    assert other.step({**CHOSEN, "rest_after": 1}, since) and other.level(CHOSEN) >= 68


@pytest.mark.parametrize("base_level,mode,wanted,expected", [
    (70, "keep", 10, 70), (70, "instant", 10, 10), (5, "gradual", 10, 5), (0, "instant", 10, 0), (0, "gradual", 1, 0),
    (100, "gradual", 100, 100), (10, "instant", 10, 10)])
def test_the_rest_never_adds_light(alone, base_level, mode, wanted, expected):
    state, clock, _returns = alone
    chosen = {**CHOSEN, "brightness": base_level, "rest_dim": mode, "rest_brightness": wanted}
    since = clock.now - 300
    levels = []
    for _ in range(40):
        state.step(chosen, since)
        levels.append(state.level(chosen))
        clock.now += 1
    assert levels[-1] == expected and max(levels) <= base_level and levels == sorted(levels, reverse=True)


def test_return_undoes_everything_at_once(alone):
    state, clock, returns = alone
    since = clock.now
    clock.now += 310
    state.step(CHOSEN, since)
    clock.now += 7
    assert state.step(CHOSEN, None) is False
    assert state.level(CHOSEN) == 70 and returns == [clock.now] and state.phase(CHOSEN) == rest.RETURNING
    clock.now += 0.1
    state.delivered()
    assert state.phase(CHOSEN) == rest.NORMAL and state.last_return_ms == 100.0


def test_the_whole_waking_gesture_is_taken(alone):
    state, clock, _returns = alone
    since = clock.now
    clock.now += 320
    state.step(CHOSEN, since)
    assert state.finger(True, False) and not state.active
    assert state.finger(False, False) and state.finger(False, True)        # moved, lifted
    assert not state.finger(True, False) and not state.finger(False, True)       # the next one is a gesture
    # Its delay starts again, although the computer is still idle.
    assert not state.step(CHOSEN, since)
    clock.now += 300
    assert state.step(CHOSEN, since)
    # A finger whose lifting was lost does not take the next gesture.
    assert state.finger(True, False) and not state.finger(True, False)


@pytest.mark.parametrize("change", [{"theme": "kojiro"}, {"brightness": 80}])
def test_a_new_choice_ends_the_rest(alone, change):
    state, clock, _returns = alone
    since = clock.now
    clock.now += 400
    assert state.step(CHOSEN, since)
    chosen = {**CHOSEN, **change}
    assert not state.step(chosen, since) and state.level(chosen) == chosen["brightness"]


def test_music_holds_the_rest_only_when_asked(alone):
    state, clock, _returns = alone
    since = clock.now
    clock.now += 400
    keep = {**CHOSEN, "rest_keep_playing": True}
    assert not state.step(keep, since, playing=True)
    clock.now += 5                                       # between two tracks
    assert not state.step(keep, since)
    clock.now += rest.PLAYING_GRACE
    assert state.step(keep, since)
    assert not state.step(keep, since, playing=True)
    assert state.step(CHOSEN, since, playing=True)


def test_silence_is_not_absence(alone):
    """Paused music says nothing about the person: only the computer without use counts."""
    state, clock, _returns = alone
    clock.now += 4000
    assert not state.step({**CHOSEN, "rest_keep_playing": True}, None)


def test_trial_ends_by_itself(alone):
    state, clock, _returns = alone
    off = {**CHOSEN, "rest_enabled": False}
    state.start_trial()
    assert state.step(off, None) and state.trial
    clock.now += rest.TRIAL_SECONDS - 0.1
    assert state.step(off, None) and state.level(off) == 10
    assert 0 < state.wait(off, None) <= 0.11
    clock.now += 0.1
    assert not state.step(off, None) and not state.trial and state.level(off) == 70


def test_waits_reach_every_change(alone):
    """A thread that only sleeps as told sees the start on time and every level of the dimming."""
    state, clock, _returns = alone
    since, seen = clock.now, []
    for _ in range(400):
        active = state.step(CHOSEN, since)
        if active and (not seen or seen[-1] != state.level(CHOSEN)):
            seen.append(state.level(CHOSEN))
        if state.phase(CHOSEN) == rest.RESTING:
            break
        clock.now += state.wait(CHOSEN, since)
    assert seen == list(range(70, 9, -1))


def test_backlight_steps_of_the_hardware():
    frame = ax206.AX206.__new__(ax206.AX206)
    frame.capabilities = base.Capabilities(brightness_steps=8)
    assert base.dims_backlight(frame) and not base.dims_backlight(
        SimpleNamespace(capabilities=base.Capabilities(brightness_steps=2)))
    steps = [base.backlight_step(frame, level) for level in range(101)]
    assert steps[0] == 0 and min(steps[1:]) == 1 and max(steps) == 7           # 1 % never switches it off


# ------------------------------------------------------------------ whole displays

class Panel(SimulatedDisplay):
    """Remembers every brightness it was told, and takes touches."""

    def __init__(self, size=(320, 240), backlight=True, **options):
        super().__init__(size, **options)
        self.told = []
        self.on_input = None
        self.capabilities.touch = "single"
        self.capabilities.brightness = backlight

    def set_brightness(self, percent):
        super().set_brightness(percent)
        self.told.append(percent)

    def tap(self, clock, x=100, y=100):
        for kind in (touch.DOWN, touch.UP):
            self.on_input(SimpleNamespace(kind=kind, x=x, y=y, received=clock.now))


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.clock, self.path = Clock(), tmp_path
        self.since, self.app, self.thread = None, None, None
        monkeypatch.setattr(ipc, "active_seat", lambda *_: (USER, "2"))
        monkeypatch.setattr(telemetry, "snapshot", lambda: STATS)
        create = themes.create
        monkeypatch.setattr(themes, "create", lambda name, ctx=None: SegmentCrewTheme(
            themes.REGISTRY[name], ctx, self.clock.wall, self.clock) if name == "segmentcrew" else create(name, ctx))

    def start(self, panels, **chosen):
        self.config = str(self.path / "s.json")
        settings.save({"rest_enabled": True, "brightness": 70, **chosen}, self.config)
        app = self.app = FastRuntime(settings.SettingsStore(self.config), notifier=FakeNotifier(), simulate=panels,
                                     status_file=str(self.path / "run" / "status.json"),
                                     state_directory=str(self.path / "state"), clock=self.clock)
        app.backoff = health.Backoff(base=0.01, cap=0.05, jitter=0)
        self.thread = threading.Thread(target=app.run, daemon=True)
        self.thread.start()
        assert wait_for(lambda: len(app.sessions) == len(panels) and all(p.frames for p in panels))
        assert wait_for(lambda: all(session.theme is not None for session in app.sessions.values()))
        assert wait_for(lambda: app.media_hub is not None and app.media_hub.server is not None
                        and app.media_hub.server.listening)
        return list(app.sessions.values())

    def close(self):
        if self.app is not None:
            self.app.stop()
            self.thread.join(8)

    def say(self, **fields):
        self.app.media_hub.on_message(USER, {
            "type": "presence", "v": 1, "source": "ext-idle-notify", "reason": "", "since": self.since,
            "sent": self.clock.now, "session": "2", **fields})

    def leave(self):
        """The person stops using the computer now; the agent tells it when it knows."""
        self.since = self.clock.now

    def use(self):
        self.since = None
        self.clock.now += 0.001
        self.say()

    def at(self, seconds):
        """Move to ``seconds`` after the last use, with the messages the agent would send."""
        self.clock.now = self.since + seconds
        self.say()
        self.settle()

    def settle(self):
        """Every display draws and shows a frame of this moment."""
        for session in list(self.app.sessions.values()):
            for _ in range(2):
                posted = session.mailbox.posted + session.mailbox.dropped
                session.wake_render.set()
                assert wait_for(lambda s=session, p=posted: s.mailbox.posted + s.mailbox.dropped > p)
            assert session.mailbox.wait_consumed(5)
            session.mailbox.call()
            assert wait_for(lambda s=session: s.driver is None or s.last_io == self.clock.now)


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path, monkeypatch)
    yield made
    made.close()


def shown(session):
    return session.theme.info.id


def test_two_displays_one_absence(world):
    """The person leaves at 20:54:30. The first display rests after 5 minutes and is at 10 %
    when the clock turns to 21:00; the second, with the rest off, never notices."""
    first, second = Panel((480, 320)), Panel((320, 240))
    a, b = world.start([first, second], displays={
        "simulated": {"theme": "kojiro", "brightness": 70},
        "simulated-1": {"theme": "big_media_player", "brightness": 45, "rest_enabled": False}})
    kojiro = a.theme
    world.leave()
    world.at(299.9)
    assert shown(a) == "kojiro" and first.brightness == 70
    reference = SegmentCrewTheme(themes.REGISTRY["segmentcrew"], a.ctx, world.clock.wall, world.clock)
    for second_of_ramp in range(31):
        world.at(300 + second_of_ramp)
        assert wait_for(lambda t=second_of_ramp: first.brightness == 70 - 2 * t), (second_of_ramp, first.told)
        wanted = reference.render(480, 320, a.settings(), a.ctx)
        assert wait_for(lambda w=wanted: np.array_equal(np.asarray(first.last_image), np.asarray(w))), second_of_ramp
    assert time.strftime("%H:%M:%S", time.localtime(world.clock.wall())) == "21:00:00"
    assert not reference._shift.plans[0].incomplete(10000) and shown(a) == "segmentcrew"
    assert a.status()["rest"]["phase"] == "resting"
    assert shown(b) == "big_media_player" and set(second.told) == {45}
    world.use()
    assert wait_for(lambda: first.brightness == 70 and shown(a) == "kojiro")
    assert a.theme is kojiro                                         # the same one, as it was
    assert settings.read_file(world.config)[0]["displays"]["simulated"]["brightness"] == 70


def test_touch_during_the_dimming_does_nothing_else(world):
    first, second = Panel(), Panel()
    a, b = world.start([first, second], theme="kojiro")
    world.leave()
    world.at(312)
    assert wait_for(lambda: first.brightness == 46 and second.brightness == 46)
    first.tap(world.clock)
    assert wait_for(lambda: first.brightness == 70 and shown(a) == "kojiro")
    assert a.touch.events == 0 and a.touch.page is None and not a.touch.overrides.values
    world.at(330)
    assert second.brightness == 10 and shown(b) == "segmentcrew"        # only the one that was touched
    assert first.brightness == 70
    world.at(613)                                                       # five minutes after the touch
    assert shown(a) == "segmentcrew"


@pytest.mark.parametrize("theme", settings.THEME_IDS)
def test_every_theme_rests_and_returns(world, theme):
    panel = Panel()
    session, = world.start([panel], theme=theme)
    before = session.theme
    world.leave()
    world.at(299.5)
    assert session.theme is before and panel.brightness == 70
    world.at(331)
    assert shown(session) == "segmentcrew" and panel.brightness == 10
    assert (session.theme is before) == (theme == "segmentcrew")              # one clock, never two
    world.use()
    assert wait_for(lambda: session.theme is before and panel.brightness == 70)
    settings.save({**settings.read_file(world.config)[0], "rest_enabled": False}, world.config)
    assert wait_for(lambda: not session.settings()["rest_enabled"])
    world.leave()
    world.at(4000)
    assert session.theme is before and panel.brightness == 70


def test_each_display_has_its_delay(world):
    panels = [Panel(), Panel()]
    a, b = world.start(panels, theme="planet", displays={"simulated-1": {"rest_after": 10, "rest_dim": "instant"}})
    world.leave()
    world.at(599)
    assert (shown(a), shown(b)) == ("segmentcrew", "planet") and [p.brightness for p in panels] == [10, 70]
    world.at(601)
    assert shown(b) == "segmentcrew" and wait_for(lambda: panels[1].brightness == 10)
    assert panels[1].told == [70, 10]


@pytest.mark.parametrize("loss", ["agent gone", "agent silent", "another session", "another user", "source lost"])
def test_losing_the_agent_brings_the_theme_back(world, monkeypatch, loss):
    panel = Panel()
    session, = world.start([panel], theme="planet")
    world.leave()
    world.at(340)
    assert shown(session) == "segmentcrew"
    if loss == "agent gone":
        world.app.media_hub._disconnected(USER)
    elif loss == "agent silent":
        world.clock.now += 46
    elif loss == "source lost":
        world.clock.now += 1
        world.say(since=None, source="none", reason="lost")
    else:
        monkeypatch.setattr(ipc, "active_seat", lambda *_: (USER, "7") if loss == "another session" else (1001, "7"))
    session.wake_render.set()
    assert wait_for(lambda: shown(session) == "planet" and panel.brightness == 70)
    assert world.app.status()["presence"]["idle"] is False


def test_an_old_message_changes_nothing(world):
    panel = Panel()
    session, = world.start([panel], theme="planet")
    world.leave()
    world.at(340)
    world.use()
    world.say(since=world.clock.now - 340, sent=world.clock.now - 10)
    world.say(since=world.clock.now + 50, sent=world.clock.now + 60)              # nor one still to come
    world.settle()
    assert shown(session) == "planet"


def test_new_choices_end_the_rest(world):
    panel = Panel()
    session, = world.start([panel], theme="planet")
    world.leave()
    world.at(340)
    settings.save({**settings.read_file(world.config)[0], "brightness": 55}, world.config)
    assert wait_for(lambda: panel.brightness == 55 and shown(session) == "planet")


def test_a_failing_clock_gives_the_theme_back(world, monkeypatch):
    panel, other = Panel(), Panel()
    session, second = world.start([panel, other], theme="planet", displays={"simulated-1": {"rest_enabled": False}})
    monkeypatch.setattr(SegmentCrewTheme, "render", lambda *_: 1 / 0)
    world.leave()
    world.clock.now += 301
    world.say()
    assert wait_for(lambda: "rest_error" in kinds(world.app))
    assert wait_for(lambda: shown(session) == "planet" and panel.brightness == 70)
    assert kinds(world.app).count("rest_error") == 1 and "theme_fallback" not in kinds(world.app)
    assert session.link.state == second.link.state == health.HEALTHY


def test_reconnecting_while_it_rests(world):
    panel = Panel()
    session, = world.start([panel], theme="planet")
    world.leave()
    world.at(340)
    panel.connected = False
    assert wait_for(lambda: session.driver is None)
    panel.told.clear()
    panel.connected = True
    for _ in range(100):                             # its attempts wait on the clock
        world.clock.now += 0.1
        world.say()
        if wait_for(lambda: session.driver is not None, 0.05):
            break
    assert wait_for(lambda: panel.told[:1] == [10])            # not a flash of the full light
    world.use()
    assert wait_for(lambda: panel.brightness == 70)


def test_a_display_without_backlight_levels_darkens_its_picture(world):
    panel = Panel(backlight=False)
    session, = world.start([panel], theme="segmentcrew", sc_colon="fixed", sc_reduced_motion=True)
    world.leave()
    world.at(200)
    full = np.asarray(panel.last_image).astype(int)
    world.at(340)
    dark = np.asarray(panel.last_image).astype(int)
    assert set(panel.told) == {70}                            # one reduction, never two
    assert dark.max() <= full.max() * 10 / 70 + 1 and dark[-30:].max() > 0             # the strip as well
    assert session.status()["rest"]["dimming"] == "picture"
    world.use()
    world.settle()
    assert np.asarray(panel.last_image).max() == full.max()


def test_patterns_and_trials_come_first(world):
    panel = Panel()
    session, = world.start([panel], theme="planet")
    world.app._spool_command({"action": "rest_test", "display": "simulated"})
    assert wait_for(lambda: session.rest.trial and shown(session) == "segmentcrew")
    world.use()                                                      # the mouse that pressed the button
    world.settle()
    assert shown(session) == "segmentcrew"
    world.app._spool_command({"action": "identify", "display": "simulated"})
    assert wait_for(lambda: session.pattern is not None and not session.rest.active)
    world.app._spool_command({"action": "clear_pattern", "display": "simulated"})
    assert wait_for(lambda: session.pattern is None and shown(session) == "planet")
    world.app._spool_command({"action": "rest_test", "display": "simulated"})
    assert wait_for(lambda: shown(session) == "segmentcrew")
    world.app._spool_command({"action": "rest_test_stop", "display": "simulated"})
    assert wait_for(lambda: shown(session) == "planet" and not session.rest.trial)


def test_stopping_while_it_rests_leaves_the_normal_light(world):
    panel = Panel()
    world.start([panel], theme="planet")
    world.leave()
    world.at(340)
    assert panel.brightness == 10
    world.close()
    world.app = None
    assert panel.brightness == 70


def test_a_hundred_rests_leave_nothing_behind(world):
    import gc
    panel = Panel((160, 80))
    session, = world.start([panel], theme="planet")
    held = None

    def holding():
        return threading.active_count(), len(runtime.os.listdir("/proc/self/fd"))
    for turn in range(100):
        world.leave()
        world.at(331)
        assert shown(session) == "segmentcrew" and panel.brightness == 10, turn
        world.use()
        assert wait_for(lambda: shown(session) == "planet" and panel.brightness == 70), turn
        if turn == 4:
            gc.collect()
            held = holding()
    # A file being written at the moment of either count is not a leak: ninety-five turns would show more.
    assert wait_for(lambda: all(now <= then for now, then in zip(holding(), held, strict=True))), (held, holding())
    assert session.commands.empty() and session.link.state == health.HEALTHY and panel.opens == 1
    assert len(panel.told) <= 1 + 100 * 3                     # the levels, not one command per frame
    gc.collect()
    assert sum(isinstance(one, SegmentCrewTheme) for one in gc.get_objects()) <= 1
