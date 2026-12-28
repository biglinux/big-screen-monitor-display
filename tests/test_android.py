"""Android displays: BSDP protocol, hub (pairing, auth, limits) and the runtime end to end.

The phone is played by tests/android_client.py, which speaks BSDP like the
app does (TLS, HELLO/CHALLENGE, rectangles, PRESENTED, touches).
"""

import contextlib
import json
import operator
import os
import queue
import secrets
import socket
import ssl
import threading
import time
import zlib
from functools import partial
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops, ImageDraw

from android_client import Client, decode, discover, free_port_pair
from bsmd import health, settings, touch
from bsmd.displays.android import protocol as bsdp
from bsmd.displays.android.driver import MAX_COMMANDS_PER_SECOND, AndroidDisplay, render_size
from bsmd.displays.android.hub import (
    DISCOVERY_PER_SECOND,
    FAILURES_BEFORE_BAN,
    MAX_ADDRESSES_COUNTED,
    MAX_HANDSHAKES,
    MAX_HANDSHAKES_PER_ADDRESS,
    AndroidHub,
)
from bsmd.displays.android.link import Link
from bsmd.displays.android.security import (
    CODES_PER_MINUTE,
    MAX_PAIRED,
    MAX_PENDING,
    DeviceStore,
    PairingRefused,
    PairingWindow,
)
from bsmd.displays.base import TIMEOUT, DisplayError
from test_runtime import FakeNotifier, FastRuntime, wait_for

HERE = os.path.dirname(__file__)


# ------------------------------------------------------------------ protocol

def test_framing_round_trip_and_limits():
    data = bsdp.json_message(bsdp.HELLO, {"a": 1}) + bsdp.message(bsdp.PING, b"\0\0\0\7")
    parser = bsdp.Parser(limit=bsdp.MAX_CLIENT_PAYLOAD, kinds=bsdp.CLIENT_KINDS)
    out = []
    for byte in data:                         # one byte at a time: partial headers and payloads
        out += parser.feed(bytes([byte]))
    assert [m.kind for m in out] == [bsdp.HELLO, bsdp.PING]
    assert out[0].json() == {"a": 1}
    with pytest.raises(bsdp.ProtocolError):
        bsdp.Parser().feed(b"XX\x01\x01\0\0\0\0")
    with pytest.raises(bsdp.ProtocolError):
        bsdp.Parser().feed(b"BS\x02\x01\0\0\0\0")
    with pytest.raises(bsdp.ProtocolError):       # computer -> app types are refused from an app
        bsdp.Parser(kinds=bsdp.CLIENT_KINDS).feed(bsdp.message(bsdp.RECT, b""))
    with pytest.raises(bsdp.ProtocolError):       # oversized before the payload even arrives
        bsdp.Parser(limit=1024).feed(bsdp.HEADER.pack(b"BS", 1, bsdp.STATS, 4096))
    with pytest.raises(bsdp.ProtocolError):
        bsdp.Message(bsdp.HELLO, b"[1,2]").json()
    with pytest.raises(bsdp.ProtocolError):
        bsdp.Message(bsdp.HELLO, b"\xff\xfe").json()
    with pytest.raises(bsdp.ProtocolError):
        bsdp.Message(bsdp.HELLO, json.dumps({"a": "x" * bsdp.MAX_JSON}).encode()).json()


@pytest.mark.parametrize("parse,payload", [
    (bsdp.TouchEvent.parse, bsdp.TOUCH_BODY.pack(bsdp.TOUCH_DOWN, 0, 1, 1, 0, 1) + b"x"),
    (bsdp.TouchEvent.parse, bsdp.TOUCH_BODY.pack(bsdp.TOUCH_DOWN, 0, 1, 1, 0, 1)[:-1]),
    (bsdp.TouchEvent.parse, bsdp.TOUCH_BODY.pack(200, 0, 1, 1, 0, 1)),
    (bsdp.parse_presented, bsdp.PRESENTED_BODY.pack(1, 0, 0)[:-1]),
    (bsdp.parse_presented, bsdp.PRESENTED_BODY.pack(1, 0, 0) + b"x"),
    (bsdp.parse_token, b"\0\0\7"),
    (bsdp.parse_view, {"w": 63, "h": 720}),
    (bsdp.parse_view, {"w": 1280, "h": 16385}),
    (bsdp.parse_view, {"w": 1280}),
])
def test_malformed_messages_of_a_session_are_refused(parse, payload):
    with pytest.raises(bsdp.ProtocolError):
        parse(payload)


def hello_body(**extra):
    body = {"proto": 1, "device_id": "0123456789abcdef0123", "name": "Galaxy", "model": "S24",
            "manufacturer": "Samsung", "android": "14", "sdk": 34, "app_version": "1.0",
            "screen": {"w": 2340, "h": 1080}, "view": {"w": 2340, "h": 1080}, "density": 450,
            "formats": ["fill", "rgb-zlib", "jpeg", "nonsense"], "transport": "wifi",
            "nonce": bsdp.b64e(b"n" * 16)}
    body.update(extra)
    return body


def test_hello_is_validated():
    hello = bsdp.Hello.parse(hello_body(name="Galaxy\x00\x1b[31m" + "x" * 100))
    assert hello.name.startswith("Galaxy") and "\x1b" not in hello.name and len(hello.name) <= 40
    assert hello.formats == (bsdp.FMT_FILL, bsdp.FMT_RGB_ZLIB, bsdp.FMT_JPEG)
    for bad in ({"proto": 2}, {"device_id": "../../etc"}, {"device_id": "ABC"}, {"nonce": "short"},
                {"device_id": "../../../../etc/passwd"}, {"device_id": "a" * 65},
                {"nonce": bsdp.b64e(b"n" * 15)}, {"nonce": bsdp.b64e(b"n" * 200)},
                {"commit": bsdp.b64e(b"c" * 31)},
                {"view": {"w": 10, "h": 10}}, {"screen": "x"}):
        with pytest.raises(bsdp.ProtocolError):
            bsdp.Hello.parse(hello_body(**bad))
    assert bsdp.Hello.parse(hello_body(transport="satellite")).transport == "other"
    assert bsdp.Hello.parse(hello_body(formats=[[], {}, 1, "jpeg"])).formats == (bsdp.FMT_JPEG,)


def test_impossible_numbers_and_deep_nesting_are_refused():
    for number in ("1e999", "-1e999", "NaN", "1" + "0" * 400):
        body = json.dumps(hello_body()).replace('"w": 2340', f'"w": {number}')
        with pytest.raises(bsdp.ProtocolError):
            bsdp.Hello.parse(bsdp.Message(bsdp.HELLO, body.encode()).json())
    with pytest.raises(bsdp.ProtocolError):
        bsdp.Message(bsdp.HELLO, b"[" * 60000).json()


def sample_image(size=(320, 200)):
    image = Image.new("RGB", size, (20, 30, 40))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 150, 60), fill=(200, 80, 20))
    draw.text((20, 100), "CPU 42%  GPU 61 °C", fill=(255, 255, 255))
    for x in range(160, 320):                 # photographic-ish gradient with noise
        for y in range(0, 200, 2):
            draw.point((x, y), fill=((x * 7 + y * 3) % 256, (y * 5) % 256, (x * y) % 256))
    return image


@pytest.mark.parametrize("quality", ["lossless", "balanced", "economy"])
def test_encode_rect_round_trip(quality):
    image = sample_image()
    for box in ((0, 0, 320, 200), (10, 10, 150, 60), (200, 0, 320, 120)):
        encoded = bsdp.encode_rect(image, box, image.size, quality)
        x, y, w, h, cw, ch, fmt, _ = bsdp.RECT_HEADER.unpack_from(encoded.payload)
        assert (x, y, x + w, y + h) == box and (cw, ch) == image.size
        part = decode(fmt, w, h, encoded.payload[bsdp.RECT_HEADER.size:])
        diff = ImageChops.difference(part, image.crop(box)).getextrema()
        if fmt in (bsdp.FMT_FILL, bsdp.FMT_RGB_ZLIB):
            assert all(high == 0 for _low, high in diff)      # exact
        else:
            assert quality != "lossless" and fmt == bsdp.FMT_JPEG
    assert bsdp.encode_rect(image, (10, 10, 150, 60), image.size, quality).fmt == bsdp.FMT_FILL


def test_encode_rect_respects_the_formats_the_app_has():
    image = sample_image()
    encoded = bsdp.encode_rect(image, (0, 0, 320, 200), image.size, "economy", (bsdp.FMT_RGB_ZLIB,))
    assert encoded.fmt == bsdp.FMT_RGB_ZLIB


def test_sas_and_proofs_are_bound_to_every_input():
    fp, sn, cn, dev = b"f" * 32, b"s" * 32, b"c" * 16, "0123456789abcdef"
    an, pn = b"a" * 32, b"p" * 32
    code = bsdp.sas_code(fp, sn, cn, dev, an, pn)
    assert len(code) == 6 and code.isdigit()
    assert code != bsdp.sas_code(b"g" * 32, sn, cn, dev, an, pn)          # another certificate (a MITM)
    assert code != bsdp.sas_code(fp, sn, cn, dev, pn, an)
    welcome = bsdp.welcome_proof(b"k" * 32, sn, cn, dev, "new", "fp")
    assert welcome not in (bsdp.welcome_proof(b"j" * 32, sn, cn, dev, "new", "fp"),
                           bsdp.welcome_proof(b"k" * 32, sn, cn, dev, "newf", "p"),
                           bsdp.auth_proof(b"k" * 32, sn, cn, dev))
    proof = bsdp.auth_proof(b"k" * 32, sn, cn, dev)
    assert proof != bsdp.auth_proof(b"k" * 32, sn, cn, dev + "0")
    assert proof != bsdp.pair_proof(b"k" * 32, sn, cn, dev)       # labels separate the two uses
    channels = {bsdp.channel_proof(b"k" * 32, sn, cn, dev, seen) for seen in (b"", fp, b"g" * 32)}
    assert len(channels) == 3 and proof not in channels


def build_vectors():
    """Byte-exact vectors the Kotlin tests check (android/app/src/test)."""
    token, server_nonce, client_nonce, dev = bytes(range(32)), bytes(range(32, 64)), bytes(range(64, 80)), \
        "00112233445566778899aabbccddeeff"
    fp, app_code_nonce, server_code_nonce = bytes(range(100, 132)), bytes(range(140, 172)), bytes(range(180, 212))
    image = Image.new("RGB", (4, 2), (1, 2, 3))
    image.putpixel((3, 1), (250, 128, 7))
    rect = bsdp.encode_rect(image, (0, 0, 4, 2), (4, 2), "lossless")
    return {
        "device_id": dev, "token": bsdp.b64e(token), "server_nonce": bsdp.b64e(server_nonce),
        "client_nonce": bsdp.b64e(client_nonce), "fingerprint": bsdp.b64e(fp),
        "auth_proof": bsdp.b64e(bsdp.auth_proof(token, server_nonce, client_nonce, dev)),
        "channel_proof": bsdp.b64e(bsdp.channel_proof(token, server_nonce, client_nonce, dev, fp)),
        "channel_proof_cable": bsdp.b64e(bsdp.channel_proof(token, server_nonce, client_nonce, dev, b"")),
        "pair_proof": bsdp.b64e(bsdp.pair_proof(token, server_nonce, client_nonce, dev)),
        "app_code_nonce": bsdp.b64e(app_code_nonce), "server_code_nonce": bsdp.b64e(server_code_nonce),
        "commitment": bsdp.b64e(bsdp.commitment(app_code_nonce)),
        "sas": bsdp.sas_code(fp, server_nonce, client_nonce, dev, app_code_nonce, server_code_nonce),
        "welcome_proof": bsdp.b64e(bsdp.welcome_proof(token, server_nonce, client_nonce, dev, "",
                                                      bsdp.b64e(fp))),
        "display_id": bsdp.display_id(dev),
        "ping": bsdp.message(bsdp.PING, bsdp.TOKEN_BODY.pack(0x01020304)).hex(),
        "touch": bsdp.touch(bsdp.TOUCH_MOVE, 513, 260, 123456789).hex(),
        "presented": bsdp.message(bsdp.PRESENTED, bsdp.PRESENTED_BODY.pack(77, 12, 1)).hex(),
        "present": bsdp.present(77, (1280, 720)).hex(),
        "brightness": bsdp.message(bsdp.BRIGHTNESS, bytes([55])).hex(),
        "rect_zlib": bsdp.message(bsdp.RECT, rect.payload).hex(),
        "rect_zlib_pixels": [list(image.getpixel((x, y))) for y in range(2) for x in range(4)],
        "rect_fill": bsdp.message(bsdp.RECT, bsdp.rect(8, 9, 10, 11, (64, 48), bsdp.FMT_FILL, b"\x10\x20\x30")).hex(),
        "json_view": bsdp.json_message(bsdp.VIEW, {"w": 1080, "h": 2340}).hex(),
    }


