"""Where album covers may come from, what is refused, and what is remembered.

The remote covers come from an HTTP server of the test on the loopback; the
names used here are resolved by the test, never by the network.
"""

import base64
import http.server
import io
import ipaddress
import os
import socket
import ssl
import subprocess
import threading
import time
import urllib.parse

import pytest
from PIL import Image

from bsmd.media import artwork
from test_media import png_bytes, spin_until


# ---------------------------------------------------------------- addresses

@pytest.mark.parametrize("address,public", [
    ("93.184.215.14", True), ("2606:4700::6810:84e5", True), ("::ffff:93.184.215.14", True),
    ("127.0.0.1", False), ("10.1.2.3", False), ("172.16.0.1", False), ("192.168.1.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("100.127.255.254", False), ("0.0.0.0", False),
    ("224.0.0.1", False), ("240.0.0.1", False), ("255.255.255.255", False),
    ("::1", False), ("::", False), ("fe80::1", False), ("fd00::1", False), ("fec0::1", False), ("ff02::1", False),
    ("::ffff:127.0.0.1", False), ("::ffff:192.168.1.1", False), ("::ffff:100.64.0.1", False),
    ("2002:c0a8:101::1", False), ("64:ff9b::c0a8:101", False), ("::192.168.1.1", False)])
def test_only_internet_addresses_are_public(address, public):
    assert artwork.is_public(ipaddress.ip_address(address)) is public


def test_name_with_one_private_address_is_refused(monkeypatch):
    def answer(*addresses):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0)) for address in addresses])
    answer("93.184.215.14", "93.184.215.15")
    assert artwork.public_addresses("cover.example") == ["93.184.215.14", "93.184.215.15"]
    for addresses in (["93.184.215.14", "10.0.0.1"], []):
        answer(*addresses)
        with pytest.raises(artwork.ArtError):
            artwork.public_addresses("cover.example")


# ---------------------------------------------------------------- downloads

@pytest.fixture
def web():
    """(port, seen requests, routes): ``routes[path]`` is called with the handler."""
    seen, routes = [], {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.requestline.split()[1]           # self.path has the first slashes joined
            seen.append((self.headers["Host"], path))
            routes[path.partition("?")[0]](self)

        def log_message(self, *_args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False          # server_close waits for them: no thread outlives the test
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield server.server_address[1], seen, routes
    server.shutdown()
    server.server_close()


def resolve(host):
    """The names of the test are on its server; every other one goes through the real check."""
    return ["127.0.0.1"] if host.endswith(".example") else artwork.public_addresses(host)


def body(data, length=True):
    def respond(handler):
        handler.send_response(200)
        if length:
            handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        try:
            handler.wfile.write(data)
        except ConnectionError:
            pass
    return respond


def redirect(location):
    def respond(handler):
        handler.send_response(302)
        handler.send_header("Location", location)
        handler.end_headers()
    return respond


def test_download_keeps_the_name_and_follows_redirects(web):
    port, seen, routes = web
    routes.update({"/a": redirect("/b"), "/b": redirect(f"http://cdn.example:{port}/c"), "/c": redirect("/d"),
                   "/d": body(b"picture")})
    assert artwork.fetch_remote(f"http://cover.example:{port}/a?size=640", resolve) == b"picture"
    assert seen == [(f"cover.example:{port}", "/a?size=640"), (f"cover.example:{port}", "/b"),
                    (f"cdn.example:{port}", "/c"), (f"cdn.example:{port}", "/d")]


@pytest.mark.parametrize("target", ["http://127.0.0.1:{port}/secret", "http://localhost:{port}/secret",
                                    "http://[::ffff:127.0.0.1]:{port}/secret", "file:///etc/passwd",
                                    "http://user:pw@cover.example:{port}/secret"])
def test_redirect_to_this_computer_is_refused(web, target):
    port, seen, routes = web
    routes.update({"/a": redirect(target.format(port=port)), "/secret": body(b"private")})
    with pytest.raises(artwork.ArtError):
        artwork.fetch_remote(f"http://cover.example:{port}/a", resolve)
    assert [path for _host, path in seen] == ["/a"]


@pytest.mark.parametrize("asked", ["//covers//a", "/a?size=640&x=1", "/a%20b", "/"])
def test_path_is_asked_as_written(web, asked):
    port, seen, routes = web
    routes[asked.partition("?")[0]] = body(b"picture")
    assert artwork.fetch_remote(f"http://cover.example:{port}{asked}", resolve) == b"picture"
    assert [path for _host, path in seen] == [asked]


def test_endless_redirects_stop(web):
    port, seen, routes = web
    routes["/a"] = redirect("/a")
    with pytest.raises(artwork.ArtError, match="too many redirects"):
        artwork.fetch_remote(f"http://cover.example:{port}/a", resolve)
    assert len(seen) == artwork.MAX_REDIRECTS + 1


def test_connection_goes_to_the_checked_address(web, monkeypatch):
    port, _seen, routes = web
    routes["/a"] = body(b"picture")
    answers = iter(["93.184.215.14", "127.0.0.1"])           # a name that changes after the check
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), 0))])
    connected = []

    def connect(address, timeout):
        connected.append(address)
        sock = socket.socket()
        sock.settimeout(timeout)
        sock.connect(("127.0.0.1", port))
        return sock
    monkeypatch.setattr(socket, "create_connection", connect)
    assert artwork.fetch_remote(f"http://cover.example:{port}/a") == b"picture"
    assert connected == [("93.184.215.14", port)] and next(answers) == "127.0.0.1"


