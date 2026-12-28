"""ZireMon (Palm OS): bridge Bluetooth SPP e o parser C do app no Palm.

O parser ``ParseTelemetryLine`` é compilado com o gcc do host sobre um shim das
APIs do Palm OS, para garantir que todo pacote da bridge é aceito pelo Palm.
"""

import importlib
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import types

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PALM = os.path.join(ROOT, "device-clients", "palmos")
sys.path.insert(0, os.path.join(PALM, "pc"))

bridge = importlib.import_module("bsmd_palm_bridge")
palm_bt = importlib.import_module("palm_bt")
send_prc = importlib.import_module("send_prc")

LINE_BUF_SIZE = 256         # ziremon.c: buffer de linha do Palm (inclui o '\0')

SNAP = {
    "cpu_percent": 12.6, "cpu_temp": "61°C", "cpu_temp_value": 61.4, "cpu_freq_mhz": 4120,
    "gpus": [
        {"percent": 3.0, "usage_known": True, "temp": "41°C", "temp_value": 41, "mem_total_mb": 512},
        {"percent": 77.0, "usage_known": True, "temp": "66°C", "temp_value": 66, "mem_total_mb": 16368},
    ],
    "active_gpu_idx": 0,
    "ram_percent": 33.2, "ram_used_mb": 15872, "ram_total_mb": 47513,
    "disk_percent": 63.0, "net_rx_mbps": 1.25, "net_tx_mbps": 0.04, "hostname": "estacao",
}


def fields(line):
    assert line.endswith("\n")
    return line[:-1].split("|")


def test_packet_layout_and_values():
    f = fields(bridge.build_packet(SNAP, "Artista - Faixa"))
    assert len(f) == 14 and f[0] == "M"
    assert f[1:4] == ["13", "61", "4120"]
    assert f[4:6] == ["77", "66"]            # GPU dedicada (mais VRAM), não a ativa da rotação
    assert f[6:9] == ["33", "15.5", "46.4"]
    assert f[9:12] == ["63", "1.2", "0.0"] or f[9:12] == ["63", "1.3", "0.0"]
    assert f[12:] == ["estacao", "Artista - Faixa"]


def test_gpu_choice_is_stable_and_overridable():
    assert bridge.build_packet(dict(SNAP, active_gpu_idx=1)) == bridge.build_packet(SNAP)
    assert fields(bridge.build_packet(SNAP, gpu_index=0))[4:6] == ["3", "41"]
    assert fields(bridge.build_packet(SNAP, gpu_index=9))[4:6] == ["77", "66"]
    assert fields(bridge.build_packet(dict(SNAP, gpus=[])))[4:6] == ["-", "-"]


def test_gpu_temperature_falls_back_to_text():
    snap = dict(SNAP, gpus=[{"percent": 10, "usage_known": True, "temp": "58°C", "temp_value": None}])
    assert fields(bridge.build_packet(snap))[4:6] == ["10", "58"]
    snap = dict(SNAP, gpus=[{"percent": 10, "usage_known": True, "temp": "?°C", "temp_value": None}])
    assert fields(bridge.build_packet(snap))[5] == "-"


def test_gpu_without_usage_reporting_is_a_dash_not_zero():
    snap = dict(SNAP, gpus=[{"percent": 0.0, "usage_known": False, "temp_value": 50, "mem_total_mb": 8000}])
    assert fields(bridge.build_packet(snap))[4:6] == ["-", "50"]


def test_empty_snapshot_still_valid():
    f = fields(bridge.build_packet({}))
    assert len(f) == 14 and f[13] == "-" and f[12]


def test_text_fields_cannot_break_the_framing():
    snap = dict(SNAP, hostname="a|b\nc" + "x" * 80)
    f = fields(bridge.build_packet(snap, "Só|Eu\nTítulo\t" + "é" * 200))
    assert len(f) == 14
    data = bridge.encode_packet(bridge.build_packet(snap, "ação 🎵 " * 30))
    assert data.count(b"\n") == 1 and len(data) < LINE_BUF_SIZE
    assert "ação".encode("cp1252") in data            # acentos chegam ao Palm (Palm Latin ~ cp1252)
    assert len(f[12].encode("cp1252")) <= bridge.HOST_MAX
    assert len(f[13].encode("cp1252")) <= bridge.MEDIA_MAX


