"""Album art and video thumbnails from ``mpris:artUrl`` (session agent only).

Sources
    file://  local files the user can read (players write covers to caches);
             regular files only, size limited.
    data:    inline base64 images (some browsers).
    http(s): fetched with a byte limit, a time limit for the whole download and
             at most 3 redirects; every hop must be http(s), and the connection
             goes to an address that was checked: never loopback, private,
             shared (100.64.0.0/10), link-local or multicast, so a player cannot
             make the agent probe the local network. Proxies are not used: they
             would resolve the name themselves. The system resolver keeps its own
             time limit: a lookup in course is not interrupted by ours.
Processing
    Decoded with Pillow under a pixel limit, only common still-image formats,
    reduced to ``MAX_SIDE`` and converted to raw RGB. The service receives
    those pixels, never a file, so it never runs an image decoder on data
    coming from the session.
Cache
    Processed PNGs of remote covers in
    ``$XDG_CACHE_HOME/big-screen-monitor-display/art`` (bounded by count and
    size) plus a small in-memory LRU. A local file stays out of the disk and is
    identified by its time and size too: players write each cover over the last.

Loading runs in worker threads; results return through ``GLib.idle_add``.
"""

import base64
import collections
import contextlib
import hashlib
import io
import ipaddress
import logging
import os
import socket
import stat
import threading
import time
import urllib.parse

from PIL import Image

log = logging.getLogger("bsmd.media")

MAX_SIDE = 240
MAX_BYTES = 6 * 1024 * 1024
MAX_URL = MAX_BYTES * 4 // 3 + 200     # a data: URL carries the image itself
MAX_ADDRESS = 16384                    # a file or http(s) URL; the longest path, percent-encoded, fits
MAX_PIXELS = 40_000_000
MAX_WEBP_PIXELS = 4096 * 4096          # its decoder holds four copies of the image
TIMEOUT = 6.0             # one answer of the server
DEADLINE = 20.0           # the whole download, redirects included, except the name lookups
FAILED_FOR = 60.0         # a cover that failed is asked for again after this
MAX_REDIRECTS = 3
MAX_ERROR = 200           # an error may quote the address, up to MAX_URL long
FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "BMP")
DISK_FILES = 300
DISK_BYTES = 40 * 1024 * 1024
MEMORY = 24
USER_AGENT = "BigScreenMonitorDisplay-art/1.0"


class ArtError(Exception):
    pass


def art_id(url):
    return hashlib.sha1(url.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:20]


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "big-screen-monitor-display", "art")


# ---------------------------------------------------------------- fetching

def is_public(address):
    """True for a unicast address of the internet, also when IPv6 only wraps an IPv4 one."""
    address = getattr(address, "ipv4_mapped", None) or address
    if (address.is_multicast or address.is_reserved or getattr(address, "is_site_local", False)
            or getattr(address, "sixtofour", None) is not None):
        return False
    return address.is_global


