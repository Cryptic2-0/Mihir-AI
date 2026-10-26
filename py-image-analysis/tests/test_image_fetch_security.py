"""Drive the real HTTPX/httpcore transport without opening network sockets."""
import asyncio
import socket
import ssl
import threading
import time
from types import SimpleNamespace

import httpcore
import pytest
from httpcore._backends.auto import AutoBackend

from app.core import image_fetch
from tests.conftest import make_image


class WireStream(httpcore.AsyncNetworkStream):
    def __init__(self, response):
        self.response = response
        self.sent = b""
        self.tls = []
        self.closed = False

    async def read(self, max_bytes, timeout=None):
        data, self.response = self.response[:max_bytes], self.response[max_bytes:]
        return data

    async def write(self, buffer, timeout=None):
        self.sent += buffer

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.tls.append((server_hostname, ssl_context.check_hostname, ssl_context.verify_mode))
        return self

    async def aclose(self):
        self.closed = True

    def get_extra_info(self, info):
        return None


def response(body=b"", status="200 OK", headers=()):
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers, "", ""]
    return "\r\n".join(lines).encode() + body


@pytest.fixture
def wire(monkeypatch):
    settings = SimpleNamespace(
        max_upload_bytes=1024 * 1024, ssl_ca_bundle="", ssl_verify=True,
        image_fetch_timeout_seconds=3, image_fetch_max_redirects=3,
        image_fetch_block_private=True, image_fetch_allowed_hosts="",
    )
    monkeypatch.setattr(image_fetch, "get_settings", lambda: settings)
    monkeypatch.setattr(image_fetch, "_decoy_photo", lambda url: None)
    state = SimpleNamespace(settings=settings, dns={}, resolved=[], targets=[], streams=[], responses=[])

    def resolve(host, port, **kwargs):
        state.resolved.append(host)
        addresses = state.dns[host]
        if callable(addresses):
            addresses = addresses()
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM,
                 socket.IPPROTO_TCP, "", (ip, port or 0)) for ip in addresses]

    async def connect(backend, host, port, **kwargs):
        state.targets.append((host, port))
        item = state.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        stream = WireStream(item)
        state.streams.append(stream)
        return stream

    monkeypatch.setattr(image_fetch.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
    return state


@pytest.mark.anyio
async def test_rebinding_pins_tcp_and_preserves_host_tls_and_path(wire, monkeypatch):
    def rebinding_answer():
        return ["93.184.216.34"] if len(wire.resolved) == 1 else ["127.0.0.1"]

    wire.dns["photos.example"] = rebinding_answer
    data = make_image()
    wire.responses = [response(data, headers=["Content-Type: image/png"])]
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9999")
    assert await image_fetch.fetch_image("https://photos.example:8443/a.png?token=abc") == (data, "image/png")
    assert wire.resolved == ["photos.example"]
    assert wire.targets == [("93.184.216.34", 8443)]
    assert b"GET /a.png?token=abc HTTP/1.1\r\n" in wire.streams[0].sent
    assert b"Host: photos.example:8443\r\n" in wire.streams[0].sent
    assert wire.streams[0].tls == [("photos.example", True, ssl.CERT_REQUIRED)]
    assert wire.streams[0].closed


@pytest.mark.anyio
@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
async def test_any_private_dns_answer_prevents_every_connection(wire, address):
    wire.dns["photos.example"] = ["93.184.216.34", address]
    with pytest.raises(image_fetch.ImageFetchError, match="non-public"):
        await image_fetch.fetch_image("https://photos.example/photo")
    assert not wire.targets


@pytest.mark.anyio
async def test_private_redirect_is_rejected_before_connect(wire):
    wire.dns.update({"photos.example": ["93.184.216.34"], "metadata.example": ["169.254.169.254"]})
    wire.responses = [response(status="302 Found", headers=["Location: http://metadata.example/latest"])]
    with pytest.raises(image_fetch.ImageFetchError, match="non-public"):
        await image_fetch.fetch_image("https://photos.example/photo")
    assert wire.targets == [("93.184.216.34", 443)]
    assert wire.resolved == ["photos.example", "metadata.example"]


@pytest.mark.anyio
async def test_redirect_to_same_ip_uses_new_tls_hostname_and_relative_url(wire):
    wire.dns.update({"first.example": ["93.184.216.34"], "second.example": ["93.184.216.34"]})
    data = make_image()
    wire.responses = [
        response(status="302 Found", headers=["Location: https://second.example/folder/photo"]),
        response(status="302 Found", headers=["Location: ../final"]),
        response(data, headers=["Content-Type: application/octet-stream"]),
    ]
    assert await image_fetch.fetch_image("https://first.example/start") == (data, "image/png")
    assert wire.targets == [("93.184.216.34", 443)] * 3
    assert [stream.tls[0][0] for stream in wire.streams] == ["first.example", "second.example", "second.example"]
    assert b"GET /final HTTP/1.1" in wire.streams[2].sent
    assert b"Host: second.example" in wire.streams[2].sent


@pytest.mark.anyio
async def test_connection_failure_falls_back_only_to_other_validated_ips(wire):
    wire.dns["photos.example"] = ["2606:4700:4700::1111", "93.184.216.34"]
    wire.responses = [httpcore.ConnectError("unavailable"), response(make_image())]
    await image_fetch.fetch_image("https://photos.example/photo")
    assert wire.targets == [("2606:4700:4700::1111", 443), ("93.184.216.34", 443)]
    assert wire.resolved == ["photos.example"]


@pytest.mark.anyio
async def test_size_limit_still_stops_stream(wire):
    wire.dns["photos.example"] = ["93.184.216.34"]
    wire.settings.max_upload_bytes = 2
    wire.responses = [response(make_image())]
    with pytest.raises(image_fetch.ImageFetchError, match="maximum download size"):
        await image_fetch.fetch_image("http://photos.example/photo")
    assert wire.streams[0].closed


@pytest.mark.anyio
async def test_redirect_budget_is_unchanged(wire):
    wire.dns["photos.example"] = ["93.184.216.34"]
    wire.settings.image_fetch_max_redirects = 1
    wire.responses = [response(status="302 Found", headers=["Location: /next"])] * 2
    with pytest.raises(image_fetch.ImageFetchError, match="Too many redirects"):
        await image_fetch.fetch_image("http://photos.example/photo")
    assert len(wire.targets) == 2


@pytest.mark.anyio
async def test_decoy_bytes_bypass_http_unchanged(wire, monkeypatch):
    monkeypatch.setattr(image_fetch, "_decoy_photo", lambda url: (b"stored", "image/jpeg"))
    assert await image_fetch.fetch_image("decoy://123") == (b"stored", "image/jpeg")
    assert not wire.targets and not wire.resolved


@pytest.mark.anyio
async def test_tls_context_construction_does_not_block_event_loop(wire, monkeypatch):
    original = image_fetch._PinnedTransport
    main_thread = threading.get_ident()
    threads = []

    def construct(*args):
        threads.append(threading.get_ident())
        time.sleep(0.06)
        return original(*args)

    monkeypatch.setattr(image_fetch, "_PinnedTransport", construct)
    wire.dns["photos.example"] = ["93.184.216.34"]
    wire.responses = [response(make_image())]
    task = asyncio.create_task(image_fetch.fetch_image("https://photos.example/photo"))
    ticks = 0
    while not task.done():
        ticks += 1
        await asyncio.sleep(0.005)
    await task
    assert ticks >= 4
    assert threads and all(thread != main_thread for thread in threads)


@pytest.mark.anyio
async def test_total_deadline_includes_slow_dns(wire, monkeypatch):
    original = image_fetch.socket.getaddrinfo

    def slow_dns(*args, **kwargs):
        time.sleep(0.3)
        return original(*args, **kwargs)

    monkeypatch.setattr(image_fetch.socket, "getaddrinfo", slow_dns)
    wire.settings.image_fetch_timeout_seconds = 0.12
    wire.dns["photos.example"] = ["93.184.216.34"]
    started = time.monotonic()
    with pytest.raises(image_fetch.ImageFetchError, match="^Could not download the image: timeout$"):
        await image_fetch.fetch_image("https://photos.example/photo?secret=hidden")
    assert time.monotonic() - started < 0.25
    assert not wire.targets
    # A cancelled DNS worker may finish, but must never lead to a late connection.
    await asyncio.sleep(0.3)
    assert not wire.targets


@pytest.mark.anyio
async def test_total_deadline_stops_slow_body_despite_each_read_progressing(wire, monkeypatch):
    original = WireStream.read

    async def slow_body(stream, max_bytes, timeout=None):
        if stream.response.startswith(b"HTTP/1.1"):
            return await original(stream, stream.response.index(b"\r\n\r\n") + 4, timeout)
        await asyncio.sleep(0.02)
        return await original(stream, 1, timeout)

    monkeypatch.setattr(WireStream, "read", slow_body)
    wire.settings.image_fetch_timeout_seconds = 0.15
    wire.dns["photos.example"] = ["93.184.216.34"]
    wire.responses = [response(b"x" * 100, headers=["Content-Type: image/png"])]
    started = time.monotonic()
    with pytest.raises(image_fetch.ImageFetchError, match="^Could not download the image: timeout$"):
        await image_fetch.fetch_image("https://photos.example/photo?secret=hidden")
    assert time.monotonic() - started < 0.5
    assert wire.targets == [("93.184.216.34", 443)]
    assert wire.streams[0].closed