def test_media_text_from_playerctl(tmp_path):
    fake = tmp_path / "playerctl"
    fake.write_text("#!/bin/sh\nprintf 'Banda\\tMúsica | Ao vivo\\n'\n")
    fake.chmod(0o755)
    assert bridge.media_text(str(fake)) == "Banda - Música / Ao vivo"
    fake.write_text("#!/bin/sh\necho 'No players found' >&2\nexit 1\n")
    assert bridge.media_text(str(fake)) == "-"
    assert bridge.media_text(str(tmp_path / "missing")) == "-"


@pytest.mark.parametrize("line, argv0", [
    ("CMD|PLAY_PAUSE", "playerctl"), ("CMD|NEXT\r", "playerctl"), ("CMD|PREV", "playerctl"),
])
def test_media_commands(line, argv0):
    calls = []
    assert bridge.handle_palm_command(line, run=lambda argv, **kw: calls.append(argv))
    assert calls[0][0] == argv0


def test_volume_and_unknown_commands(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="Volume: 0.50\n")
    monkeypatch.setattr(bridge.lite.shutil, "which", lambda name: "/usr/bin/" + name if name == "wpctl" else None)
    assert bridge.handle_palm_command("CMD|VOL_UP", run=run) == "VOL_UP"
    assert calls[-1] == ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"]
    monkeypatch.setattr(bridge.lite.shutil, "which", lambda name: "/usr/bin/" + name)
    bridge.handle_palm_command("CMD|VOL_DOWN", run=run)
    assert calls[-1] == ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-5%"]
    n = len(calls)
    assert bridge.handle_palm_command("CMD|rm -rf /", run=run) is None
    assert bridge.handle_palm_command("lixo", run=run) is None
    assert len(calls) == n


def test_sdp_channel_parse():
    resp = bytes.fromhex("07000200") + b"\x35\x0c\x35\x03\x19\x01\x00\x35\x05\x19\x00\x03\x08\x05"
    assert bridge.parse_sdp_rfcomm_channel(resp) == 5
    assert bridge.parse_sdp_rfcomm_channel(b"\x07\x00\x02") is None


def test_palm_autodetect():
    assert palm_bt.pick_palm([("AA", "Fone"), ("BB", "Palm Zire72")]) == "BB"
    assert palm_bt.pick_palm([("AA", "Tungsten T3"), ("BB", "Zire 72")]) is None     # ambíguo
    assert palm_bt.pick_palm([("AA", "Fone")]) is None
    assert palm_bt.resolve_palm("00:07:e0:11:22:33", devices=[]) == "00:07:e0:11:22:33"
    assert palm_bt.resolve_palm(devices=[("CC", "zire72")]) == "CC"
    with pytest.raises(SystemExit, match="Fone"):
        palm_bt.resolve_palm(devices=[("AA", "Fone")])


@pytest.mark.parametrize("mac", ["11:22", "00:07:E0:11:22:3G", "00:07:E0:11:22:33:44", "palm", "listem"])
def test_malformed_address_is_refused(mac):
    """BlueZ refuses it too, but as one more reason to wait for the Palm."""
    with pytest.raises(SystemExit, match="AA:BB:CC:DD:EE:FF"):
        palm_bt.resolve_palm(mac, devices=[("CC", "zire72")])


