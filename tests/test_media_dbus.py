"""MPRIS client against real D-Bus traffic on a private bus.

A private ``dbus-daemon`` is started for the module, so the user's session is
never touched. The players are :mod:`tests.mpris_fake` servers (real D-Bus
objects); the code under test is the production client, core and IPC.
Skipped when PyGObject or dbus-daemon are missing (minimal CI images).
"""

import os
import shutil
import signal
import subprocess
import sys
import threading
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

if not shutil.which("dbus-daemon"):
    pytest.skip("dbus-daemon not installed", allow_module_level=True)

from bsmd import runtime, settings, themes  # noqa: E402
from bsmd.media import agent, artwork, hub, ipc, model, mpris, volume  # noqa: E402
from mpris_fake import FakePlayer  # noqa: E402
from test_media import png_bytes  # noqa: E402


@pytest.fixture(scope="module")
def bus_address():
    proc = subprocess.Popen(["dbus-daemon", "--session", "--print-address", "--nofork", "--nopidfile"],
                            stdout=subprocess.PIPE, text=True)
    address = proc.stdout.readline().strip()
    yield address
    proc.terminate()
    proc.wait(timeout=5)
    proc.stdout.close()


def connect(address):
    return Gio.DBusConnection.new_for_address_sync(
        address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None, None)


def spin(condition, timeout=3.0):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if condition():
            return True
        time.sleep(0.01)
    return condition()


@pytest.fixture
def watcher(bus_address):
    events = []
    w = mpris.MprisWatcher(connect(bus_address), lambda bus, areas: events.append((bus, areas)))
    w.start()
    yield w, events
    w.stop()


@pytest.fixture
def player_conn(bus_address):
    return connect(bus_address)


def test_detects_player_and_reads_metadata(watcher, player_conn):
    w, _events = watcher
    fake = FakePlayer(player_conn, "fakeone", identity="Fake One")
    try:
        assert spin(lambda: w.players.get(fake.name) is not None and w.players[fake.name].ready)
        player = w.players[fake.name]
        assert player.identity == "Fake One"
        assert player.meta["title"] == "First Light"
        assert player.meta["artist"] == "Test Band"
        assert player.meta["length_us"] == 180_000_000
        assert player.can["next"] and player.can["seek"]
    finally:
        fake.close()


def test_signals_update_status_track_and_seek(watcher, player_conn):
    w, _events = watcher
    fake = FakePlayer(player_conn, "faketwo")
    try:
        assert spin(lambda: fake.name in w.players and w.players[fake.name].ready)
        fake.set_status("Playing")
        assert spin(lambda: w.players[fake.name].status == "Playing")
        assert w.players[fake.name].playing_since is not None
        fake.set_track(1)
        assert spin(lambda: w.players[fake.name].meta["title"] == "Second Wind")
        assert w.players[fake.name].meta["artist"] == "Test Band, Guest"
        fake.seek_to(90_000_000)
        assert spin(lambda: abs((w.players[fake.name].position_us or 0) - 90_000_000) < 1_000_000)
        fake.set_status("Paused")
        assert spin(lambda: w.players[fake.name].status == "Paused")
        frozen = w.players[fake.name].position_now()
        time.sleep(0.2)
        assert w.players[fake.name].position_now() == frozen      # paused: the bar stops
    finally:
        fake.close()