@pytest.mark.parametrize("length", [True, False], ids=["announced", "not announced"])
def test_download_size_is_limited(web, monkeypatch, length):
    port, _seen, routes = web
    monkeypatch.setattr(artwork, "MAX_BYTES", 1000)
    routes.update({"/fits": body(b"x" * 1000, length), "/big": body(b"x" * 1001, length)})
    assert len(artwork.fetch_remote(f"http://cover.example:{port}/fits", resolve)) == 1000
    with pytest.raises(artwork.ArtError, match="too large"):
        artwork.fetch_remote(f"http://cover.example:{port}/big", resolve)


@pytest.mark.parametrize("part", ["headers", "body"])
def test_slow_server_does_not_hold_the_download(web, monkeypatch, part):
    port, _seen, routes = web
    monkeypatch.setattr(artwork, "DEADLINE", 0.6)

    def drip(handler):
        handler.wfile.write(b"HTTP/1.0 200 OK\r\n" + (b"\r\n" if part == "body" else b"X-Slow: "))
        try:
            for _ in range(40):
                handler.wfile.write(b"x")
                time.sleep(0.1)
        except ConnectionError:
            pass
    routes["/a"] = drip
    start = time.monotonic()
    with pytest.raises(artwork.ArtError):
        artwork.fetch_remote(f"http://cover.example:{port}/a", resolve)
    assert time.monotonic() - start < 2.5


def test_certificate_must_name_the_host(tmp_path, monkeypatch):
    cert, key = str(tmp_path / "cert.pem"), str(tmp_path / "key.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "2", "-subj", "/CN=cover.example",
                    "-addext", "subjectAltName=DNS:cover.example"], check=True, capture_output=True, timeout=20)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve():
        for _ in range(3):
            raw, _address = listener.accept()
            try:
                with context.wrap_socket(raw, server_side=True) as sock:
                    sock.recv(4096)
                    sock.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 7\r\n\r\npicture")
            except OSError:
                raw.close()
    threading.Thread(target=serve, daemon=True).start()
    try:
        with pytest.raises(artwork.ArtError, match="CERTIFICATE_VERIFY_FAILED"):      # signed by nobody
            artwork.fetch_remote(f"https://cover.example:{port}/a", resolve)
        monkeypatch.setattr(artwork, "_tls_context", lambda: ssl.create_default_context(cafile=cert))
        assert artwork.fetch_remote(f"https://cover.example:{port}/a", resolve) == b"picture"
        with pytest.raises(artwork.ArtError, match="CERTIFICATE_VERIFY_FAILED"):
            artwork.fetch_remote(f"https://other.example:{port}/a", resolve)
    finally:
        listener.close()


# ---------------------------------------------------------------- local files and data URLs