class FakeBluez:
    """The dbus and GLib names the Palm tools import, over the devices the test declares.

    ``on_loop`` runs instead of the main loop, as BlueZ calling back would.
    """

    def __init__(self, devices):
        self.devices = devices          # {object path: Device1 properties}
        self.on_loop = lambda: None
        self.options = self.profile = self.receiver = None
        self.closed = []

    # org.bluez, org.bluez.obex and the bus itself
    def get_object(self, _name, path):
        return path

    def GetManagedObjects(self):
        return {path: {"org.bluez.Device1": device} for path, device in self.devices.items()}

    def RegisterProfile(self, _path, _uuid, options):
        self.options = options

    def UnregisterProfile(self, _path):
        pass

    def CreateSession(self, _mac, _options):
        return "/session"

    def RemoveSession(self, path):
        self.closed.append(path)

    def SendFile(self, _path):
        return "/transfer", {"Size": 1}

    def add_signal_receiver(self, receiver, **_match):
        self.receiver = receiver

    def modules(self):
        bluez = self

        class Object:
            def __init__(self, _bus, _path):
                bluez.profile = self

        class Properties:
            def __init__(self, path):
                self.path = path

            def Get(self, _interface, name):
                if self.path not in bluez.devices:
                    raise RuntimeError("org.freedesktop.DBus.Error.UnknownObject")     # DBusException here
                return bluez.devices[self.path][name]

        class MainLoop:
            def run(self):
                bluez.on_loop()

            def quit(self):
                pass

        def interface(target, name):
            return Properties(target) if name == "org.freedesktop.DBus.Properties" else bluez

        dbus = types.ModuleType("dbus")
        dbus.SystemBus = dbus.SessionBus = lambda: bluez
        dbus.Interface, dbus.UInt16, dbus.DBusException = interface, int, RuntimeError
        dbus.service = types.ModuleType("dbus.service")
        dbus.service.Object, dbus.service.method = Object, lambda *_a, **_k: lambda function: function
        dbus.mainloop = types.ModuleType("dbus.mainloop")
        dbus.mainloop.glib = types.ModuleType("dbus.mainloop.glib")
        dbus.mainloop.glib.DBusGMainLoop = lambda **_k: None
        repository = types.ModuleType("gi.repository")
        repository.GLib = types.SimpleNamespace(MainLoop=MainLoop, timeout_add_seconds=lambda *_a: None)
        return {"dbus": dbus, "dbus.service": dbus.service, "dbus.mainloop": dbus.mainloop,
                "dbus.mainloop.glib": dbus.mainloop.glib, "gi": types.ModuleType("gi"), "gi.repository": repository}


PALM_PATH, OTHER_PATH = "/org/bluez/hci0/dev_palm", "/org/bluez/hci0/dev_other"
GONE_PATH = "/org/bluez/hci0/dev_gone"          # BlueZ answers with an error when asked about it


@pytest.fixture
def bluez(monkeypatch):
    fake = FakeBluez({PALM_PATH: {"Paired": True, "Address": "AA", "Alias": "Zire 72"},
                      OTHER_PATH: {"Paired": False, "Address": "BB", "Alias": "Palm"}})
    for name, module in fake.modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(bridge.signal, "signal", lambda *_: None)
    return fake


class FixedSampler:
    interval = 0.01

    def line(self):
        return "M|telemetry\n"


def test_listening_answers_only_paired_devices(bluez, monkeypatch):
    """Guards: security refusal: who may read the computer's data and send commands."""
    # Linux's numbers, which a Python built without the BlueZ headers does not name.
    monkeypatch.setattr(socket, "AF_BLUETOOTH", 31, raising=False)
    monkeypatch.setattr(socket, "BTPROTO_RFCOMM", 3, raising=False)
    received = {}

    def scenario():
        for path in (OTHER_PATH, GONE_PATH, PALM_PATH):
            ours, theirs = socket.socketpair()
            with ours:
                ours.settimeout(5)
                bluez.profile.NewConnection(path, types.SimpleNamespace(take=theirs.detach), {})
                received[path] = ours.recv(64)
                bluez.profile.RequestDisconnection(path)
                deadline = time.monotonic() + 5
                while ours.recv(64):                    # until the bridge closes its end
                    assert time.monotonic() < deadline, f"{path} is still connected"

    bluez.on_loop = scenario
    bridge.run_listen(FixedSampler(), threading.Event(), 0)
    assert received[OTHER_PATH] == received[GONE_PATH] == b"" and received[PALM_PATH].startswith(b"M|telemetry")
    assert bluez.options["RequireAuthentication"] is True