def test_commands_respect_capabilities(watcher, player_conn):
    w, _events = watcher
    fake = FakePlayer(player_conn, "fakethree", can_next=False)
    try:
        assert spin(lambda: fake.name in w.players and w.players[fake.name].ready)
        replies = []
        w.command(fake.name, "play_pause", lambda ok, msg: replies.append((ok, msg)))
        assert spin(lambda: fake.props["PlaybackStatus"] == "Playing")
        assert spin(lambda: replies and replies[0][0])
        replies.clear()
        assert w.command(fake.name, "next", lambda ok, msg: replies.append((ok, msg))) is False
        assert replies == [(False, "not supported by this player")]
        assert not any(call[0] == "Next" for call in fake.calls)       # refused locally, never sent
        w.set_property(fake.name, "Shuffle", GLib.Variant("b", True))
        assert spin(lambda: fake.props["Shuffle"] is True)
        assert spin(lambda: w.players[fake.name].shuffle is True)
        w.seek_to(fake.name, 30_000_000)
        assert spin(lambda: fake.props["Position"] == 30_000_000)
        assert ("SetPosition", ("/test/track/0", 30_000_000)) in fake.calls
    finally:
        fake.close()


@pytest.mark.parametrize("signalled", [True, False])
def test_player_slow_to_answer_is_read_later(bus_address, monkeypatch, signalled):
    monkeypatch.setattr(mpris, "RESYNC", 30.0 if signalled else 1.0)
    conn, changes = connect(bus_address), []
    w = mpris.MprisWatcher(connect(bus_address), lambda bus, areas: changes.append((bus, areas)))
    w.start()
    name = "org.mpris.MediaPlayer2.starting"
    owner = Gio.bus_own_name_on_connection(conn, name, Gio.BusNameOwnerFlags.NONE, None, None)
    try:
        assert spin(lambda: name in w.players and w.players[name].errors >= 2)      # it has no objects yet
        assert not w.players[name].ready
        fake = FakePlayer(conn, "starting")
        if signalled:
            fake.set_status("Playing")
        assert spin(lambda: w.players[name].ready and w.players[name].meta["title"])
        assert signalled or w.players[name].identity == "Test Player"
        fake.close()
    finally:
        Gio.bus_unown_name(owner)
        w.stop()


def test_silent_player_is_not_asked_for_ever(bus_address, player_conn, monkeypatch):
    monkeypatch.setattr(mpris, "RESYNC", 1.0)
    monkeypatch.setattr(mpris, "ATTEMPTS", 2)
    errors = []
    w = mpris.MprisWatcher(connect(bus_address), lambda bus, areas: None, errors.append)
    w.start()
    name = "org.mpris.MediaPlayer2.silent"
    owner = Gio.bus_own_name_on_connection(player_conn, name, Gio.BusNameOwnerFlags.NONE, None, None)
    try:
        assert spin(lambda: name in w.players and w.players[name].errors == 4)      # two interfaces, twice
        for _ in range(3):
            w._resync()
        spin(lambda: False, 0.2)
        assert w.players[name].errors == 4 and len(errors) == 2                     # each told once
    finally:
        Gio.bus_unown_name(owner)
        w.stop()


@pytest.mark.parametrize("running", [True, False])
def test_playerctld_is_no_player(bus_address, player_conn, running):
    """It repeats another player, which would be listed twice."""
    w = mpris.MprisWatcher(connect(bus_address), lambda bus, areas: None)
    if not running:
        w.start()
        spin(lambda: False, 0.1)
    mirror, real = FakePlayer(player_conn, "playerctld"), None
    try:
        real = FakePlayer(connect(bus_address), "real")
        if running:
            assert spin(lambda: mirror.name in bus_names(player_conn) and real.name in bus_names(player_conn))
            w.start()
        assert spin(lambda: real.name in w.players and w.players[real.name].ready)
        spin(lambda: False, 0.1)
        assert set(w.players) == {real.name}
    finally:
        w.stop()
        mirror.close()
        if real:
            real.close()


def bus_names(conn):
    return conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames", None,
                          None, Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]


def test_answer_of_the_previous_owner_is_dropped(watcher, player_conn):
    w, _events = watcher
    fake = FakePlayer(player_conn, "restarted")
    try:
        assert spin(lambda: fake.name in w.players and w.players[fake.name].ready)
        late = GLib.Variant("(a{sv})", ({"PlaybackStatus": GLib.Variant("s", "Playing")},))

        class Answer:
            def call_finish(self, _result):
                return late
        w._on_getall(Answer(), None, (fake.name, ":1.99999", mpris.PLAYER_IFACE))
        assert w.players[fake.name].status == "Stopped"
        w._on_getall(Answer(), None, (fake.name, w.players[fake.name].owner, mpris.PLAYER_IFACE))
        assert w.players[fake.name].status == "Playing"
    finally:
        fake.close()