def test_shared_vectors_are_current():
    path = os.path.join(HERE, "data", "bsdp-vectors.json")
    expected = build_vectors()
    if os.environ.get("BSM_WRITE_VECTORS"):
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(expected, handle, indent=1, sort_keys=True)
            handle.write("\n")
    with open(path, encoding="utf-8") as handle:
        assert json.load(handle) == expected


def test_render_size_follows_profile_and_choice():
    assert render_size((2340, 1080), {"performance_profile": "auto"}) == (1280, 591)
    assert render_size((2340, 1080), {"performance_profile": "economy"}) == (960, 443)
    assert render_size((1080, 2340), {"performance_profile": "fluid"}) == (886, 1920)
    assert render_size((2340, 1080), {"android_resolution": "native"}) == (2340, 1080)
    assert render_size((800, 480), {"android_resolution": "1920"}) == (800, 480)     # never upscaled


# ------------------------------------------------------------------ hub

class LanListener:
    """The hub's listener as it would be on a home network: 127.0.0.7 connects as 192.168.0.7.
    The rest of 127.0.0.0/8 stays what it is, programs of this computer."""

    def __init__(self, sock):
        self.sock = sock
        self.fileno, self.close = sock.fileno, sock.close

    def accept(self):
        sock, (address, port) = self.sock.accept()
        return sock, (address.replace("127.0.0.", "192.168.0."), port)


@pytest.fixture
def hub(tmp_path):
    hubs = []

    def make(lan=False, **kwargs):
        made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False, **kwargs)
        port = free_port_pair()
        assert made.listen(port, host="127.0.0.1"), made.error
        if lan:
            made.listener = LanListener(made.listener)
        hubs.append(made)
        return made
    yield make
    for made in hubs:
        made.stop()


def open_ticket(hub_):
    ticket, secret = secrets.token_hex(8), bsdp.b64e(secrets.token_bytes(16))
    hub_.open_pairing(ticket, secret, 60)
    return ticket, secret


def test_identity_is_created_once_and_private(tmp_path, hub):
    first = hub()
    directory = os.path.join(str(tmp_path / "state"), "android")
    assert oct(os.stat(directory).st_mode & 0o777) == "0o700"
    client = Client(first.port)
    assert client.login(*open_ticket(first))
    client.close()
    assert {name: oct(os.stat(os.path.join(directory, name)).st_mode & 0o777) for name in os.listdir(directory)} == \
        dict.fromkeys(("server.key", "server.crt", "server.json", "paired.json"), "0o600")
    fp, server_id = first.identity.fingerprint, first.identity.server_id
    first.stop()
    again = hub()
    assert (again.identity.fingerprint, again.identity.server_id) == (fp, server_id)


def test_discovery_answers_without_secrets(hub):
    made = hub()
    reply = discover(made.port)
    assert reply["name"] == "Test PC" and reply["port"] == made.port and reply["server_id"] == made.identity.server_id
    assert reply["fp"] == made.identity.fingerprint_b64 and reply["pairing"] is False
    assert "token" not in json.dumps(reply) and "secret" not in json.dumps(reply)


def test_pairing_by_ticket_then_authentication(hub):
    made = hub()
    ticket, secret = open_ticket(made)
    client = Client(made.port)
    assert client.login(ticket, secret), client.reject
    assert client.challenge["need"] == "pair" and client.challenge["fp"] == made.identity.fingerprint_b64
    assert len(client.token) == 32 and client.welcome["display_id"] == bsdp.display_id(client.device_id)
    assert client.welcome["fp"] == bsdp.b64e(client.cert_fp)
    assert wait_for(lambda: made.available(client.device_id))
    client.close()
    # The ticket was single use.
    other = Client(made.port)
    assert not other.login(ticket, secret) and other.reject["reason"] == bsdp.R_EXPIRED
    # The paired phone comes back with its token (challenge-response, pinned certificate).
    again = Client(made.port, device_id=client.device_id, token=client.token, pinned=client.cert_fp)
    assert again.login() and again.challenge["need"] == "auth" and "token" not in again.welcome
    paired = made.status()["paired"]
    assert [p["name"] for p in paired] == ["Pixel Test"] and "token" not in json.dumps(paired)
    again.close()


def test_wrong_secrets_are_refused_and_rate_limited(hub):
    made = hub(lan=True)
    ticket, secret = open_ticket(made)
    client = Client(made.port)
    assert client.login(ticket, secret)
    client.close()
    bad = Client(made.port, device_id=client.device_id, token=b"x" * 32)
    assert not bad.login() and bad.reject["reason"] == bsdp.R_AUTH
    stranger = Client(made.port, token=b"y" * 32)       # never paired
    assert not stranger.login() and stranger.reject["reason"] == bsdp.R_UNKNOWN
    wrong_ticket = Client(made.port)
    assert not wrong_ticket.login("0123456789abcdef", secret) and wrong_ticket.reject["reason"] == bsdp.R_EXPIRED
    for _ in range(6):
        attempt = Client(made.port, device_id=client.device_id, token=b"z" * 32)
        try:
            attempt.login()
        except (OSError, ConnectionError, TimeoutError):
            break
        assert wait_for(lambda: not handshake_threads())      # each one is counted before the next
    # Banned now: even the right token is turned away for a while.
    blocked = Client(made.port, device_id=client.device_id, token=client.token)
    with pytest.raises((OSError, ConnectionError, TimeoutError)):
        blocked.login()
    # Not the phone nobody knows, nor the old ticket: the five wrong proofs.
    assert made.counters["auth_failed"] == 6 and made.failures["192.168.0.1"][0] == FAILURES_BEFORE_BAN


def test_app_without_a_channel_proof_needs_its_token(hub):
    made = hub(lan=True)
    client = Client(made.port, legacy=True)
    assert client.login(*open_ticket(made))
    client.close()
    bad = Client(made.port, legacy=True, device_id=client.device_id, token=b"x" * 32)
    assert not bad.login() and bad.reject["reason"] == bsdp.R_AUTH


def test_local_programs_cannot_ban_the_phones_over_adb(hub):
    """All of them, and any program of this computer, connect from 127.0.0.1."""
    made = hub()
    phone = Client(made.port, transport="usb-adb")
    assert phone.login(*open_ticket(made))
    phone.close()
    for _ in range(FAILURES_BEFORE_BAN + 1):
        assert not Client(made.port, device_id=phone.device_id, token=b"x" * 32).login()
    again = Client(made.port, device_id=phone.device_id, token=phone.token)
    assert again.login()
    again.close()


def test_pairing_by_confirmation(hub):
    made = hub()
    client = Client(made.port).connect()
    client.hello()
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("ok", client.pair_confirm()))
    thread.start()
    assert wait_for(lambda: made.status()["requests"])
    request = made.status()["requests"][0]
    assert wait_for(lambda: client.pair_wait) and request["code"] == client.pair_wait["code"]
    assert request["name"] == "Pixel Test"
    made.decide(request["request"], True)
    thread.join(5)
    assert result["ok"] and client.token is not None
    assert made.status()["requests"] == []
    client.close()


def test_code_nonces_are_revealed_only_after_both_commitments(hub):
    """A machine in the middle that knows one side's code cannot look for a nonce that gives
    the other side the same one: what it would try is fixed, or hidden, until too late."""
    made = hub(lan=True)
    client = Client(made.port).connect()
    challenge = client.hello()
    assert "sas_nonce" not in challenge and made.status()["requests"] == []
    client.code_nonce = secrets.token_bytes(32)              # another nonce than the committed one
    client.send_json(bsdp.PAIR, client.confirm_body())
    with pytest.raises(OSError):
        client.recv()
    assert made.status()["requests"] == [] and wait_for(
        lambda: made.failures.get("192.168.0.1", (0,))[0] == 1)
    client.close()


def test_old_app_is_told_to_update_before_pairing_by_code(hub):
    made = hub()
    client = Client(made.port, legacy=True).connect()
    client.hello()
    assert client.pair_confirm() is False and client.reject["reason"] == bsdp.R_VERSION
    assert made.status()["requests"] == [] and made.status()["paired"] == []
    client.close()


@pytest.mark.parametrize("transport", ["wifi", "usb-accessory"])
def test_old_app_keeps_its_pairing(tmp_path, transport):
    """Paired by QR code with an old app, it stays paired, with the old app and the new one."""
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    made.prepare()

    def connect(**kwargs):
        pc_end, phone_end = socket.socketpair()
        link = Link(pc_end, transport="network" if transport == "wifi" else transport, address="phone").start()
        threading.Thread(target=made.handshake, args=(link, b""), daemon=True).start()
        client = Client(sock=phone_end, transport=transport, **kwargs).connect()
        client.hello()
        return client
    first = connect(legacy=True)
    assert first.pair_ticket(*open_ticket(made))
    for legacy in (True, False):
        again = connect(legacy=legacy, device_id=first.device_id, token=first.token)
        assert again.challenge["need"] == "auth" and again.auth()
        assert again.welcome["fp"] == made.identity.fingerprint_b64 and "token" not in again.welcome
        again.close()
    first.close()
    made.stop()


def test_known_phone_pairs_again_and_gets_a_proof(hub):
    """A phone that holds no pin confirms with the codes: the answer proves the old token."""
    made = hub()
    first = Client(made.port)
    assert first.login(*open_ticket(made)) and "proof" not in first.welcome
    first.close()
    again = Client(made.port, device_id=first.device_id, token=first.token).connect()
    assert again.hello()["need"] == "auth"
    thread, result = ask_to_pair(made, again)                # the client checks the proof
    made.decide(made.status()["requests"][0]["request"], True)
    thread.join(5)
    assert result.get("ok") and again.token != first.token
    again.close()


def test_pairing_by_confirmation_can_be_refused(hub):
    made = hub()
    client = Client(made.port).connect()
    client.hello()
    result = {}
    thread = threading.Thread(target=lambda: result.setdefault("ok", client.pair_confirm()))
    thread.start()
    assert wait_for(lambda: made.status()["requests"])
    made.decide(made.status()["requests"][0]["request"], False)
    thread.join(5)
    assert result["ok"] is False and client.reject["reason"] == bsdp.R_DENIED
    assert made.status()["paired"] == []
    client.close()


def test_other_protocol_version_is_told_to_update(hub):
    made = hub()
    client = Client(made.port).connect()
    assert client.hello({"proto": 2}) is None and client.reject["reason"] == bsdp.R_VERSION
    client.close()


def test_handshake_rejects_garbage_and_silence(hub):
    made = hub()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    with socket.create_connection(("127.0.0.1", made.port)) as raw, context.wrap_socket(raw) as sock:
        sock.sendall(b"GET / HTTP/1.1\r\n\r\n")
        sock.settimeout(5)
        assert sock.recv(100) == b""                      # closed, nothing leaked
    with socket.create_connection(("127.0.0.1", made.port)) as raw:     # not even TLS
        raw.sendall(b"hello\r\n")
        raw.settimeout(5)
        try:
            data = raw.recv(100)
        except ConnectionResetError:
            data = b""                                    # reset: closed as well
        # Closed, or a TLS alert record (0x15) first, depending on the OpenSSL build: never BSDP data.
        assert data == b"" or data[0] == 0x15
    assert wait_for(lambda: made.counters["tls_failed"] >= 1, timeout=3)


def test_revoking_drops_the_connection(hub):
    made = hub()
    ticket, secret = open_ticket(made)
    client = Client(made.port)
    assert client.login(ticket, secret)
    assert made.revoke(client.welcome["display_id"]) == [client.device_id]
    assert wait_for(lambda: client.bye is not None or not client.running)
    client.close()
    again = Client(made.port, device_id=client.device_id, token=client.token)
    assert not again.login() and again.reject["reason"] == bsdp.R_UNKNOWN


def test_a_fault_of_the_computer_closes_the_link_without_blaming_the_phone(hub, monkeypatch):
    made = hub(lan=True)
    ticket, secret = open_ticket(made)

    def broken(*_args):
        raise KeyError("a bug")
    monkeypatch.setattr(made.store, "add", broken)
    client = Client(made.port)
    with pytest.raises(OSError):                      # closed at once, not left open
        client.login(ticket, secret)
    assert wait_for(lambda: not made.slots) and made.failures == {}