def test_autodetection_ignores_unpaired_devices(bluez):
    assert palm_bt.paired_devices() == [("AA", "Zire 72")]


def test_endless_line_is_dropped(monkeypatch):
    chunks = [b"x" * 128] * 5 + [b"CMD|NEXT\n", b""]
    seen = []
    monkeypatch.setattr(bridge, "handle_palm_command", seen.append)
    bridge.rx_loop(types.SimpleNamespace(recv=lambda _size: chunks.pop(0)), threading.Event())
    assert seen == ["CMD|NEXT"]


def test_interval_has_a_minimum(monkeypatch):
    seen = []
    monkeypatch.setattr(bridge.signal, "signal", lambda *_: None)
    monkeypatch.setattr(bridge, "run_rfcomm_client", lambda mac, sampler, _stop: seen.append((mac, sampler.interval)))
    bridge.main(["--target", "00:07:E0:11:22:33", "--interval", "0"])
    assert seen == [("00:07:E0:11:22:33", 0.2)]


def test_send_prc_reports_what_did_not_arrive(bluez, tmp_path):
    with pytest.raises(FileNotFoundError):
        send_prc.send_file("AA", str(tmp_path / "missing.prc"))
    app = tmp_path / "app.prc"
    app.write_bytes(b"prc")
    for status in ("error", None):                              # None: no answer until the timeout
        bluez.on_loop = lambda status=status: status and bluez.receiver("", {"Status": status}, [], path="/transfer")
        with pytest.raises(RuntimeError, match="OBEX"):
            send_prc.send_file("AA", str(app))
    bluez.on_loop = lambda: bluez.receiver("", {"Status": "complete"}, [], path="/transfer")
    send_prc.send_file("AA", str(app))
    assert bluez.closed == ["/session"] * 3


SHIM = r"""
#include <stdio.h>
#include <string.h>
typedef char Char; typedef short Int16; typedef unsigned short UInt16;
typedef unsigned char UInt8; typedef unsigned char Boolean;
#define true 1
#define false 0
#define MemMove(d, s, n) memmove((d), (s), (n))
#define MemSet(p, n, v) memset((p), (v), (n))
#define StrCopy strcpy
#define HIST_LEN 48
"""

MAIN = r"""
int main(void) {
    static char line[1024];
    size_t n = fread(line, 1, sizeof(line) - 1, stdin);
    line[n] = 0;
    if (n && line[n - 1] == '\n') line[n - 1] = 0;
    if (!ParseTelemetryLine(line)) { puts("REJECT"); return 0; }
    printf("%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s\n", gData.cpuPct, gData.cpuTemp, gData.cpuMhz,
           gData.gpuPct, gData.gpuTemp, gData.ramPct, gData.ramUsed, gData.ramTotal, gData.diskPct,
           gData.netRx, gData.netTx, gData.host, gData.media);
    printf("%d %d %d %d %d\n", gData.cpuVal, gData.gpuVal, gData.ramVal, gData.diskVal, gData.netVal);
    return 0;
}
"""


@pytest.fixture(scope="module")
def palm_parser(tmp_path_factory):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("sem compilador C no host")
    with open(os.path.join(PALM, "palm", "ziremon.c"), encoding="latin-1") as fh:
        src = fh.read()
    struct = src[src.index("typedef struct {\n    Boolean valid;"):src.index("typedef struct {\n    UInt8 themeIdx;")]
    body = src[src.index("static Int16 ParseIntSimple"):src.index("/* --- Drawing --- */")]
    hist = "static UInt8 gHistCpu[HIST_LEN];\nstatic UInt8 gHistGpu[HIST_LEN];\nstatic UInt8 gHistNet[HIST_LEN];\n"
    out = tmp_path_factory.mktemp("palm")
    (out / "parse.c").write_text(SHIM + struct + "static TelemetryData gData;\n" + hist + body + MAIN,
                                 encoding="latin-1")
    exe = out / "parse"
    subprocess.run([cc, "-std=c99", "-Wall", "-Wno-unused-function", "-o", str(exe), str(out / "parse.c")],
                   check=True)
    return lambda data: subprocess.run([str(exe)], input=data, capture_output=True, check=True).stdout