def public_addresses(host):
    """The addresses of ``host``; ArtError unless every one of them is public."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise ArtError(f"cannot resolve {host}: {error}") from None
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not addresses or not all(is_public(ipaddress.ip_address(address)) for address in addresses):
        raise ArtError("address not allowed")
    return addresses


def split_address(url):
    if len(url) > MAX_ADDRESS:             # urlsplit remembers the last 128 addresses whole
        raise ArtError("address too long")
    return urllib.parse.urlsplit(url)


def check_remote_url(url):
    try:
        parsed = split_address(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as error:
        raise ArtError(f"bad URL: {error}") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ArtError("only http(s) URLs are fetched")
    if parsed.username or parsed.password:
        raise ArtError("credentials in URL")
    return parsed, port


class _Wire(io.RawIOBase):
    """The connected socket as http.client uses it, with one deadline over every read."""

    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline

    def makefile(self, _mode):
        return io.BufferedReader(_Wire(self.sock, self.deadline))

    def sendall(self, data):
        self.sock.sendall(data)

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(_time_left(self.deadline))
        return self.sock.recv_into(buffer)


def _time_left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("the server is too slow")
    return min(TIMEOUT, left)


def _tls_context():
    import ssl
    return ssl.create_default_context()


def _connect(addresses, port, deadline):
    problem = None
    for address in addresses:
        try:
            return socket.create_connection((address, port), timeout=_time_left(deadline))
        except OSError as error:
            problem = error
    raise problem


def _get(parsed, port, addresses, deadline):
    """(status, Location, body) of one hop. Only ``addresses`` are connected to; the
    name serves for the Host header and for the certificate."""
    import http.client            # loaded with the first remote cover only
    connection = http.client.HTTPConnection(parsed.hostname, port)
    if parsed.scheme == "https":
        connection.default_port = http.client.HTTPS_PORT
    sock = _connect(addresses, port, deadline)
    try:
        if parsed.scheme == "https":
            sock.settimeout(_time_left(deadline))
            sock = _tls_context().wrap_socket(sock, server_hostname=parsed.hostname)
        connection.sock = _Wire(sock, deadline)
        target = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        connection.request("GET", urllib.parse.quote(target, safe="/?&=%:@!$'()*+,;~[]"),
                           headers={"User-Agent": USER_AGENT, "Accept": "image/*", "Connection": "close"})
        with connection.getresponse() as response:
            if response.status != 200:
                return response.status, response.headers.get("Location"), b""
            length = response.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > MAX_BYTES:
                raise ArtError("image too large")
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ArtError("image too large")
            return response.status, None, data
    except http.client.HTTPException as error:
        raise ArtError(f"download failed: {error!r}") from None
    finally:
        sock.close()


def fetch_remote(url, resolve=public_addresses):
    deadline = time.monotonic() + DEADLINE
    for _hop in range(MAX_REDIRECTS + 1):
        parsed, port = check_remote_url(url)
        try:
            status, location, data = _get(parsed, port, resolve(parsed.hostname), deadline)
        except (OSError, ValueError) as error:
            raise ArtError(f"download failed: {error}") from None
        if status == 200:
            return data
        if status not in (301, 302, 303, 307, 308) or not location:
            raise ArtError(f"HTTP {status}")
        url = urllib.parse.urljoin(url, location)
    raise ArtError("too many redirects")


def local_file(url):
    """(path, identifier) of a ``file://`` cover."""
    parsed = split_address(url)
    if parsed.netloc not in ("", "localhost"):
        raise ArtError("the file is on another computer")
    path = urllib.parse.unquote(parsed.path)
    if not os.path.isabs(path):
        raise ArtError("relative path")
    try:
        info = os.stat(path)
    except OSError as error:
        raise ArtError(f"cannot read {path}: {error.strerror}") from None
    except ValueError:
        raise ArtError("bad path") from None
    if not stat.S_ISREG(info.st_mode):
        raise ArtError("not a regular file")
    if info.st_size > MAX_BYTES:
        raise ArtError("image too large")
    return path, art_id(f"{url}\n{info.st_mtime_ns}\n{info.st_size}")


def read_local(path):
    try:
        # Without blocking: the file may have become a pipe since local_file looked at it.
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ArtError("not a regular file")
            return handle.read(MAX_BYTES)
    except OSError as error:
        raise ArtError(f"cannot read {path}: {error.strerror}") from None


def read_data_url(url):
    header, _, payload = url.partition(",")
    if ";base64" not in header or not header.startswith("data:image/"):
        raise ArtError("unsupported data URL")
    if len(payload) > MAX_BYTES * 4 // 3 + 4:
        raise ArtError("image too large")
    try:
        return base64.b64decode(payload, validate=False)
    except ValueError:
        raise ArtError("bad base64") from None


def is_local(url):
    return url[:5].lower() == "file:"


def fetch(url):
    scheme = url.partition(":")[0][:20].lower()
    if scheme == "file":
        return read_local(local_file(url)[0])
    if scheme == "data":
        return read_data_url(url)
    if scheme in ("http", "https"):
        return fetch_remote(url)
    raise ArtError(f"unsupported scheme {scheme!r}")


_DECODING = threading.Lock()       # a cover near MAX_PIXELS takes 160 MB: one at a time


def normalize(data, max_side=MAX_SIDE):
    """Validated, reduced RGB image from encoded bytes."""
    try:
        with _DECODING, Image.open(io.BytesIO(data), formats=FORMATS) as image:
            if image.width * image.height > (MAX_WEBP_PIXELS if image.format == "WEBP" else MAX_PIXELS):
                raise ArtError("image too large")
            image.draft("RGB", (max_side * 2, max_side * 2))
            if image.mode not in ("RGB", "L"):
                # Pillow converts the whole image to weigh transparency: sample it down first.
                image.thumbnail((max_side * 4, max_side * 4), Image.Resampling.NEAREST)
                image = image.convert("RGBA")
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            if image.mode == "RGBA":
                image = Image.alpha_composite(Image.new("RGBA", image.size, (0, 0, 0, 255)), image)
            return image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError) as error:
        raise ArtError(f"invalid image: {error}") from None


def to_message(identifier, image):
    return {"type": "art", "id": identifier, "w": image.width, "h": image.height,
            "rgb": base64.b64encode(image.tobytes()).decode("ascii")}


# ---------------------------------------------------------------- cache + loader

