"""Service runtime: discovery, one pipeline per display, recovery and supervision.

Threads
    telemetry      - bsmd.telemetry.Collector (1 s cadence), shared by every display
    render:<id>    - asks the display's theme for a frame, posts it to its mailbox
    transport:<id> - owns that display's driver: connect, present, brightness, recovery
    main           - supervisor: discovery (hot-plug), settings reload, watchdog,
                     status file, command spool

Each display is a :class:`DisplaySession` with its own link state machine,
backoff, theme and statistics, so a failing panel never stalls or resets the
others. Only a session's transport thread touches its device. The supervisor
pings the systemd watchdog only while every subsystem of every session keeps
making progress; a thread stuck inside a call stops the pings and systemd
restarts the process (WatchdogSec=).
"""

import collections
import copy
import logging
import os
import queue
import select
import signal
import threading
import time
import weakref
from datetime import datetime

from PIL import Image, ImageDraw

from . import __version__, frames, health, i18n, patterns, rest, settings as settings_mod, telemetry, themes, touch
from .displays import discovery, registry
from .displays.ax206 import AX206
from .displays.base import DISCONNECTED as GONE, EXTERNAL_KINDS, FATAL_KINDS, IO, NEEDS_REPLUG, NOT_FOUND, PROTOCOL, \
    TELEMETRY, TIMEOUT, DisplayError, Transfer, backlight_step, dims_backlight
from .health import (DEGRADED, DISCONNECTED, FAILED, HEALTHY, RECOVERING, RETRYING, STARTING,
                     STOPPED)
from .settings import atomic_write_json
from .statusfile import (SYSTEM_STATUS, find_status_file, read_status, runtime_dir,  # noqa: F401 (public API)
                         state_dir, status_path)

log = logging.getLogger("bsmd")

# Character poses are drawn "on twos" (8 drawings per second), so the automatic
# profile stops at 8 fps; "fluid" makes walking and weather smoother.
FPS_PROFILES = {"economy": 4.0, "balanced": 8.0, "fluid": 15.0, "auto": 8.0}
# Seconds between telemetry samples: values and charts move this often.
TELEMETRY_INTERVAL = {"economy": 2.0, "balanced": 1.0, "fluid": 0.5, "auto": 1.0}
# Panels behind slow links get a lower automatic ceiling (whole frames over
# serial at 115200 baud-class throughput, or PNG/JPEG encoding per frame).
TRANSPORT_FPS_CAP = {"turing_rev_c": 4.0, "turing_usb": 6.0, "xuanfang_rev_b": 6.0}
LED_RGB = {"off": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0), "green": (0, 255, 0),
           "blue": (0, 0, 255), "cyan": (0, 255, 255), "magenta": (255, 0, 255), "yellow": (255, 255, 0),
           "orange": (255, 128, 0), "purple": (128, 0, 255)}
MAX_SPOOL_FILES = 32


class RenderContext:
    """What a theme may know about the pipeline when drawing a frame."""

    def __init__(self, runtime=None, preview=False, session=None):
        self.runtime = runtime
        self.session = session
        self.preview = preview
        self.target_fps = 8.0
        self.state_dir = state_dir()
        self.on_battery = False
        self.shape = "rect"
        self.display_id = session.id if session else None

    def telemetry(self):
        return telemetry.snapshot()

    def media(self):
        """Shared media snapshot (Big Media Player): the service hub, or the
        configuration window's in-process hub for previews; None without data."""
        hub = getattr(self.runtime, "media_hub", None) if self.runtime is not None else None
        if hub is None:
            from .media import hub as hub_mod
            hub = hub_mod.local()
        return hub.view() if hub is not None else None


# ---------------------------------------------------------------- sources

class SimulatedSource:
    """A SimulatedDisplay standing in for a USB panel (tests, --simulate)."""

    def __init__(self, panel):
        self.panel = panel
        self.profile = None

    def present(self):
        return self.panel.connected

    def create(self, _settings):
        return self.panel

    def describe(self):
        return {"profile": "simulated", "name": "Simulated panel", "confidence": "confirmed",
                "transport": "memory", "validation": "-", "ids": None, "port": None}


class UsbSource:
    """A physical port; the device behind it is looked up at every connection."""

    def __init__(self, runtime, display_id):
        self.runtime = runtime
        self.display_id = display_id
        self.profile = None

    def candidate(self):
        return self.runtime.candidates.get(self.display_id)

    def present(self):
        candidate = self.candidate()
        return candidate is not None and self.runtime.profile_for(candidate) is not None

    def create(self, settings):
        candidate = self.candidate()
        profile = self.runtime.profile_for(candidate) if candidate else None
        if profile is None:
            raise DisplayError(NOT_FOUND, "display not connected")
        self.profile = profile
        if candidate.asleep and profile.id == "turing_rev_c" and candidate.port:
            # Opening the port wakes the panel; it then re-enumerates on the
            # same USB port with a new identity, picked up by discovery.
            from .displays.turing_serial import wake_rev_c
            wake_rev_c(candidate.port)
            raise DisplayError(NOT_FOUND, "rev. C panel woken up, waiting for it to re-enumerate")
        return profile.create(candidate, discovery.driver_options(settings))

    def describe(self):
        candidate = self.candidate()
        profile = self.profile or (self.runtime.profile_for(candidate) if candidate else None)
        result = {"profile": profile.id if profile else None, "name": profile.name if profile else None,
                  "transport": profile.transport if profile else None,
                  "validation": profile.validation if profile else None,
                  "confidence": candidate.confidence if candidate else None,
                  "ids": candidate.device.ids if candidate else None,
                  "serial": candidate.device.serial if candidate else None,
                  "port": candidate.port if candidate else None,
                  "usb_path": candidate.device.path if candidate else None}
        return result


class AndroidSource:
    """A paired phone or tablet; present while its app holds a link to the hub."""

    def __init__(self, runtime, device_id):
        self.runtime = runtime
        self.device_id = device_id
        self.profile = None

    def present(self):
        hub = self.runtime.android
        return hub is not None and hub.available(self.device_id)

    def create(self, settings):
        from .displays.android.driver import AndroidDisplay
        hub = self.runtime.android
        link = hub.claim(self.device_id) if hub is not None else None
        if link is None:
            raise DisplayError(NOT_FOUND, "the phone is not connected")
        return AndroidDisplay(link, settings, clock=self.runtime.clock,
                              release=lambda old: hub.release(self.device_id, old))

    def preferred_name(self):
        hub = self.runtime.android
        hello = hub.hello(self.device_id) if hub is not None else None
        if hello is not None:
            return hello.name
        entry = hub.store.get(self.device_id) if hub is not None and hub.store is not None else None
        return entry.get("name") if entry else None

    def describe(self):
        hub = self.runtime.android
        hello = hub.hello(self.device_id) if hub is not None else None
        return {"profile": "android", "name": self.preferred_name() or "Android",
                "transport": "android", "validation": "B", "confidence": "confirmed", "ids": None,
                "port": None, "model": " ".join(p for p in (hello.manufacturer, hello.model) if p) if hello else None,
                "android": hello.android if hello else None}


# ---------------------------------------------------------------- session

class _TouchHost:
    """What the touch interface may do with its session."""

    def __init__(self, session):
        self.session = session

    def base_settings(self):
        return self.session.base_settings()

    def request(self, command, *args):
        self.session.request(command, *args)
        self.session.wake_render.set()

    def wake(self):
        self.session.wake_render.set()

    def name(self):
        return self.session.name()

    def state(self):
        return self.session.link.state

    def panel_size(self):
        settings = self.session.settings()
        return self.session._render_size(settings)

    def can_quit(self):
        """The client on the device can be closed from the panel (FOSTON)."""
        return hasattr(self.session.driver, "quit_client")

    def can_calibrate(self):
        return hasattr(self.session.driver, "calibrate")

    def device_oriented(self):
        """The device rotates itself (Android): orientation also offers "automatic"."""
        driver = self.session.driver
        return driver is not None and getattr(driver.capabilities, "orientation", "panel") == "device"

    def media(self):
        """Media snapshot for the touch controls; None when off or unavailable."""
        if not self.session.settings().get("touch_media", True):
            return None
        try:
            state = self.session.ctx.media()
        except Exception:  # noqa: BLE001
            return None
        return state.snapshot if state is not None and state.connected else None

    def media_command(self, action, value=0.0):
        return self.session.runtime.media_command(action, value)

    def brightness_supported(self):
        driver = self.session.driver
        return bool(driver is not None and driver.capabilities.brightness)