def test_palm_parses_bridge_packet(palm_parser):
    line = bridge.build_packet(SNAP, "Artista - Faixa")
    got = palm_parser(bridge.encode_packet(line)).decode("cp1252").splitlines()
    assert got[0] == "|".join(fields(line)[1:])
    assert got[1] == "13 77 33 63 2"


def test_palm_accepts_worst_case_packet(palm_parser):
    snap = dict(SNAP, hostname="h" * 90, net_rx_mbps=99999.9, net_tx_mbps=99999.9, cpu_freq_mhz=99999)
    line = bridge.build_packet(snap, "Ç" * 300)
    got = palm_parser(bridge.encode_packet(line)).decode("cp1252").splitlines()
    assert got[0] != "REJECT"
    assert got[0].split("|")[-1] == "Ç" * bridge.MEDIA_MAX


def test_palm_rejects_garbage(palm_parser):
    assert palm_parser(b"CMD|NEXT\n").strip() == b"REJECT"
    assert palm_parser(b"M|1|2|3\n").strip() == b"REJECT"


# The whole client over the Palm OS names it calls: a script of events on stdin, what it did on stdout.
PALM_OS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef char Char; typedef short Int16; typedef unsigned short UInt16; typedef int Int32;
typedef unsigned int UInt32; typedef unsigned char UInt8; typedef unsigned char Boolean;
typedef short Coord; typedef UInt16 Err; typedef int FontID; typedef void *MemPtr;
typedef void *WinHandle; typedef void *FormPtr;
#define true 1
#define false 0
#define errNone 0
typedef struct { UInt8 index, r, g, b; } RGBColorType;
typedef struct { struct { Coord x, y; } topLeft, extent; } RectangleType;
enum { stdFont, boldFont, largeBoldFont };
enum { winScreenDensity, kDensityLow = 72, kDensityDouble = 144, kCoordinatesDouble = 144 };
enum { nilEvent, penDownEvent, keyDownEvent, winEnterEvent, winExitEvent, menuEvent,
       frmLoadEvent, frmOpenEvent, frmUpdateEvent, appStopEvent };
enum { vchrRockerRight = 256, vchrRockerLeft, pageDownChr, pageUpChr };
enum { serErrLineErr = 0x301, serErrTimeOut, serErrNotOpen, evtWaitForever = -1, sysAppLaunchCmdNormalLaunch = 0 };
typedef struct {
    int eType; Coord screenX, screenY;
    union {
        struct { int chr; } keyDown; struct { int itemID; } menu; struct { int formID; } frmLoad;
        struct { WinHandle exitWindow; } winExit; struct { WinHandle enterWindow; } winEnter;
    } data;
} EventType, *EventPtr;
typedef Boolean (*Handler)(EventPtr);

static char form; static Handler handler; static UInt32 ticks;
static int port_open, link_error; static char incoming[600]; static int queued = frmLoadEvent;
static char drawn[4000];

