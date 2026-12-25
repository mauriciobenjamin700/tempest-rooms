"""``max_connections`` and ``max_connections_per_host`` of the TCP server.

Without them one address can hold every descriptor of the process, and the next
player waits for a ``hello`` that never comes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest

from tempest_rooms import RoomRegistry, serve_game_rooms_tcp
from tests.rooms.tcp_player import TcpPlayer

Join = Callable[..., Awaitable[TcpPlayer]]
"""Open a player that the ``connect`` fixture closes."""


@pytest.fixture
async def connect() -> AsyncIterator[Join]:
    """Open players from any loopback address, and drop them at the end."""
    players: list[TcpPlayer] = []

    async def open_player(server: asyncio.Server, host: str = "") -> TcpPlayer:
        port = server.sockets[0].getsockname()[1]
        origin = (host, 0) if host else None
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", port, local_addr=origin
        )
        players.append(TcpPlayer(reader, writer))
        return players[-1]

    yield open_player
    for player in players:
        player.writer.transport.abort()


async def welcomed(player: TcpPlayer) -> bool:
    """Tell whether the server said ``hello`` or dropped the connection."""
    try:
        async with asyncio.timeout(3):
            await player.until("hello")
    except (asyncio.IncompleteReadError, ConnectionError):
        return False
    return True


async def freed(server: asyncio.Server, connect: Join, host: str = "") -> bool:
    """Wait for a place: the server hears about a departure a moment later."""
    for _ in range(50):
        if await welcomed(await connect(server, host)):
            return True
        await asyncio.sleep(0.02)
    return False


async def test_a_connection_over_the_total_is_dropped_before_hello(
    connect: Join,
) -> None:
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=2
    ) as server:
        first, second = await connect(server), await connect(server)
        assert await welcomed(first)
        assert await welcomed(second)
        extra = await connect(server)
        with pytest.raises((asyncio.IncompleteReadError, ConnectionError)) as dropped:
            await asyncio.wait_for(extra.frame(), 3)
        if isinstance(dropped.value, asyncio.IncompleteReadError):
            assert dropped.value.partial == b""
        assert await first.create()
        await second.close()
        assert await freed(server, connect)


async def test_refused_connections_do_not_change_the_count(connect: Join) -> None:
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=1, max_connections_per_host=1
    ) as server:
        seated = await connect(server)
        assert await welcomed(seated)
        for _ in range(5):
            assert not await welcomed(await connect(server))
        await seated.close()
        assert await freed(server, connect)
        assert not await welcomed(await connect(server))


async def test_one_host_does_not_take_the_place_of_the_others(connect: Join) -> None:
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=3, max_connections_per_host=2
    ) as server:
        with contextlib.suppress(OSError):
            assert await welcomed(await connect(server, "127.0.0.2"))
            greedy = [await connect(server) for _ in range(6)]
            assert [await welcomed(player) for player in greedy] == [
                True,
                True,
                False,
                False,
                False,
                False,
            ]
            return
    pytest.skip("this machine has a single loopback address")


async def test_a_silent_connection_gives_its_place_back(connect: Join) -> None:
    """A dropped phone keeps its place until the heartbeat timeout, no longer."""
    async with await serve_game_rooms_tcp(
        RoomRegistry(),
        port=0,
        heartbeat_seconds=1,
        heartbeat_timeout_seconds=1.2,
        max_connections_per_host=1,
    ) as server:
        assert await welcomed(await connect(server))
        assert not await welcomed(await connect(server))
        await asyncio.sleep(1.3)
        assert await freed(server, connect)


async def test_there_is_no_limit_by_default(connect: Join) -> None:
    async with await serve_game_rooms_tcp(RoomRegistry(), port=0) as server:
        players = [await connect(server) for _ in range(40)]
        assert all([await welcomed(player) for player in players])


async def test_the_log_names_the_limit_and_not_the_client(
    connect: Join, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "tempest_rooms.tcp")
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=2, max_connections_per_host=1
    ) as server:
        assert await welcomed(await connect(server))
        assert not await welcomed(await connect(server))
    async with await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=1
    ) as server:
        assert await welcomed(await connect(server))
        assert not await welcomed(await connect(server))
    assert [record.getMessage() for record in caplog.records] == [
        "refusing TCP room connection: max_connections_per_host (1) reached",
        "refusing TCP room connection: max_connections (1) reached",
    ]


@pytest.mark.parametrize("name", ["max_connections", "max_connections_per_host"])
@pytest.mark.parametrize("value", [0, -1])
async def test_a_limit_below_one_is_refused(name: str, value: int) -> None:
    with pytest.raises(ValueError, match=f"{name} must be at least 1 or None"):
        await serve_game_rooms_tcp(RoomRegistry(), port=0, **{name: value})