class ArtCache:
    def __init__(self, directory=None):
        self.directory = directory or cache_dir()
        self.memory = collections.OrderedDict()
        self.lock = threading.Lock()

    def recall(self, identifier):
        """The image if it is in memory."""
        with self.lock:
            image = self.memory.get(identifier)
            if image is not None:
                self.memory.move_to_end(identifier)
            return image

    def get(self, identifier):
        image = self.recall(identifier)
        if image is not None:
            return image
        path = os.path.join(self.directory, f"{identifier}.png")
        try:
            with Image.open(path, formats=("PNG",)) as cached:
                image = cached.convert("RGB")
            os.utime(path)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, SyntaxError) as error:       # damaged: downloaded again
            log.debug("art cache file %s dropped: %s", identifier, error)
            with contextlib.suppress(OSError):
                os.unlink(path)
            return None
        self.remember(identifier, image)
        return image

    def put(self, identifier, image):
        self.remember(identifier, image)
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            tmp = os.path.join(self.directory, f".{identifier}.tmp")
            image.save(tmp, "PNG", optimize=False)
            os.replace(tmp, os.path.join(self.directory, f"{identifier}.png"))
            self.prune()
        except OSError as error:
            log.debug("art cache write failed: %s", error)

    def remember(self, identifier, image):
        with self.lock:
            self.memory[identifier] = image
            self.memory.move_to_end(identifier)
            while len(self.memory) > MEMORY:
                self.memory.popitem(last=False)

    def prune(self):
        try:
            entries = [(entry.stat().st_mtime, entry.stat().st_size, entry.path)
                       for entry in os.scandir(self.directory) if entry.name.endswith(".png")]
        except OSError:
            return
        entries.sort()
        total = sum(size for _m, size, _p in entries)
        while entries and (len(entries) > DISK_FILES or total > DISK_BYTES):
            _mtime, size, path = entries.pop(0)
            total -= size
            try:
                os.unlink(path)
            except OSError:
                pass

    def usage(self):
        try:
            entries = [entry.stat().st_size for entry in os.scandir(self.directory) if entry.name.endswith(".png")]
        except OSError:
            return 0, 0
        return len(entries), sum(entries)

    def clear(self):
        with self.lock:
            self.memory.clear()
        try:
            for entry in os.scandir(self.directory):
                if entry.name.endswith(".png"):
                    os.unlink(entry.path)
        except OSError:
            pass


class ArtLoader:
    """Loads URLs in background threads (at most ``WORKERS`` at once, newest first).

    ``on_done(url, identifier, image_or_None, error)`` is called on the GLib main
    loop after every ``request``; two for a cover being loaded share one answer.
    """

    WORKERS = 2

    def __init__(self, on_done, cache=None, schedule=None):
        self.on_done = on_done
        self.cache = cache or ArtCache()
        self.schedule = schedule
        self.pending = collections.OrderedDict()      # url -> None
        self.running = set()
        self.failed = {}                              # id of a remote cover -> (error, when)
        self.lock = threading.Lock()

    def _post(self, *args):
        if self.schedule:
            self.schedule(self.on_done, *args)
        else:
            from gi.repository import GLib
            GLib.idle_add(lambda: self.on_done(*args) and False)

    def keep(self, urls):
        """Forget the covers that wait for a worker and are not in ``urls``: nobody
        shows them any more, and each address may carry the image itself."""
        with self.lock:
            for url in self.pending.keys() - urls:
                del self.pending[url]

    def request(self, url):
        identifier = art_id(url)
        with self.lock:
            error, when = self.failed.get(identifier, ("", 0.0))
            if error and time.monotonic() - when > FAILED_FOR:
                del self.failed[identifier]
                error = ""
            if not error:
                # A local file may have changed since the read in course began: read it once more.
                if url not in self.running or is_local(url):
                    self.pending[url] = None
                    self.pending.move_to_end(url, last=False)
                    self._start_workers()
                return
        self._post(url, identifier, None, error)

    def _start_workers(self):
        for url in list(self.pending):
            if len(self.running) >= self.WORKERS:
                return
            if url in self.running:
                continue
            del self.pending[url]
            self.running.add(url)
            threading.Thread(target=self._work, args=(url,), name="art", daemon=True).start()

    def _load(self, url):
        """(identifier, image) of ``url``, from the cache when it is there."""
        if is_local(url):
            path, identifier = local_file(url)
            image = self.cache.recall(identifier)
            if image is None:
                image = normalize(read_local(path))
                self.cache.remember(identifier, image)
            return identifier, image
        identifier = art_id(url)
        image = self.cache.get(identifier)
        if image is None:
            image = normalize(fetch(url))
            self.cache.put(identifier, image)
        return identifier, image

    def _work(self, url):
        identifier, image, error = art_id(url), None, ""
        try:
            identifier, image = self._load(url)
        except ArtError as problem:
            error = str(problem)
        except Exception as problem:  # noqa: BLE001 - a broken image must not kill the agent
            error = repr(problem)
        error = error[:MAX_ERROR]
        if error:
            log.info("album art unavailable (%s): %s", url[:120], error)
        with self.lock:
            self.running.discard(url)
            if error and not is_local(url):
                self.failed[identifier] = (error, time.monotonic())
                if len(self.failed) > 200:
                    self.failed.pop(next(iter(self.failed)))
            # Before the next worker starts: a newer read of the same file must answer last.
            self._post(url, identifier, image, error)
            self._start_workers()

    def retry_failed(self):
        with self.lock:
            self.failed.clear()