def test_a_message_before_its_turn_ends_the_handshake(hub):
    made = hub(lan=True)
    ticket, secret = open_ticket(made)
    client = Client(made.port).connect()
    nonce = bsdp.b64d(client.hello()["nonce"])
    proof = bsdp.pair_proof(bsdp.b64d(secret), nonce, bsdp.b64d(client.nonce), client.device_id)
    client.send_json(bsdp.VIEW, {"method": "ticket", "ticket": ticket, "proof": bsdp.b64e(proof)})
    assert wait_for(lambda: made.failures.get("192.168.0.1", (0,))[0] == 1)
    assert made.status()["paired"] == []
    client.close()


def test_a_flood_while_the_code_waits_ends_the_request(hub):
    made = hub(lan=True)
    client = Client(made.port).connect()
    client.hello()
    client.send_json(bsdp.PAIR, client.confirm_body())
    assert wait_for(lambda: made.status()["requests"])
    client.send(bsdp.json_message(bsdp.STATS, {}) * 200)
    assert wait_for(lambda: made.status()["requests"] == [])
    assert wait_for(lambda: made.failures.get("192.168.0.1", (0,))[0] == 1)
    client.close()


def test_a_code_nobody_answers_expires(hub, monkeypatch):
    monkeypatch.setattr("bsmd.displays.android.security.PENDING_SECONDS", 0.6)
    made = hub()
    client = Client(made.port).connect()
    client.hello()
    assert client.pair_confirm(timeout=5) is False and client.reject["reason"] == bsdp.R_EXPIRED
    assert made.status()["paired"] == []
    client.close()


def test_phones_waiting_for_a_session_are_limited(hub, monkeypatch):
    monkeypatch.setattr("bsmd.displays.android.hub.MAX_LINKS", 2)
    made = hub()
    clients = [Client(made.port) for _ in range(3)]
    for client in clients:
        assert client.login(*open_ticket(made))
        assert wait_for(lambda client=client: client.device_id in made.devices())
    assert wait_for(lambda: clients[0].bye == {"reason": bsdp.R_REPLACED})
    assert made.devices() == sorted(client.device_id for client in clients[1:])
    for client in clients:
        client.close()


def test_discovery_answers_only_requests_and_not_too_many(hub):
    clock, judged = [100.0], []
    made = hub(clock=lambda: clock[0])
    made._discovery = lambda judge=made._discovery: judged.append(judge())
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        answers = []

        def ask(data):
            sock.sendto(data, ("127.0.0.1", made.port + 1))

        def read_until(nonce):
            while not answers or answers[-1] != nonce:
                answers.append(json.loads(sock.recv(2048)[6:])["nonce"])
        refused = (b"BSMD!1strange", b"", b"BSMD?1" + b"x" * 59)
        for data in refused:
            ask(data)
        for number in range(DISCOVERY_PER_SECOND + 10):
            ask(b"BSMD?1%d" % number)
        read_until(str(DISCOVERY_PER_SECOND - 1))
        assert wait_for(lambda: len(judged) == len(refused) + DISCOVERY_PER_SECOND + 10)
        clock[0] += 1
        ask(b"BSMD?1next")
        read_until("next")
    assert answers == [*map(str, range(DISCOVERY_PER_SECOND)), "next"]


def test_silent_handshakes_count_and_never_take_every_slot(hub, monkeypatch):
    from bsmd.displays.android import hub as hub_module
    monkeypatch.setattr(hub_module, "HANDSHAKE_TIMEOUT", 1.0)
    made = hub(lan=True)
    silent = [Client(made.port) for _ in range(hub_module.MAX_HANDSHAKES_PER_ADDRESS)]
    try:
        for client in silent:
            client.connect()
        assert wait_for(lambda: len(made.slots) == len(silent))
        other = made._take_slot("192.168.0.9", None)  # another phone still gets in
        made._free_slot(other)
        assert made._take_slot("192.168.0.1", None) is None
        assert wait_for(lambda: made.failures.get("192.168.0.1", (0,))[0] == len(silent))
    finally:
        for client in silent:
            client.close()


def test_pending_requests_belong_to_one_address():
    clock = [0.0]
    window = PairingWindow(lambda: clock[0])
    first, second = (bsdp.Hello.parse(hello_body(device_id=letter * 20)) for letter in "ab")

    def ask(hello, code, address):
        try:
            return window.request(hello, code, address, "wifi")
        except PairingRefused as refusal:
            return refusal.reason
    old = ask(first, "111111", "192.168.0.7")
    assert ask(second, "222222", "192.168.0.7") == bsdp.R_BUSY
    assert ask(first, "222222", "192.168.0.9") == bsdp.R_BUSY and old.wait(0) is None     # not taken over
    assert ask(first, "333333", "192.168.0.7").code == "333333" and old.wait(0) is False
    assert ask(second, "222222", "192.168.0.8").code == "222222"
    assert sorted(entry["code"] for entry in window.public()) == ["222222", "333333"]


def test_codes_waiting_on_the_screen_are_limited():
    window = PairingWindow(lambda: 0.0)

    def ask(number):
        hello = bsdp.Hello.parse(hello_body(device_id=f"{number:020d}"))
        return window.request(hello, "111111", f"192.168.0.{number}", "wifi")
    for number in range(MAX_PENDING):
        ask(number)
    with pytest.raises(PairingRefused) as refusal:
        ask(99)
    assert refusal.value.reason == bsdp.R_BUSY and len(window.public()) == MAX_PENDING


@pytest.mark.parametrize("first", [True, False])
def test_only_the_first_answer_to_a_code_counts(first):
    window = PairingWindow(lambda: 0.0)
    request = window.request(bsdp.Hello.parse(hello_body()), "111111", "192.168.0.7", "wifi")
    window.decide(request.id, first)
    window.decide(request.id, not first)
    assert request.wait(0) is first


def test_a_ticket_works_until_it_expires_and_once():
    clock = [0.0]
    window = PairingWindow(lambda: clock[0])
    window.open("ticket", bsdp.b64e(b"s" * 16), 60)
    clock[0] = 59.9
    assert window.is_open() and window.peek("ticket") == b"s" * 16
    clock[0] = 60.0
    assert not window.is_open() and window.peek("ticket") is None and window.take("ticket") is None
    window.open("ticket", bsdp.b64e(b"s" * 16), 60)
    assert window.take("ticket") == b"s" * 16 and window.take("ticket") is None


def test_the_network_cannot_use_up_the_codes_of_the_cable():
    clock = [0.0]
    window = PairingWindow(lambda: clock[0])

    def ask(number, address, transport):
        hello = bsdp.Hello.parse(hello_body(device_id=f"{number:020d}"))
        return window.request(hello, "111111", address, transport)
    for number in range(CODES_PER_MINUTE - 4):
        window.forget(ask(number, f"192.168.0.{number}", "wifi"))
    for number in range(20, 24):                      # these stay on the screen
        ask(number, f"192.168.0.{number}", "wifi")
    with pytest.raises(PairingRefused):
        ask(30, "192.168.0.30", "wifi")
    for number in range(40, 40 + CODES_PER_MINUTE):
        window.forget(ask(number, "usb:3-1", "usb-accessory"))
    with pytest.raises(PairingRefused) as refusal:    # and the cable has a limit too
        ask(50, "usb:3-1", "usb-accessory")
    assert refusal.value.reason == bsdp.R_RATE


def test_codes_per_minute_are_limited_for_all_addresses():
    clock = [0.0]
    window = PairingWindow(lambda: clock[0])

    def ask(number):
        hello = bsdp.Hello.parse(hello_body(device_id=f"{number:020d}"))
        window.forget(window.request(hello, "111111", f"192.168.0.{number}", "wifi"))
    for number in range(CODES_PER_MINUTE):
        ask(number)
        clock[0] += 1
    with pytest.raises(PairingRefused) as refusal:
        ask(99)
    assert refusal.value.reason == bsdp.R_RATE
    clock[0] = 60.5                                   # the first of them is a minute old
    ask(99)


def test_every_code_nobody_approved_counts(hub):
    """Asking again and again would show enough codes to find the one on the phone."""
    made = hub(lan=True)
    device_id = "0123456789abcdef"
    shown = []
    failures = 0
    try:
        for failures in range(FAILURES_BEFORE_BAN + 3):
            client = Client(made.port, device_id=device_id)
            shown.append(client)
            client.connect()
            client.hello()
            client.send_json(bsdp.PAIR, client.confirm_body())
            assert client.recv().kind == bsdp.PAIR_WAIT
            # The one before is replaced, and counted, as soon as its thread wakes up.
            assert wait_for(lambda n=failures: made.failures.get("192.168.0.1", (0,))[0] == n)
    except OSError:                                   # turned away: no more codes
        pass
    finally:
        for client in shown:
            client.close()
    assert len(shown) == FAILURES_BEFORE_BAN + 2 and shown[-1].challenge is None


def test_refused_pairing_counts_once(hub):
    made = hub(lan=True)
    client = Client(made.port).connect()
    client.hello()
    thread, result = ask_to_pair(made, client)
    made.decide(made.status()["requests"][0]["request"], False)
    thread.join(5)
    assert result["ok"] is False and wait_for(lambda: not handshake_threads())
    assert made.failures["192.168.0.1"][0] == 1
    client.close()


def after_hello(made):
    client = Client(made.port).connect()
    client.hello()
    client.send(b"GET / HTTP/1.1\r\n\r\n")
    return client


def raw(data):
    def start(made):
        sock = socket.create_connection(("127.0.0.1", made.port))
        sock.sendall(data)
        return sock
    return start


@pytest.mark.parametrize("start", [after_hello, raw(b"GET / HTTP/1.1\r\n\r\n"), raw(b""), raw(b"\x16\x03\x01")],
                         ids=["garbage after HELLO", "no TLS", "silence", "silence inside TLS"])
def test_garbage_and_silence_are_failures(hub, monkeypatch, start):
    monkeypatch.setattr("bsmd.displays.android.hub.HANDSHAKE_TIMEOUT", 0.5)
    made = hub(lan=True)
    peer = start(made)
    try:
        assert wait_for(lambda: made.failures.get("192.168.0.1", (0,))[0] == 1)
    finally:
        peer.close()


def test_what_ends_with_the_listener_is_no_failure(hub, monkeypatch):
    monkeypatch.setattr("bsmd.displays.android.hub.HANDSHAKE_TIMEOUT", 0.5)
    made = hub(lan=True)
    silent = raw(b"")(made)
    assert wait_for(lambda: made.slots)
    made.stop_listening()
    assert wait_for(lambda: not handshake_threads()) and made.failures == {}
    silent.close()


def test_refusals_a_phone_meets_by_itself_are_no_failure(hub):
    """An app that tries again after each of them must not ban its address, which may be the
    whole home behind another router."""
    made = hub(lan=True)
    waiting = Client(made.port, source="127.0.0.5").connect()
    waiting.hello()
    thread, _result = ask_to_pair(made, waiting)
    neighbor = Client(made.port, source="127.0.0.6")
    assert neighbor.login(*open_ticket(made))
    neighbor.close()

    def refused(**kwargs):
        return Client(made.port, source="127.0.0.6", **kwargs)
    for _ in range(FAILURES_BEFORE_BAN + 1):
        busy = refused(device_id=waiting.device_id).connect()     # its request is open on another address
        busy.hello()
        assert busy.pair_confirm() is False and busy.reject["reason"] == bsdp.R_BUSY
        old = refused(legacy=True).connect()
        old.hello()
        assert old.pair_confirm() is False and old.reject["reason"] == bsdp.R_VERSION
        stranger = refused(token=b"y" * 32)
        assert not stranger.login() and stranger.reject["reason"] == bsdp.R_UNKNOWN
        late = refused()
        assert not late.login("0123456789abcdef", bsdp.b64e(b"s" * 16)) and late.reject["reason"] == bsdp.R_EXPIRED
        left = refused().connect()                    # the link broke before anything was proven
        left.hello()
        for client in (busy, old, stranger, late, left):
            client.close()
    again = refused(device_id=neighbor.device_id, token=neighbor.token)
    assert again.login() and made.failures == {}
    again.close()
    waiting.close()
    thread.join(5)


def handshake_threads():
    return [thread for thread in threading.enumerate() if thread.name.startswith("android-hs")]


