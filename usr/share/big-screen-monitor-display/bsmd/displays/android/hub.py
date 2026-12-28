"""Where Android apps reach the service: listeners, handshake, pairing, links.

Network (opt-in, ``android_network``): TCP ``android_port`` (7717) with TLS
1.2+, and a UDP responder on the next port so apps find the computer on the
local network without mDNS. Nothing is listened on while the option is off.
Private VPNs count as local networks: Tailscale/Headscale (100.64.0.0/10),
ZeroTier, WireGuard. Their addresses go into the QR code and into WELCOME, so
a phone paired at home keeps reaching the computer through the VPN anywhere.

USB: Android Open Accessory links (:mod:`.aoa`) are handed in by
:meth:`AndroidHub.adopt` and go through the same handshake (no TLS: the
cable is the channel, the device token still authenticates).

After the handshake an authenticated :class:`~.link.Link` waits in
``links`` until the display session of that device claims it
(:meth:`claim`). A device that connects again (Wi-Fi -> USB, a new app
start) replaces its previous link: the old one is closed, so frames and
touches of an earlier connection can never reach the new one, and the device
keeps one display (its id comes from the device, not the transport).
"""

import collections
import contextlib
import hmac
import ipaddress
import json
import logging
import queue
import secrets
import select
import socket
import ssl
import threading
import time

from ..base import DISCONNECTED, PROTOCOL, TIMEOUT, DisplayError
from . import protocol as bsdp
from .link import Link
from .security import DeviceStore, PairingRefused, PairingWindow, ServerIdentity

log = logging.getLogger("bsmd")

DISCOVERY_REQUEST = b"BSMD?1"
HANDSHAKE_TIMEOUT = 10.0
MAX_HANDSHAKES = 8
MAX_HANDSHAKES_PER_ADDRESS = 4
MAX_LINKS = 16
# From one network address. A phone on bad Wi-Fi tries about seven times a minute.
HANDSHAKES_PER_MINUTE = 60
FAILURES_BEFORE_BAN = 5
BAN_SECONDS = 60.0
MAX_ADDRESSES_COUNTED = 256
DISCOVERY_PER_SECOND = 20
MAX_ADDRESSES = 8
# Tailscale, Headscale and NetBird hand out addresses of the shared (CGNAT)
# range: neither "private" nor "global" for ipaddress, but just as local.
CGNAT = ipaddress.ip_network("100.64.0.0/10")
VPN_INTERFACES = ("tailscale", "wg", "zt", "tun", "tap", "nebula", "netbird", "wt0")
SKIPPED_INTERFACES = ("lo", "docker", "veth", "virbr", "br-", "podman", "cni", "flannel", "lxcbr", "lxdbr",
                      "vboxnet", "vmnet")


def default_route_interfaces(path="/proc/net/route"):
    """Interfaces holding an IPv4 default route (the way to the home network comes first)."""
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            rows = [line.split() for line in handle.readlines()[1:]]
    except OSError:
        return set()
    return {row[0] for row in rows if len(row) > 7 and row[1] == "00000000" and row[7] == "00000000"}


def order_addresses(entries, default_ifaces=()):
    """Reachable IPv4 addresses of this computer, best first, as ``{iface, address, kind}``.

    ``entries`` are ``(interface, address)`` pairs. Loopback, public, multicast
    and container/VM bridge addresses are dropped. ``kind`` is ``vpn`` for
    Tailscale-like (100.64.0.0/10) addresses and VPN interfaces, ``lan`` for the
    rest. Order: the default-route network, then Tailscale-like VPNs (the way
    in from anywhere), then other networks, then other VPNs; so a short list
    (the QR code) still carries the VPN address.
    """
    ranked = []
    seen = set()
    for index, (iface, text) in enumerate(entries):
        if not iface or iface.startswith(SKIPPED_INTERFACES):
            continue
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            continue
        if ip.version != 4 or ip.is_loopback or ip.is_multicast or ip.is_unspecified or text in seen:
            continue
        cgnat = ip in CGNAT
        if not (ip.is_private or cgnat):
            continue
        seen.add(text)
        vpn = cgnat or iface.startswith(VPN_INTERFACES)
        if iface in default_ifaces and not vpn:
            rank = 0
        elif cgnat:
            rank = 1
        elif not vpn:
            rank = 2
        else:
            rank = 3
        ranked.append((rank, index, {"iface": iface, "address": text, "kind": "vpn" if vpn else "lan"}))
    ranked.sort(key=lambda item: item[:2])
    return [entry for _rank, _index, entry in ranked][:MAX_ADDRESSES]


