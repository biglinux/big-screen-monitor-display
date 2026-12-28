"""End-to-end pipeline tests against the simulated panel with fault injection."""

import dataclasses
import os
import signal
import stat
import threading
import time
from types import SimpleNamespace

import pytest

from bsmd import diagnostics, drivers, health, runtime, settings, themes
from bsmd.displays.base import DisplayError


class FakeNotifier:
    def __init__(self, watchdog_usec=10_000_000):
        self.watchdog_usec = watchdog_usec
        self.pings = 0
        self.messages = []

    def watchdog(self):
        self.pings += 1

    def ready(self, status=None):
        self.messages.append("READY")

    def status(self, text):
        self.messages.append(text)

    def stopping(self):
        self.messages.append("STOPPING")


class FastRuntime(runtime.Runtime):
    PROGRESS_TIMEOUT = {"telemetry": 30.0, "render": 5.0, "transport": 5.0}
    OP_TIMEOUT = {"telemetry": 30.0, "render": 5.0, "transport": 1.0}
    ABSENT_POLL = 0.1
    SUPERVISE_EVERY = 0.1
    STATUS_EVERY = 0.3
    MAX_FAILED_ATTEMPTS = 4


def wait_for(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def env(tmp_path):
    config = tmp_path / "settings.json"
    settings.save({"theme": "dark", "brightness": 50}, str(config))
    started = []

    def start(panel=None, service=False, notifier=None, **overrides):
        panel = panel or drivers.SimulatedDisplay((320, 240))
        app = FastRuntime(settings.SettingsStore(str(config)), notifier=notifier or FakeNotifier(),
                          simulate=panel, service=service, status_file=str(tmp_path / "status.json"),
                          state_directory=str(tmp_path / "state"))
        app.backoff = health.Backoff(base=0.05, cap=0.2, jitter=0)
        for key, value in overrides.items():
            setattr(app, key, value)
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault("code", app.run()), daemon=True)
        thread.start()
        started.append((app, thread))
        return app, panel, result

    yield start, config
    for app, thread in started:
        app.stop()
        thread.join(5)


def kinds(app):
    return [incident["kind"] for incident in app.incidents.recent(100)]


def test_only_the_service_opens_the_command_spool(env):
    """Guards: security refusal. The pairing secret passes through this directory."""
    start, _config = env
    app, _panel, _ = start()
    assert wait_for(lambda: os.path.isdir(app.spool_dir))
    assert stat.S_IMODE(os.stat(app.spool_dir).st_mode) == 0o700


def test_connects_and_delivers_frames(env):
    start, _config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 2)
    assert app.link.state == health.HEALTHY
    assert panel.brightness == 50
    assert app.notifier.pings > 0


def test_recovers_from_usb_disconnect_during_transfer(env):
    """Root cause of the reported freeze: stale handle after re-enumeration."""
    start, _config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 1)
    panel.faults = [drivers.DISCONNECTED]
    assert wait_for(lambda: panel.opens >= 2 and app.link.state == health.HEALTHY)
    assert "transport_disconnected" in kinds(app) and "recovered" in kinds(app)
    full_before = panel.full_frames
    assert wait_for(lambda: panel.full_frames > full_before or panel.full_frames >= 2)
    assert app.recoveries >= 1


def test_transient_timeout_degrades_without_reopen(env):
    start, _config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 1)
    states = []
    app.link._on_change = lambda old, new, reason: states.append(new)
    panel.faults = [drivers.TIMEOUT]
    assert wait_for(lambda: health.DEGRADED in states and app.link.state == health.HEALTHY)
    assert panel.opens == 1


def test_unplug_and_replug(env):
    start, _config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 1)
    panel.connected = False
    assert wait_for(lambda: app.link.state == health.RETRYING)
    pings = app.notifier.pings
    assert wait_for(lambda: app.notifier.pings > pings + 3)   # waiting is healthy, not stalled
    panel.connected = True
    assert wait_for(lambda: app.link.state == health.HEALTHY and panel.opens >= 2)