def test_connections_a_phone_did_not_need_are_no_failure(hub):
    """The app tries every address at once and closes the ones that lost before it sends anything."""
    made = hub(lan=True)
    for _ in range(FAILURES_BEFORE_BAN + 1):
        accepted = made.counters["accepted"]
        socket.create_connection(("127.0.0.1", made.port)).close()
        assert wait_for(lambda n=accepted: made.counters["accepted"] == n + 1 and not handshake_threads())
    client = Client(made.port)
    assert client.login(*open_ticket(made))
    client.close()


@pytest.mark.parametrize("start", [b"", b"\x16\x03\x01"])
def test_the_address_with_most_connections_makes_room(hub, start):
    """Connections that say nothing, or stop inside the TLS handshake, keep nobody out; the only
    connection of an address stays, however old."""
    made = hub(lan=True)
    greeted = Client(made.port).connect()
    silent = []

    def crowd(last):
        silent.append(socket.create_connection(("127.0.0.1", made.port), source_address=(f"127.0.0.{last}", 0)))
        silent[-1].sendall(start)
        accepted = len(silent) + 1
        assert wait_for(lambda: made.counters["accepted"] == accepted)
    try:
        assert greeted.hello()["need"] == "pair"
        for last in (4, 2, 2, 2, 3, 3, 3):
            crowd(last)
        time.sleep(0.2)
        client = Client(made.port, source="127.0.0.9")
        assert client.login(*open_ticket(made)), client.reject
        client.close()
        for index, closed in ((1, True), (0, False), (2, False), (4, False)):
            silent[index].settimeout(3 if closed else 0.2)
            with contextlib.nullcontext() if closed else pytest.raises(TimeoutError):
                assert silent[index].recv(1) == b""
        assert wait_for(lambda: len(handshake_threads()) == MAX_HANDSHAKES - 1)
        assert made.failures == {}                    # it did nothing wrong: the computer chose
        assert greeted.pair_ticket(*open_ticket(made))
    finally:
        greeted.close()
        for sock in silent:
            sock.close()


def test_only_connections_make_no_room_for_more(hub):
    made = hub(lan=True)
    singles = [made._take_slot(f"10.0.0.{number}", None) for number in range(MAX_HANDSHAKES)]
    assert all(singles) and made._take_slot("10.0.0.99", None) is None and made.slots == singles
    for slot in singles[:2]:
        made._free_slot(slot)
    pair = [made._take_slot("10.0.0.50", None) for _ in range(2)]
    assert made._take_slot("10.0.0.50", None) is None and made._take_slot("10.0.0.7", None) is None
    assert not any(slot.evicted for slot in singles + pair)


def test_all_of_loopback_is_one_address(hub):
    """A local program has 127.0.0.0/8 for itself: eight connections keep no phone out, and one
    pairing request is all it shows."""
    made = hub(lan=True)
    phone = Client(made.port, source="127.0.0.7")
    assert phone.login(*open_ticket(made))
    phone.close()
    idle = [socket.create_connection(("127.0.0.1", made.port), source_address=(f"127.0.1.{last}", 0))
            for last in range(20, 28)]
    try:
        assert wait_for(lambda: made.counters["accepted"] + made.counters["rejected"] == 1 + len(idle))
        assert len(made.slots) == MAX_HANDSHAKES_PER_ADDRESS
        again = Client(made.port, source="127.0.0.7", device_id=phone.device_id, token=phone.token)
        assert again.login()
        again.close()
    finally:
        for sock in idle:
            sock.close()
    assert wait_for(lambda: not made.slots)
    asking = [Client(made.port, transport="usb-adb", source=f"127.0.1.{last}").connect() for last in (30, 31)]
    for client in asking:
        client.hello()
    thread, _result = ask_to_pair(made, asking[0])
    assert asking[1].pair_confirm() is False and asking[1].reject["reason"] == bsdp.R_BUSY
    for client in asking:
        client.close()
    thread.join(5)


@pytest.mark.parametrize("ending", ["left after HELLO", "unknown device", "old ticket"])
def test_connections_without_a_login_have_a_budget(hub, monkeypatch, caplog, ending):
    """None of these endings is a failure, but each costs a TLS handshake and lines in the log."""
    clock = [1000.0]
    monkeypatch.setattr("bsmd.displays.android.hub.HANDSHAKES_PER_MINUTE", 6)
    made = hub(lan=True, clock=lambda: clock[0])
    phone = Client(made.port, source="127.0.0.7")
    assert phone.login(*open_ticket(made))
    phone.close()

    def come_and_go():
        client = Client(made.port, source="127.0.0.66", token=b"y" * 32 if ending == "unknown device" else None)
        if ending == "left after HELLO":
            client.connect().hello()
            client.close()
        else:
            client.login("0123456789abcdef", bsdp.b64e(b"s" * 16))

    def login():
        again = Client(made.port, source="127.0.0.7", device_id=phone.device_id, token=phone.token)
        ok = again.login()
        again.close()
        return ok
    accepted = made.counters["accepted"]
    with caplog.at_level("INFO", logger="bsmd"):
        for _ in range(12):
            with contextlib.suppress(OSError):
                come_and_go()
            assert wait_for(lambda: not handshake_threads())
    assert made.counters["accepted"] - accepted == 6 and made.failures == {}
    assert len([r for r in caplog.records if "no more for now" in r.getMessage()]) == 1
    assert all(login() for _ in range(8))             # logins do not count, and others are not affected
    clock[0] += 61
    come_and_go()
    assert wait_for(lambda: made.counters["accepted"] - accepted == 6 + 8 + 1)


def test_an_address_cannot_make_the_hub_forget_what_it_spent(hub):
    clock = [1000.0]
    made = hub(clock=lambda: clock[0])
    for table in (made.failures, made.unfinished):
        for _ in range(5):
            made._count(table, "10.0.0.1")
        for number in range(3 * MAX_ADDRESSES_COUNTED):
            clock[0] += 0.01
            assert made._count(table, f"10.1.{number // 256}.{number % 256}") == 1
        assert len(table) == MAX_ADDRESSES_COUNTED and table["10.0.0.1"][0] == 5
    clock[0] += 61
    made._count(made.failures, "10.0.0.2")            # its minute is over: it leaves first
    assert "10.0.0.2" in made.failures and len(made.failures) == MAX_ADDRESSES_COUNTED


@contextlib.contextmanager
def crowding(made, attack):
    """Two other addresses that keep four connections each, opening a new one as soon as one ends."""
    stop = threading.Event()

    def run(source):
        while not stop.is_set():
            with contextlib.suppress(OSError):
                attack(source, stop)
    threads = [threading.Thread(target=run, args=(f"127.0.0.{66 + number % 2}",)) for number in range(8)]
    accepted = made.counters["accepted"]
    for thread in threads:
        thread.start()
    try:
        assert wait_for(lambda: made.counters["accepted"] >= accepted + MAX_HANDSHAKES)
        yield
    finally:
        stop.set()
        for thread in threads:
            thread.join(10)


def attempts_to_connect(made, phone, delay):
    """How many times a paired phone had to try, for each of its connections."""
    needed = []
    for _ in range(12):
        for attempt in range(1, 4):
            client = Client(made.port, source="127.0.0.7", device_id=phone.device_id, token=phone.token)
            with contextlib.suppress(OSError):
                client.sock = socket.create_connection(("127.0.0.1", made.port), source_address=("127.0.0.7", 0))
                time.sleep(delay)
                client.sock = tls_client(client.sock)
                client.cert_fp = made.identity.fingerprint
                client.hello()
                if client.auth():
                    needed.append(attempt)
                    break
            client.close()
        else:
            needed.append(None)
        client.close()
    return needed


def tls_client(raw):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    raw.settimeout(5)
    return context.wrap_socket(raw)


def hold_silently(made):
    def attack(source, stop):
        with socket.create_connection(("127.0.0.1", made.port), source_address=(source, 0)) as sock:
            sock.settimeout(0.05)
            while not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    if not sock.recv(1):
                        return
    return attack


def leave_after_hello(made):
    def attack(source, _stop):
        client = Client(made.port, source=source)
        try:
            client.connect().hello()
        finally:
            client.close()
    return attack


@pytest.mark.parametrize("delay", [0, 0.02])
@pytest.mark.parametrize("attack", [hold_silently, leave_after_hello])
def test_two_addresses_cannot_keep_a_paired_phone_out(hub, attack, delay):
    made = hub(lan=True)
    phone = Client(made.port, source="127.0.0.7")
    assert phone.login(*open_ticket(made))
    phone.close()
    with crowding(made, attack(made)):
        needed = attempts_to_connect(made, phone, delay)
    assert all(attempt in (1, 2) for attempt in needed), needed


def test_pairing_removed_during_the_handshake(hub, caplog):
    made = hub()
    client = Client(made.port)
    assert client.login(*open_ticket(made))
    client.close()
    again = Client(made.port, device_id=client.device_id, token=client.token).connect()
    assert again.hello()["need"] == "auth"
    made.revoke(client.welcome["display_id"])
    with caplog.at_level("ERROR", logger="bsmd"):
        assert again.auth() is False and again.reject["reason"] == bsdp.R_UNKNOWN
    assert not caplog.records
    again.close()


def relay_from_the_cable(made, app, legacy=False):
    """What a hostile USB host does: the phone answers it on the cable, it answers the computer's
    network door with that. Returns the client that stands at the door."""
    door = Client(made.port, device_id=app.device_id, legacy=legacy).connect()
    door.nonce = app.nonce
    door.code_nonce = app.code_nonce
    app.challenge = door.hello()                      # passed on as it came
    body = app.auth_body()                            # app.cert_fp is empty: no TLS on the cable
    if legacy:
        body.pop("channel", None)
    door.send_json(bsdp.AUTH, body)
    door._finish()
    return door


def test_answers_of_a_phone_on_the_cable_are_useless_on_the_network(hub, tmp_path):
    made = hub()
    phone = Client(made.port)
    assert phone.login(*open_ticket(made))
    phone.close()
    for stripped in (False, True):                    # with the proof of the channel, or without it
        on_cable = Client(device_id=phone.device_id, token=phone.token, sock=object())
        door = relay_from_the_cable(made, on_cable, legacy=stripped)
        assert door.welcome is None and door.reject["reason"] == bsdp.R_AUTH, stripped
        door.close()
    honest = Client(made.port, device_id=phone.device_id, token=phone.token, pinned=phone.cert_fp)
    assert honest.login()
    honest.close()


def test_an_updated_app_is_held_to_the_proof_of_the_channel(hub):
    """An old app keeps its pairing; from the first time it sends the proof, it always must."""
    made = hub()
    old = Client(made.port, legacy=True)
    assert old.login(*open_ticket(made))
    old.close()

    def login(legacy):
        client = Client(made.port, device_id=old.device_id, token=old.token, legacy=legacy)
        ok = client.login()
        client.close()
        return ok
    assert login(legacy=True) and login(legacy=True) and login(legacy=False)
    made.stop()
    made = hub()                                      # remembered across a restart
    assert login(legacy=True) is False and login(legacy=False)


def ask_to_pair(made, client):
    """``client`` (after HELLO) waits for the decision in a thread; returns (thread, result)."""
    result = {}

    def run():
        try:
            result["ok"] = client.pair_confirm()
        except OSError as error:                      # the computer closed the link
            result["error"] = error
    thread = threading.Thread(target=run)
    thread.start()
    assert wait_for(lambda: made.status()["requests"])
    return thread, result


def test_abandoned_pairing_counts_as_a_failure(hub):
    made = hub(lan=True)
    client = Client(made.port).connect()
    client.hello()
    client.send_json(bsdp.PAIR, client.confirm_body())
    assert wait_for(lambda: made.status()["requests"])
    client.close()
    assert wait_for(lambda: made.failures.get("192.168.0.1", (0,))[0] == 1)
    assert made.status()["requests"] == []


def pair_by_code(made, client):
    client.connect()
    client.hello()
    thread, result = ask_to_pair(made, client)
    made.decide(made.status()["requests"][0]["request"], True)
    thread.join(5)
    assert result.get("ok"), result
    return client


def stored_devices(made):
    with open(made.store.path, encoding="utf-8") as handle:
        return json.load(handle)["devices"]


def test_pairing_cancelled_on_the_phone_is_undone(hub):
    """The computer allowed first; then the person at the phone saw another code there."""
    made = hub()
    stranger = pair_by_code(made, Client(made.port))
    stranger.send_json(bsdp.BYE, {"reason": "cancelled"})
    assert wait_for(lambda: stored_devices(made) == {})
    stranger.close()

    phone = Client(made.port)
    assert phone.login(*open_ticket(made))
    phone.close()
    before = stored_devices(made)
    again = pair_by_code(made, Client(made.port, device_id=phone.device_id))
    assert stored_devices(made) != before
    again.send_json(bsdp.BYE, {"reason": "cancelled"})
    assert wait_for(lambda: stored_devices(made) == before)
    again.close()
    back = Client(made.port, device_id=phone.device_id, token=phone.token)
    assert back.login()
    back.close()