#define MemMove(d, s, n) memmove((d), (s), (n))
#define MemSet(p, n, v) memset((p), (v), (n))
#define StrCopy strcpy
#define StrCat strcat
#define StrLen (Int16)strlen
#define StrNCopy strncpy
#define StrPrintF sprintf
static void StrNCat(char *d, const char *s, int size) { strncat(d, s, size - strlen(d)); }
#define WinPushDrawState() (drawn[0] = 0)
#define WinPopDrawState() printf("DRAW%s\n", drawn)
#define WinSetCoordinateSystem(c) (void)(c)
#define WinSetForeColorRGB(c, o) (void)(c)
#define WinSetBackColorRGB(c, o) (void)(c)
#define WinSetTextColorRGB(c, o) (void)(c)
#define WinDrawRectangle(r, c) (void)(r)
#define WinScreenGetAttribute(a, p) (*(p) = kDensityDouble, errNone)
static void WinDrawChars(const char *s, Int16 n, Coord x, Coord y) {
    (void)x; (void)y; strcat(drawn, "|"); strncat(drawn, s, n);
}
#define FntSetFont(f) (void)(f)
#define FntCharsWidth(s, n) ((n) * 10)
static int fits_answer;
static void FntCharsInWidth(const char *s, Coord *w, Int16 *n, Boolean *fits) {
    (void)s; if (*n * 10 > *w) *n = *w / 10; *w = *n * 10;
    *fits = fits_answer++ & 1;
}
#define FrmGetActiveForm() ((FormPtr)&form)
#define FrmGetFormPtr(id) ((FormPtr)&form)
#define FrmInitForm(id) ((FormPtr)&form)
#define FrmSetActiveForm(f) (void)(f)
#define FrmSetEventHandler(f, h) (handler = (h))
#define FrmDrawForm(f) (void)(f)
#define FrmGotoForm(id) (void)(id)
#define FrmCloseAllForms()
#define FrmAlert(id) (void)(id)
#define FrmDispatchEvent(e) handler(e)
#define SysHandleEvent(e) false
#define MenuHandleEvent(m, e, r) ((void)(r), false)
#define PrefSetAppPreferences(...)
static Int16 PrefGetAppPreferences(int c, int id, void *p, UInt16 *size, Boolean saved) {
    (void)c; (void)id; (void)saved; memset(p, 1, *size); return 2;
}
#define SysTicksPerSecond() 100
#define TimGetTicks() ticks
#define EvtResetAutoOffTimer() puts("AWAKE")

typedef struct { int size; UInt8 UUID[16]; } BtLibSdpUuidType;
typedef struct { UInt8 address[6]; } BtLibDeviceAddressType;
enum { btLibUuidSize16, btVdServer, btVdClient, btVdUseUuidList, sysFileCVirtRfComm };
typedef struct {
    int role;
    union {
        struct { BtLibSdpUuidType uuid; const char *name; } server;
        struct { int method; BtLibDeviceAddressType remoteDevAddr;
                 union { struct { BtLibSdpUuidType *tab; int len; } uuidList; } u; } client;
    } u;
} BtVdOpenParams;
typedef struct { int function; MemPtr drvrDataP; int drvrDataSize; } SrmOpenConfigType;
static Err SrmExtOpen(int type, SrmOpenConfigType *c, int size, UInt16 *port) {
    (void)type; (void)size;
    puts(((BtVdOpenParams *)c->drvrDataP)->role == btVdClient ? "CONNECT" : "LISTEN");
    port_open = 1; link_error = 0; *port = 7; return errNone;
}
#define SrmClose(p) (port_open = 0)
#define SrmSend(p, d, n, e) (*(e) = errNone)
static Err SrmReceiveCheck(UInt16 p, UInt32 *n) { (void)p; *n = strlen(incoming); return link_error; }
static UInt32 SrmReceive(UInt16 p, char *d, UInt32 n, int t, Err *e) {
    (void)p; (void)t; memcpy(d, incoming, n); memmove(incoming, incoming + n, strlen(incoming) - n + 1);
    *e = errNone; return n;
}