class Guess(Exception):
    """The peer had a proof wrong, or showed a code that nobody approved."""


class Slot:
    """One network connection that has not finished its handshake."""

    def __init__(self, address, sock):
        self.address = address
        self.sock = sock
        self.link = None
        self.evicted = False

    @property
    def silent(self):
        """Nobody knows yet who is there."""
        return self.link is None or self.link.hello is None

    def evict(self):
        self.evicted = True
        try:
            # Not SSLSocket.shutdown(), which would take the TLS state away from its thread.
            socket.socket.shutdown(self.sock, socket.SHUT_RDWR)
        except OSError:
            pass


class AndroidHub:
    def __init__(self, state_directory, on_link=None, clock=time.monotonic, host_name=None,
                 identity=None, store=None, usb=True):
        import os
        self.directory = os.path.join(state_directory, "android")
        self.identity = identity or ServerIdentity(self.directory, host_name)
        self.store = store
        self.pairing = PairingWindow(clock)
        self.on_link = on_link            # called (device id) when a link is ready to be claimed
        self.clock = clock
        self.lock = threading.Lock()
        self.links = {}                   # device id -> Link (authenticated)
        self.claimed = {}                 # device id -> Link handed to a session
        self.slots = []                   # handshakes in progress over the network, oldest first
        # Of the last minute, address -> (count, since): handshakes that did not authenticate,
        # whatever the reason, and among them the failures that get the address banned.
        self.unfinished = {}
        self.failures = {}
        self.stop_event = threading.Event()   # of the current listener; its links and threads keep it
        self.listener = None
        self.udp = None
        self.port = None
        self.host = None
        self.thread = None
        self.error = None
        self.ready = False
        self.counters = {"accepted": 0, "rejected": 0, "paired": 0, "auth_failed": 0, "tls_failed": 0,
                         "discovery": 0}
        # Phones that switched to USB accessory mode (bsmd/displays/android/aoa.py).
        if usb:
            from .aoa import AccessoryWatcher
            self.aoa = AccessoryWatcher(self, clock=clock)
        else:
            self.aoa = None

    # ------------------------------------------------------------ lifecycle
    def prepare(self):
        """Load or create the identity and the paired-device store."""
        if self.ready:
            return True
        import os
        try:
            self.identity.load()
            if self.store is None:
                self.store = DeviceStore(os.path.join(self.directory, "paired.json"))
            self.ready = True
            self.error = None
        except Exception as error:  # noqa: BLE001 - reported in the status, never fatal
            self._report(f"identity: {error}")
        return self.ready

    def _report(self, error):
        """Keep ``error`` for the status; logged once, however often the attempt is repeated."""
        if error != self.error:
            log.warning("android: %s", error)
        self.error = error

    def listen(self, port, host="0.0.0.0"):
        """Start (or move) the network listener; False when it cannot."""
        if not self.prepare():
            return False
        if self.listener is not None and self.port == port and self.host == host:
            return True
        self.stop_listening()
        tcp = udp = None
        try:
            tls = self.identity.tls_context()
            tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
            tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            tcp.bind((host, port))
            tcp.listen(16)
            tcp.setblocking(False)
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            udp.bind((host, port + 1))
            udp.setblocking(False)
        except OSError as error:
            for sock in (tcp, udp):
                if sock is not None:
                    sock.close()
            self._report(f"cannot listen on port {port}: {error.strerror or error}")
            return False
        self.listener, self.udp, self.port, self.host, self.tls = tcp, udp, port, host, tls
        self.stop_event = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._accept_loop, args=(self.stop_event,), name="android-listen",
                                       daemon=True)
        self.thread.start()
        log.info("android: listening on %s TCP %d (TLS) and UDP %d (discovery)", host, port, port + 1)
        return True

    def stop_listening(self):
        self.stop_event.set()
        thread, self.thread = self.thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        for sock in (self.listener, self.udp):
            if sock is not None:
                sock.close()
        self.listener = self.udp = None
        self.port = self.host = None
        # Network links end with the listener; USB accessory links stay.
        for dev_id, link in self._all_links():
            if not link.transport.startswith("usb-accessory"):
                self._drop(dev_id, link, "network connections switched off")

    def stop(self):
        self.stop_listening()
        for dev_id, link in self._all_links():
            self._drop(dev_id, link, "service stopping", bye="shutdown")
        if self.aoa is not None:
            self.aoa.stop()

    def _all_links(self):
        with self.lock:
            return list(self.links.items()) + list(self.claimed.items())

    def _drop(self, dev_id, link, reason, bye=None):
        with self.lock:
            if self.links.get(dev_id) is link:
                del self.links[dev_id]
            if self.claimed.get(dev_id) is link:
                del self.claimed[dev_id]
        link.close(reason, bye=bye)

    # ------------------------------------------------------------ sessions
    def available(self, dev_id):
        """A live link (waiting or in use) exists for ``dev_id``."""
        with self.lock:
            link = self.links.get(dev_id) or self.claimed.get(dev_id)
        return link is not None and link.alive

    def devices(self):
        """Device ids with a live link (display sessions should exist for them)."""
        with self.lock:
            items = list(self.links.items()) + list(self.claimed.items())
        return sorted({dev_id for dev_id, link in items if link.alive})

    def claim(self, dev_id):
        """The waiting link of ``dev_id`` (now owned by the caller), or None."""
        with self.lock:
            link = self.links.pop(dev_id, None)
            if link is None or not link.alive:
                return None
            old = self.claimed.get(dev_id)
            self.claimed[dev_id] = link
        if old is not None and old is not link:
            old.close("replaced by a newer connection")
        return link

    def release(self, dev_id, link):
        with self.lock:
            if self.claimed.get(dev_id) is link:
                del self.claimed[dev_id]

    def disconnect(self, dev_id, reason):
        """Close every link of ``dev_id`` telling the app why (display switched off)."""
        for key, link in self._all_links():
            if key == dev_id:
                self._drop(key, link, f"display {reason}", bye=reason)

    def hello(self, dev_id):
        with self.lock:
            link = self.links.get(dev_id) or self.claimed.get(dev_id)
        return link.hello if link is not None else None

    # ------------------------------------------------------------ commands
    def open_pairing(self, ticket, secret, seconds):
        self.prepare()
        self.pairing.open(ticket, secret, seconds)
        log.info("android: pairing window open for %ds", seconds)

    def close_pairing(self):
        self.pairing.close()

    def decide(self, request_id, approved):
        return self.pairing.decide(request_id, approved)

    def revoke(self, display_id):
        if not self.prepare():
            return []
        victims = self.store.revoke(display_id)
        for dev_id in victims:
            for key, link in self._all_links():
                if key == dev_id:
                    self._drop(key, link, "pairing removed", bye=bsdp.R_REVOKED)
        if victims:
            log.info("android: pairing of %s removed", display_id)
        return victims

    # ------------------------------------------------------------ network
    def _accept_loop(self, stop):
        while not stop.is_set():
            try:
                ready, _, _ = select.select([self.listener, self.udp], [], [], 0.5)
            except (OSError, ValueError):
                break
            if self.udp in ready:
                self._discovery()
            if self.listener in ready:
                try:
                    sock, addr = self.listener.accept()
                except OSError:
                    stop.wait(0.2)            # out of descriptors: the listener stays readable
                    continue
                # Any program of this computer has all of 127.0.0.0/8, and it is one address here.
                address = "127.0.0.1" if ipaddress.ip_address(addr[0]).is_loopback else addr[0]
                slot = self._take_slot(address, sock)
                if slot is None:
                    self.counters["rejected"] += 1
                    sock.close()
                    continue
                self.counters["accepted"] += 1
                threading.Thread(target=self._serve_tcp, args=(slot, stop),
                                 name=f"android-hs:{address}", daemon=True).start()

    def _take_slot(self, address, sock):
        """A handshake slot for ``address``, or None. When all are taken, the address that holds
        the most gives one up, as long as it still holds no fewer than ``address`` then does: the
        only connection of an address never makes room for another one."""
        with self.lock:
            held = collections.Counter(slot.address for slot in self.slots)
            if held[address] >= MAX_HANDSHAKES_PER_ADDRESS or \
                    self._counted(self.failures, address) >= FAILURES_BEFORE_BAN or \
                    self._counted(self.unfinished, address) >= HANDSHAKES_PER_MINUTE:
                return None
            if len(self.slots) >= MAX_HANDSHAKES:
                fullest = max(held, key=held.get)
                if held[fullest] - 1 < held[address] + 1:
                    return None
                own = [slot for slot in self.slots if slot.address == fullest]
                gone = next((slot for slot in own if slot.silent), own[0])
                self.slots.remove(gone)
                gone.evict()
            slot = Slot(address, sock)
            self.slots.append(slot)
            return slot

    def _free_slot(self, slot):
        with self.lock:
            if slot in self.slots:             # not when it had to give way
                self.slots.remove(slot)

    def _discovery(self):
        try:
            data, addr = self.udp.recvfrom(512)
        except OSError:
            return
        if not data.startswith(DISCOVERY_REQUEST) or len(data) > 64:
            return
        now = self.clock()
        window = getattr(self, "_disc_window", (now, 0))
        if now - window[0] >= 1.0:
            window = (now, 0)
        if window[1] >= DISCOVERY_PER_SECOND:
            return
        self._disc_window = (now, window[1] + 1)
        self.counters["discovery"] += 1
        reply = {"proto": bsdp.VERSION, "server_id": self.identity.server_id, "name": self.identity.name,
                 "port": self.port, "fp": self.identity.fingerprint_b64, "pairing": self.pairing.is_open(),
                 "nonce": data[len(DISCOVERY_REQUEST):].decode("ascii", "replace")[:32]}
        try:
            self.udp.sendto(b"BSMD!1" + json.dumps(reply, separators=(",", ":")).encode("utf-8"), addr)
        except OSError:
            pass

    def _counted(self, table, address):
        """What ``table`` counted for ``address`` in the last minute (``lock`` held)."""
        count, since = table.get(address, (0, 0.0))
        if count and self.clock() - since > BAN_SECONDS:
            del table[address]
            return 0
        return count

    def _count(self, table, address):
        """Counts one more for ``address``; returns the new count."""
        with self.lock:
            now = self.clock()
            count = self._counted(table, address) + 1
            if address not in table and len(table) >= MAX_ADDRESSES_COUNTED:
                # One whose minute is over, or else the lowest count: an address that spent its
                # share is not forgotten because many others show up once.
                del table[min(table, key=lambda key: (now - table[key][1] <= BAN_SECONDS, *table[key]))]
            table[address] = (count, table[address][1] if count > 1 else now)
            return count

    def _serve_tcp(self, slot, stop):
        sock, address = slot.sock, slot.address
        # Every phone over adb, and every program of this computer, comes from there: a ban
        # would hit the wrong one.
        loopback = address == "127.0.0.1"
        spoke = failed = False
        try:
            sock.settimeout(HANDSHAKE_TIMEOUT)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            try:
                if not sock.recv(1, socket.MSG_PEEK):
                    # The app tries all addresses at once and drops the slower ones: this is how
                    # they end, without any cost of TLS, so it is not counted.
                    sock.close()
                    return
                spoke = True
                with self.lock:           # wrapping moves the descriptor to another object
                    slot.sock = sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
                sock.do_handshake()
            except (ssl.SSLError, OSError) as error:
                sock.close()
                if not slot.evicted:
                    self.counters["tls_failed"] += 1
                    log.info("android %s: TLS handshake failed: %s", address, error)
                # Garbage or silence, not a connection that broke.
                failed = isinstance(error, (ssl.SSLError, TimeoutError)) and not isinstance(
                    error, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
                return
            slot.link = Link(sock, transport="usb-adb" if loopback else "network", address=address, tls=True,
                             clock=self.clock, expects_hello=True).start()
            failed = self.handshake(slot.link, self.identity.fingerprint, stop)
        finally:
            if failed and not (loopback or slot.evicted or stop.is_set()):
                self._count(self.failures, address)
            authenticated = slot.link is not None and slot.link.device_id is not None
            if spoke and not (loopback or authenticated) and \
                    self._count(self.unfinished, address) == HANDSHAKES_PER_MINUTE:
                log.info("android %s: %d connections without a login in a minute, no more for now", address,
                         HANDSHAKES_PER_MINUTE)
            self._free_slot(slot)

    # ------------------------------------------------------------ handshake
    def adopt(self, link):
        """Run the handshake on a link made elsewhere (USB accessory) in a thread."""
        if not self.prepare():
            link.close("service identity unavailable")
            return
        threading.Thread(target=self.handshake, args=(link, b""), name=f"android-hs:{link.address}",
                         daemon=True).start()

    def handshake(self, link, cert_fp, stop=None):
        """Run the handshake and offer the link to the sessions. ``stop`` is set when the
        listener the link came through closes: nothing more is accepted through it.

        True when the peer failed, which gets its address banned: it guessed (:class:`Guess`),
        sent something malformed or let the time run out. A refusal that a phone meets by
        itself (busy, not paired, another version), a link that broke and a fault of this
        computer are no failure."""
        inbox = queue.Queue(maxsize=16)

        def collect(_link, msg):
            try:
                inbox.put_nowait(msg)
            except queue.Full:
                raise bsdp.ProtocolError("too many messages during the handshake")

        def ended():
            with contextlib.suppress(queue.Full):      # full: nobody is waiting for a message
                inbox.put_nowait(None)
        link.on_end = ended
        link.set_handler(collect)
        ok = failed = False
        try:
            ok = self._handshake(link, cert_fp, inbox, stop)
        except (bsdp.ProtocolError, Guess) as error:
            log.info("android %s: handshake refused: %s", link.address, error)
            failed = True
        except DisplayError as error:
            log.info("android %s: handshake ended: %s", link.address, error)
            failed = error.kind in (TIMEOUT, PROTOCOL)
        except Exception:  # noqa: BLE001 - a fault of this computer: the link must still be closed
            log.exception("android %s: handshake failed", link.address)
        if not ok:
            link.close("handshake failed")
            return failed
        link.on_end = None
        link.set_handler(None)            # messages wait in the backlog for the session
        dev_id = link.device_id
        old = in_use = victim = None
        with self.lock:
            stopped = stop is not None and stop.is_set()
            if not stopped:
                old = self.links.get(dev_id)
                self.links[dev_id] = link
                in_use = self.claimed.get(dev_id)
                if len(self.links) > MAX_LINKS:
                    oldest = min(self.links, key=lambda key: self.links[key].created)
                    victim = self.links.pop(oldest)
        if stopped:
            link.close("network connections switched off")
            return False
        for stale in (old, victim):
            if stale is not None and stale is not link:
                stale.close("replaced by a newer connection", bye=bsdp.R_REPLACED)
        if in_use is not None:
            # The session reconnects and claims this link (transport change, app restart).
            in_use.close("replaced by a newer connection", bye=bsdp.R_REPLACED)
        log.info("android %s: %s ready (%s)", link.address, link.hello.name, link.transport)
        if self.on_link is not None:
            self.on_link(dev_id)
        return False

    def _next(self, link, inbox, timeout, kinds):
        """The next message of ``kinds``; ``timeout`` None waits as long as the link lives."""
        deadline = None if timeout is None else self.clock() + timeout
        while True:
            if not link.alive:
                raise link.error or DisplayError(DISCONNECTED, "link closed")
            try:
                msg = inbox.get(timeout=None if deadline is None else max(0, deadline - self.clock()))
            except queue.Empty:
                raise DisplayError(TIMEOUT, f"{link.address}: no answer during the handshake") from None
            if msg is None:               # the end of the link
                continue
            if msg.kind in (bsdp.STATS, bsdp.PONG):
                continue
            if msg.kind not in kinds:
                raise bsdp.ProtocolError(f"unexpected message 0x{msg.kind:02x} during the handshake")
            return msg

    def _reject(self, link, reason, message=""):
        try:
            link.send(bsdp.json_message(bsdp.REJECT, {"reason": reason, "message": message}), timeout=1.0)
            link.flush(1.0)
        except DisplayError:
            pass
        return False

    def _handshake(self, link, cert_fp, inbox, stop):
        # A phone on the cable may open the app hours after it was plugged in.
        timeout = None if link.transport == "usb-accessory" else HANDSHAKE_TIMEOUT
        body = self._next(link, inbox, timeout, {bsdp.HELLO}).json()
        if bsdp.integer(body.get("proto"), 0, 255) != bsdp.VERSION:
            # Tell the app why (it asks to update) instead of just closing.
            return self._reject(link, bsdp.R_VERSION, f"this computer speaks BSDP {bsdp.VERSION}")
        hello = bsdp.Hello.parse(body)
        if link.transport == "network" and hello.transport in ("wifi", "ethernet", "usb-tether", "vpn"):
            link.transport = hello.transport
        elif link.transport in ("network", "usb-adb") and hello.transport == "usb-adb":
            link.transport = "usb-adb"
        link.hello = hello
        known = self.store.get(hello.device_id)
        server_nonce, code_nonce = secrets.token_bytes(32), secrets.token_bytes(32)
        link.send(bsdp.json_message(bsdp.CHALLENGE, {
            "proto": bsdp.VERSION, "server_id": self.identity.server_id, "name": self.identity.name,
            "nonce": bsdp.b64e(server_nonce), "need": "auth" if known else "pair",
            "pairing": self.pairing.is_open(), "fp": bsdp.b64e(cert_fp) if cert_fp else "",
            "sas_commit": bsdp.b64e(bsdp.commitment(code_nonce))}))
        msg = self._next(link, inbox, HANDSHAKE_TIMEOUT, {bsdp.AUTH, bsdp.PAIR})
        body = msg.json()
        paired = self.store.get(hello.device_id)       # again: it may have been removed meanwhile
        previous = bsdp.b64d(paired["token"], 64) if paired else None
        token = None
        usb = getattr(link, "usb_hash", None)
        bound = False                     # the app proved which channel it is on
        if msg.kind == bsdp.AUTH:
            if previous is None:
                self.counters["auth_failed"] += 1
                return self._reject(link, bsdp.R_UNKNOWN, "this device is not paired with the computer")
            expected = bsdp.auth_proof(previous, server_nonce, hello.nonce, hello.device_id)
            ok = hmac.compare_digest(expected, bsdp.b64d(body.get("proof"), 64))
            bound = "channel" in body
            if bound:
                expected = bsdp.channel_proof(previous, server_nonce, hello.nonce, hello.device_id, cert_fp)
                ok = hmac.compare_digest(expected, bsdp.b64d(body["channel"], 64)) and ok
            elif paired.get("channel_proof"):
                ok = False                # its app always sends one: somebody took it out
            if not ok:
                self.counters["auth_failed"] += 1
                self._reject(link, bsdp.R_AUTH)
                raise Guess("wrong proof of the token")
        elif body.get("method") == "ticket":
            ticket = body.get("ticket")
            secret = self.pairing.peek(ticket)
            if secret is None:
                return self._reject(link, bsdp.R_EXPIRED, "the pairing code expired: show a new one")
            expected = bsdp.pair_proof(secret, server_nonce, hello.nonce, hello.device_id)
            if not hmac.compare_digest(expected, bsdp.b64d(body.get("proof"), 64)):
                self._reject(link, bsdp.R_AUTH)
                raise Guess("wrong proof of the pairing ticket")
            if self.pairing.take(ticket) is None:      # another phone was faster
                return self._reject(link, bsdp.R_EXPIRED, "the pairing code expired: show a new one")
            token, _undo = self.store.add(hello, link.transport, usb)
        elif body.get("method") == "confirm":
            if not hello.commit:
                return self._reject(link, bsdp.R_VERSION, "update the app to pair with a code, or use the QR code")
            app_code_nonce = bsdp.b64d(body.get("reveal"), 64)
            if len(app_code_nonce) < 16 or bsdp.commitment(app_code_nonce) != hello.commit:
                raise bsdp.ProtocolError("the code nonce does not match its commitment")
            code = bsdp.sas_code(cert_fp, server_nonce, hello.nonce, hello.device_id, app_code_nonce, code_nonce)
            try:
                request = self.pairing.request(hello, code, link.address, link.transport)
            except PairingRefused as refusal:
                return self._reject(link, refusal.reason, str(refusal))
            # Revealed only now that the app's nonce is known and the code cannot change any more.
            link.send(bsdp.json_message(bsdp.PAIR_WAIT, {"code": code, "sas_nonce": bsdp.b64e(code_nonce),
                                                         "timeout": int(request.expires - self.clock())}))
            log.info("android %s: %s asks to pair (code %s)", link.address, hello.name, code)
            try:
                while (decision := request.wait(0.5)) is None:
                    if stop is not None and stop.is_set():
                        return False
                    if self.clock() >= request.expires:
                        self._reject(link, bsdp.R_EXPIRED, "nobody answered on the computer")
                        break
                    if not link.alive:
                        break
                    self._drain(inbox)
            finally:
                self.pairing.forget(request)
            if decision is False:
                self._reject(link, bsdp.R_DENIED)
            if not decision:
                raise Guess("the code was not approved")
            token, undo = self.store.add(hello, link.transport, usb)
            link.on_cancelled = undo
            if link.bye_reason == bsdp.CANCELLED:  # said while this computer was storing it
                undo()
                raise DisplayError(DISCONNECTED, "cancelled on the phone")
        else:
            raise bsdp.ProtocolError("unknown pairing method")
        if token is not None:
            self.counters["paired"] += 1
            log.info("android %s: %s paired", link.address, hello.name)
        else:
            self.store.seen(hello.device_id, link.transport, hello.name, usb=usb, channel_proof=bound)
        with self.lock:
            self.failures.pop(link.address, None)
        link.device_id = hello.device_id
        welcome = {"display_id": bsdp.display_id(hello.device_id), "server_id": self.identity.server_id,
                   "name": self.identity.name, "fp": self.identity.fingerprint_b64}
        addresses = self.network_addresses()
        if addresses:
            # The app remembers them: paired at home, it still finds the computer through
            # Tailscale (or another VPN) away from home, without typing an address.
            welcome["addresses"] = addresses
        if token is not None:
            welcome["token"] = bsdp.b64e(token)
        if previous is not None:
            # Over the cable nothing else tells the app that this is the computer it knows.
            welcome["proof"] = bsdp.b64e(bsdp.welcome_proof(previous, server_nonce, hello.nonce, hello.device_id,
                                                            welcome.get("token", ""), welcome["fp"]))
        link.send(bsdp.json_message(bsdp.WELCOME, welcome))
        return True

    @staticmethod
    def _drain(inbox):
        while True:
            try:
                msg = inbox.get_nowait()
            except queue.Empty:
                return
            if msg is not None and msg.kind not in (bsdp.STATS, bsdp.PONG, bsdp.VIEW):
                raise bsdp.ProtocolError("unexpected message while waiting for approval")

    # ------------------------------------------------------------ status
    def addresses(self):
        """Local and VPN IPv4 addresses of this computer (QR code, window, WELCOME); see order_addresses."""
        try:
            import psutil
            entries = [(name, addr.address) for name, addrs in psutil.net_if_addrs().items()
                       for addr in addrs if addr.family == socket.AF_INET]
            return order_addresses(entries, default_route_interfaces())
        except Exception:  # noqa: BLE001
            return []

    def network_addresses(self):
        """Addresses a phone can use over the network now (none while only adb on 127.0.0.1 listens)."""
        if self.listener is None or self.host == "127.0.0.1":
            return []
        return [entry["address"] for entry in self.addresses()]

    def status(self):
        with self.lock:
            links = [(dev_id, link, False) for dev_id, link in self.links.items()] + \
                    [(dev_id, link, True) for dev_id, link in self.claimed.items()]
        return {
            "ready": self.ready,
            "listening": self.listener is not None,
            "network": self.listener is not None and self.host != "127.0.0.1",
            "port": self.port,
            "error": self.error,
            "server_id": self.identity.server_id,
            "name": self.identity.name,
            "fingerprint": self.identity.fingerprint_b64 if self.ready else None,
            "addresses": self.addresses() if self.listener is not None and self.host != "127.0.0.1" else [],
            "pairing_open": self.pairing.is_open(),
            "requests": self.pairing.public(),
            "paired": self.store.public() if self.store is not None else [],
            "usb_error": self.aoa.error if self.aoa is not None else None,
            "connected": [{"display_id": bsdp.display_id(dev_id), "transport": link.transport,
                           "address": link.address, "in_use": in_use, "bytes_in": link.bytes_in,
                           "bytes_out": link.bytes_out}
                          for dev_id, link, in_use in links if link.alive],
            "counters": dict(self.counters),
        }