@pytest.mark.parametrize("messages", [[(bsdp.BYE, {"reason": "paused"})],
                                      [(bsdp.VIEW, {"w": 1280, "h": 720}), (bsdp.BYE, {"reason": "cancelled"})]])
def test_a_pairing_in_use_is_not_undone(hub, messages):
    made = hub()
    client = pair_by_code(made, Client(made.port))
    for kind, body in messages:
        client.send_json(kind, body)
    assert wait_for(lambda: not made.available(client.device_id))
    assert list(stored_devices(made)) == [client.device_id]
    client.close()


def test_a_full_list_gets_back_the_phone_a_cancelled_pairing_pushed_out(tmp_path):
    store = DeviceStore(str(tmp_path / "paired.json"), clock=iter(range(1000)).__next__)
    hellos = [bsdp.Hello.parse(hello_body(device_id=f"{number:020d}")) for number in range(MAX_PAIRED + 1)]
    for hello in hellos[:-1]:
        store.add(hello)
    before = dict(store.devices)
    _token, undo = store.add(hellos[-1])
    assert hellos[0].device_id not in store.devices
    undo()
    undo()                                            # said twice: nothing more happens
    assert store.devices == before

    token, undo = store.add(hellos[-1])               # and one that found its way back meanwhile
    again, _undo = store.add(hellos[0])
    undo()
    assert store.token(hellos[0].device_id) == again != token
    assert hellos[-1].device_id not in store.devices


def test_only_the_pairing_that_was_cancelled_is_undone(tmp_path):
    """Its BYE may come after the window removed the phone, or after it paired by other means."""
    store = DeviceStore(str(tmp_path / "paired.json"))
    hello = bsdp.Hello.parse(hello_body())
    store.add(hello)
    _token, undo = store.add(hello)
    store.revoke(bsdp.display_id(hello.device_id))
    undo()
    assert store.devices == {}
    _token, undo = store.add(hello)
    newer, _undo = store.add(hello)
    undo()
    assert store.token(hello.device_id) == newer


def test_pairings_wait_for_the_disk_and_logins_do_not(hub, monkeypatch):
    from bsmd.displays.android import security
    made = hub()
    write, waited = security.atomic_write_json, []

    def writing(*args, durable=False, **kwargs):
        waited.append(durable)
        write(*args, durable=durable, **kwargs)
    monkeypatch.setattr(security, "atomic_write_json", writing)

    def written():
        done, waited[:] = list(waited), []
        return done
    phone = Client(made.port)
    assert phone.login(*open_ticket(made)) and written() == [True]
    phone.close()
    again = Client(made.port, device_id=phone.device_id, token=phone.token)
    assert again.login() and written() == [False]
    again.close()
    _token, undo = made.store.add(bsdp.Hello.parse(hello_body()))
    undo()
    assert written() == [True, True]
    made.revoke(phone.welcome["display_id"])
    assert written() == [True]


def test_a_cancel_that_arrives_while_the_pairing_is_stored(hub, monkeypatch):
    made = hub()
    add = made.store.add

    def slow_disk(*args):
        link = made.slots[0].link
        result = add(*args)
        client.send_json(bsdp.BYE, {"reason": "cancelled"})
        assert wait_for(lambda: link.bye_reason == "cancelled" and not link.alive)
        return result
    monkeypatch.setattr(made.store, "add", slow_disk)
    client = Client(made.port).connect()
    client.hello()
    thread, result = ask_to_pair(made, client)
    made.decide(made.status()["requests"][0]["request"], True)
    thread.join(5)
    assert not result.get("ok") and wait_for(lambda: not handshake_threads())
    assert stored_devices(made) == {}
    client.close()


def test_switching_the_network_off_ends_a_pairing_in_progress(hub):
    made = hub()
    client = Client(made.port, transport="wifi").connect()
    client.hello()
    thread, result = ask_to_pair(made, client)
    request = made.status()["requests"][0]["request"]
    made.stop_listening()
    made.decide(request, True)                        # too late
    thread.join(5)
    assert not result.get("ok") and made.devices() == []
    client.close()


def test_a_link_of_a_closed_listener_is_not_registered(hub):
    made = hub()
    pc_end, phone_end = socket.socketpair()
    link = Link(pc_end, transport="network", address="192.168.0.7").start()
    stop = threading.Event()
    thread = threading.Thread(target=made.handshake, args=(link, b"", stop), daemon=True)
    thread.start()
    ticket, secret = open_ticket(made)
    client = Client(sock=phone_end, transport="wifi").connect()
    try:
        client.hello()
        stop.set()
        with contextlib.suppress(OSError):            # the answer may still arrive before the link closes
            client.pair_ticket(ticket, secret)
        thread.join(5)
        assert not link.alive and made.devices() == []
    finally:
        made.stop()
        phone_end.close()


def test_ticket_needs_its_secret(hub):
    """The ticket id alone (seen over a shoulder, in a log) pairs nothing and stays usable."""
    made = hub()
    ticket, secret = open_ticket(made)
    client = Client(made.port)
    assert not client.login(ticket, bsdp.b64e(b"x" * 16)) and client.reject["reason"] == bsdp.R_AUTH
    assert made.status()["paired"] == [] and made.pairing.peek(ticket) == bsdp.b64d(secret)


def test_repeated_errors_are_logged_once(hub, caplog):
    made = hub()
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        with caplog.at_level("WARNING", logger="bsmd"):
            for _ in range(3):
                assert made.listen(taken.getsockname()[1], host="127.0.0.1") is False
    assert made.error and len(caplog.records) == 1


@pytest.mark.parametrize("name", ["server.key", "server.crt"])
@pytest.mark.parametrize("content", [b"", b"garbage \xff", None])
def test_damaged_certificate_is_made_again(tmp_path, hub, caplog, name, content):
    first = hub()
    old = first.identity.fingerprint
    first.stop()
    path = tmp_path / "state" / "android" / name
    path.unlink() if content is None else path.write_bytes(content)
    with caplog.at_level("WARNING", logger="bsmd"):
        again = hub()
    assert again.identity.fingerprint != old and "pair again" in caplog.text
    client = Client(again.port)
    assert client.login(*open_ticket(again)) and client.cert_fp == again.identity.fingerprint
    client.close()


def test_paired_phones_survive_a_read_error(tmp_path, hub, monkeypatch):
    made = hub()
    client = Client(made.port)
    assert client.login(*open_ticket(made))
    client.close()
    made.stop()
    state = tmp_path / "state" / "android"
    for name in ("paired.json", "server.json"):
        before = (state / name).read_bytes()

        def denied(path, *args, _name=name, **kwargs):
            if str(path).endswith(_name):
                raise PermissionError(13, "Permission denied", str(path))
            return open(path, *args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr("bsmd.displays.android.security.open", denied, raising=False)
            other = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
            assert other.prepare() is False and "Permission denied" in other.error
        assert (state / name).read_bytes() == before
        assert other.prepare() and len(other.status()["paired"]) == 1      # it heals by itself


def test_damaged_list_of_phones_is_kept_aside(tmp_path, hub, caplog):
    made = hub()
    made.stop()
    path = tmp_path / "state" / "android" / "paired.json"
    path.write_text('{"devices": {"half')
    with caplog.at_level("WARNING", logger="bsmd"):
        again = hub()
    assert again.status()["paired"] == [] and "pair again" in caplog.text
    client = Client(again.port)
    assert client.login(*open_ticket(again))
    client.close()
    assert (path.parent / "paired.json.damaged").read_text() == '{"devices": {"half'


def test_damaged_entries_are_dropped_and_kept_aside(tmp_path, hub, caplog):
    made = hub()
    client = Client(made.port)
    assert client.login(*open_ticket(made))
    client.close()
    made.stop()
    state = tmp_path / "state" / "android"
    data = json.loads((state / "paired.json").read_text())
    data["devices"]["fedcba9876543210"] = {"token": "short", "name": "Broken"}
    data["devices"]["fedcba9876543211"] = {"token": "", "name": "Broken"}       # anyone could prove it
    text = json.dumps(data)
    (state / "paired.json").write_text(text)
    with caplog.at_level("WARNING", logger="bsmd"):
        again = hub()
    assert [entry["name"] for entry in again.status()["paired"]] == ["Pixel Test"]
    assert "2 of 3" in caplog.text and "short" not in caplog.text
    assert (state / "paired.json.damaged").read_text() == text
    assert "Broken" not in (state / "paired.json").read_text()
    again.stop()
    caplog.clear()
    hub()                                             # said once, not at every start
    assert "damaged" not in caplog.text


@pytest.mark.parametrize("content", ['{"server_id": "XYZ"}', '{"server_id": 5}', "[]", "{"])
def test_damaged_server_id_is_reported_and_kept_aside(tmp_path, hub, caplog, content):
    old = hub()
    old.stop()
    path = tmp_path / "state" / "android" / "server.json"
    path.write_text(content)
    with caplog.at_level("WARNING", logger="bsmd"):
        again = hub()
    assert again.identity.server_id != old.identity.server_id and "pair again" in caplog.text
    assert (path.parent / "server.json.damaged").read_text() == content


# ------------------------------------------------------------------ remote access (Tailscale / VPN)

def test_addresses_put_the_home_network_first_and_keep_the_vpn():
    from bsmd.displays.android.hub import order_addresses
    entries = [("zt4hoippeg", "192.168.193.137"), ("docker0", "172.17.0.1"), ("lo", "127.0.0.1"),
               ("enp10s0u4", "192.168.7.1"), ("tailscale0", "100.109.119.104"), ("enp7s0", "192.168.0.235"),
               ("wan0", "8.8.8.8"), ("virbr0", "192.168.122.1"), ("enp7s0", "fe80::1"), ("wlan0", "not an ip"),
               ("wg0", "10.8.0.2"), ("enp7s0", "192.168.0.235")]
    ordered = order_addresses(entries, {"enp7s0"})
    assert [entry["address"] for entry in ordered] == [
        "192.168.0.235",            # the default route: the home network, fastest at home
        "100.109.119.104",          # Tailscale: the way in from anywhere, kept in the short QR list
        "192.168.7.1",              # other local networks
        "192.168.193.137", "10.8.0.2"]   # other VPNs (ZeroTier, WireGuard)
    kinds = {entry["address"]: entry["kind"] for entry in ordered}
    assert kinds["100.109.119.104"] == kinds["10.8.0.2"] == kinds["192.168.193.137"] == "vpn"
    assert kinds["192.168.0.235"] == kinds["192.168.7.1"] == "lan"
    # Public, loopback, bridge and IPv6 addresses never leave the computer.
    assert len(order_addresses([("eth0", f"10.0.0.{n}") for n in range(20)])) == 8


def test_default_route_interfaces_are_read_from_the_kernel_table(tmp_path):
    from bsmd.displays.android.hub import default_route_interfaces
    table = tmp_path / "route"
    table.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                     "enp7s0\t00000000\t0100A8C0\t0003\t0\t0\t100\t00000000\n"
                     "enp7s0\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\n"
                     "tailscale0\t0040A864\t00000000\t0001\t0\t0\t0\t00C0FFFF\n")
    assert default_route_interfaces(str(table)) == {"enp7s0"}
    assert default_route_interfaces(str(tmp_path / "missing")) == set()


def test_vpn_phone_learns_the_addresses_and_is_shown_as_vpn(tmp_path):
    """A phone that came in through Tailscale is labelled VPN, and every WELCOME tells the app
    the computer's addresses, so a phone paired at home finds it through the VPN later."""
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    made.prepare()
    made.network_addresses = lambda: ["192.168.0.235", "100.109.119.104"]
    pc_end, phone_end = socket.socketpair()
    try:
        link = Link(pc_end, transport="network", address="100.125.194.90").start()
        threading.Thread(target=made.handshake, args=(link, b""), daemon=True).start()
        ticket, secret = open_ticket(made)
        client = Client(sock=phone_end, transport="vpn").connect()
        assert client.hello() is not None and client.pair_ticket(ticket, secret), client.reject
        assert client.welcome["addresses"] == ["192.168.0.235", "100.109.119.104"]
        assert wait_for(lambda: made.status()["connected"])
        assert made.status()["connected"][0]["transport"] == "vpn"
        assert made.status()["paired"][0]["last_transport"] == "vpn"
    finally:
        made.stop()
        phone_end.close()