static void EvtGetEvent(EventPtr e, Int32 timeout) {
    char line[512]; int n = 0;
    (void)timeout;
    memset(e, 0, sizeof(*e));
    if (queued) {
        e->eType = queued; e->data.frmLoad.formID = 1000;
        queued = queued == frmLoadEvent ? frmOpenEvent : 0;
        return;
    }
    if (!fgets(line, sizeof(line), stdin)) { e->eType = appStopEvent; return; }
    printf("> %s", line);
    if (sscanf(line, "wait %d", &n) == 1) ticks += n * 100;
    else if (!strncmp(line, "data ", 5)) strcpy(incoming, line + 5);
    else if (!strncmp(line, "drop", 4)) link_error = serErrNotOpen;
    else if (sscanf(line, "menu %d", &n) == 1) { e->eType = menuEvent; e->data.menu.itemID = n; }
    else if (!strncmp(line, "covered", 7)) { e->eType = winExitEvent; e->data.winExit.exitWindow = &form; }
    else if (!strncmp(line, "uncovered", 9)) { e->eType = winEnterEvent; e->data.winEnter.enterWindow = &form; }
    else if (!strncmp(line, "tap", 3)) { e->eType = penDownEvent; e->screenX = 80; e->screenY = 100; }
    else exit(2);
}
"""


@pytest.fixture(scope="module")
def palm_client(tmp_path_factory):
    """Run a script of events; returns what the client did after each one."""
    out = tmp_path_factory.mktemp("palm_client")
    (out / "PalmOS.h").write_text("#ifndef PALM\n#define PALM\n" + PALM_OS + "#endif\n", encoding="utf-8")
    for header in ("SerialMgr.h", "BtLib.h", "BtCommVdrv.h"):
        (out / header).write_text("", encoding="utf-8")
    (out / "main.c").write_text(
        '#include "ziremon.c"\nint main(void) { return PilotMain(sysAppLaunchCmdNormalLaunch, NULL, 0); }\n',
        encoding="utf-8")
    exe = out / "ziremon"
    subprocess.run(["cc", "-std=gnu99", "-g", "-fsanitize=address,undefined", "-Wall", "-Wno-multichar",
                    "-I", str(out), "-I", os.path.join(PALM, "palm"), "-o", str(exe), str(out / "main.c")],
                   check=True)

    def play(*events):
        done = subprocess.run([str(exe)], input="".join(event + "\n" for event in events), text=True,
                              capture_output=True, check=True, timeout=20)
        return [step.splitlines()[1:] for step in done.stdout.split("> ")[1:]]
    return play


TELEMETRY = "data M|13|61|4120|77|66|33|15.5|46.4|63|1.2|0.0|estacao|"
MENU = {"connect": "menu 1001", "listen": "menu 1005"}


def test_palm_sleeps_without_telemetry(palm_client):
    waiting, receiving, soon, later = palm_client("wait 1", TELEMETRY + "Faixa", "wait 5", "wait 6")
    assert "AWAKE" not in waiting
    assert "AWAKE" in receiving and "AWAKE" in soon
    assert "AWAKE" not in later


def test_palm_clears_stale_numbers(palm_client):
    receiving, silent, back, dropped = palm_client(TELEMETRY + "Faixa", "wait 11", TELEMETRY + "Outra", "drop")
    assert "|13%|" in receiving[0] and "|BT ONLINE|" in receiving[0]
    assert "|NO DATA|" in silent[0] and "13%" not in silent[0] and "Faixa" not in silent[0]
    assert "|BT ONLINE|" in back[0] and "Outra" in back[0]
    assert dropped[0] == "LISTEN" and "|WAIT PC|" in dropped[1] and "13%" not in dropped[1]


def test_palm_leaves_open_menu_alone(palm_client):
    covered, receiving, uncovered = palm_client("covered", TELEMETRY + "Faixa", "uncovered")
    assert not [line for line in covered + receiving if line.startswith("DRAW")]
    assert "|13%|" in uncovered[0]


def test_palm_calls_again_after_drop(palm_client):
    called, _, dropped, tapped = palm_client(MENU["connect"], TELEMETRY + "Faixa", "drop", "tap")
    assert "CONNECT" in called
    assert "LISTEN" not in dropped and "|OFFLINE|" in dropped[-1]
    assert "CONNECT" in tapped
    listened = palm_client(MENU["listen"], TELEMETRY + "Faixa", "drop")
    assert listened[2][0] == "LISTEN"


def test_palm_shortens_long_song(palm_client):
    (long, short) = palm_client(TELEMETRY + "x" * 48, TELEMETRY + "Faixa")
    assert "|Media: " + "x" * 18 + "|..." in long[0]
    assert short[0].endswith("|Media: Faixa")