def test_answers_after_the_end_are_dropped(bus_address, player_conn):
    fake, changes = FakePlayer(player_conn, "late"), []
    try:
        for steps in range(6):                    # ListNames, GetNameOwner and GetAll in course, one after the other
            w = mpris.MprisWatcher(connect(bus_address), lambda bus, areas: changes.append((bus, areas)))
            w.start()
            for _ in range(steps):
                GLib.MainContext.default().iteration(True)
            w.stop()
            changes.clear()
            spin(lambda: False, 0.1)
            assert not changes and not w.players
    finally:
        fake.close()


def test_cover_after_the_end_is_dropped(bus_address, monkeypatch):
    monkeypatch.setattr(volume, "BACKENDS", ())
    states = []
    core = agent.MediaCore(connect(bus_address), settings.defaults(), on_state=lambda: states.append(True))
    core.start()
    core.close()
    core._on_art("https://example.org/a.png", "a", None, "timed out")
    spin(lambda: False, 0.3)
    assert not states


def test_player_exit_is_detected(watcher, player_conn):
    w, events = watcher
    fake = FakePlayer(player_conn, "fakefour")
    assert spin(lambda: fake.name in w.players)
    fake.close()
    assert spin(lambda: fake.name not in w.players)
    assert any(bus == fake.name and "removed" in areas for bus, areas in events)


def test_unknown_length_stays_unknown(watcher, player_conn):
    w, _events = watcher
    fake = FakePlayer(player_conn, "fakelive", length=False)
    try:
        assert spin(lambda: fake.name in w.players and w.players[fake.name].ready)
        assert w.players[fake.name].meta["length_us"] is None
        snapshot = model.clean_player(w.players[fake.name].to_wire())
        assert model.is_live(snapshot)
    finally:
        fake.close()


def test_core_snapshot_to_hub_to_theme(bus_address, player_conn, monkeypatch, tmp_path):
    """Agent core -> wire messages -> service hub -> rendered frame, all real code."""
    monkeypatch.setattr(volume, "BACKENDS", ())          # never touch the real audio server in tests
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    art = tmp_path / "cover.png"
    from PIL import Image
    Image.new("RGB", (64, 64), (200, 30, 30)).save(art)
    service_hub = hub.MediaHub()
    received = []

    def sink(message, coalesce=None):
        received.append(message["type"])
        service_hub.on_message(1000, message)

    values = dict(settings.defaults(), theme="big_media_player")
    core = agent.MediaCore(connect(bus_address), values, sink=sink)
    core.start()
    spotify = FakePlayer(player_conn, "spotifytest", identity="Spotify Test", art_url=f"file://{art}")
    browser = FakePlayer(connect(bus_address), "firefoxtest.instance_1", identity="Browser Test")
    try:
        spotify.set_status("Playing")
        assert spin(lambda: service_hub.view().snapshot is not None and
                    service_hub.view().snapshot.get("active") == spotify.name, 4)
        assert spin(lambda: "art" in received, 4)
        view = service_hub.view()
        player = next(p for p in view.players if p["bus"] == spotify.name)
        assert player["art"] and view.art(player["art"]).getpixel((5, 5))[0] > 150
        # A browser tab starting to play must not steal the display while Spotify plays.
        browser.set_status("Playing")
        spin(lambda: False, 0.3)
        assert service_hub.view().snapshot["active"] == spotify.name

        class Ctx(runtime.RenderContext):
            def media(self):
                return service_hub.view()
        ctx = Ctx(preview=False)
        theme = themes.create("big_media_player", ctx)
        image = theme.render(480, 320, dict(values, bmp_visualizer="off"), ctx)
        assert image.size == (480, 320)
        # Commands through the core reach the player.
        replies = []
        core.command("play_pause", "", 0, lambda ok, msg: replies.append(ok))
        assert spin(lambda: spotify.props["PlaybackStatus"] == "Paused")
        # Paused Spotify + browser playing for a while -> the browser takes over (auto mode).
        assert spin(lambda: service_hub.view().snapshot["active"] == browser.name, 5)
    finally:
        spotify.close()
        browser.close()
        core.stop()