def test_welcome_has_no_addresses_without_network_connections(hub):
    made = hub()                                           # only 127.0.0.1 (adb reverse)
    assert made.network_addresses() == []
    ticket, secret = open_ticket(made)
    client = Client(made.port)
    assert client.login(ticket, secret) and "addresses" not in client.welcome
    client.close()


def test_listening_on_the_network_offers_the_vpn_address(tmp_path, monkeypatch):
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    monkeypatch.setattr(made, "addresses", lambda: [{"iface": "tailscale0", "address": "100.109.119.104",
                                                     "kind": "vpn"}])
    try:
        assert made.listen(free_port_pair(), host="0.0.0.0"), made.error
        assert made.network_addresses() == ["100.109.119.104"]
    finally:
        made.stop()


def test_hello_keeps_the_vpn_transport():
    body = {"proto": 1, "device_id": "d" * 36, "name": "Phone", "transport": "vpn", "nonce": bsdp.b64e(b"n" * 24),
            "view": {"w": 1080, "h": 2400}, "screen": {"w": 1080, "h": 2400}}
    assert bsdp.Hello.parse(body).transport == "vpn"
    assert bsdp.Hello.parse(dict(body, transport="carrier-pigeon")).transport == "other"


def test_service_lets_tailscale_in_and_keeps_the_internet_out():
    unit = os.path.join(os.path.dirname(HERE), "usr/lib/systemd/system/big-screen-monitor-display.service")
    with open(unit, encoding="utf-8") as handle:
        lines = dict(line.split("=", 1) for line in handle.read().splitlines()
                     if line.startswith(("IPAddressAllow=", "IPAddressDeny=")))
    allowed = lines["IPAddressAllow"].split()
    assert lines["IPAddressDeny"].strip() == "any"
    assert "100.64.0.0/10" in allowed                      # Tailscale / Headscale / NetBird
    import ipaddress
    for network in allowed:
        net = ipaddress.ip_network(network)
        assert not net.is_global, network                  # nothing routable on the Internet


def test_link_answers_pings_and_bounds_its_backlog():
    a, b = socket.socketpair()
    link = Link(a, transport="usb-accessory", address="usb").start()
    try:
        b.sendall(bsdp.message(bsdp.PING, bsdp.TOKEN_BODY.pack(99)))
        b.settimeout(3)
        reply = bsdp.Parser().feed(b.recv(100))
        assert reply[0].kind == bsdp.PONG and bsdp.parse_token(reply[0].payload) == 99
        b.sendall(bsdp.json_message(bsdp.STATS, {}) * 80)     # nobody handles them yet
        assert wait_for(lambda: not link.alive, timeout=3)
    finally:
        link.close()
        b.close()


@pytest.mark.parametrize("message", [bsdp.message(bsdp.PING, bsdp.TOKEN_BODY.pack(7)),
                                     bsdp.message(bsdp.PONG, bsdp.TOKEN_BODY.pack(7)),
                                     bsdp.json_message(bsdp.STATS, {"fps": 2}),
                                     bsdp.json_message(bsdp.VIEW, {"w": 1280, "h": 720})])
def test_a_phone_left_in_an_earlier_session_is_told_over_the_network(hub, message):
    made = hub(lan=True)
    client = Client(made.port).connect()
    client.send(message)
    answer = client.recv()
    assert (answer.kind, answer.json()) == (bsdp.BYE, {"reason": "closed"})
    with pytest.raises(OSError):
        client.recv()
    assert made.failures == {}
    client.close()


def test_goodbye_is_answered_over_the_accessory():
    for transport, answered in (("usb-accessory", [bsdp.BYE]), ("wifi", [])):
        a, b = socket.socketpair()
        link = Link(a, transport=transport, address="x").start()
        try:
            b.settimeout(3)
            b.sendall(bsdp.json_message(bsdp.BYE, {"reason": "background"}))
            assert [msg.kind for msg in bsdp.Parser().feed(b.recv(100))] == answered, transport
            assert wait_for(lambda link=link: not link.alive, timeout=3)
        finally:
            link.close()
            b.close()


def test_what_waits_for_a_slow_peer_is_bounded(monkeypatch):
    monkeypatch.setattr("bsmd.displays.android.link.OUTBOX_LIMIT", 4096)
    a, b = socket.socketpair()
    link = Link(a, transport="wifi", address="x")         # not started: nothing leaves
    try:
        link.send(b"x" * 5000)                            # one message is always accepted
        with pytest.raises(DisplayError) as refusal:
            link.send(b"x", timeout=0)
        assert refusal.value.kind == TIMEOUT and link.queued() == 5000
    finally:
        link.close()
        b.close()


def test_pings_of_a_peer_that_never_reads_are_bounded(monkeypatch):
    from bsmd.displays.android import link as link_module
    monkeypatch.setattr(link_module, "OUTBOX_LIMIT", 4096)
    a, b = socket.socketpair()
    link = Link(a, transport="wifi", address="x").start()
    ping = bsdp.message(bsdp.PING, bsdp.TOKEN_BODY.pack(1)) * 1000
    try:
        a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        for _ in range(200):
            b.sendall(ping)
        assert wait_for(lambda: link.bytes_in == 200 * len(ping))
        assert link.alive and link.queued() < 8192
    finally:
        link.close()
        b.close()


# ------------------------------------------------------------------ runtime end to end

@pytest.fixture
def android_runtime(tmp_path):
    started = []

    def start(data=None):
        config = tmp_path / "settings.json"
        made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
        port = free_port_pair()
        assert made.listen(port, host="127.0.0.1")
        # Network off, USB on: the runtime keeps a loopback listener on this port.
        # Animated by default: frames keep coming even on an idle CI machine.
        settings.save(dict(data or {"theme": "brother_away"}, android_port=port), str(config))
        app = FastRuntime(settings.SettingsStore(str(config)), notifier=FakeNotifier(),
                          status_file=str(tmp_path / "run" / "status.json"),
                          state_directory=str(tmp_path / "state"), scan=lambda: [], android=made)
        app.SESSION_LINGER = 1.0
        app.backoff = health.Backoff(base=0.05, cap=0.2, jitter=0)
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault("code", app.run()), daemon=True)
        thread.start()
        started.append((app, thread))
        return app, made, config
    yield start
    for app, thread in started:
        app.stop()
        thread.join(5)


def paired_client(made, **kwargs):
    ticket, secret = open_ticket(made)
    client = Client(made.port, **kwargs)
    assert client.login(ticket, secret), client.reject
    return client


def test_phone_becomes_a_display_with_real_frames(android_runtime):
    app, made, _config = android_runtime()
    client = paired_client(made, view=(1600, 720))
    display = client.welcome["display_id"]
    assert wait_for(lambda: display in app.sessions and app.sessions[display].link.state == health.HEALTHY)
    assert wait_for(lambda: client.frames >= 3, timeout=10)
    session = app.sessions[display]
    assert session.driver.native_size == (1280, 576) and client.canvas.size == (1280, 576)
    assert client.config["orientation"] == "landscape" and client.config["canvas"] == [1280, 576]
    assert session.name() == "Pixel Test"
    # What the phone shows is what the theme drew (lossless over the loopback "cable").
    assert wait_for(lambda: session.stats["frames_sent"] >= 3)
    status = app.status()
    entry = next(d for d in status["displays"] if d["id"] == display)
    assert entry["device"]["driver"] == "android" and entry["capabilities"]["orientation"] == "device"
    assert status["android"]["connected"][0]["in_use"] is True
    client.close()
    assert wait_for(lambda: session.link.state != health.HEALTHY, timeout=10)


def test_rotation_redraws_at_the_new_aspect(android_runtime):
    app, made, _config = android_runtime()
    client = paired_client(made, view=(1280, 720))
    display = client.welcome["display_id"]
    assert wait_for(lambda: client.frames >= 2, timeout=10)
    client.set_view(720, 1280)
    assert wait_for(lambda: client.canvas is not None and client.canvas.size == (720, 1280), timeout=10)
    assert app.sessions[display].driver.native_size == (720, 1280)
    client.close()


def test_touch_swipe_changes_only_this_phones_theme(android_runtime):
    app, made, _config = android_runtime()
    client = paired_client(made, view=(1280, 720))
    display = client.welcome["display_id"]
    assert wait_for(lambda: client.frames >= 2, timeout=10)
    session = app.sessions[display]
    before = session.settings()["theme"]
    client.swipe(1000, 360, 300, 360)
    themes = list(settings.THEME_IDS)
    expected = themes[(themes.index(before) + 1) % len(themes)]
    assert wait_for(lambda: session.settings()["theme"] == expected, timeout=5)
    assert app.store.get()["theme"] == before            # the global setting is untouched
    client.close()


def test_app_menu_commands_are_checked(android_runtime):
    app, made, _config = android_runtime()
    client = paired_client(made)
    display = client.welcome["display_id"]
    assert wait_for(lambda: client.frames >= 2, timeout=10)
    session = app.sessions[display]
    client.command({"cmd": "set", "key": "android_auto_rotate", "value": True})
    assert wait_for(lambda: client.config and client.config["orientation"] == "auto", timeout=5)
    client.command({"cmd": "set", "key": "language", "value": "en"})           # not settable from a phone
    client.command({"cmd": "set", "key": "android_quality", "value": "ultra"})  # invalid value
    client.command({"cmd": "reboot"})                                         # not a command at all
    client.command({"cmd": "menu"})
    assert wait_for(lambda: session.touch.page == "menu", timeout=5)
    assert "language" not in session.touch.overrides.values
    assert "android_quality" not in session.touch.overrides.values
    assert session.driver.stats["dropped_commands"] >= 1
    client.close()


def test_transport_switch_keeps_one_display(android_runtime):
    app, made, _config = android_runtime()
    first = paired_client(made, transport="wifi")
    display = first.welcome["display_id"]
    assert wait_for(lambda: first.frames >= 2, timeout=10)
    # The same phone connects again (USB plugged in): the old link is replaced.
    second = Client(made.port, device_id=first.device_id, token=first.token, transport="usb-tether")
    assert second.login()
    assert wait_for(lambda: first.bye is not None or not first.running, timeout=5)
    assert wait_for(lambda: second.frames >= 2, timeout=10)
    assert [d for d in app.sessions if d.startswith("android-")] == [display]
    frames_first = first.frames
    time.sleep(0.5)
    assert first.frames == frames_first                    # nothing more reaches the old connection
    second.close()


def test_stalled_phone_does_not_block_the_others(android_runtime):
    # An animated theme: there is always a new frame waiting for the stalled phone
    # (a static theme on an idle computer may legitimately send nothing new).
    app, made, _config = android_runtime({"theme": "brother_away"})
    slow = paired_client(made, name="Slow")
    fast = paired_client(made, name="Fast")
    assert wait_for(lambda: slow.frames >= 1 and fast.frames >= 1, timeout=10)
    slow.hold_presented = True                             # this phone stops drawing
    before = fast.frames
    assert wait_for(lambda: fast.frames >= before + 3, timeout=10)
    slow_session = app.sessions[slow.welcome["display_id"]]
    # Two timeouts in a row (6 s each): the stuck phone's session reconnects, and stays out
    # of HEALTHY (it does not flip back on the next frame).
    assert wait_for(lambda: slow_session.recovery_started is not None or slow_session.recoveries, timeout=20)
    assert wait_for(lambda: slow.bye is not None or not slow.running, timeout=5)
    assert any(i["kind"] == "transport_timeout" and i.get("display") == slow_session.id
               for i in app.incidents.recent(100))
    assert app.sessions[fast.welcome["display_id"]].link.state == health.HEALTHY
    slow.close()
    fast.close()


def test_disabled_phone_is_turned_away(android_runtime):
    app, made, config = android_runtime()
    client = paired_client(made)
    display = client.welcome["display_id"]
    assert wait_for(lambda: display in app.sessions)
    data = settings.read_file(str(config))[0]
    data["displays"] = {display: {"enabled": False}}
    settings.save(data, str(config))
    assert wait_for(lambda: display not in app.sessions, timeout=8)
    assert wait_for(lambda: client.bye is not None, timeout=5) and client.bye["reason"] == "disabled"
    assert [(entry["id"], entry["source"]) for entry in app.status()["disabled"]] == [(display, {"profile": "android"})]


