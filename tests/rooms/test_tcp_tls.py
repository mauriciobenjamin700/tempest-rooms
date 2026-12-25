"""``serve_game_rooms_tcp(ssl=...)``: the rooms in TLS, with no proxy in front.

A TLS proxy hides who connects: every guest arrives with its address, one bad
client spends the budget of all of them, and lifting the per-owner limits lets
that client open every room.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest

from tempest_rooms import (
    BROADCAST_SLOT,
    FRAME_BINARY,
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    serve_game_rooms_tcp,
    tcp,
)
from tests.rooms.certificates import make_certificate, trusting
from tests.rooms.tcp_player import TcpPlayer

Connect = Callable[..., Awaitable[TcpPlayer]]
"""Open a TLS player that the ``connect`` fixture closes."""


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with a self-signed certificate and its key."""
    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def context(certificate: Path) -> ssl.SSLContext:
    """The server's side of TLS."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certificate / "fullchain.pem", certificate / "privkey.pem")
    return context


@pytest.fixture
async def connect(certificate: Path) -> AsyncIterator[Connect]:
    """Open TLS players that check the certificate, and drop them at the end."""
    players: list[TcpPlayer] = []

    async def open_player(server: asyncio.Server) -> TcpPlayer:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1",
            server.sockets[0].getsockname()[1],
            ssl=trusting(certificate),
            server_hostname="localhost",
        )
        players.append(TcpPlayer(reader, writer))
        return players[-1]

    yield open_player
    for player in players:
        player.writer.transport.abort()


async def test_a_match_over_tls(connect: Connect, context: ssl.SSLContext) -> None:
    registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=0))
    async with await serve_game_rooms_tcp(registry, port=0, ssl=context) as server:
        assert isinstance(server, asyncio.Server)
        host, guest = await connect(server), await connect(server)
        code = await host.create(name="Ana")
        assert (await guest.join(code))["slot"] == 1
        await guest.send_bytes(bytes([BROADCAST_SLOT]) + b"tick")
        while True:
            kind, payload = await host.frame()
            if kind == FRAME_BINARY:
                break
        assert payload == b"\x01tick"
        room = registry.get(code)
        assert room is not None
        assert room.owner == "127.0.0.1"
        await guest.close()
        await host.until("player_left")


async def test_a_client_without_tls_gets_nothing(
    connect: Connect, context: ssl.SSLContext
) -> None:
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, ssl=context
    ) as server:
        plain = await TcpPlayer.open(server.sockets[0].getsockname()[1])
        await plain.send({"type": "create"})
        answer = await asyncio.wait_for(plain.reader.read(), 5)
        assert b"hello" not in answer
        await plain.close()
        assert await (await connect(server)).create()


async def test_the_connection_limits_hold_over_tls(
    connect: Connect, context: ssl.SSLContext
) -> None:
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, ssl=context, max_connections_per_host=1
    ) as server:
        await (await connect(server)).until("hello")
        extra = await connect(server)
        with pytest.raises((asyncio.IncompleteReadError, ConnectionError)):
            await extra.frame()


async def test_a_client_that_never_starts_the_handshake_is_dropped(
    monkeypatch: pytest.MonkeyPatch, context: ssl.SSLContext
) -> None:
    monkeypatch.setattr(tcp, "TLS_HANDSHAKE_TIMEOUT_SECONDS", 0.2)
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, ssl=context
    ) as server:
        mute = await TcpPlayer.open(server.sockets[0].getsockname()[1])
        assert await asyncio.wait_for(mute.reader.read(), 3) == b""
        await mute.close()


def deaf_client(certificate: Path, port: int) -> ssl.SSLSocket:
    """Open a room over TLS from a blocking socket nobody reads."""
    raw = socket.socket()
    raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    raw.connect(("127.0.0.1", port))
    client = trusting(certificate).wrap_socket(raw, server_hostname="localhost")
    client.sendall(encode_frame(FRAME_JSON, b'{"type": "create"}'))
    return client


async def test_closing_twice_with_a_client_that_ignores_the_goodbye(
    certificate: Path, context: ssl.SSLContext
) -> None:
    """TLS waits for the client's goodbye, and a frozen phone sends none."""
    registry = RoomRegistry()
    server = await serve_game_rooms_tcp(registry, port=0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    client = await asyncio.to_thread(deaf_client, certificate, port)
    try:
        async with asyncio.timeout(5):
            while not registry.room_count:
                await asyncio.sleep(0.01)
        server.close()
        await asyncio.sleep(0.05)
        server.close()
        async with asyncio.timeout(3):
            await server.wait_closed()
    finally:
        client.close()


@pytest.mark.parametrize("shut_down", [False, True])
@pytest.mark.parametrize("echoes", [2, 10], ids=["in the socket", "in TLS"])
async def test_a_goodbye_over_unread_bytes_does_not_hold_the_socket(
    certificate: Path, context: ssl.SSLContext, echoes: int, shut_down: bool
) -> None:
    """A client that says goodbye, asked for a lot and reads nothing.

    The goodbye completes the end of TLS, and what was left is a plain close
    that waits for the unread bytes. Left alone, the socket stays open for as long
    as the client does, and ``server.close()`` raises ``AttributeError`` meanwhile.
    The bytes wait in one of two places, and only one of them shows in
    ``get_write_buffer_size()``.
    """
    registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=0))
    server = await serve_game_rooms_tcp(registry, port=0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    client = await asyncio.to_thread(deaf_client, certificate, port)
    echo = encode_frame(FRAME_JSON, b'{"type": "echo", "t": "%s"}' % (b"x" * 20_000))
    try:
        async with asyncio.timeout(5):
            while not registry.room_count:
                await asyncio.sleep(0.01)
        [room] = registry._rooms.values()
        [member] = room.members.values()
        assert isinstance(member.peer, tcp.TCPRoomPeer)
        held: socket.socket = member.peer.writer.get_extra_info("socket")
        held.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        for _ in range(echoes):
            await asyncio.to_thread(client.sendall, echo)
        await asyncio.sleep(0.1)
        client.setblocking(False)
        with contextlib.suppress(ssl.SSLError):
            client.unwrap()
        await asyncio.sleep(0.1)
        if shut_down:
            server.close()
        async with asyncio.timeout(3):
            while held.fileno() != -1:
                await asyncio.sleep(0.01)
        assert registry.room_count == 0
    finally:
        client.close()
        server.close()
        await server.wait_closed()


async def test_a_renewed_certificate_needs_no_restart(
    connect: Connect, context: ssl.SSLContext, tmp_path: Path
) -> None:
    """The context is asked at every handshake, so it can be loaded again."""
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, ssl=context
    ) as server:
        player = await connect(server)
        code = await player.create()
        renewed = make_certificate(tmp_path)
        context.load_cert_chain(renewed / "fullchain.pem", renewed / "privkey.pem")
        with pytest.raises(ssl.SSLCertVerificationError):
            await connect(server)
        reader, writer = await asyncio.open_connection(
            "127.0.0.1",
            server.sockets[0].getsockname()[1],
            ssl=trusting(renewed),
            server_hostname="localhost",
        )
        assert (await TcpPlayer(reader, writer).join(code))["slot"] == 1
        writer.transport.abort()
