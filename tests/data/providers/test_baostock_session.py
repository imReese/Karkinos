"""Exercise the installed SDK against local peers, without public-provider access."""

from __future__ import annotations

import fcntl
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from data.providers import baostock as provider
from data.providers.eastmoney import capture_baostock_stock_status
from data.storage.objects import ContentAddressedObjectStore


@pytest.fixture
def sdk(tmp_path, monkeypatch):
    import baostock
    import baostock.common.contants as settings
    import baostock.common.context as context
    import baostock.util.socketutil as transport

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(settings, "BAOSTOCK_SERVER_IP", "127.0.0.1")
    monkeypatch.setattr(provider, "_IO_TIMEOUT", 0.15)
    monkeypatch.setattr(context, "default_socket", None, raising=False)
    monkeypatch.setattr(context, "user_id", "", raising=False)
    old_socket, old_send, default = (
        transport.socket,
        transport.send_msg,
        socket.getdefaulttimeout(),
    )
    yield baostock, settings, context
    assert (transport.socket, transport.send_msg) == (old_socket, old_send)
    assert socket.getdefaulttimeout() == default
    assert not context.default_socket or context.default_socket.fileno() < 0
    assert not provider._SESSION_LOCK.locked()


@pytest.mark.parametrize("peer", ["silent", "eof", "trickle"])
def test_bad_login_cannot_hold_the_session_or_publish_a_roster(
    sdk, peer, monkeypatch, tmp_path
):
    client, settings, _ = sdk
    finished = threading.Event()
    monkeypatch.setattr(provider, "_SESSION_LIMIT", 0.35)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(2)
        monkeypatch.setattr(settings, "BAOSTOCK_SERVER_PORT", listener.getsockname()[1])

        def respond():
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(2)
                conn.recv(2048)
                if peer == "silent":
                    finished.wait(3)
                elif peer == "trickle":
                    for _ in range(100):
                        if finished.wait(0.02):
                            break
                        try:
                            conn.sendall(b"x")
                        except OSError:
                            break

        host = threading.Thread(target=respond)
        host.start()
        start = provider.monotonic()
        objects = ContentAddressedObjectStore(tmp_path / "objects")
        try:
            with pytest.raises(provider.BaoStockDailyBarUnavailableError):
                capture_baostock_stock_status(
                    objects, trade_date="2026-08-21", bao_client=client
                )
            assert provider.monotonic() - start < 1.75
        finally:
            finished.set()
            host.join(timeout=3)
        assert not host.is_alive()
        assert not [p for p in (tmp_path / "objects").rglob("*") if p.is_file()]


def test_second_process_cannot_log_in_during_active_session(sdk, monkeypatch):
    client, _, _ = sdk
    calls = []
    monkeypatch.setattr(
        client,
        "login",
        lambda: calls.append("login") or SimpleNamespace(error_code="0"),
    )
    monkeypatch.setattr(client, "logout", lambda: calls.append("logout"))
    lock = Path.home() / ".karkinos" / "baostock.lock"
    with provider.baostock_session(client):
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                """
import sys,fcntl
with open(sys.argv[1],"rb") as f:
    try:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
    sys.exit(1)
""",
                str(lock),
            ],
            timeout=5,
        )
        assert probe.returncode == 0
    with lock.open("rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(
            provider.BaoStockDailyBarUnavailableError, match="session_busy"
        ):
            with provider.baostock_session(client):
                pytest.fail("concurrent session opened")
    assert calls == ["login", "logout"]


def test_broken_page_is_not_accepted_as_end_of_results(sdk, monkeypatch):
    from baostock.util import socketutil

    client, _, _ = sdk
    monkeypatch.setattr(client, "login", lambda: SimpleNamespace(error_code="0"))
    monkeypatch.setattr(client, "logout", lambda: None)
    with monkeypatch.context() as scoped:
        scoped.setattr(socketutil, "send_msg", lambda *_: None)
        with provider.baostock_session(client):
            with pytest.raises(
                provider.BaoStockDailyBarUnavailableError, match="transport_failed"
            ):
                socketutil.send_msg("next page")


def test_sdk_can_complete_a_roster_after_a_disconnected_login(
    sdk, monkeypatch, tmp_path
):
    import json

    from baostock.data.messageheader import to_message_header

    from data.market.capture import read_provider_capture, read_provider_raw_payload

    client, settings, _ = sdk
    monkeypatch.setattr(provider, "_IO_TIMEOUT", 2)
    received = []

    def packet(kind, *values):
        body = settings.MESSAGE_SPLIT.join(("0", "ok", *values))
        return (
            to_message_header(kind, len(body)) + body + "\x01<![CDATA[]]>\n"
        ).encode()

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        listener.settimeout(4)
        monkeypatch.setattr(settings, "BAOSTOCK_SERVER_PORT", listener.getsockname()[1])

        def respond():
            failed, _ = listener.accept()
            with failed:
                failed.settimeout(2)
                failed.recv(2048)
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(2)
                for response in [
                    packet("01", "login", "anonymous"),
                    packet(
                        "36",
                        "query_all_stock",
                        "anonymous",
                        "1",
                        "100",
                        json.dumps({"record": [["sh.600000", "0"]]}),
                        "2026-08-21",
                        "code,tradeStatus",
                    ),
                    packet("03", "logout", "anonymous"),
                ]:
                    data = conn.recv(2048)
                    received.append(
                        data[: settings.MESSAGE_HEADER_LENGTH].split(b"\x01")[1]
                    )
                    conn.sendall(response)

        worker = threading.Thread(target=respond)
        worker.start()
        objects = ContentAddressedObjectStore(tmp_path / "objects")
        with pytest.raises(provider.BaoStockDailyBarUnavailableError):
            capture_baostock_stock_status(
                objects, trade_date="2026-08-21", bao_client=client
            )
        ref = capture_baostock_stock_status(
            objects, trade_date="2026-08-21", bao_client=client
        )
        worker.join(timeout=4)
    assert not worker.is_alive()
    assert received == [b"00", b"35", b"02"]
    capture = read_provider_capture(objects, objects.resolve_ref(ref))
    assert json.loads(read_provider_raw_payload(objects, capture))["rows"] == [
        {"code": "sh.600000", "tradeStatus": "0"}
    ]