def test_agent_control_interface_single_instance(bus_address, monkeypatch, tmp_path):
    monkeypatch.setattr(volume, "BACKENDS", ())
    config = tmp_path / "settings.json"
    settings.save(dict(settings.defaults(), theme="big_media_player"), str(config))
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=bus_address, BSM_CONFIG=str(config),
               XDG_RUNTIME_DIR=str(tmp_path), XDG_CACHE_HOME=str(tmp_path))
    app = os.path.join(os.path.dirname(__file__), "..", "usr", "share", "big-screen-monitor-display")
    # The real command, away from the sound and the display service of this computer.
    command = [sys.executable, "-c", f"""
import runpy, sys
sys.path.insert(0, {app!r})
from bsmd.media import ipc, volume
volume.BACKENDS, ipc.SYSTEM_SOCKET = (), {str(tmp_path / "media.sock")!r}
sys.argv = ["main.py", "--media-agent"]
runpy.run_path({os.path.join(app, "main.py")!r}, run_name="__main__")
"""]
    proc = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        conn = connect(bus_address)
        assert spin(lambda: agent.agent_running(conn), 8)
        state = agent.agent_state(conn)
        assert state["type"] == "snapshot" and state["players"] == []
        ok, message = agent.call_agent(conn, "next")
        assert not ok and message == "no media player"
        second = subprocess.run(command, env=env, timeout=15, capture_output=True)
        assert second.returncode == 0          # already running: exits at once
        assert proc.poll() is None
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.mark.parametrize("values,expected", [
    ({"theme": "big_media_player"}, True), ({"theme": "planet"}, False), ({"theme": "gkrellm"}, True),
    ({"theme": "gkrellm", "gk_show_media": False}, False),
    ({"theme": "planet", "displays": {"a": {"theme": "gkrellm"}}}, True),
    ({"theme": "planet", "displays": {"a": {"theme": "gkrellm", "enabled": False}}}, False),
    ({"theme": "planet", "displays": {"a": {"theme": "gkrellm", "gk_show_media": False}}}, False)])
def test_media_agent_works_for_every_theme_that_shows_the_media(values, expected):
    assert agent.theme_in_use(dict(settings.defaults(), **values)) is expected


def test_agent_goes_dormant_and_wakes_up_with_the_theme(bus_address, monkeypatch, tmp_path):
    """The agent used to exit when the theme was unused; if the theme came back
    any other way than the window's Apply (or that launch failed), nothing fed the
    display until the next login. Now it sleeps and wakes up by itself."""
    monkeypatch.setattr(volume, "BACKENDS", ())
    monkeypatch.setattr(ipc, "socket_candidates", lambda: [str(tmp_path / "media.sock")])
    config = tmp_path / "settings.json"
    monkeypatch.setenv("BSM_CONFIG", str(config))
    settings.save(dict(settings.defaults(), rest_enabled=False, theme="standard"), str(config))
    probe = connect(bus_address)
    first = agent.Agent()
    first.conn = connect(bus_address)
    second = agent.Agent()
    second.conn = connect(bus_address)
    try:
        assert first._check_settings() is True and not first.active      # dormant, but alive
        assert not agent.agent_running(probe)
        settings.save(dict(settings.defaults(), rest_enabled=False, theme="big_media_player",
                           bmp_skin="bigamp"), str(config))
        assert first._check_settings() is True and first.active
        assert spin(lambda: agent.agent_running(probe))
        # Theme switched away for longer than the grace period: back to sleep, name released.
        monkeypatch.setattr(agent, "IDLE_EXIT_AFTER", -1.0)
        settings.save(dict(settings.defaults(), rest_enabled=False, theme="standard"), str(config))
        assert first._check_settings() is True and not first.active
        assert spin(lambda: not agent.agent_running(probe))
        # Another agent became active meanwhile (the window started one): the dormant one leaves.
        assert second._activate()
        settings.save(dict(settings.defaults(), rest_enabled=False, theme="big_media_player"), str(config))
        assert first._check_settings() is False and not first.active
        assert agent.agent_running(probe) and second.active
    finally:
        first._deactivate()
        second._deactivate()