class DisplaySession:
    """One panel: render and transport threads, link state, recovery, stats."""

    def __init__(self, runtime, display_id, source):
        self.runtime = runtime
        self.id = display_id
        self.source = source
        clock = self.clock = runtime.clock
        self.hb = {name: health.Heartbeat(f"{display_id}/{name}", clock) for name in ("render", "transport")}
        self.link = health.LinkStateMachine(clock, self._on_link_change)
        self.mailbox = frames.FrameMailbox()
        self.commands = queue.Queue()
        self.stop_event = threading.Event()
        self.wake_render = threading.Event()
        self.rest = rest.Rest(clock, on_return=self._rest_ended)
        self._backlight = None         # step the hardware has now; None: send it again
        self.backoff = copy.deepcopy(runtime.backoff)
        self.backoff.reset()
        self._connect_log = {"kind": None, "at": 0.0, "suppressed": 0}
        self.ctx = RenderContext(runtime, session=self)
        self.driver = None
        self.device_info = None
        self.failed_attempts = 0
        self.attention = None          # "replug": only unplugging the display brings it back
        self.recoveries = 0
        self.forget_picture = False    # the next driver sends the picture again
        self.picture_waits = False     # the link works, its picture failed and is tried later
        self.recovery_started = None
        self.next_attempt = 0.0
        self.last_io = clock()
        self.last_full = clock()
        self.last_sensors = 0.0
        self.intro_shown = False
        self.theme = None
        self.pattern = None            # (name, until) while a test pattern is shown
        self.sensors = {}
        self.stats = {"frames_sent": 0, "full_frames": 0, "bytes_sent": 0, "unchanged": 0,
                      "last_transfer_wall": None, "fps": 0.0, "transfer_ms": 0.0}
        self._threads = []
        self._theme_failures = 0
        self._sent_times = collections.deque(maxlen=256)
        self.last_metrics = None
        self._applied = None
        self.touch = None                  # touch.TouchUI once a touch panel is connected

    # ------------------------------------------------------------ helpers
    def _on_link_change(self, old, new, reason):
        log.info("[%s] link state %s -> %s%s", self.id, old, new, f" ({reason})" if reason else "")
        self.runtime._notify_status()

    def record(self, kind, severity, message, **fields):
        return self.runtime.incidents.record(kind, severity, message, display=self.id, **fields)

    def base_settings(self):
        return settings_mod.merged(self.runtime.store.get(), self.id)

    def settings(self):
        settings = self.base_settings()
        return self.touch.apply(settings) if self.touch is not None else settings

    # ------------------------------------------------------------ screen rest
    def settle_rest(self, settings):
        """Follow the use of the computer and of this display; True while it rests."""
        if not self._can_rest():
            return False
        runtime = self.runtime
        busy = self.pattern is not None or (self.touch is not None and self.touch.page is not None)
        return self.rest.step(settings, runtime.idle_since(), settings["rest_keep_playing"] and runtime.playing(), busy)

    def _can_rest(self):
        """A device with neither a picture nor a backlight (numeric coolers) keeps its values."""
        driver = self.driver
        return driver is not None and (dims_backlight(driver) or not self._is_telemetry())

    def _rest_ended(self):
        """Nothing drawn for the rest may reach the display any more."""
        self.mailbox.clear()
        self.mailbox.call()
        self.wake_render.set()

    def _shade(self, settings):
        """Share of its light the picture keeps on a display whose backlight has no levels."""
        driver, base = self.driver, settings["brightness"]
        if driver is None or dims_backlight(driver) or not base:
            return 1.0
        return self.rest.level(settings) / base

    def _level(self, driver, settings):
        """Percent to ask ``driver`` for: the rest dims only a backlight that has levels."""
        return self.rest.level(settings) if dims_backlight(driver) else settings["brightness"]

    def _settle_backlight(self):
        """Give the hardware the level of this moment, unless it has it already."""
        driver = self.driver
        level = self._level(driver, self.settings())
        step = backlight_step(driver, level)
        if step != self._backlight:
            self._backlight = step
            self._io("brightness", lambda: driver.set_brightness(level))

    def _rest_status(self, settings):
        driver = self.driver
        if driver is None:
            return None
        level = self.rest.level(settings)
        return {"phase": self.rest.phase(settings), "trial": self.rest.trial, "brightness": level,
                "dimming": "backlight" if dims_backlight(driver) else None if self._is_telemetry() else "picture",
                "clock": not self._is_telemetry(), "last_return_ms": self.rest.last_return_ms}

    # ------------------------------------------------------------ touch
    def _setup_touch(self, driver):
        """Route the panel's own touches to the on-panel interface (never to the desktop)."""
        if not getattr(driver.capabilities, "touch", "") or not hasattr(driver, "on_input"):
            return
        if self.touch is None:
            self.touch = touch.TouchUI(_TouchHost(self), touch.state_path(self.runtime.state_directory, self.id),
                                       clock=self.clock)
        driver.on_input = self._on_touch

    def _on_touch(self, event):
        ui, driver = self.touch, self.driver
        if ui is None or driver is None or not self.settings().get("touch_enabled", True):
            return
        if self.rest.finger(event.kind == touch.DOWN, event.kind == touch.UP):
            return
        x, y = touch.native_to_render(event.x, event.y, driver.native_size, self._orientation(self.settings()))
        self.stats["touch_events"] = self.stats.get("touch_events", 0) + 1
        self.stats["touch_latency_ms"] = round((self.clock() - event.received) * 1000.0, 1)
        ui.handle(event.kind, x, y)

    # Settings the app's own menu may change on this display (touch overrides:
    # the configuration window still wins as soon as it changes the same key).
    DEVICE_SETTABLE = ("android_quality", "android_resolution", "android_auto_rotate", "android_keep_screen_on",
                       "android_burn_in", "performance_profile", "orientation", "touch_media", "touch_enabled",
                       "brightness", "theme")

    def _on_device_command(self, name, body):
        """A command from the app's own menu (the driver checked it is on its list)."""
        ui = self.touch
        self.rest.touch()
        if name == "set":
            key, value = body.get("key"), body.get("value")
            if ui is None or key not in self.DEVICE_SETTABLE or not ui.overrides.valid(key, value):
                return
            ui.set_override(key, value)
            if key == "brightness":
                self.request("brightness", value)
            self.request("device_settings")
            self.request("invalidate")
            self.wake_render.set()
            return
        if ui is None or not self.settings().get("touch_enabled", True):
            return
        if name == "media":
            action = body.get("action")
            if action in touch.MEDIA_ACTIONS and self.settings().get("touch_media", True):
                self.runtime.media_command(action)
            return
        ui.command(name)

    def name(self):
        name = self.settings().get("name")
        if name:
            return name
        preferred = getattr(self.source, "preferred_name", None)
        if preferred is not None and preferred():
            return preferred()
        if self.device_info:
            return self.device_info.model
        return self.source.describe().get("name") or self.id

    def _orientation(self, settings):
        """Mounting the runtime rotates frames for; a device that rotates itself
        (Android) gets frames already drawn at its own aspect."""
        driver = self.driver
        if driver is not None and getattr(driver.capabilities, "orientation", "panel") == "device":
            return "horizontal"
        return settings.get("orientation")

    def _render_size(self, settings):
        if not self.device_info:
            return None
        driver = self.driver            # the transport thread may close it meanwhile
        native = driver.native_size if driver else (self.device_info.width, self.device_info.height)
        return frames.render_size(native, self._orientation(settings))

    def _model_name(self):
        return self.device_info.model if self.device_info else None

    def request(self, command, *args):
        self.commands.put((command, *args))

    def apply_settings(self):
        """Compare the effective settings with the last applied ones."""
        new = self.settings()
        old, self._applied = self._applied, new
        if old is None:
            return
        if new.get("brightness") != old.get("brightness"):
            self.request("brightness", new["brightness"])
        if any(new.get(key) != old.get(key) for key in ("profile", "model", "rev_c_size", "dc_rotation",
                                                        "dc_lead_zeros")):
            self.request("recover", "display model changed")
        if new.get("led_color") != old.get("led_color"):
            self.request("leds", new.get("led_color"))
        if new.get("orientation") != old.get("orientation"):
            self.request("invalidate")
        if hasattr(self.driver, "apply_settings"):
            self.request("device_settings")
        self.wake_render.set()

    # ------------------------------------------------------------ lifecycle
    def start(self):
        self._applied = self.settings()
        for name, target in (("render", self._render_loop), ("transport", self._transport_loop)):
            thread = threading.Thread(target=self._guarded(name, target), name=f"{name}:{self.id}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self):
        self.stop_event.set()
        self.wake_render.set()

    def join(self, timeout):
        for thread in self._threads:
            thread.join(timeout=timeout)

    def dead_threads(self):
        return [t.name for t in self._threads if not t.is_alive()]

    def ended(self):
        return len(self.dead_threads()) == len(self._threads)

    def _guarded(self, name, target):
        def runner():
            try:
                target()
            except Exception as error:  # noqa: BLE001
                # A dead pipeline thread must never look healthy: report it
                # and let the supervisor stop the watchdog pings.
                log.exception("[%s] %s thread crashed", self.id, name)
                self.record("thread_crash", health.SEVERITY_CRITICAL, f"{name} thread crashed: {error!r}",
                            thread=name)
                self.hb[name].last_progress = -1e9
        return runner

    def stalled_reasons(self):
        runtime = self.runtime
        reasons = []
        dead = self.dead_threads()
        stopping = self.stop_event.is_set()
        for name, beat in self.hb.items():
            if stopping and f"{name}:{self.id}" in dead:
                continue                    # it ended, as asked
            reason = beat.stalled(runtime.PROGRESS_TIMEOUT[name], runtime.OP_TIMEOUT[name])
            if reason:
                reasons.append(f"[{self.id}] {reason}")
        if dead and not stopping:
            reasons.append(f"threads not running: {', '.join(dead)}")
        return reasons

    # ------------------------------------------------------------ render
    def _target_fps(self, settings):
        profile = settings.get("performance_profile", "auto")
        cap = FPS_PROFILES.get(profile, FPS_PROFILES["auto"])
        if profile == "auto":
            if telemetry.SYSTEM_STATS.get("on_battery"):
                cap = min(cap, FPS_PROFILES["economy"])
            driver_id = getattr(self.driver, "DRIVER", None)
            cap = min(cap, TRANSPORT_FPS_CAP.get(driver_id, cap))
            cost = self.hb["render"].avg_duration + self.stats["transfer_ms"] / 1000.0
            if cost > 0:
                # Keep the pipeline at most ~60 % busy.
                cap = min(cap, max(2.0, 0.6 / cost))
        return cap

    def _content_fps(self):
        """Highest rate at which the panel content can change."""
        driver = self.driver            # the transport thread may close it meanwhile
        if driver is not None and getattr(driver.capabilities, "output", "raster") == TELEMETRY:
            try:
                return 1.0 / max(driver.min_interval, float(self.settings().get("dc_interval", "1")))
            except (TypeError, ValueError):
                return 1.0
        theme = self.theme
        if theme is not None and not theme.info.animated:
            # Static dashboards render a few times per second, per profile.
            return 1.0 / themes.static_period(self.settings(), self.ctx)
        return self.ctx.target_fps

    def _render_pattern(self, size):
        name, until = self.pattern
        if self.clock() >= until:
            self.pattern = None
            self.request("invalidate")      # restore the theme with a full frame
            return None
        return patterns.render(name, size[0], size[1], label=self.name(), display_id=self.id,
                               shape=self.ctx.shape)

    def _is_telemetry(self):
        driver = self.driver
        return driver is not None and getattr(driver.capabilities, "output", "raster") == TELEMETRY

    def _telemetry_step(self, settings, beat):
        """Telemetry devices (DeepCool, SmartMonitor): build a frame of values instead of an image.

        A driver may build its own frame (``build_frame(settings, stats)``);
        otherwise the DeepCool CPU metrics are used."""
        from .displays.deepcool import metrics
        driver = self.driver
        own = getattr(driver, "build_frame", None)
        stats = telemetry.snapshot()
        if not stats.get("valid"):
            # Before the collector's first pass the snapshot has no hardware at all: a
            # SmartMonitor would compile (and flash) a picture for it, then again a few
            # seconds later for the real one - two panel restarts at every start.
            beat.progress()
            self.stop_event.wait(0.2)
            return
        if self.settle_rest(settings):
            # Another picture would have to be flashed, with the panel dark meanwhile: only the
            # backlight rests.
            settings = dict(settings, brightness=self.rest.level(settings))
        generation = self.mailbox.generation
        beat.begin("metrics")
        try:
            if own is not None:
                values = None
                if settings.get("theme") == "big_media_player":
                    stats = dict(stats, media=self._media_summary(settings))
                frame = own(settings, stats)
            else:
                values = metrics.gather(stats, self.clock(), settings.get("dc_freq_source", "max"))
                frame = metrics.build_frame(driver.family, settings, values, self.clock())
        except Exception as error:  # noqa: BLE001 - never stop the session
            beat.end(False, repr(error))
            log.exception("[%s] metrics failed", self.id)
            self.stop_event.wait(1.0)
            return
        beat.end(True)
        if values is None:
            self.last_metrics = dict(frame.describe(), updated=time.time())
        else:
            self.last_metrics = dict(frame.describe(), reasons=dict(values.reasons), updated=time.time(),
                                     temp_source=stats.get("cpu_temp_source"),
                                     power_source=stats.get("cpu_power_source"),
                                     power_status=stats.get("cpu_power_status"))
        self.mailbox.put(frame, generation)
        self.mailbox.wait_consumed(timeout=2.0)
        try:
            if own is not None:
                interval = max(driver.min_interval, float(driver.frame_interval(settings)))
            else:
                interval = max(driver.min_interval, float(settings.get("dc_interval", "1")))
        except (TypeError, ValueError):
            interval = 1.0
        self.wake_render.wait(self._until_rest(interval, settings))
        self.wake_render.clear()

    def _until_rest(self, interval, settings):
        """``interval``, or less when the rest has something to do before."""
        moment = self.rest.wait(settings, self.runtime.idle_since()) if self._can_rest() else None
        return interval if moment is None else min(interval, moment)

    def _show(self, theme):
        """``theme`` is the one on the display: what it needs is sampled, and nothing else."""
        if self.theme is not theme:
            self.theme = theme
            self.runtime.wake_collector_needs()

    def _render_loop(self):
        beat = self.hb["render"]
        theme = None                  # the chosen one: it waits, as it is, while the display rests
        theme_key = None
        clock_theme = None            # shown in its place meanwhile
        while not self.stop_event.is_set():
            settings = self.settings()
            if self._is_telemetry():
                for old in (theme, clock_theme):
                    if old:
                        old.close()
                theme = theme_key = clock_theme = self.theme = None
                self._telemetry_step(settings, beat)
                continue
            size = self._render_size(settings) if self.driver else None
            if size is None:
                beat.progress()
                self.wake_render.wait(0.5)
                self.wake_render.clear()
                continue
            resting = self.settle_rest(settings)
            generation = self.mailbox.generation
            if self.pattern is not None:
                image = self._render_pattern(size)
                if image is not None:
                    beat.progress()
                    self.mailbox.put(image)
                    self.mailbox.wait_consumed(timeout=2.0)
                    self.wake_render.wait(0.5)
                    self.wake_render.clear()
                    continue
            key = (settings.get("theme"), size)
            if key != theme_key:
                if theme:
                    theme.close()
                theme = themes.create(settings.get("theme"), self.ctx)
                theme_key = key
                self._theme_failures = 0
            if resting and theme.info.id != rest.THEME:
                clock_theme = clock_theme or themes.create(rest.THEME, self.ctx)
            elif clock_theme:
                clock_theme.close()
                clock_theme = None
            shown = clock_theme or theme
            self._show(shown)
            self.ctx.target_fps = self._target_fps(settings)
            self.ctx.on_battery = bool(telemetry.SYSTEM_STATS.get("on_battery"))
            started = self.clock()
            beat.begin("render")
            try:
                image = themes.render_for_panel(shown, size[0], size[1], settings, self.ctx)
            except Exception as error:  # noqa: BLE001 - a theme bug must not stop the panel
                beat.end(False, repr(error))
                if shown is clock_theme:
                    log.exception("[%s] the screen rest failed", self.id)
                    self.record("rest_error", health.SEVERITY_ERROR, f"screen rest: {error!r}",
                                action="the theme returns")
                    self.rest.failed()
                    continue
                self._theme_failures += 1
                log.exception("[%s] theme %s failed", self.id, theme.info.id)
                if self._theme_failures in (1, 3):
                    self.record("render_error", health.SEVERITY_ERROR, f"theme {theme.info.id}: {error!r}",
                                attempts=self._theme_failures)
                if self._theme_failures >= 3 and theme.info.id != themes.FALLBACK:
                    theme.close()
                    theme = themes.create(themes.FALLBACK, self.ctx)
                    self._show(theme)
                    self.record("theme_fallback", health.SEVERITY_WARNING,
                                f"switched to '{themes.FALLBACK}' after repeated failures")
                self.stop_event.wait(1.0)
                continue
            beat.end(True)
            self._theme_failures = 0
            if self.touch is not None:
                image = self.touch.decorate(image, settings)
            shade = self._shade(settings)
            if shade < 1.0:
                image = image.convert("RGB").point([int(value * shade) for value in range(256)] * 3)
            if not self.mailbox.put(image, generation):
                continue                # the rest ended while its clock was being drawn
            interval = self._until_rest(shown.frame_interval(settings, self.ctx), settings)
            if self.touch is not None and self.touch.active():
                interval = min(interval, touch.ACTIVE_INTERVAL)
            deadline = started + interval
            # Backpressure: never render further ahead than one frame.
            self.mailbox.wait_consumed(timeout=2.0)
            remaining = deadline - self.clock()
            if remaining > 0:
                self.wake_render.wait(remaining)
            self.wake_render.clear()
        for old in (theme, clock_theme):
            if old:
                old.close()

    # ------------------------------------------------------------ transport
    def _transport_loop(self):
        beat = self.hb["transport"]
        while not self.stop_event.is_set():
            self._drain_commands()
            if self.driver is None:
                self._connect_step()
                continue
            self._settle_backlight()
            if self.driver is None:
                continue
            frame = self.mailbox.take(timeout=self._until_rest(0.5, self.settings()) if self.rest.active else 0.5)
            now = self.clock()
            if frame is None:
                if now - self.last_io > self.runtime.IDLE_PROBE_AFTER:
                    self._io("probe", self.driver.probe)
                else:
                    beat.progress()
                continue
            if not isinstance(frame, Image.Image):
                # Telemetry frame (DeepCool): sent as it is, no image conversion.
                if self._is_telemetry():
                    self._io("present", lambda f=frame: self.driver.present(f))
                    self._presented()
                continue
            if self._is_telemetry():
                continue                    # an image left over from before a profile change
            if now - self.last_full > self.runtime.FULL_REFRESH_EVERY:
                self.driver.invalidate()
                self.last_full = now
            if self.driver.capabilities.sensors and now - self.last_sensors > 5.0:
                self.last_sensors = now
                self._read_sensors()
                if self.driver is None:
                    continue                # the read failed and recovery closed it
            image = frames.to_native(frame, self.driver.native_size, self._orientation(self.settings()))
            self._io("present", lambda: self.driver.present(image))  # noqa: B023 - _io calls it at once
            self._presented()
        self._close_display()

    def _presented(self):
        if self.driver is not None and self.mailbox.taken == self.mailbox.generation:
            self.rest.delivered()

    def _read_sensors(self):
        values = self._io("sensors", self.driver.read_sensors)
        if values:
            self.sensors = {name: value for name, value in zip(self.driver.capabilities.sensors, values, strict=False)
                            if value is not None}

    def _drain_commands(self):
        while True:
            try:
                command, *args = self.commands.get_nowait()
            except queue.Empty:
                return
            if command in ("pattern", "calibrate", "touch_test"):
                self.rest.touch()
            if command == "pattern" and self._is_telemetry():
                continue                  # numeric coolers cannot show test images
            if command == "pattern":
                self.pattern = (args[0], self.clock() + (args[1] if len(args) > 1 else 10.0))
                self.wake_render.set()
                if self.driver is not None:
                    self.driver.invalidate()
            elif command == "clear_pattern":
                if self.pattern is not None:
                    self.pattern = (self.pattern[0], 0.0)
                self.wake_render.set()
            elif command in ("reconnect", "recover"):
                self.record("recovery_requested", health.SEVERITY_INFO, args[0], model=self._model_name())
                self.forget_picture = self.forget_picture or command == "reconnect"
                self._begin_recovery(args[0])
            elif self.driver is None:
                continue
            elif command == "brightness":
                self._backlight = None    # sent before the next frame
            elif command == "rest_test" and self._can_rest():
                self.rest.start_trial()
                self.wake_render.set()
            elif command == "rest_test_stop" and self.rest.trial:
                self.rest.touch()
            elif command == "leds":
                self._apply_leds(args[0])
            elif command == "invalidate":
                self.driver.invalidate()
            elif command == "calibrate" and hasattr(self.driver, "calibrate"):
                self._io("calibrate", self.driver.calibrate)
            elif command == "touch_test" and self.touch is not None:
                self.touch.start_test()
            elif command == "ba_story":
                theme = self.theme
                if theme is not None and hasattr(theme, "play_story"):
                    theme.play_story(args[0])
            elif command == "device_settings" and hasattr(self.driver, "apply_settings"):
                self._io("settings", lambda: self.driver.apply_settings(self.settings()))
            elif command == "quit_client" and hasattr(self.driver, "quit_client"):
                # The device closes its client and returns to its own menu (USB back to storage).
                self.record("client_quit", health.SEVERITY_INFO, "client closed on the device by request")
                self._io("quit_client", self.driver.quit_client)

    def _apply_leds(self, color):
        if self.driver is not None and self.driver.capabilities.leds and hasattr(self.driver, "set_leds"):
            self._io("leds", lambda: self.driver.set_leds(LED_RGB.get(color, (0, 0, 0))))

    def _io(self, op, func):
        beat = self.hb["transport"]
        beat.begin(op)
        try:
            result = func()
        except DisplayError as error:
            beat.end(False, str(error))
            self._handle_error(error, op)
            return None
        except Exception as error:  # noqa: BLE001 - unexpected driver bug: recover, don't die
            beat.end(False, repr(error))
            log.exception("[%s] unexpected error during %s", self.id, op)
            self._handle_error(DisplayError(PROTOCOL, f"unexpected {op} error", error), op)
            return None
        beat.end(True)
        self.last_io = self.clock()
        if self.link.state in (HEALTHY, DEGRADED):
            self._link_works(f"{op} succeeded")
        if isinstance(result, Transfer):
            self._account(result)
        return result

    def _upload_retry(self):
        """Seconds until the driver sends again a picture that failed, None when none waits."""
        driver = self.driver            # the transport thread may close it meanwhile
        return driver.retry_in() if hasattr(driver, "retry_in") else None

    def _link_works(self, reason):
        """The link is healthy, unless the display still waits for its picture."""
        waits = self._upload_retry() is not None
        self.link.to(DEGRADED if waits else HEALTHY, "the picture waits for its next upload" if waits else reason)
        if self.picture_waits and not waits:
            self.record("recovered", health.SEVERITY_INFO, "the picture was sent", model=self._model_name())
        self.picture_waits = waits

    def _account(self, transfer):
        if not transfer.bytes:
            self.stats["unchanged"] += 1
            return
        self.stats["frames_sent"] += 1
        self.stats["full_frames"] += int(transfer.full)
        self.stats["bytes_sent"] += transfer.bytes
        self.stats["last_transfer_wall"] = time.time()
        now = self.clock()
        self._sent_times.append(now)
        while self._sent_times and now - self._sent_times[0] > 5.0:
            self._sent_times.popleft()
        span = now - self._sent_times[0]
        self.stats["fps"] = (len(self._sent_times) - 1) / span if span > 0 else 0.0
        ms = transfer.duration * 1000
        self.stats["transfer_ms"] = ms if not self.stats["transfer_ms"] else self.stats["transfer_ms"] * 0.8 + ms * 0.2

    def _handle_error(self, error, op):
        beat = self.hb["transport"]
        if op == "brightness":
            self._backlight = None
        severity = health.SEVERITY_ERROR if error.kind in FATAL_KINDS else health.SEVERITY_WARNING
        self.record(f"transport_{error.kind}", severity, str(error), operation=op, model=self._model_name(),
                    attempts=beat.consecutive_errors, duration_ms=round(beat.last_duration * 1000, 1))
        if error.kind in FATAL_KINDS or beat.consecutive_errors >= 2:
            self._begin_recovery(f"{op}: {error.kind}")
        else:
            if self.link.state == HEALTHY:
                self.link.to(DEGRADED, f"{op}: {error.kind}")
            if self.driver:
                self.driver.invalidate()

    def _close_display(self):
        driver, self.driver = self.driver, None
        if driver is not None:
            if self.stop_event.is_set() and self.link.state in (HEALTHY, DEGRADED):
                settings = self.settings()
                try:
                    if self.rest.active:
                        driver.set_brightness(settings["brightness"])
                    if getattr(driver.capabilities, "output", "raster") != TELEMETRY:
                        orientation = self._orientation(settings)
                        driver.present(frames.to_native(stopped_frame(*frames.render_size(
                            driver.native_size, orientation)), driver.native_size, orientation))
                except Exception:  # noqa: BLE001 - best effort on shutdown
                    pass
            driver.close()
        if self.link.state != STOPPED and self.stop_event.is_set():
            try:
                self.link.to(STOPPED, "session stopped")
            except health.InvalidTransition:
                pass

    def _begin_recovery(self, reason):
        if self.link.state in (HEALTHY, DEGRADED):
            self.link.to(RECOVERING, reason)
        self.recovery_started = self.clock()
        driver, self.driver = self.driver, None
        self.mailbox.clear()
        if driver is not None:
            driver.close()
        self.next_attempt = 0.0

    def _wait_until(self, deadline):
        remaining = deadline - self.clock()
        if remaining > 0:
            self.stop_event.wait(min(0.5, remaining))
        self.hb["transport"].progress()

    def _connect_step(self):
        beat = self.hb["transport"]
        now = self.clock()
        if now < self.next_attempt:
            self._wait_until(self.next_attempt)
            return
        settings = self.settings()
        if not self.source.present():
            if self.link.state in (STARTING, RECOVERING):
                self.link.to(DISCONNECTED, "display not found")
                self.record("device_absent", health.SEVERITY_WARNING, "display not connected",
                            action="waiting for it")
            if self.link.state == DISCONNECTED:
                self.link.to(RETRYING, "polling for the display")
            self.next_attempt = now + self.runtime.ABSENT_POLL
            beat.progress()
            return
        if self.link.state in (STARTING, FAILED):
            self.link.to(RECOVERING, "display found")
        elif self.link.state == RETRYING:
            self.link.to(RECOVERING, "retrying connection")
        elif self.link.state == DISCONNECTED:
            self.link.to(RETRYING, "display found")
            self.link.to(RECOVERING, "connecting")
        driver = None
        beat.begin("open")
        try:
            driver = self.source.create(settings)
            if self.forget_picture and hasattr(driver, "forget_picture"):
                driver.forget_picture()
            self.forget_picture = False
            if hasattr(driver, "on_progress"):
                driver.on_progress = self._driver_progress
            info = driver.open()
            level = self._level(driver, settings)
            driver.set_brightness(level)
            driver.invalidate()
        except DisplayError as error:
            beat.end(False, str(error))
            if driver is not None:
                driver.close()
            self._connect_failed(error, driver)
            return
        except Exception as error:  # noqa: BLE001
            beat.end(False, repr(error))
            log.exception("[%s] unexpected error while opening the display", self.id)
            if driver is not None:
                driver.close()
            self._connect_failed(DisplayError(IO, "unexpected open error", error), driver)
            return
        beat.end(True)
        first = self.device_info is None
        self._backlight = backlight_step(driver, level)
        self.driver = driver
        self.device_info = info
        self.ctx.shape = getattr(driver.capabilities, "shape", "rect")
        self._setup_touch(driver)
        if hasattr(driver, "on_command"):
            driver.on_command = self._on_device_command
        if hasattr(driver, "on_wake"):
            driver.on_wake = self.wake_render.set
        self.last_io = self.last_full = self.clock()
        took = None if self.recovery_started is None else round(self.clock() - self.recovery_started, 2)
        self.link.to(HEALTHY, "display ready")
        self.picture_waits = False
        self._link_works("display ready")
        if not first or self.recovery_started is not None:
            self.recoveries += 1
            if not self.picture_waits:
                self.record("recovered", health.SEVERITY_INFO, "display communication restored",
                            model=info.model, attempts=self.failed_attempts + 1, recovery_s=took)
        else:
            log.info("[%s] display ready: %s %dx%d at %s", self.id, info.model, info.width, info.height,
                     info.location)
        self.failed_attempts = 0
        self.attention = None
        self.backoff.reset()
        self._connect_log = {"kind": None, "at": 0.0, "suppressed": 0}
        self.recovery_started = None
        if self._is_telemetry():
            # What the theme needs (fans for Kojiro...) must be sampled before the first
            # capture of the picture, or those values are left out of it.
            self.runtime.wake_collector_needs()
            sample_now = getattr(self.runtime.collector, "sample_optional_now", None)
            if sample_now is not None:
                sample_now()
        self._apply_leds(settings.get("led_color", "off"))
        if not self.intro_shown and getattr(driver.capabilities, "output", "raster") != TELEMETRY:
            self.intro_shown = True
            self._show_intro(settings)
        self.wake_render.set()

    def _media_summary(self, settings):
        """The playing track for a telemetry device that shows the Big Media Player."""
        from .media import selection
        try:
            state = self.ctx.media()
        except Exception:  # noqa: BLE001 - media is optional
            state = None
        snapshot = state.snapshot if state is not None and state.connected else None
        if not snapshot or not snapshot.get("players"):
            return {"present": False}
        manager = selection.ActivePlayerManager.from_settings(settings)
        player = next((p for p in snapshot["players"] if p["bus"] == snapshot.get("active")), None) or \
            selection.pick(snapshot, manager, time.monotonic())
        if player is None:
            return {"present": False}
        volume = snapshot.get("volume") or {}
        summary = {"present": True, "status": player.get("status"), "title": player.get("title", ""),
                   "artist": player.get("artist", ""), "album": player.get("album", ""),
                   "identity": player.get("identity", ""), "length_us": player.get("length_us"),
                   "position_us": player.get("position_us"), "position_mono": player.get("position_mono"),
                   "rate": player.get("rate", 1.0), "art": player.get("art"),
                   "volume": volume.get("percent"), "muted": volume.get("muted", False)}
        if settings.get("bmp_visualizer") == "spectrum":
            from .displays.smartmonitor import fields as sm_fields
            summary["bands"] = sm_fields.panel_bands(state.spectrum_bands())
        if settings.get("sm_bmp_track_refresh") and player.get("art"):
            art = state.art(player["art"])
            if art is not None:
                summary["art_image"] = art
        return summary

    def _driver_progress(self, _what=""):
        """Long driver operations (a theme flash) report each step: keep the watchdog
        from taking it for a hang, and stop when the session is stopping."""
        beat = self.hb["transport"]
        if beat.op_started is not None:
            beat.op_started = self.clock()
        beat.progress()
        return self.stop_event.is_set()

    def _show_intro(self, settings):
        size = self._render_size(settings)
        image = themes.intro_frame(size[0], size[1], settings)
        if image is not None and self.driver is not None:
            self._io("intro", lambda: self.driver.present(
                frames.to_native(image, self.driver.native_size, self._orientation(settings))))
            self.stop_event.wait(0.6)

    def _record_connect_failure(self, error):
        """One incident per kind of open failure, then a summary every CONNECT_LOG_EVERY
        seconds while the same failure repeats."""
        kind, now, state = f"connect_{error.kind}", self.clock(), self._connect_log
        if kind == state["kind"] and now - state["at"] < self.runtime.CONNECT_LOG_EVERY:
            state["suppressed"] += 1
            return
        repeated = state["suppressed"] if kind == state["kind"] else 0
        self.record(kind, health.SEVERITY_ERROR, str(error), operation="open", attempts=self.failed_attempts,
                    strategy="close + reopen + backoff", repeated_since_last=repeated or None)
        state.update(kind=kind, at=now, suppressed=0)

    def _connect_failed(self, error, driver):
        runtime = self.runtime
        now = self.clock()
        self.failed_attempts += 1
        if self.recovery_started is None:
            self.recovery_started = now
        if error.kind == NEEDS_REPLUG:
            # The firmware is stuck until its power is removed: say so once, keep the
            # process (a restart cannot help) and poll cheaply until it is replugged.
            if self.attention != "replug":
                self.attention = "replug"
                self.record("needs_replug", health.SEVERITY_CRITICAL, str(error),
                            action="unplug the display's USB cable and plug it in again")
            if self.link.state == RECOVERING:
                self.link.to(RETRYING, "waiting for the display to be plugged in again")
            self.next_attempt = now + runtime.REPLUG_POLL
            return
        self._record_connect_failure(error)
        if error.kind == NOT_FOUND and self.source.present():
            # Plugged in but nothing answers (the FOSTON with its client closed, a
            # panel still booting): back off. Polling every ABSENT_POLL here logged
            # an incident every 2 s for as long as the device stayed like that.
            if self.link.state == RECOVERING:
                self.link.to(RETRYING, "display present but not answering")
            self.next_attempt = now + self.backoff.next_delay()
            return
        if error.kind in (NOT_FOUND, GONE):
            # The device went away (or is re-enumerating): poll for it at the
            # absent cadence instead of backing off exponentially.
            if self.link.state == RECOVERING:
                self.link.to(DISCONNECTED, "display vanished")
            self.next_attempt = now + runtime.ABSENT_POLL
            return
        if self.link.state == RECOVERING:
            self.link.to(RETRYING, f"open failed: {error.kind}")
        if (self.failed_attempts == runtime.RESET_PORT_AFTER and isinstance(driver, AX206)
                and error.kind in (TIMEOUT, IO, PROTOCOL)):
            # Escalation: targeted USB reset of this display only (VID/PID and
            # bus/address checked); other USB devices are never touched.
            if self._reset_ax206(driver):
                self.record("usb_reset", health.SEVERITY_WARNING, "USB reset of the display device",
                            attempts=self.failed_attempts)
        if error.kind not in EXTERNAL_KINDS and self.failed_attempts >= runtime.MAX_FAILED_ATTEMPTS:
            self.link.to(FAILED, f"{self.failed_attempts} failed attempts")
            # systemd restarts the process only when every display has failed
            # (Runtime._supervise); with another display still working this one
            # just retries every 60 s, and the incident must say so.
            others = [s for s in runtime.sessions.values() if s is not self]
            if not runtime.service:
                action = "slow retry"
            elif all(s.link.state == FAILED for s in others):
                action = "process restart by systemd"
            else:
                action = "retry every 60 s; the other displays keep running"
            self.record("recovery_failed", health.SEVERITY_CRITICAL, "display present but not responding",
                        attempts=self.failed_attempts, action=action)
            self.next_attempt = now + 60.0
            return
        delay = self.backoff.next_delay()
        if error.kind in EXTERNAL_KINDS:
            delay = max(delay, 10.0)
        self.next_attempt = now + delay

    @staticmethod
    def _reset_ax206(driver):
        try:
            match = {} if driver.bus is None else {
                "custom_match": lambda d: (d.bus, d.address) == (driver.bus, driver.address)}
            driver.dev = driver._usb.core.find(idVendor=driver.VID, idProduct=driver.PID, **match)
            return driver.reset_port()
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------ status
    def status(self):
        settings = self.settings()
        now = self.clock()
        info = self.device_info
        last_wall = self.stats["last_transfer_wall"]
        driver = self.driver
        return {
            "id": self.id,
            "name": self.name(),
            "enabled": settings.get("enabled", True),
            "state": self.link.state,
            "state_since_s": round(now - self.link.since, 1),
            "connected": driver is not None,
            "source": self.source.describe(),
            "device": None if not info else {"driver": info.driver, "model": info.model, "width": info.width,
                                             "height": info.height, "location": info.location,
                                             "details": {k: v for k, v in info.details.items()
                                                         if isinstance(v, (str, int, float, bool, type(None)))}},
            "capabilities": driver.capabilities.as_dict() if driver is not None else None,
            "settings": {key: settings.get(key) for key in ("theme", "orientation", "brightness",
                                                            "performance_profile", "profile", "led_color")},
            "pipeline": {name: beat.snapshot() for name, beat in self.hb.items()},
            "stats": dict(self.stats, frames_dropped=self.mailbox.dropped,
                          last_transfer_age_s=None if last_wall is None else round(time.time() - last_wall, 1),
                          target_fps=round(self._content_fps(), 1)),
            "recoveries": self.recoveries,
            "failed_attempts": self.failed_attempts,
            "attention": self.attention,
            "upload_retry_s": self._upload_retry(),
            "sensors": dict(self.sensors),
            "pattern": self.pattern[0] if self.pattern else None,
            "rest": self._rest_status(settings),
            "touch": None if self.touch is None else {"events": self.touch.events, "page": self.touch.page,
                                                      "overrides": sorted(self.touch.overrides.values)},
            "metrics": self.last_metrics,
            "incidents": [entry for entry in self.runtime.incidents.recent(60)
                          if entry.get("display") == self.id][-15:],
        }


def _telemetry_needs(settings):
    """Optional data a theme drawn by a telemetry device's driver needs (Kojiro widgets,
    the Standard theme's process list snapshot)."""
    processes = {"fans": False, "disks": set(), "processes": True, "sensors": False, "addrs": False}
    if settings.get("theme") == "standard":
        from .displays.smartmonitor.layout import process_minutes
        return processes if process_minutes(settings) else None
    if settings.get("theme") in ("gkrellm", "old_computer"):
        return processes          # their process count is a live value
    if settings.get("theme") != "kojiro":
        return None
    try:
        from .kojiro import data as kojiro_data, model as kojiro_model
        config = settings.get("kojiro")
        if not isinstance(config, dict) or "layouts" not in config:
            config, _problems = kojiro_model.validate(config)
        portrait = str(settings.get("orientation", "")).startswith("vertical")
        widgets, _ref = kojiro_model.layout_for(config, portrait)
        landscape, _ref = kojiro_model.layout_for(config, False)
        return kojiro_data.needs(list(widgets) + list(landscape))
    except Exception:  # noqa: BLE001 - a broken layout only loses optional data
        log.debug("Kojiro needs of a telemetry display could not be computed", exc_info=True)
        return None


# ---------------------------------------------------------------- runtime

class Runtime:
    PROGRESS_TIMEOUT = {"telemetry": 20.0, "render": 30.0, "transport": 30.0}
    OP_TIMEOUT = {"telemetry": 20.0, "render": 20.0, "transport": 30.0}
    FULL_REFRESH_EVERY = 300.0     # heal panel-side corruption the diff cannot see
    IDLE_PROBE_AFTER = 15.0        # liveness check when a static theme sends nothing
    ABSENT_POLL = 2.0
    DISCOVERY_EVERY = 2.0          # sysfs scan for hot-plugged panels, where udev does not announce them
    DISCOVERY_FALLBACK = 10.0      # and where it does
    SESSION_LINGER = 45.0          # forget a session whose device has been gone this long
    MAX_FAILED_ATTEMPTS = 8
    CONNECT_LOG_EVERY = 600.0      # the same open failure again: one summary per 10 min
    REPLUG_POLL = 3.0              # a display waiting to be replugged: cheap (no I/O until it is)
    RESET_PORT_AFTER = 4
    SELF_EXIT_AFTER_STALL = 90.0   # when systemd's watchdog is not configured
    STATUS_EVERY = 2.0
    SUPERVISE_EVERY = 1.0

    def __init__(self, store, notifier=None, simulate=None, service=False,
                 status_file=None, state_directory=None, clock=time.monotonic, scan=None, android=None):
        self.store = store
        self.notifier = notifier
        if simulate is not None and not isinstance(simulate, (list, tuple)):
            simulate = [simulate]
        self.simulate = simulate
        self.service = service
        self.clock = clock
        self.scan = scan or discovery.scan_usb
        self.status_file = status_file or status_path()
        self.spool_dir = os.path.join(os.path.dirname(self.status_file), "commands")
        self.state_directory = state_directory or state_dir()
        self.started = clock()
        self.hb = {"telemetry": health.Heartbeat("telemetry", clock)}
        self.idle_link = health.LinkStateMachine(clock, lambda *_: self._notify_status())
        try:
            os.makedirs(self.state_directory, exist_ok=True)
        except OSError:
            pass
        self.incidents = health.IncidentLog(os.path.join(self.state_directory, "incidents.jsonl")
                                            if os.path.isdir(self.state_directory) else None, logger=log)
        self.stop_event = threading.Event()
        self.backoff = health.Backoff(base=1.0, cap=30.0)
        self.collector = telemetry.Collector(self.hb["telemetry"])
        self.sessions = {}              # display id -> DisplaySession (insertion order = primary first)
        self._leaving = []              # removed sessions whose threads still run
        self.usb_devices = []           # latest scan, shared with the Android accessory watcher
        self.candidates = {}            # display id -> discovery.Candidate (latest scan)
        self.pending = []               # candidates that need a manual family choice
        self.disabled = []              # candidates switched off in the settings
        self.last_seen = {}
        self.exit_code = 0
        self.stalled_since = None
        self.stall_reported = False
        self._last_discovery = -1e9
        self._last_status_text = None
        self._proc = None
        self._removed_recoveries = 0
        self.media_hub = None          # started when a display shows the media or may rest
        self._media_lock = threading.Lock()   # sessions ask from their own threads: start it once
        # Android phones and tablets (bsmd/displays/android). The hub listens on the
        # network only when "android_network" is on; tests pass their own hub.
        if android is None and simulate is None:
            from .displays.android.hub import AndroidHub
            android = AndroidHub(self.state_directory, on_link=self._android_link_ready, clock=clock)
        elif android is not None and android.on_link is None:
            android.on_link = self._android_link_ready
        self.android = android
        # Writing to an eventfd takes no lock, so a signal handler may do it.
        self._wake_fd = os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)
        weakref.finalize(self, os.close, self._wake_fd)
        self._signals = collections.deque()
        self._udev = None               # socket of udev's announcements, once running

    # ------------------------------------------------------------ compatibility
    @property
    def primary(self):
        return next(iter(self.sessions.values()), None)

    @property
    def link(self):
        primary = self.primary
        return primary.link if primary else self.idle_link

    @property
    def driver(self):
        primary = self.primary
        return primary.driver if primary else None

    @property
    def device_info(self):
        primary = self.primary
        return primary.device_info if primary else None

    @property
    def recoveries(self):
        return self._removed_recoveries + sum(s.recoveries for s in list(self.sessions.values()))

    @property
    def theme(self):
        primary = self.primary
        return primary.theme if primary else None

    # ------------------------------------------------------------ helpers
    def _settings(self):
        return self.store.get()

    def overall_state(self):
        sessions = list(self.sessions.values())
        if not sessions:
            return self.idle_link.state
        states = [s.link.state for s in sessions]
        if all(state == HEALTHY for state in states):
            return HEALTHY
        if any(state in (HEALTHY, DEGRADED) for state in states):
            return DEGRADED
        return states[0]

    def _status_text(self):
        sessions = [s for s in list(self.sessions.values()) if s.device_info and s.driver]
        state = self.overall_state()
        if state in (HEALTHY, DEGRADED) and len(sessions) == 1:
            session = sessions[0]
            info = session.device_info
            return (f"{state}: {info.model} {info.width}x{info.height}, "
                    f"theme {session.settings().get('theme')}, {session.stats['fps']:.1f} fps")
        if state in (HEALTHY, DEGRADED) and sessions:
            names = ", ".join(f"{s.device_info.model} {s.device_info.width}x{s.device_info.height}"
                              for s in sessions)
            return f"{state}: {len(sessions)} displays ({names})"
        if state in (DISCONNECTED, RETRYING):
            return f"{state}: waiting for a supported display"
        return state

    def _notify_status(self):
        if self.notifier:
            text = self._status_text()
            if text != self._last_status_text:
                self._last_status_text = text
                self.notifier.status(text)

    def request(self, command, *args, display=None):
        """Queue a command for one display (``display``) or all of them."""
        if command == "reload":
            self.store.refresh(force=True)
            self._apply_settings(set(self._settings()))
            return
        for session in list(self.sessions.values()):
            if display in (None, "*", session.id):
                session.request(command, *args)

    def profile_for(self, candidate):
        """Family to drive ``candidate`` with, or None (needs a manual choice)."""
        settings = self._settings()
        entry = settings_mod.merged(settings, candidate.id)
        override = entry.get("profile", "auto")
        if override != "auto":
            return discovery.choose_profile(candidate, override)
        model = settings.get("model", "auto")
        if model != "auto":
            wanted = registry.get(model)
            return wanted if any(m.profile.id == wanted.id for m in candidate.matches) else None
        return candidate.auto_profile()

    def _start_media_hub(self):
        with self._media_lock:
            # Another thread may have started it meanwhile, or the shutdown begun.
            if self.media_hub is None and not self.stop_event.is_set():
                self._start_media_hub_locked()

    def _start_media_hub_locked(self):
        from .media.hub import MediaHub
        from .media.ipc import SOCKET_NAME
        path = os.path.join(os.path.dirname(self.status_file), SOCKET_NAME)
        self.media_hub = MediaHub(path, on_change=self._wake_media_sessions, on_presence=self._settle_rests,
                                  clock=self.clock)
        if self.media_hub.start():
            log.info("media socket listening at %s", path)
        else:
            self.incidents.record("media_socket", health.SEVERITY_WARNING,
                                  f"media socket unavailable: {self.media_hub.server.error}",
                                  action="Big Media Player shows its idle screen; no screen rest")

    def _wake_media_sessions(self):
        for session in list(self.sessions.values()):
            if session.theme is not None and session.theme.info.id == "big_media_player":
                session.wake_render.set()

    def _settle_rests(self):
        """The person came back, or stopped using the computer: every display follows at once."""
        for session in list(self.sessions.values()):
            session.settle_rest(session.settings())

    def idle_since(self):
        """Moment of the last use of the computer; None while it is used or when nobody tells."""
        return self.media_hub.idle_since() if self.media_hub is not None else None

    def playing(self):
        if self.media_hub is None:
            return False
        return any(player["status"] == "Playing" for player in self.media_hub.view().players)

    def media_command(self, action, value=0.0):
        """A Big Media Player control touched on a panel: forwarded to the media
        agent of the active session (MPRIS there). False when nobody can do it."""
        hub = self.media_hub
        if hub is None or not hasattr(hub, "command"):
            return False
        return hub.command(action, value)

    def wake_collector_needs(self):
        sessions = [s for s in list(self.sessions.values()) if s.theme is not None]
        ids = {s.theme.info.id for s in sessions}
        # Telemetry devices (SmartMonitor) have no theme object, and need the socket too.
        if self.media_hub is None and any(
                (s.theme is not None or getattr(s, "_is_telemetry", lambda: False)())
                and settings_mod.needs_agent(s.settings()) for s in list(self.sessions.values())):
            self._start_media_hub()
        needs = [s.theme.needs for s in sessions if isinstance(getattr(s.theme, "needs", None), dict)]
        # Telemetry devices (SmartMonitor) have no theme object: the theme is drawn by the
        # driver's capture, which needs the same optional data (fans, disks, processes...).
        for session in list(self.sessions.values()):
            if session.theme is None and getattr(session, "_is_telemetry", lambda: False)():
                wanted = _telemetry_needs(session.settings())
                if wanted is not None:
                    needs.append(wanted)
        collector = self.collector
        collector.active = bool(self.sessions)
        collector.want_processes = bool(ids & {"standard", "gkrellm", "old_computer"}) or any(
            n["processes"] for n in needs)
        collector.want_sensors = "gkrellm" in ids or any(n["sensors"] for n in needs)
        collector.want_fans = any(n["fans"] for n in needs)
        collector.want_disks = set().union(*(n["disks"] for n in needs)) if needs else set()
        collector.want_addrs = any(n["addrs"] for n in needs)
        # The fastest profile among the panels decides (each panel may override it).
        collector.interval = min((TELEMETRY_INTERVAL.get(s.settings().get("performance_profile"),
                                                         TELEMETRY_INTERVAL["auto"]) for s in sessions),
                                 default=telemetry.Collector.INTERVAL)

    # ------------------------------------------------------------ lifecycle
    def install_signal_handlers(self):
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1, signal.SIGHUP):
            signal.signal(signum, self._on_signal)

    def _on_signal(self, signum, _frame):
        # The interrupted code may hold any of the locks the work needs: the supervisor does it.
        self._signals.append(signum)
        self._wake()

    def _handle_signals(self):
        while self._signals:
            signum = self._signals.popleft()
            if signum == signal.SIGHUP:
                self.request("reload")
            elif signum == signal.SIGUSR1:
                self.request("recover", "SIGUSR1 (user request)")
            else:
                self.stop()

    def _wake(self):
        """End the supervisor's pause now (from any thread or a signal handler)."""
        os.eventfd_write(self._wake_fd, 1)

    def _pause(self):
        """Wait for the next supervision, a wake-up or a USB device coming or going."""
        deadline = time.monotonic() + self.SUPERVISE_EVERY
        sources = [self._wake_fd] if self._udev is None else [self._wake_fd, self._udev]
        while True:
            ready = select.select(sources, [], [], max(0.0, deadline - time.monotonic()))[0]
            if self._wake_fd in ready:
                os.eventfd_read(self._wake_fd)
                return
            if not ready:
                return
            try:
                if not discovery.usb_changed(self._udev):
                    continue
                # One plug is a burst of events (device, interfaces, ports): scan after it.
                self.stop_event.wait(0.2)
                discovery.usb_changed(self._udev)
            except OSError as error:
                log.warning("udev announcements ended (%s): scanning every %.0f s", error, self.DISCOVERY_EVERY)
                self._udev.close()
                self._udev = None
            self._last_discovery = -1e9
            return

    def stop(self):
        self.stop_event.set()
        self._wake()
        for session in list(self.sessions.values()):
            session.stop()

    def start_threads(self):
        try:
            os.makedirs(self.spool_dir, mode=0o700, exist_ok=True)
        except OSError:
            pass
        self.collector.start()
        if self.simulate:
            for index, panel in enumerate(self.simulate):
                self._add_session("simulated" if index == 0 else f"simulated-{index}", SimulatedSource(panel))

    def _add_session(self, display_id, source):
        if any(session.id == display_id for session in self._leaving):
            return None                 # its old thread still holds the device: next scan
        session = DisplaySession(self, display_id, source)
        self.sessions[display_id] = session
        session.start()
        log.info("[%s] display session started", display_id)
        return session

    def _remove_session(self, display_id, reason):
        session = self.sessions.pop(display_id, None)
        if session is None:
            return
        self._removed_recoveries += session.recoveries
        session.stop()
        self._leaving.append(session)
        self.incidents.record("display_removed", health.SEVERITY_INFO, reason, display=display_id)
        self.wake_collector_needs()

    def run(self):
        """Blocking supervisor loop. Returns the process exit code."""
        self.start_threads()
        if self.simulate is None and self.scan is discovery.scan_usb:
            self._udev = discovery.udev_events()
        if self.notifier:
            self.notifier.ready(self._status_text())
        last_status = -1e9
        while not self.stop_event.is_set():
            self._supervise()
            now = self.clock()
            if now - last_status >= self.STATUS_EVERY:
                last_status = now
                self.write_status()
            self._handle_signals()
            if not self.stop_event.is_set():
                self._pause()
            self._handle_signals()
        self._shutdown()
        return self.exit_code

    def _shutdown(self):
        if self.notifier:
            self.notifier.stopping()
        if self._udev is not None:
            self._udev.close()
        self.collector.stop()
        if self.android is not None:
            self.android.stop()
        with self._media_lock:
            if self.media_hub is not None:
                self.media_hub.stop()
        sessions = list(self.sessions.values())
        for session in sessions:
            session.stop()
            session.mailbox.clear()
        for session in sessions:
            session.join(timeout=4.0)
        if self.idle_link.state != STOPPED:
            try:
                self.idle_link.to(STOPPED, "shutdown")
            except health.InvalidTransition:
                pass
        self.write_status()

    # ------------------------------------------------------------ discovery
    def discover(self):
        devices = self.usb_devices = self.scan()
        assigned = {display_id for display_id, entry in (self._settings().get("displays") or {}).items()
                    if entry.get("profile", "auto") != "auto"}
        found = discovery.discover(devices, assigned)
        now = self.clock()
        self.last_seen.update(dict.fromkeys(self.candidates, now))      # there until this scan
        self.candidates = {candidate.id: candidate for candidate in found}
        settings = self._settings()
        pending, disabled = [], []
        for candidate in found:
            self.last_seen[candidate.id] = now
            entry = settings_mod.merged(settings, candidate.id)
            if not entry.get("enabled", True):
                if candidate.id in self.sessions:
                    self._remove_session(candidate.id, "display disabled in the settings")
                disabled.append(candidate)
                continue
            if self.profile_for(candidate) is None:
                pending.append(candidate)
                continue
            if candidate.id not in self.sessions:
                self._add_session(candidate.id, UsbSource(self, candidate.id))
        self.pending, self.disabled = pending, disabled
        for display_id in list(self.sessions):
            if display_id.startswith("android-"):
                continue                  # managed by _supervise_android
            if (display_id not in self.candidates
                    and now - self.last_seen.get(display_id, now) > self.SESSION_LINGER):
                self._remove_session(display_id, "display unplugged")
        if not self.sessions:
            if self.idle_link.state == STARTING:
                self.idle_link.to(DISCONNECTED, "no supported display connected")
                self.incidents.record("device_absent", health.SEVERITY_WARNING,
                                      "no supported display connected", action="waiting for it")
            if self.idle_link.state == DISCONNECTED:
                self.idle_link.to(RETRYING, "polling for displays")

    # ------------------------------------------------------------ android
    def _android_link_ready(self, _device_id):
        """A phone finished its handshake (hub thread): add its session soon."""
        self._wake()

    def _supervise_android(self):
        hub = self.android
        settings = self._settings()
        if not hub.ready and not getattr(self, "_android_prepared", False):
            self._android_prepared = True     # identity and paired list (shown in the window)
            hub.prepare()
        # Network on: every interface (TLS, paired devices only). Network off but USB
        # on: loopback only, for phones tunnelled over USB debugging (adb reverse).
        host = "0.0.0.0" if settings.get("android_network") else \
            ("127.0.0.1" if settings.get("android_usb", True) else None)
        if host is not None:
            port = int(settings.get("android_port", 7717))
            if (hub.port, hub.host) != (port, host) and not hub.listen(port, host) and \
                    getattr(self, "_android_error", None) != hub.error:
                self.incidents.record("android_listen", health.SEVERITY_WARNING, hub.error or "cannot listen",
                                      action="Android phones cannot connect over the network")
            self._android_error = hub.error
        elif hub.listener is not None:
            hub.stop_listening()
        aoa = getattr(hub, "aoa", None)
        if aoa is not None:
            aoa.step(settings, self.usb_devices)
        now = self.clock()
        from .displays.android.protocol import display_id
        for device_id in hub.devices():
            display = display_id(device_id)
            self.last_seen[display] = now
            entry = settings_mod.merged(settings, display)
            if not entry.get("enabled", True):
                if display in self.sessions:
                    self._remove_session(display, "display disabled in the settings")
                hub.disconnect(device_id, "disabled")
                continue
            if display not in self.sessions:
                self._add_session(display, AndroidSource(self, device_id))
        for display in [d for d in self.sessions if d.startswith("android-")]:
            session = self.sessions[display]
            if (session.driver is None and not session.source.present()
                    and now - self.last_seen.get(display, now) > self.SESSION_LINGER):
                self._remove_session(display, "phone disconnected")

    # ------------------------------------------------------------ supervisor
    def _supervise(self):
        changed = self.store.refresh()
        if changed:
            self._apply_settings(changed)
        now = self.clock()
        leaving = [session for session in self._leaving if not session.ended()]
        if len(leaving) != len(self._leaving):
            self._last_discovery = -1e9     # its device may be back
        self._leaving = leaving
        every = self.DISCOVERY_EVERY if self._udev is None else self.DISCOVERY_FALLBACK
        if self.simulate is None and now - self._last_discovery >= every:
            self._last_discovery = now
            try:
                self.discover()
            except Exception as error:  # noqa: BLE001 - never let discovery stop the supervisor
                log.exception("discovery failed")
                self.incidents.record("discovery_error", health.SEVERITY_WARNING, repr(error))
        if self.android is not None:
            try:
                self._supervise_android()
            except Exception as error:  # noqa: BLE001 - never let Android stop the supervisor
                log.exception("android supervision failed")
                self.incidents.record("android_error", health.SEVERITY_WARNING, repr(error))
        self._read_spool()
        self.wake_collector_needs()       # Kojiro widgets can change what must be sampled
        reasons = []
        beat = self.hb["telemetry"]
        reason = beat.stalled(self.PROGRESS_TIMEOUT["telemetry"], self.OP_TIMEOUT["telemetry"])
        if reason:
            reasons.append(reason)
        for session in list(self.sessions.values()) + self._leaving:
            reasons += session.stalled_reasons()
        if not reasons:
            if self.stall_reported:
                self.incidents.record("pipeline_resumed", health.SEVERITY_INFO, "pipeline progressing again")
            self.stalled_since = None
            self.stall_reported = False
            if self.notifier:
                self.notifier.watchdog()
        else:
            if self.stalled_since is None:
                self.stalled_since = now
            if not self.stall_reported:
                self.stall_reported = True
                self.incidents.record("pipeline_stalled", health.SEVERITY_CRITICAL,
                                      "; ".join(reasons), action="watchdog pings suspended")
            no_watchdog = not (self.notifier and self.notifier.watchdog_usec)
            if self.service and no_watchdog and now - self.stalled_since > self.SELF_EXIT_AFTER_STALL:
                log.critical("pipeline stalled for %.0fs without systemd watchdog; exiting",
                             now - self.stalled_since)
                self.write_status()
                os._exit(4)
        sessions = list(self.sessions.values())
        if self.service and sessions and all(s.link.state == FAILED for s in sessions):
            # Every panel is present but unresponsive: a fresh process (and a
            # fresh libusb/serial state) is the next escalation step.
            self.exit_code = 3
            self.stop()
        self._notify_status()

    def _apply_settings(self, changed):
        settings = self._settings()
        log.info("settings changed: %s", ", ".join(sorted(changed)))
        for problem in self.store.problems:
            self.incidents.record("settings_invalid", health.SEVERITY_WARNING, problem)
        if "language" in changed:
            i18n.set_language(settings.get("language"))
        if self.simulate is None and changed & {"displays", "model"}:
            self._last_discovery = -1e9     # re-evaluate enabled displays and families now
        for session in list(self.sessions.values()):
            session.apply_settings()

    def _read_spool(self):
        """Per-display commands dropped by the GUI (through bsm-helper for the service)."""
        try:
            # A dot file is a command still being written: it gets its name when complete.
            names = sorted(name for name in os.listdir(self.spool_dir) if not name.startswith("."))[:MAX_SPOOL_FILES]
        except OSError:
            return
        for name in names:
            path = os.path.join(self.spool_dir, name)
            try:
                if not name.endswith(".json") or os.path.getsize(path) > 4096:
                    raise ValueError("ignored")
                with open(path, encoding="utf-8") as handle:
                    command = settings_mod.parse_json(handle.read())
            except (OSError, ValueError):
                command = None
            try:
                os.unlink(path)
            except OSError:
                pass
            if isinstance(command, dict):
                try:
                    self._spool_command(command)
                except Exception as error:  # noqa: BLE001 - one bad command must not end the supervisor
                    log.exception("spool command failed")
                    self.incidents.record("command_error", health.SEVERITY_WARNING, repr(error))

    def _spool_command(self, command):
        command = settings_mod.validate_command(command)
        if command is None:
            return
        action, display = command["action"], command["display"]
        if action == "reconnect":
            self.request("reconnect", "requested from the configuration window", display=display)
        elif action == "identify":
            self.request("pattern", "identify", 8.0, display=display)
        elif action == "clear_pattern":
            self.request("clear_pattern", display=display)
        elif action in ("calibrate", "touch_test", "quit_client", "rest_test", "rest_test_stop"):
            self.request(action, display=display)
        elif action.startswith("android_"):
            hub = self.android
            if hub is None:
                return
            if action == "android_pair_open":
                hub.open_pairing(command["ticket"], command["secret"], command["seconds"])
            elif action == "android_pair_close":
                hub.close_pairing()
            elif action in ("android_approve", "android_deny"):
                hub.decide(command["request"], action == "android_approve")
            elif action == "android_revoke":
                hub.revoke(display)
                if display in self.sessions:
                    self._remove_session(display, "pairing removed")
            self.write_status()
        else:
            self.request("pattern", command["pattern"], float(command["seconds"]), display=display)

    # ------------------------------------------------------------ status
    def _switched_off(self, settings, android):
        """What the trays call the displays nobody drives because the settings say so."""
        shown = []
        for candidate in self.disabled:
            profile = self.profile_for(candidate)
            shown.append((candidate.id, profile.name if profile else candidate.device.product,
                          profile.id if profile else ""))
        shown += [(phone["display_id"], phone["name"], "android") for phone in (android or {}).get("paired", ())
                  if not settings_mod.merged(settings, phone["display_id"]).get("enabled", True)]
        return [{"id": display_id, "name": settings_mod.merged(settings, display_id).get("name") or name,
                 "source": {"profile": profile}} for display_id, name, profile in shown]

    def status(self):
        if self._proc is None:
            import psutil
            self._proc = psutil.Process()
            self._proc.cpu_percent(None)
        with self._proc.oneshot():
            cpu = self._proc.cpu_percent(None)
            rss = self._proc.memory_info().rss / 1048576
            threads = self._proc.num_threads()
        settings = self._settings()
        now = self.clock()
        sessions = list(self.sessions.values())
        displays = [session.status() for session in sessions]
        primary = displays[0] if displays else None
        link = self.link
        android = self.android.status() if self.android is not None else None
        return {
            "version": __version__,
            "pid": os.getpid(),
            "service": self.service,
            "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
            "uptime_s": round(now - self.started, 1),
            "state": self.overall_state(),
            "state_since_s": round(now - link.since, 1),
            "connected": any(s.driver is not None for s in sessions),
            # Top-level device/stats/pipeline describe the first display (3.x/4.0 readers).
            "device": primary["device"] if primary else None,
            "settings": {key: settings.get(key) for key in
                         ("theme", "orientation", "brightness", "model", "performance_profile")},
            "settings_problems": list(self.store.problems),
            "pipeline": dict({"telemetry": self.hb["telemetry"].snapshot()},
                             **(primary["pipeline"] if primary else {})),
            "stats": primary["stats"] if primary else {},
            "recoveries": self.recoveries,
            "upload_retry_s": next((d["upload_retry_s"] for d in displays if d["upload_retry_s"] is not None), None),
            "displays": displays,
            "pending": [dict(candidate.describe(), reason="needs a manual family choice")
                        for candidate in self.pending],
            "disabled": self._switched_off(settings, android),
            "sensor_errors": dict(self.collector.sensor_errors),
            "process": {"cpu_percent": round(cpu, 1), "rss_mb": round(rss, 1), "threads": threads},
            "watchdog": bool(self.notifier and self.notifier.watchdog_usec),
            "stalled": self.stall_reported,
            "incidents": self.incidents.recent(30),
            "sound_events": next((list(s.theme.sound_events) for s in sessions
                                  if getattr(s.theme, "sound_events", None)), []),
            "media": self.media_hub.status() if self.media_hub is not None else None,
            "presence": self.media_hub.presence_status() if self.media_hub is not None else None,
            "android": android,
        }

    def write_status(self):
        try:
            atomic_write_json(self.status_file, self.status())
        except OSError as error:
            log.debug("cannot write status file: %s", error)


def stopped_frame(width, height):
    image = Image.new("RGB", (width, height), (16, 18, 24))
    draw = ImageDraw.Draw(image)
    font = themes.ui_font(max(12, height // 14), bold=True)
    small = themes.ui_font(max(10, height // 22))
    title = "Big Screen Monitor"
    note = i18n._("Monitoring stopped")
    for text, font_, y, color in ((title, font, height // 2 - height // 10, (235, 240, 255)),
                                  (note, small, height // 2 + height // 40, (150, 160, 185))):
        width_ = draw.textlength(text, font=font_)
        draw.text(((width - width_) / 2, y), text, font=font_, fill=color)
    return image


def spool_command(command, status_file=None):
    """Drop a per-display command where a runtime started by this user reads it."""
    directory = os.path.join(os.path.dirname(status_file or status_path()), "commands")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    name = f"{time.time_ns()}-{os.getpid()}.json"
    atomic_write_json(os.path.join(directory, name), command, mode=0o600)
    return name