def test_display_absent_at_start_waits_instead_of_exiting(env):
    start, _config = env
    panel = drivers.SimulatedDisplay((320, 240), connected=False)
    app, panel, result = start(panel)
    assert wait_for(lambda: app.link.state == health.RETRYING)
    time.sleep(0.3)
    assert "code" not in result
    panel.connected = True
    assert wait_for(lambda: panel.frames >= 1)


def test_hung_transfer_stops_watchdog_pings(env):
    start, _config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 1)
    during_stall, ping = [], app.notifier.watchdog
    app.notifier.watchdog = lambda: (during_stall.append(app.stalled_since), ping())
    panel.faults = [("hang", 2.5)]
    app.request("invalidate")   # force a non-empty transfer
    assert wait_for(lambda: app.stall_reported, timeout=6)
    pings = app.notifier.pings
    assert "pipeline_stalled" in kinds(app)
    assert wait_for(lambda: not app.stall_reported and app.notifier.pings > pings, timeout=6)  # resumes after
    assert not any(during_stall)             # no fake heartbeat while stuck


def pings_stop(app):
    """True once supervision goes on without watchdog pings."""
    if not wait_for(lambda: app.stall_reported, timeout=6):
        return False
    pings = app.notifier.pings
    time.sleep(0.5)
    return app.notifier.pings == pings


@pytest.mark.parametrize("loop", ["_render_loop", "_transport_loop"])
def test_crashed_thread_stops_watchdog_pings(env, monkeypatch, loop):
    monkeypatch.setattr(runtime.DisplaySession, loop, lambda self: 1 / 0)
    start, _config = env
    app, _panel, _ = start()
    assert pings_stop(app)
    assert "thread_crash" in kinds(app)


def test_stuck_sensor_read_stops_watchdog_pings(env, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(runtime.telemetry.Collector, "sample_once", lambda self, now=None: release.wait(20))
    start, _config = env
    app, _panel, _ = start(OP_TIMEOUT=dict(FastRuntime.OP_TIMEOUT, telemetry=0.3))
    assert pings_stop(app)
    release.set()
    assert wait_for(lambda: not app.stall_reported)


def test_display_lost_during_a_sensor_read_recovers(env):
    """The read every 5 s may be the first to notice the unplugged cable."""
    panel = drivers.SimulatedDisplay((320, 240))
    panel.capabilities = dataclasses.replace(panel.capabilities, sensors=("temperature",))

    def read_sensors():
        if panel.opens == 1:
            raise DisplayError(drivers.DISCONNECTED, "unplugged")
        return (21.5,)

    panel.read_sensors = read_sensors
    start, _config = env
    app, panel, _ = start(panel)
    assert wait_for(lambda: panel.opens >= 2 and app.link.state == health.HEALTHY)
    assert "thread_crash" not in kinds(app)


@pytest.fixture
def signals():
    names = (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1, signal.SIGHUP)
    old = {signum: signal.getsignal(signum) for signum in names}
    yield
    for signum, handler in old.items():
        signal.signal(signum, handler)


def test_signals_never_take_a_lock_in_the_handler(env, signals):
    """The interrupted code may hold the very lock the reload needs."""
    start, _config = env
    app, panel, result = start(SUPERVISE_EVERY=30.0)
    assert wait_for(lambda: panel.frames >= 1)
    reloads = []
    app._apply_settings = lambda changed: reloads.append(changed)
    app.install_signal_handlers()
    with app.store._lock:
        signal.raise_signal(signal.SIGHUP)              # returns: the work waits for the supervisor
    assert wait_for(lambda: reloads, timeout=3)          # at once, not at the next supervision
    signal.raise_signal(signal.SIGTERM)
    assert wait_for(lambda: "code" in result, timeout=6)


def test_persistent_failure_exits_for_systemd_restart(env):
    start, _config = env
    panel = drivers.SimulatedDisplay((320, 240), fail_open=100)
    app, panel, result = start(panel, service=True)
    assert wait_for(lambda: "code" in result, timeout=10)
    assert result["code"] == 3
    assert "recovery_failed" in kinds(app)


def test_live_settings_changes(env):
    start, config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 1)
    settings.save({"theme": "neon", "brightness": 90, "orientation": "vertical"}, str(config))
    assert wait_for(lambda: panel.brightness == 90)
    assert wait_for(lambda: panel.last_image is not None and panel.last_image.size == (320, 240))
    assert panel.opens == 1    # applied without reconnecting