def test_one_agent_per_session_also_for_the_rest(bus_address, monkeypatch, tmp_path):
    """The window starts an agent at every Apply that needs one: a second leaves at once, unless
    the first comes from before the screen rest and only follows the media."""
    monkeypatch.setattr(volume, "BACKENDS", ())
    config = tmp_path / "settings.json"
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=bus_address, BSM_CONFIG=str(config), XDG_CACHE_HOME=str(tmp_path),
               XDG_RUNTIME_DIR=str(tmp_path))
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        env.pop(name, None)
    app = os.path.join(os.path.dirname(__file__), "..", "usr", "share", "big-screen-monitor-display")
    command = [sys.executable, "-c", f"""
import sys
sys.path.insert(0, {app!r})
from bsmd.media import agent, ipc, volume
volume.BACKENDS, ipc.SYSTEM_SOCKET = (), {str(tmp_path / "media.sock")!r}
sys.exit(agent.run_agent())
"""]
    settings.save(dict(settings.defaults(), theme="big_media_player", rest_enabled=False), str(config))
    media_only = subprocess.Popen(command, env=env)
    both = None
    try:
        probe = connect(bus_address)
        assert spin(lambda: agent.agent_running(probe), 8)
        assert not agent.agent_running(probe, agent.presence.BUS_NAME)
        # What an agent from before the rest does: the setting is on, and it does not know it.
        os.kill(media_only.pid, signal.SIGSTOP)
        settings.save(dict(settings.defaults(), theme="big_media_player", rest_enabled=True), str(config))
        both = subprocess.Popen(command, env=env)
        assert spin(lambda: agent.agent_running(probe, agent.presence.BUS_NAME), 8)
        assert subprocess.run(command, env=env, timeout=15).returncode == 0
        assert both.poll() is None
    finally:
        os.kill(media_only.pid, signal.SIGCONT)
        for process in filter(None, (media_only, both)):
            process.terminate()
            process.wait(timeout=5)


# ---------------------------------------------------------------- covers of a whole list

@pytest.fixture
def display(bus_address, player_conn, monkeypatch, tmp_path):
    """(core, player, hub) with covers in ``tmp_path``: ``agent -> service`` without the socket."""
    monkeypatch.setattr(volume, "BACKENDS", ())
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    service_hub = hub.MediaHub()
    core = agent.MediaCore(connect(bus_address), dict(settings.defaults(), theme="big_media_player"),
                           sink=lambda message, coalesce=None: service_hub.on_message(1000, message))
    core.start()
    fake = FakePlayer(player_conn, "covers")
    fake.set_status("Playing")
    assert spin(lambda: fake.name in core.watcher.players and core.watcher.players[fake.name].ready)
    yield core, fake, service_hub
    fake.close()
    core.close()


def shown_cover(service_hub):
    view = service_hub.view()
    image = view.art(view.players[0]["art"]) if view.players else None
    return image.getpixel((0, 0)) if image is not None else None