def test_a_failing_android_pass_does_not_end_the_supervisor(android_runtime, monkeypatch):
    app, _hub, _config = android_runtime()
    real, errors = app._supervise_android, [RuntimeError("boom")]

    def fail_once():
        if errors:
            raise errors.pop()
        passes.append(True)
        real()

    passes = []
    monkeypatch.setattr(app, "_supervise_android", fail_once)
    assert wait_for(lambda: passes)
    assert "android_error" in [incident["kind"] for incident in app.incidents.recent(100)]


def test_spool_commands_reach_the_hub(android_runtime, tmp_path):
    app, made, _config = android_runtime()
    ticket, secret = secrets.token_hex(8), bsdp.b64e(secrets.token_bytes(16))
    app._spool_command({"action": "android_pair_open", "display": "*", "ticket": ticket, "secret": secret,
                        "seconds": 60})
    assert made.pairing.is_open()
    client = Client(made.port)
    assert client.login(ticket, secret)
    display = client.welcome["display_id"]
    assert wait_for(lambda: display in app.sessions)
    app._spool_command({"action": "android_revoke", "display": display})
    assert display not in app.sessions and made.status()["paired"] == []
    status = json.dumps(app.status())
    assert secret not in status and bsdp.b64e(client.token) not in status
    client.close()


def test_spool_validation_of_android_commands():
    good = {"action": "android_pair_open", "display": "*", "ticket": "0123456789abcdef",
            "secret": bsdp.b64e(b"s" * 16), "seconds": 5000}
    assert settings.validate_command(good)["seconds"] == 900
    assert settings.validate_command(dict(good, secret="short")) is None
    assert settings.validate_command(dict(good, ticket="nothex!!nothex!!")) is None
    assert settings.validate_command({"action": "android_approve", "request": "zz"}) is None
    assert settings.validate_command({"action": "android_revoke", "display": "usb-1-2"}) is None
    assert settings.validate_command({"action": "android_revoke", "display": "android-0123456789ab"})
    assert settings.DISPLAY_ID.match("android-0123456789ab") and not settings.DISPLAY_ID.match("android-XYZ")


# ------------------------------------------------------------------ media controls

def test_media_controls_reach_the_agent_and_only_whitelisted(tmp_path, monkeypatch):
    from bsmd.media import ipc
    from bsmd.media.hub import MediaHub
    monkeypatch.setattr(ipc, "active_seat_uid", lambda *_args: os.getuid())
    path = str(tmp_path / "media.sock")
    media = MediaHub(path)
    media.server = ipc.Server(path, media.on_message, authorize=lambda uid: True)
    assert media.server.start()
    publisher = ipc.Publisher([path])
    received = []
    publisher.on_command = received.append
    publisher.start()
    try:
        publisher.publish({"type": "snapshot", "v": 1, "players": [], "active": None, "volume": {}},
                          coalesce="snapshot")
        assert wait_for(lambda: media.states)
        assert media.command("next") is True
        assert media.command("launch_browser") is False
        media.server.send(os.getuid(), {"type": "command", "action": "rm -rf"})   # forged: dropped by the agent
        assert wait_for(lambda: received == ["next"], timeout=3)
        time.sleep(0.3)
        assert received == ["next"]
    finally:
        publisher.stop()
        media.stop()