def test_local_covers_that_are_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    picture = tmp_path / "c.png"
    picture.write_bytes(png_bytes())
    assert artwork.fetch(f"file://localhost{picture}") == picture.read_bytes()
    with open(tmp_path / "big.png", "wb") as handle:
        handle.truncate(artwork.MAX_BYTES + 1)
    os.mkfifo(tmp_path / "pipe.png")
    for url in (f"file://otherhost{picture}", "file:c.png", f"file://{tmp_path}/big.png",
                f"file://{tmp_path}/pipe.png", f"file://{picture}%00.png"):
        with pytest.raises(artwork.ArtError):
            artwork.fetch(url)


def test_data_urls_that_are_refused(monkeypatch):
    monkeypatch.setattr(artwork, "MAX_BYTES", 90)
    payload = base64.b64encode(b"x" * 90).decode()
    assert artwork.fetch("data:image/png;base64," + payload) == b"x" * 90
    for url in ("data:text/html;base64," + payload, "data:image/png," + payload,
                "data:image/png;base64," + payload + "A" * 8):
        with pytest.raises(artwork.ArtError):
            artwork.fetch(url)


# ---------------------------------------------------------------- decoding

def test_pixels_are_limited_before_decoding(monkeypatch):
    monkeypatch.setattr(artwork, "MAX_PIXELS", 100 * 100)
    monkeypatch.setattr(artwork, "MAX_WEBP_PIXELS", 50 * 50)
    assert artwork.normalize(png_bytes((100, 100))).size == (100, 100)
    assert artwork.normalize(png_bytes((50, 50), fmt="WEBP")).size == (50, 50)
    for data in (png_bytes((101, 100)), png_bytes((51, 50), fmt="WEBP")):
        with pytest.raises(artwork.ArtError, match="too large"):
            artwork.normalize(data)