def test_covers_return_after_a_long_list(display, tmp_path):
    from PIL import Image
    _core, fake, service_hub = display
    colors = [(10 * index, 0, 0) for index in range(hub.ART_CACHE + 2)]
    for index, color in enumerate(colors):
        Image.new("RGB", (4, 4), color).save(tmp_path / f"{index}.png")
    for index in [*range(len(colors)), 0, 1]:
        fake.art_url = (tmp_path / f"{index}.png").as_uri()
        fake.set_track(index)
        assert spin(lambda wanted=colors[index]: shown_cover(service_hub) == wanted), f"cover {index}"


def test_player_running_through_covers_waits_for_the_last(display, monkeypatch):
    core, fake, service_hub = display
    release = threading.Event()

    def fetch(url):
        release.wait(5)
        return png_bytes((4, 4), (int(url.rpartition("/")[2]), 0, 0), "BMP")
    monkeypatch.setattr(artwork, "fetch", fetch)
    player = core.watcher.players[fake.name]
    for index in range(200):
        player.meta["art_url"] = f"https://cover.example/{index}"
        core._update_art(fake.name, player, True)
    assert list(core.loader.pending) == ["https://cover.example/199"]
    release.set()
    assert spin(lambda: shown_cover(service_hub) == (199, 0, 0))


def test_cover_that_failed_is_tried_on_the_next_track(display, monkeypatch):
    core, fake, service_hub = display
    network = []

    def fetch(_url):
        if not network:
            raise artwork.ArtError("network down")
        return png_bytes((4, 4), (90, 0, 0), "BMP")
    monkeypatch.setattr(artwork, "fetch", fetch)
    monkeypatch.setattr(artwork, "FAILED_FOR", 0.0)
    fake.art_url = "https://cover.example/album"
    fake.set_track(1)
    assert spin(lambda: core.art[fake.name][2] == "error")
    network.append("up")
    fake.set_track(2)                            # another track of the same album
    assert spin(lambda: shown_cover(service_hub) == (90, 0, 0))


def test_long_cover_address_does_not_fill_the_snapshot(display):
    core, fake, service_hub = display
    fake.art_url = "file:///" + "x" * 15_000
    fake.set_track(1)
    assert spin(lambda: core.art[fake.name][2] == "error")
    assert len(ipc.encode(core.snapshot())) < 10_000
    assert spin(lambda: service_hub.view().agent["errors"])


def test_cover_in_use_outlives_the_covers_of_another_player(display, bus_address, tmp_path):
    from PIL import Image
    _core, album, service_hub = display
    red, blues = (250, 0, 0), [(0, 0, 5 * index) for index in range(hub.ART_CACHE + 2)]
    for index, color in enumerate([*blues, red]):
        Image.new("RGB", (4, 4), color).save(tmp_path / f"{index}.png")

    def cover_of(fake):
        view = service_hub.view()
        player = next((p for p in view.players if p["bus"] == fake.name), {})
        image = view.art(player.get("art"))
        return image.getpixel((0, 0)) if image is not None else None
    album.art_url = (tmp_path / f"{len(blues)}.png").as_uri()
    album.set_track(0)
    assert spin(lambda: cover_of(album) == red)
    album.set_status("Paused")
    browser = FakePlayer(connect(bus_address), "browsercovers")
    try:
        browser.set_status("Playing")
        for index, color in enumerate(blues):
            browser.art_url = (tmp_path / f"{index}.png").as_uri()
            browser.set_track(index)
            assert spin(lambda wanted=color: cover_of(browser) == wanted), f"cover {index}"
        assert cover_of(album) == red
        album.set_status("Playing")
        album.set_track(1)                       # the next track of the same album
        spin(lambda: False, 0.2)
        assert cover_of(album) == red
    finally:
        browser.close()


def test_cover_file_written_over_is_shown(display, tmp_path):
    from PIL import Image
    _core, fake, service_hub = display
    cover = tmp_path / "current.png"
    fake.art_url = cover.as_uri()
    for index, color in enumerate([(200, 0, 0), (0, 200, 0), (0, 0, 200)]):
        Image.new("RGB", (4, 4), color).save(cover)
        os.utime(cover, ns=(index, index))
        fake.set_track(index)
        assert spin(lambda wanted=color: shown_cover(service_hub) == wanted), f"track {index}"


