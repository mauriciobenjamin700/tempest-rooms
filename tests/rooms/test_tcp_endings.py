"""What a TCP client is told before its connection ends.

A raw stream has no close code, so the server has a ``close`` message. It goes
out in two cases, and any other ending is the end of the stream alone.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from tempest_rooms import (
    BROADCAST_SLOT,
    FRAME_JSON,
    REPLACED_CLOSE_CODE,
    TOO_MANY_ATTEMPTS_CLOSE_CODE,
    RoomRegistry,
    encode_frame,
    serve_game_rooms_tcp,
)
from tests.rooms.tcp_player import TcpPlayer


@asynccontextmanager
async def serving(**options: Any) -> AsyncIterator[tuple[asyncio.Server, int]]:
    """Serve new rooms; yield the server and its port."""
    registry = RoomRegistry(send_timeout=0.3)
    async with await serve_game_rooms_tcp(registry, port=0, **options) as server:
        yield server, server.sockets[0].getsockname()[1]


async def goodbyes(player: TcpPlayer) -> list[dict[str, Any]]:
    """Read until the connection ends; return the ``close`` messages."""
    seen: list[dict[str, Any]] = []
    while True:
        try:
            kind, message = await player.frame()
        except (asyncio.IncompleteReadError, ConnectionError):
            player.writer.close()
            return seen
        if kind == FRAME_JSON and message["type"] == "close":
            seen.append(message)


async def test_a_player_back_on_another_connection_is_told() -> None:
    async with serving() as (_, port):
        player, again = await TcpPlayer.open(port), await TcpPlayer.open(port)
        await player.send({"type": "create"})
        seat = await player.until("welcome")
        await again.send(
            {
                "type": "resume",
                "code": seat["room"]["code"],
                "player_id": seat["player_id"],
                "resume_token": seat["resume_token"],
            }
        )
        await again.until("welcome")
        assert await goodbyes(player) == [
            {"type": "close", "code": REPLACED_CLOSE_CODE, "reason": "replaced"}
        ]
        await again.close()


async def test_a_connection_out_of_attempts_is_told() -> None:
    async with serving() as (_, port):
        player = await TcpPlayer.open(port)
        for _ in range(6):
            await player.send({"type": "join", "code": "0000"})
        assert await goodbyes(player) == [
            {
                "type": "close",
                "code": TOO_MANY_ATTEMPTS_CLOSE_CODE,
                "reason": "too many attempts",
            }
        ]


async def _stay_silent(server: asyncio.Server, player: TcpPlayer) -> None:
    """Say nothing for longer than the server waits."""


async def _send_a_large_frame(server: asyncio.Server, player: TcpPlayer) -> None:
    """Announce more bytes than the server takes."""
    await player.send_raw(b"x" * 2000)


async def _close_the_server(server: asyncio.Server, player: TcpPlayer) -> None:
    """End the server with the player connected."""
    server.close()


@pytest.mark.parametrize(
    "ending", [_stay_silent, _send_a_large_frame, _close_the_server]
)
async def test_the_other_endings_come_with_no_notice(
    ending: Callable[[asyncio.Server, TcpPlayer], Awaitable[None]],
) -> None:
    async with serving(
        heartbeat_seconds=1, heartbeat_timeout_seconds=1.1, max_frame_bytes=1000
    ) as (server, port):
        player = await TcpPlayer.open(port)
        await player.create()
        await ending(server, player)
        assert await goodbyes(player) == []


async def test_a_connection_over_the_limit_gets_no_notice() -> None:
    async with serving(max_connections=1) as (_, port):
        first = await TcpPlayer.open(port)
        await first.until("hello")
        assert await goodbyes(await TcpPlayer.open(port)) == []
        await first.close()


async def test_a_player_who_stopped_reading_gets_no_notice() -> None:
    """The registry closes it with 1013, which has nowhere to go."""
    async with serving() as (_, port):
        host = await TcpPlayer.open(port)
        code = await host.create()
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.setblocking(False)
            loop = asyncio.get_running_loop()
            await loop.sock_connect(sock, ("127.0.0.1", port))
            join = json.dumps({"type": "join", "code": code}).encode()
            await loop.sock_sendall(sock, encode_frame(FRAME_JSON, join))
            await host.until("player_joined")
            flood = bytes([BROADCAST_SLOT]) + b"x" * 60_000
            for _ in range(100):
                await host.send_bytes(flood)
            assert (await host.until("player_left"))["type"] == "player_left"
            received = b""
            async with asyncio.timeout(5):
                while chunk := await loop.sock_recv(sock, 1 << 20):
                    received += chunk
            assert b"player_id" in received
            assert b'"close"' not in received
        await host.close()