@pytest.mark.parametrize("size", [(40, 40), (2000, 2000)])
@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_transparency_is_shown_over_black(mode, size):
    picture = Image.new("RGBA", size, (250, 250, 250, 255))
    picture.paste((250, 250, 250, 0), (0, 0, size[0] // 2, size[1]))
    if mode == "P":
        picture = picture.quantize(8)
    buffer = io.BytesIO()
    (picture if mode == "P" else picture.convert(mode)).save(buffer, "PNG")
    image = artwork.normalize(buffer.getvalue())
    middle = image.height // 2
    assert image.mode == "RGB" and max(image.size) <= artwork.MAX_SIDE
    assert max(image.getpixel((image.width // 4, middle))) < 5
    assert min(image.getpixel((image.width * 3 // 4, middle))) > 240


def test_large_cover_is_reduced_before_transparency(monkeypatch):
    """Guards: memory: the whole picture is never converted."""
    converted = []
    convert = Image.Image.convert

    def record(image, mode=None, *args, **kwargs):
        converted.append(image.size)
        return convert(image, mode, *args, **kwargs)
    data = io.BytesIO()
    Image.new("RGBA", (3000, 3000), (9, 9, 9, 255)).save(data, "PNG")
    monkeypatch.setattr(Image.Image, "convert", record)
    artwork.normalize(data.getvalue())
    assert converted and max(max(size) for size in converted) <= 4 * artwork.MAX_SIDE


# ---------------------------------------------------------------- cache and loader

def loader_for(directory):
    results = []
    loader = artwork.ArtLoader(lambda *args: results.append(args), cache=artwork.ArtCache(str(directory)),
                               schedule=lambda func, *args: func(*args))
    return loader, results


def load(loader, results, url):
    results.clear()
    loader.request(url)
    assert spin_until(lambda: results)
    _url, identifier, image, error = results[0]
    return identifier, image, error


def test_rewritten_local_cover_is_read_again(tmp_path):
    cache, picture = tmp_path / "cache", tmp_path / "cover.png"
    loader, results = loader_for(cache)
    picture.write_bytes(png_bytes(color=(200, 0, 0)))
    red, image, _error = load(loader, results, picture.as_uri())
    assert image.getpixel((0, 0)) == (200, 0, 0)
    assert load(loader, results, picture.as_uri())[0] == red             # unchanged: the same cover
    picture.write_bytes(png_bytes(color=(0, 0, 200)))
    os.utime(picture, ns=(1, 1))
    blue, image, _error = load(loader, results, picture.as_uri())
    assert blue != red and image.getpixel((0, 0)) == (0, 0, 200)
    # The next session finds the file as it is by then, not a copy.
    picture.write_bytes(png_bytes(color=(0, 200, 0)))
    assert load(*loader_for(cache), picture.as_uri())[1].getpixel((0, 0)) == (0, 200, 0)
    assert not cache.exists()


def test_failed_cover_answers_again_and_is_retried_later(tmp_path, monkeypatch):
    asked = []

    def fetch(url):
        asked.append(url)
        if len(asked) == 1:
            raise artwork.ArtError("network down")
        return png_bytes()
    monkeypatch.setattr(artwork, "fetch", fetch)
    loader, results = loader_for(tmp_path)
    url = "https://cover.example/a.png"
    assert load(loader, results, url)[2] == "network down"
    assert load(loader, results, url)[2] == "network down" and len(asked) == 1
    monkeypatch.setattr(artwork, "FAILED_FOR", 0.0)
    assert load(loader, results, url)[1] is not None and len(asked) == 2


def test_damaged_cached_cover_is_downloaded_again(tmp_path, monkeypatch):
    monkeypatch.setattr(artwork, "fetch", lambda _url: png_bytes(color=(1, 2, 3)))
    url = "https://cover.example/a.png"
    cached = tmp_path / f"{artwork.art_id(url)}.png"
    noise = io.BytesIO()
    Image.effect_noise((240, 240), 50).convert("RGB").save(noise, "PNG")
    damaged = bytearray(noise.getvalue())
    damaged[36] ^= 0x55                    # Pillow answers this one with a SyntaxError
    cached.write_bytes(damaged)
    loader, results = loader_for(tmp_path)
    assert load(loader, results, url)[1].getpixel((0, 0)) == (1, 2, 3)
    assert Image.open(cached).getpixel((0, 0)) == (1, 2, 3)


def test_cache_is_private_and_bounded_in_memory(tmp_path):
    cache = artwork.ArtCache(str(tmp_path / "art"))
    for index in range(artwork.MEMORY + 3):
        cache.put(f"id{index}", Image.new("RGB", (2, 2)))
    assert len(cache.memory) == artwork.MEMORY
    assert (tmp_path / "art").stat().st_mode & 0o777 == 0o700


def test_two_covers_load_at_once(tmp_path, monkeypatch):
    release, active, peak = threading.Event(), [], []

    def fetch(url):
        active.append(url)
        peak.append(len(active))
        release.wait(5)
        active.remove(url)
        return png_bytes()
    monkeypatch.setattr(artwork, "fetch", fetch)
    loader, results = loader_for(tmp_path)
    for index in range(6):
        loader.request(f"https://cover.example/{index}.png")
    time.sleep(0.2)
    release.set()
    assert spin_until(lambda: len(results) == 6)
    assert max(peak) <= artwork.ArtLoader.WORKERS


def test_covers_that_wait_are_only_those_in_use(tmp_path, monkeypatch):
    release = threading.Event()

    def fetch(_url):
        release.wait(5)
        return png_bytes()
    monkeypatch.setattr(artwork, "fetch", fetch)
    loader, results = loader_for(tmp_path)
    urls = [f"https://cover.example/{index}.png" for index in range(20)]
    for index, url in enumerate(urls):
        loader.keep({urls[2], url} if index > 2 else set(urls[:3]))        # one player keeps the third
        loader.request(url)
    assert set(loader.pending) == {urls[2], urls[-1]}
    release.set()
    assert spin_until(lambda: {result[0] for result in results} == {*urls[:3], urls[-1]})


def test_failed_covers_are_remembered_without_their_address(tmp_path, monkeypatch):
    """Guards: memory: a data: address carries the picture itself, and urlsplit keeps what it splits."""
    loader, results = loader_for(tmp_path)
    split, urlsplit = [], urllib.parse.urlsplit
    monkeypatch.setattr(urllib.parse, "urlsplit", lambda url, *args: split.append(len(url)) or urlsplit(url, *args))
    for scheme in ("file://", "https://cover.example"):
        assert load(loader, results, f"{scheme}/{'a' * 100_000}")[2] == "address too long"
    url = "data:image/png;base64," + "A" * 100_000
    assert load(loader, results, url)[2]
    assert load(loader, results, url)[2]
    assert max(len(key) + len(error) for key, (error, _when) in loader.failed.items()) < 300
    assert max(split, default=0) <= artwork.MAX_ADDRESS