# ---------------------------------------------------------------- values a player may send

def test_odd_player_values_are_survived(display):
    core, fake, service_hub = display
    fake.extra = {"mpris:length": GLib.Variant("d", float("inf")), "xesam:title": GLib.Variant("s", "t" * 3_000_000),
                  "xesam:artist": GLib.Variant("as", ["a" * 1000] * 5000),
                  "mpris:trackid": GLib.Variant("s", "/not a path"),
                  "mpris:artUrl": GLib.Variant("s", "file:///" + "x" * 9_000_000)}
    fake.props["Rate"] = float("inf")
    fake.changed("Metadata", "Rate")
    player = core.watcher.players[fake.name]
    assert spin(lambda: player.meta["title"].startswith("ttt"))
    assert player.meta["length_us"] is None and player.rate == 1.0 and player.meta["art_url"] == ""
    assert len(ipc.encode(core.snapshot())) < 10_000
    assert spin(lambda: service_hub.view().players[0]["title"] == "t" * model.MAX_TEXT)

    replies = []
    core.command("seek_to", "", 5_000_000, lambda ok, message: replies.append(ok))
    assert spin(lambda: replies == [True])
    assert [name for name, _args in fake.calls] == ["Seek"]            # SetPosition needs an object path
    for value in (float("inf"), float("nan")):
        core.command("seek_to", "", value, lambda ok, message: replies.append(ok))
        core.command("volume_set", "", value, lambda ok, message: replies.append(ok))
    assert replies == [True] + [False] * 4

    # A new session finds the same player already with those values.
    other = mpris.MprisWatcher(core.conn, lambda bus, areas: None)
    other.start()
    try:
        assert spin(lambda: fake.name in other.players and other.players[fake.name].ready)
    finally:
        other.stop()


def test_values_outside_the_specification_are_ignored(display, monkeypatch):
    core, fake, _service_hub = display
    player = core.watcher.players[fake.name]
    failures = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: failures.append(error))
    fake.props["LoopStatus"] = "Playlist"
    fake.changed("LoopStatus")
    assert spin(lambda: player.loop == "Playlist")
    fake.props.update(PlaybackStatus="Exploded", LoopStatus="Forever")
    fake.changed("PlaybackStatus", "LoopStatus")
    assert spin(lambda: player.loop is None) and player.status == "Playing"
    path = "/org/mpris/MediaPlayer2"
    fake.conn.emit_signal(None, path, mpris.PROPS_IFACE, "PropertiesChanged", GLib.Variant("(s)", ("odd",)))
    fake.conn.emit_signal(None, path, mpris.PLAYER_IFACE, "Seeked", GLib.Variant("(s)", ("odd",)))
    fake.conn.emit_signal(None, path, mpris.PLAYER_IFACE, "Seeked", GLib.Variant("()", ()))
    fake.props["LoopStatus"] = "Track"
    fake.changed("LoopStatus")
    assert spin(lambda: player.loop == "Track") and not failures and player.position_us is not None