def test_broken_theme_falls_back(env, monkeypatch):
    from bsmd import themes
    original = themes.LegacyTheme.render

    def broken(self, *args):
        if self.info.id == "planet":
            raise RuntimeError("boom")
        return original(self, *args)

    monkeypatch.setattr(themes.LegacyTheme, "render", broken)
    start, config = env
    settings.save({"theme": "planet"}, str(config))
    app, panel, _ = start()
    assert wait_for(lambda: "theme_fallback" in kinds(app))
    frames = panel.frames
    assert wait_for(lambda: panel.frames > frames)


def test_errors_far_apart_keep_the_theme(env, monkeypatch):
    from bsmd import themes
    original = themes.LegacyTheme.render
    calls = []

    def flaky(self, *args):
        calls.append(1)
        if len(calls) % 2:
            raise RuntimeError("boom")
        return original(self, *args)

    monkeypatch.setattr(themes.LegacyTheme, "render", flaky)
    start, config = env
    settings.save({"theme": "planet"}, str(config))
    app, _panel, _ = start()
    assert wait_for(lambda: len(calls) >= 8, timeout=20)
    assert "theme_fallback" not in kinds(app)


def test_status_file_is_written(env):
    start, _config = env
    app, panel, _ = start()
    assert wait_for(lambda: panel.frames >= 1)
    assert wait_for(lambda: (runtime.read_status(app.status_file) or {}).get("state") == "healthy")
    status = runtime.read_status(app.status_file)
    assert status["device"]["width"] == 320
    assert set(status["pipeline"]) == {"telemetry", "render", "transport"}


def session_of(app):
    return next(iter(app.sessions.values()))


def test_present_but_refusing_backs_off_and_logs_once(env):
    """A device that is plugged in but answers nothing (FOSTON with its client closed)
    logged an incident every ABSENT_POLL forever; now one incident and a growing delay."""
    start, _config = env
    panel = drivers.SimulatedDisplay((320, 240), refuse_open=10_000)
    app, panel, _ = start(panel, CONNECT_LOG_EVERY=60.0)
    assert wait_for(lambda: panel.open_attempts >= 5)
    session = session_of(app)
    assert app.link.state == health.RETRYING
    assert session.backoff.attempt >= 4                       # exponential, not the fixed poll
    assert kinds(app).count("connect_not_found") == 1
    panel.refuse_open = 0                                     # the client was started on the device
    assert wait_for(lambda: app.link.state == health.HEALTHY and panel.frames >= 1)
    assert "recovered" in kinds(app)


def test_repeated_failure_is_summarised(env):
    start, _config = env
    panel = drivers.SimulatedDisplay((320, 240), refuse_open=10_000)
    app, panel, _ = start(panel, CONNECT_LOG_EVERY=0.4)
    assert wait_for(lambda: kinds(app).count("connect_not_found") >= 2, timeout=6)
    repeated = [i for i in app.incidents.recent(100) if i["kind"] == "connect_not_found"]
    assert "repeated_since_last" not in repeated[0] and repeated[1]["repeated_since_last"] >= 1


def test_absent_device_still_polls_at_the_absent_cadence(env):
    start, _config = env
    panel = drivers.SimulatedDisplay((320, 240), connected=False)
    app, panel, _ = start(panel)
    assert wait_for(lambda: app.link.state == health.RETRYING)
    assert session_of(app).backoff.attempt == 0               # unplugged: cheap fixed polling


def test_recovery_failed_says_what_really_happens(env):
    """systemd restarts the service only when every display failed; with another one
    working the incident must not promise a restart (it did, 6 times a day)."""
    start, _config = env
    broken, good = drivers.SimulatedDisplay((320, 240), fail_open=10_000), drivers.SimulatedDisplay((160, 80))
    app, _panel, result = start([broken, good], service=True)
    assert wait_for(lambda: "recovery_failed" in kinds(app), timeout=10)
    failed = next(i for i in app.incidents.recent(100) if i["kind"] == "recovery_failed")
    assert failed["action"] == "retry every 60 s; the other displays keep running"
    time.sleep(0.5)
    assert "code" not in result and good.frames >= 1