def test_touch_bar_shows_media_controls_only_when_they_work():
    class Host:
        snapshot = {"players": [{"bus": "org.mpris.MediaPlayer2.x", "status": "Playing", "title": "Song",
                                 "artist": "Band", "can": {"next": True, "previous": False, "pause": True,
                                                           "play": True, "control": True}}],
                    "active": "org.mpris.MediaPlayer2.x", "volume": {"available": False}}
        sent = []

        def base_settings(self):
            return {"theme": "big_media_player", "touch_media": True}

        def request(self, *args):
            pass

        def wake(self):
            pass

        def name(self):
            return "Phone"

        def state(self):
            return "healthy"

        def media(self):
            return self.snapshot

        def media_command(self, action, value=0.0):
            self.sent.append(action)
            return True

        def brightness_supported(self):
            return True

    host = Host()
    ui = touch.TouchUI(host, thumbnails=False)
    ui.handle(touch.DOWN, 100, 100)
    ui.handle(touch.UP, 100, 100)
    ui.decorate(Image.new("RGB", (1280, 720)), host.base_settings())
    actions = [(action, arg) for _box, action, arg in ui.buttons]
    assert ("media", "next") in actions and ("media", "play_pause") in actions
    assert ("media", "previous") not in actions                      # the player cannot go back
    assert not any(arg in ("volume_up", "mute") for _a, arg in actions)    # no volume control here
    box = next(box for box, action, arg in ui.buttons if arg == "next")
    ui.handle(touch.DOWN, (box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
    ui.handle(touch.UP, (box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
    assert host.sent == ["next"]


def test_driver_refuses_a_dead_link():
    with pytest.raises(DisplayError):
        AndroidDisplay(None)
    a, b = socket.socketpair()
    link = Link(a, transport="wifi", address="x")
    link.hello = bsdp.Hello.parse(hello_body())
    driver = AndroidDisplay(link)
    link.close()
    with pytest.raises(DisplayError):
        driver.open()
    b.close()


@pytest.fixture
def phone_display():
    """An open AndroidDisplay whose clock stands still, and the phone's end of its link."""
    ours, theirs = socket.socketpair()
    link = Link(ours, transport="wifi", address="x")
    link.hello = bsdp.Hello.parse(hello_body())
    driver = AndroidDisplay(link, clock=lambda: 100.0)
    link.start()
    driver.open()
    yield driver, theirs
    link.close()
    theirs.close()


def test_phone_turned_there_and_back_keeps_its_picture(phone_display):
    driver, phone = phone_display
    (width, height), told = driver.view, threading.Event()
    driver.on_command = lambda _name, _body: told.set()
    phone.sendall(bsdp.json_message(bsdp.VIEW, {"w": height, "h": width}) +
                  bsdp.json_message(bsdp.VIEW, {"w": width, "h": height}) +
                  bsdp.json_message(bsdp.COMMAND, {"cmd": "menu"}))
    assert told.wait(5)
    driver.present(sample_image())
    assert driver.view == (width, height)


def test_touches_stay_inside_the_picture(phone_display):
    driver, phone = phone_display
    touched, events = threading.Event(), []
    driver.on_input = lambda event: events.append((event.x, event.y)) or touched.set()
    phone.sendall(bsdp.touch(bsdp.TOUCH_DOWN, 65535, 65535, 1))
    assert touched.wait(5)
    assert events == [(driver.native_size[0] - 1, driver.native_size[1] - 1)]


def test_commands_of_a_phone_are_limited(phone_display):
    driver, phone = phone_display
    received = []
    driver.on_command = lambda name, _body: received.append(name)
    phone.sendall(bsdp.json_message(bsdp.COMMAND, {"cmd": "reboot"}) +
                  bsdp.json_message(bsdp.COMMAND, {"cmd": "menu"}) * (MAX_COMMANDS_PER_SECOND + 5))
    assert wait_for(lambda: sum(driver.stats[key] for key in ("commands", "dropped_commands")) ==
                    MAX_COMMANDS_PER_SECOND + 6)
    assert received == ["menu"] * (MAX_COMMANDS_PER_SECOND - 1)      # the refused one counts too


def test_only_known_numbers_of_a_phone_are_kept(phone_display):
    driver, phone = phone_display
    phone.sendall(bsdp.json_message(bsdp.STATS, {"fps": 30, "battery": "full", "temperature": [1], "note": 5}))
    assert wait_for(lambda: driver.device_stats)
    assert driver.device_stats == {"fps": 30}


@pytest.mark.parametrize("kind", [bsdp.HELLO, bsdp.AUTH, bsdp.PAIR])
def test_a_handshake_message_ends_the_session(phone_display, kind):
    driver, phone = phone_display
    phone.sendall(bsdp.json_message(kind, hello_body()))
    assert wait_for(lambda: not driver.link.alive)


def test_zlib_rect_is_plain_rgb():
    image = Image.new("RGB", (3, 1), (9, 8, 7))
    payload = bsdp.encode_rect(image, (0, 0, 3, 1), (3, 1), "lossless", (bsdp.FMT_RGB_ZLIB,)).payload
    assert zlib.decompress(payload[bsdp.RECT_HEADER.size:]) == bytes([9, 8, 7] * 3)


# ------------------------------------------------------------------ USB accessory (AOA)

from bsmd.displays.android import aoa  # noqa: E402
from bsmd.displays.discovery import UsbDevice  # noqa: E402


def fake_device(root, name, vid, pid, serial="", interfaces=(), product="Phone"):
    path = root / name
    path.mkdir(parents=True)
    for key, value in (("idVendor", f"{vid:04x}"), ("idProduct", f"{pid:04x}"), ("serial", serial),
                       ("busnum", "3"), ("devnum", "7"), ("product", product), ("manufacturer", "Maker")):
        (path / key).write_text(value + "\n")
    for index, (cls, sub, proto) in enumerate(interfaces):
        iface = path / f"{name}:1.{index}"
        iface.mkdir()
        (iface / "bInterfaceClass").write_text(cls)
        (iface / "bInterfaceSubClass").write_text(sub)
        (iface / "bInterfaceProtocol").write_text(proto)


def test_android_phones_are_recognised_by_their_interfaces(tmp_path):
    fake_device(tmp_path, "3-1", 0x04E8, 0x6860, "R58M", [aoa.MTP])              # Samsung, file transfer
    fake_device(tmp_path, "3-2", 0x18D1, 0x4EE7, "PIX", [aoa.ADB])              # Pixel, debugging
    fake_device(tmp_path, "3-3", 0x1908, 0x0102, "", [("ff", "00", "00")])      # AX206 display
    fake_device(tmp_path, "3-4", 0x18D1, 0x2D00, "R58M", [("ff", "ff", "00")])  # already an accessory
    phones = aoa.android_phones(str(tmp_path))
    assert [p["path"] for p in phones] == ["3-1", "3-2"]
    assert phones[0]["serial"] == "R58M" and phones[0]["bus"] == 3 and phones[0]["address"] == 7


class FakeUsbError(Exception):
    pass


class FakeTimeout(FakeUsbError):
    pass


class FakeUsb:
    """Just enough of pyusb (usb.core + usb.util) for AOA."""
    USBTimeoutError, USBError = FakeTimeout, FakeUsbError
    ENDPOINT_IN, ENDPOINT_OUT = 0x80, 0x00

    def __init__(self, device):
        self.device = device
        self.util = self

    def find(self, **_kwargs):
        return self.device

    @staticmethod
    def endpoint_direction(address):
        return address & 0x80

    def claim_interface(self, device, _interface):
        device.claimed = True

    def release_interface(self, device, _interface):
        device.claimed = False
        device.in_use_at_release = device.in_use

    def dispose_resources(self, _device):
        pass

    @staticmethod
    def find_descriptor(intf, custom_match):
        return next((ep for ep in intf if custom_match(ep)), None)


class Endpoint:
    wMaxPacketSize = 512

    def __init__(self, sock, address, device=None):
        self.sock = sock
        self.bEndpointAddress = address
        self.device = device

    def read(self, size, timeout=500):
        self.sock.settimeout(timeout / 1000)
        self.device.in_use += 1
        try:
            data = self.sock.recv(size)
        except socket.timeout:
            raise FakeTimeout() from None
        finally:
            self.device.in_use -= 1
        if not data:
            raise OSError("unplugged")
        return data

    def write(self, data, timeout=3000):
        self.device.writes.append(len(data))
        self.sock.sendall(bytes(data))
        return len(data)


class AccessoryDevice:
    bus, address = 3, 9

    def __init__(self, protocol=2):
        self.protocol = protocol
        self.transfers = []
        self.claimed = False
        self.configured = True
        self.in_use = 0                    # transfers in progress
        self.in_use_at_release = None
        self.writes = []
        self.pc_end, self.phone_end = socket.socketpair()

    def ctrl_transfer(self, request_type, request, value, index, data=None, timeout=None):
        self.transfers.append((request_type, request, index, bytes(data) if isinstance(data, bytes) else data))
        if request == aoa.GET_PROTOCOL:
            return bytes([self.protocol, 0])
        return 0

    def is_kernel_driver_active(self, _interface):
        return False

    def set_configuration(self):
        if self.configured:
            raise FakeUsbError("Resource busy")            # adb holds the other interface
        self.configured = True

    def get_active_configuration(self):
        if not self.configured:
            raise FakeUsbError("Configuration not set")
        return {(0, 0): [Endpoint(self.pc_end, 0x81, self), Endpoint(self.pc_end, 0x01, self)]}

    def unplug(self):
        self.pc_end.close()
        self.phone_end.close()


@pytest.fixture
def bridge():
    made = []

    def start(configured=True):
        device = AccessoryDevice()
        device.configured = configured
        opened = aoa.AccessoryBridge(device, FakeUsb(device), FakeUsb(device))
        made.append((device, opened, opened.open()))
        return made[-1]
    yield start
    for device, opened, sock in made:
        opened.close()
        assert opened.released.wait(5)
        sock.close()
        device.unplug()


def test_accessory_writes_end_with_a_short_packet(bridge):
    device, _bridge, sock = bridge()
    device.phone_end.settimeout(5)
    for writes in ([512, 0], [100], [16384], [16384, 1024, 0]):
        device.writes.clear()
        sock.sendall(b"x" * sum(writes))
        got = 0
        while got < sum(writes):
            got += len(device.phone_end.recv(65536))
        assert wait_for(partial(operator.eq, device.writes, writes)), (writes, device.writes)


def test_accessory_is_configured_only_when_needed(bridge):
    assert bridge(configured=True)[0].claimed
    assert bridge(configured=False)[0].claimed


def test_accessory_is_released_after_its_last_transfer(bridge):
    device, opened, _sock = bridge()
    assert wait_for(lambda: device.in_use == 1)
    opened.close()
    assert opened.released.wait(5)
    assert device.in_use_at_release == 0 and device.claimed is False


def test_idle_accessory_stays_claimed_until_the_app_opens(tmp_path, monkeypatch):
    from bsmd.displays.android import hub as hub_module
    monkeypatch.setattr(hub_module, "HANDSHAKE_TIMEOUT", 0.3)
    device = AccessoryDevice()
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    made.prepare()
    info = UsbDevice(path="3-1", vid=aoa.GOOGLE_VID, pid=0x2D00, serial="R58M", bus=3, address=9)
    clock = [100.0]
    watcher = aoa.AccessoryWatcher(made, usb_core=FakeUsb(device), usb_util=FakeUsb(device),
                                   clock=lambda: clock[0])
    made.aoa = watcher

    def step(**kwargs):
        clock[0] += 2
        watcher.step({"android_usb": True, **kwargs}, [info])
    try:
        step()
        _bridge, link = watcher.bridges["3-1"]
        time.sleep(0.8)
        step()
        assert watcher.bridges["3-1"][1] is link and link.alive
        client = Client(sock=device.phone_end, transport="usb-accessory").connect()
        assert client.hello()["need"] == "pair"
        step(android_usb=False)                       # nobody is connected through it: let it go
        assert wait_for(lambda: not device.claimed)
    finally:
        made.stop()
        device.unplug()


def test_idle_accessory_costs_no_wakeups_of_ours(tmp_path, monkeypatch):
    """A phone may sit on the cable for hours with the app closed."""
    device = AccessoryDevice()
    waits = []
    real_get = queue.Queue.get

    def get(self, block=True, timeout=None):
        if threading.current_thread().name.startswith("android-hs"):
            waits.append(timeout)
        return real_get(self, block, timeout)
    monkeypatch.setattr(queue.Queue, "get", get)
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    bridge = aoa.AccessoryBridge(device, FakeUsb(device), FakeUsb(device))
    link = Link(bridge.open(), transport="usb-accessory", address="usb:3-1").start()
    try:
        made.adopt(link)
        assert wait_for(lambda: waits)
        time.sleep(0.8)
        assert waits == [None] and bridge.theirs.gettimeout() is None
        device.unplug()                               # and the end of the cable still ends everything
        assert bridge.released.wait(3) and wait_for(lambda: not link.alive)
        assert wait_for(lambda: not handshake_threads())
    finally:
        bridge.close()
        link.close()
        made.stop()


def test_a_phone_left_in_an_earlier_session_connects_again_over_the_cable(tmp_path):
    """The service was restarted: the app on the cable cannot see it, and goes on with its PING
    and STATS every five seconds."""
    device = AccessoryDevice()
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    made.prepare()
    info = UsbDevice(path="3-1", vid=aoa.GOOGLE_VID, pid=0x2D00, serial="R58M", bus=3, address=9)
    clock = [100.0]
    watcher = aoa.AccessoryWatcher(made, usb_core=FakeUsb(device), usb_util=FakeUsb(device),
                                   clock=lambda: clock[0])
    made.aoa = watcher
    try:
        watcher.step({"android_usb": True}, [info])
        app = Client(sock=device.phone_end, transport="usb-accessory").connect()
        app.send(bsdp.message(bsdp.PING, bsdp.TOKEN_BODY.pack(7)) + bsdp.json_message(bsdp.STATS, {"fps": 2}))
        assert [app.recv().kind] == [bsdp.BYE]
        app.send_json(bsdp.BYE, {"reason": "closed"})             # what the app answers to it
        assert watcher.bridges["3-1"][0].released.wait(5)
        clock[0] += 2
        watcher.step({"android_usb": True}, [info])
        again = Client(sock=device.phone_end, transport="usb-accessory").connect()
        assert again.hello()["need"] == "pair"
    finally:
        made.stop()
        device.unplug()


def test_usb_error_goes_away_with_the_phone(tmp_path):
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    device = AccessoryDevice()
    usb = FakeUsb(device)

    def denied(*_args):
        raise FakeUsbError("Access denied")
    usb.claim_interface = denied
    found = [UsbDevice(path="3-1", vid=aoa.GOOGLE_VID, pid=0x2D00, serial="R58M", bus=3, address=9)]
    clock = [100.0]
    watcher = aoa.AccessoryWatcher(made, usb_core=usb, usb_util=usb, clock=lambda: clock[0])
    watcher.step({"android_usb": True}, found)
    assert "Access denied" in watcher.error
    found.clear()
    clock[0] += 2
    watcher.step({"android_usb": True}, found)
    assert watcher.error is None
    device.unplug()


@pytest.mark.parametrize("vid,pid,enabled", [
    (aoa.GOOGLE_VID, 0x4EE7, True),                       # a Pixel with USB debugging, not an accessory
    (0x04E8, 0x2D00, True),
    (aoa.GOOGLE_VID, 0x2D00, False),
])
def test_other_usb_devices_are_left_alone(vid, pid, enabled):
    device = AccessoryDevice()
    watcher = aoa.AccessoryWatcher(None, usb_core=FakeUsb(device), usb_util=FakeUsb(device))
    watcher.step({"android_usb": enabled}, [UsbDevice(path="3-1", vid=vid, pid=pid, serial="", bus=3, address=9)])
    assert (device.claimed, watcher.bridges, watcher.error) == (False, {}, None)
    device.unplug()


def test_an_accessory_without_bulk_endpoints_is_released():
    device = AccessoryDevice()
    device.get_active_configuration = lambda: {(0, 0): [Endpoint(device.pc_end, 0x81, device)]}
    watcher = aoa.AccessoryWatcher(None, usb_core=FakeUsb(device), usb_util=FakeUsb(device))
    info = UsbDevice(path="3-1", vid=aoa.GOOGLE_VID, pid=0x2D00, serial="", bus=3, address=9)
    watcher.step({"android_usb": True}, [info])
    assert "bulk endpoints" in watcher.error and watcher.bridges == {} and not device.claimed
    device.unplug()


def test_one_usb_scan_serves_displays_and_phones(tmp_path):
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    offered, scans = [], []
    made.aoa = SimpleNamespace(step=lambda _settings, devices: offered.append(list(devices)), stop=lambda: None)
    plugged = [UsbDevice(path="3-1", vid=aoa.GOOGLE_VID, pid=0x2D00, serial="R58M", bus=3, address=9)]
    config = str(tmp_path / "settings.json")
    settings.save({"android_usb": False}, config)         # no listener in this test
    app = FastRuntime(settings.SettingsStore(config), notifier=FakeNotifier(),
                      status_file=str(tmp_path / "status.json"), state_directory=str(tmp_path / "state"),
                      scan=lambda: scans.append(1) or plugged, android=made)
    try:
        app._supervise()
        assert (offered, len(scans)) == ([plugged], 1)
        plugged = []
        app._last_discovery = -1e9
        app._supervise()
        assert (offered[-1], len(scans)) == ([], 2)
    finally:
        app.stop()
        made.stop()


def test_switch_sends_the_aoa_sequence():
    device = AccessoryDevice()
    assert aoa.switch_to_accessory({"vid": 1, "pid": 2, "bus": 3, "address": 9}, usb_core=FakeUsb(device)) == 2
    requests = [(t[1], t[2]) for t in device.transfers]
    assert requests == [(51, 0)] + [(52, i) for i in range(6)] + [(53, 0)]
    assert device.transfers[2][3] == b"BigScreenMonitorDisplay\0"       # model string the app filters on
    old = AccessoryDevice(protocol=0)
    with pytest.raises(DisplayError):
        aoa.switch_to_accessory({"vid": 1, "pid": 2, "bus": 3, "address": 9}, usb_core=FakeUsb(old))
    assert [t[1] for t in old.transfers] == [51]                       # nothing else sent to it
    for dev in (device, old):
        dev.pc_end.close()
        dev.phone_end.close()


def test_auto_switch_only_for_phones_paired_over_usb(tmp_path):
    fake_device(tmp_path, "3-1", 0x04E8, 0x6860, "KNOWN", [aoa.MTP])
    fake_device(tmp_path, "3-2", 0x04E8, 0x6860, "STRANGER", [aoa.MTP])
    switched = []
    clock = [100.0]
    auto = aoa.AutoSwitcher(str(tmp_path), switch=switched.append, clock=lambda: clock[0])
    status = {"paired": [{"display_id": "android-0123456789ab", "usb": aoa.serial_hash("KNOWN")}]}
    assert [p["serial"] for p in auto.step(status)] == ["KNOWN"]
    assert auto.step(status) == []                                     # once per plug (a minute)
    clock[0] += 61
    assert len(auto.step(status)) == 1
    assert auto.step(status, enabled=False) == [] and aoa.AutoSwitcher(str(tmp_path)).step({"paired": []}) == []
    assert "KNOWN" not in json.dumps(status)                           # only a hash is remembered


def test_accessory_link_pairs_and_is_remembered(tmp_path):
    device = AccessoryDevice()
    made = AndroidHub(str(tmp_path / "state"), host_name="Test PC", usb=False)
    made.prepare()
    info = UsbDevice(path="3-1", vid=aoa.GOOGLE_VID, pid=0x2D00, serial="R58M", bus=3, address=9)
    watcher = aoa.AccessoryWatcher(made, usb_core=FakeUsb(device), usb_util=FakeUsb(device))
    made.aoa = watcher
    try:
        watcher.step({"android_usb": True}, [info])
        assert device.claimed and "3-1" in watcher.bridges
        client = Client(sock=device.phone_end, transport="usb-accessory").connect()
        challenge = client.hello()
        assert challenge["need"] == "pair" and challenge["fp"] == ""          # no TLS on the cable
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault("ok", client.pair_confirm()))
        thread.start()
        assert wait_for(lambda: made.status()["requests"])
        assert made.status()["requests"][0]["transport"] == "usb-accessory"
        made.decide(made.status()["requests"][0]["request"], True)
        thread.join(5)
        assert result["ok"] and wait_for(lambda: made.available(client.device_id))
        assert made.status()["paired"][0]["usb"] == aoa.serial_hash("R58M")
        watcher.step({"android_usb": False}, [info])       # switched off: nothing new adopted
    finally:
        made.stop()
        device.pc_end.close()
        device.phone_end.close()


def test_touch_menu_offers_calibration_only_where_it_exists():
    class Host:
        calibrate = False

        def base_settings(self):
            return {"theme": "standard"}

        def request(self, *args):
            pass

        def wake(self):
            pass

        def name(self):
            return "Phone"

        def state(self):
            return "healthy"

        def can_calibrate(self):
            return self.calibrate

        def device_oriented(self):
            return True

    host = Host()
    ui = touch.TouchUI(host, thumbnails=False)
    ui.command("menu")
    ui.decorate(Image.new("RGB", (1280, 720)), host.base_settings())
    assert "calibrate" not in [action for _box, action, _arg in ui.buttons]
    host.calibrate = True
    ui.decorate(Image.new("RGB", (1280, 720)), host.base_settings())
    assert "calibrate" in [action for _box, action, _arg in ui.buttons]
    ui.command("menu")
    ui._open("orientation", ui.clock())
    ui.decorate(Image.new("RGB", (1280, 720)), host.base_settings())
    assert ("orientation", "auto") in [(a, arg) for _box, a, arg in ui.buttons]     # phones can follow the sensor