def test_sound_is_recorded_only_while_it_is_shown(display, monkeypatch):
    """Guards: privacy and idle cost: recording is asked for, plays along and ends with the agent."""
    pytest.importorskip("numpy")
    from bsmd.media import spectrum
    calls = []

    class Capture:
        state, running = "off", False

        def __init__(self, _on_bands, _sensitivity):
            pass

        def start(self):
            calls.append("start")
            self.running = True

        def stop(self):
            calls.append("stop")
            self.running = False
    monkeypatch.setattr(spectrum, "SpectrumCapture", Capture)
    core, fake, _service_hub = display
    player = core.watcher.players[fake.name]
    core._tick()
    assert calls == []                                              # playing, but nobody asked for it
    fake.set_status("Paused")
    assert spin(lambda: player.status == "Paused")
    core.apply_settings(dict(core.values, bmp_visualizer="spectrum"))
    assert calls == []                                              # asked for, but nothing plays
    fake.set_status("Playing")
    assert spin(lambda: calls == ["start"])
    core._tick()
    assert calls == ["start"]
    fake.set_status("Paused")
    assert spin(lambda: calls == ["start", "stop"])
    fake.set_status("Playing")
    assert spin(lambda: calls[2:] == ["start"])
    core.apply_settings(dict(core.values, bmp_visualizer="off"))
    assert calls[3:] == ["stop"]
    core.apply_settings(dict(core.values, bmp_visualizer="spectrum"))
    core.stop()
    assert calls[4:] == ["start", "stop"]


def test_two_names_on_one_connection_are_both_followed(watcher, player_conn):
    w, _events = watcher
    fake = FakePlayer(player_conn, "namea")
    second = "org.mpris.MediaPlayer2.nameb"
    owner = Gio.bus_own_name_on_connection(player_conn, second, Gio.BusNameOwnerFlags.NONE, None, None)
    try:
        assert spin(lambda: all(name in w.players and w.players[name].ready for name in (fake.name, second)))
        fake.set_status("Playing")
        assert spin(lambda: [w.players[name].status for name in (fake.name, second)] == ["Playing"] * 2)
        fake.seek_to(70_000_000)
        assert spin(lambda: all(w.players[name].position_us >= 70_000_000 for name in (fake.name, second)))
        Gio.bus_unown_name(owner)
        owner = None
        assert spin(lambda: second not in w.players)
        fake.set_status("Paused")
        assert spin(lambda: w.players[fake.name].status == "Paused")
    finally:
        if owner:
            Gio.bus_unown_name(owner)
        fake.close()


# ---------------------------------------------------------------- commands the agent refuses

def test_commands_a_player_does_not_announce_are_not_sent(display):
    core, fake, _service_hub = display
    player = core.watcher.players[fake.name]
    replies = []
    player.shuffle = player.loop = player.volume = None           # properties this player does not have
    for action in ("shuffle", "loop", "player_volume"):
        core.command(action, "", 1.0, lambda ok, message: replies.append(ok))
    assert replies == [False] * 3
    replies.clear()
    player.shuffle, player.loop, player.volume = False, "None", 0.5
    fake.set_caps(CanSeek=False, CanControl=False)
    assert spin(lambda: not player.can["control"] and not player.can["seek"])
    for action in ("play_pause", "stop", "seek_to", "seek_by", "shuffle", "loop", "player_volume", "launch"):
        core.command(action, "", 1.0, lambda ok, message: replies.append(ok))
    assert replies == [False] * 8
    spin(lambda: False, 0.2)
    assert fake.calls == []


def test_player_volume_and_seek_stay_in_range(display):
    core, fake, _service_hub = display
    player = core.watcher.players[fake.name]
    for action, value in (("player_volume", 9.0), ("player_volume", -1.0), ("seek_to", 1e15), ("seek_to", -5.0)):
        fake.calls.clear()
        core.command(action, "", value)
        assert spin(lambda: fake.calls)
        got = fake.calls[0][-1]
        assert got in ({"player_volume": (1.0, 0.0),
                        "seek_to": (("/test/track/0", player.meta["length_us"] - 1), ("/test/track/0", 0))}[action])


def test_dormant_agent_refuses_calls(bus_address, monkeypatch, tmp_path):
    monkeypatch.setenv("BSM_CONFIG", str(tmp_path / "settings.json"))
    answers = []

    class Invocation:
        def return_dbus_error(self, name, _message):
            answers.append(name)
    agent.Agent()._on_call(None, None, None, None, "Command", GLib.Variant("(ssd)", ("next", "", 0.0)), Invocation())
    assert answers == ["org.freedesktop.DBus.Error.ServiceUnknown"]