class UploadingDisplay(drivers.SimulatedDisplay):
    """A display whose picture can fail and wait, like the SmartMonitor's."""

    def __init__(self, **options):
        super().__init__((320, 240), **options)
        self.waits, self.forgotten = None, 0

    def retry_in(self):
        return self.waits

    def forget_picture(self):
        self.forgotten += 1
        self.waits = None


def test_a_picture_that_waits_keeps_the_link_degraded(env):
    start, _config = env
    app, panel, _ = start(UploadingDisplay())
    assert wait_for(lambda: panel.frames >= 1 and app.link.state == health.HEALTHY)
    panel.waits, panel.faults = 1200.0, [drivers.DISCONNECTED]
    assert wait_for(lambda: panel.opens >= 2 and app.link.state == health.DEGRADED)
    assert wait_for(lambda: panel.frames >= 3)
    session = session_of(app)
    status = session.status()
    assert status["state"] == "degraded" and status["upload_retry_s"] == 1200.0 and "recovered" not in kinds(app)
    assert "20 min" in diagnostics.describe_state(status)
    assert diagnostics.describe_state(app.status()) == diagnostics.describe_state(status)
    panel.waits = None                                        # the next attempt went well
    assert wait_for(lambda: app.link.state == health.HEALTHY)
    assert kinds(app).count("recovered") == 1 and session.status()["upload_retry_s"] is None
    panel.waits, panel.faults = 1200.0, [drivers.DISCONNECTED]
    assert wait_for(lambda: app.link.state == health.DEGRADED and session.picture_waits)
    session.request("reconnect", "requested from the configuration window")
    assert wait_for(lambda: panel.forgotten == 1 and app.link.state == health.HEALTHY)
    assert kinds(app).count("recovered") == 2


def test_only_the_person_makes_a_picture_be_sent_again(env):
    start, config = env
    app, panel, _ = start(UploadingDisplay())
    assert wait_for(lambda: panel.frames >= 1)
    session = session_of(app)
    for change in ({"dc_rotation": "90"}, {"rev_c_size": "8.8"}):
        opens = panel.opens
        settings.save({"theme": "dark", "brightness": 50, **change}, str(config))
        app.request("reload")
        assert wait_for(lambda opens=opens: panel.opens > opens)
    session.request("recover", "slow panel")
    assert wait_for(lambda: panel.opens >= 4) and panel.forgotten == 0
    session.request("reconnect", "requested from the configuration window")
    assert wait_for(lambda: panel.forgotten == 1 and panel.opens >= 5)


def test_reconnect_without_a_driver_is_not_lost(env):
    start, _config = env
    app, panel, _ = start(UploadingDisplay(fail_open=10_000))
    assert wait_for(lambda: app.link.state == health.RETRYING)
    session = session_of(app)
    session.next_attempt = session.clock() + 3600
    session.request("reconnect", "requested from the configuration window")
    assert wait_for(lambda: panel.forgotten == 1)


@pytest.mark.parametrize("theme,media,wanted", [
    ("big_media_player", True, True), ("gkrellm", True, True), ("gkrellm", False, False), ("planet", True, False)])
def test_media_socket_opens_for_the_themes_that_show_the_media(tmp_path, monkeypatch, theme, media, wanted):
    app = runtime.Runtime(settings.SettingsStore(str(tmp_path / "s.json")), simulate=None,
                          status_file=str(tmp_path / "run" / "status.json"),
                          state_directory=str(tmp_path / "state"), scan=lambda: [])
    started = []
    monkeypatch.setattr(app, "_start_media_hub", lambda: started.append(True))
    app.sessions["usb-1-1"] = SimpleNamespace(theme=themes.create(theme),
                                              settings=lambda: {"theme": theme, "gk_show_media": media})
    app.wake_collector_needs()
    assert bool(started) is wanted
    # A panel whose driver draws the theme (SmartMonitor) has no theme object.
    started.clear()
    app.sessions["usb-1-1"] = SimpleNamespace(theme=None, _is_telemetry=lambda: True,
                                              settings=lambda: {"theme": theme, "gk_show_media": media})
    app.wake_collector_needs()
    assert bool(started) is wanted
