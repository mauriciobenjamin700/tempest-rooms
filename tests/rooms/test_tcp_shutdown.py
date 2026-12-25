"""``server.close()`` ends the live connections, so a server with players exits.

``asyncio`` leaves the connections open on ``close()`` and then waits for each
of them in ``wait_closed()``, which ``serve_forever()`` also awaits when it is
cancelled. Left at that, Ctrl+C on the documented ``server.py`` would do nothing
for as long as one player stayed, and the documented lifespan would hold a
deploy the same way.
"""

from __future__ import annotations

import asyncio
import gc
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest

from tempest_rooms import (
    RoomIdentity,
    RoomPolicy,
    RoomRegistry,
    serve_game_rooms_tcp,
)
from tempest_rooms._server import LiveConnections
from tests.rooms.tcp_player import TcpPlayer

Connect = Callable[[int], Awaitable[TcpPlayer]]
"""Open a player that the ``connect`` fixture closes."""


@pytest.fixture
async def connect() -> AsyncIterator[Connect]:
    """Open players, and close them even when the test fails."""
    players: list[TcpPlayer] = []

    async def open_player(port: int) -> TcpPlayer:
        player = await TcpPlayer.open(port)
        players.append(player)
        return player

    yield open_player
    for player in players:
        player.writer.transport.abort()


def port_of(server: asyncio.Server) -> int:
    """Return the port a server listens on."""
    port: int = server.sockets[0].getsockname()[1]
    return port


async def ended(player: TcpPlayer) -> bool:
    """Read what is left of a stream; tell whether it ended."""
    try:
        while True:
            await player.frame()
    except (asyncio.IncompleteReadError, ConnectionError):
        return True
    except TimeoutError:
        return False


class TestClose:
    async def test_wait_closed_returns_with_players_connected(
        self, connect: Connect
    ) -> None:
        registry = RoomRegistry()
        server = await serve_game_rooms_tcp(registry, port=0)
        host, guest = await connect(port_of(server)), await connect(port_of(server))
        code = await host.create()
        await guest.join(code)
        server.close()
        async with asyncio.timeout(3):
            await server.wait_closed()
        room = registry.get(code)
        assert room is not None
        assert [member.connected for member in room.members.values()] == [False, False]
        assert await ended(host)
        assert await ended(guest)

    async def test_leaving_the_async_with_block(self, connect: Connect) -> None:
        async with asyncio.timeout(3):
            async with await serve_game_rooms_tcp(RoomRegistry(), port=0) as server:
                player = await connect(port_of(server))
                await player.create()
        assert await ended(player)

    async def test_cancelling_serve_forever(self, connect: Connect) -> None:
        """What Ctrl+C does under ``asyncio.run``."""
        server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
        port = port_of(server)
        serving = asyncio.create_task(server.serve_forever())
        player = await connect(port)
        await player.create()
        serving.cancel()
        await asyncio.wait({serving}, timeout=3)
        assert serving.cancelled()
        assert not server.is_serving()
        assert await ended(player)

    async def test_closing_ends_serve_forever(self, connect: Connect) -> None:
        server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
        serving = asyncio.create_task(server.serve_forever())
        player = await connect(port_of(server))
        await player.create()
        server.close()
        await asyncio.wait({serving}, timeout=3)
        assert serving.cancelled()

    @pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
    async def test_a_connection_that_arrives_during_the_close(
        self, connect: Connect, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No connection the server was handed outlives it.

        One accepted in the very step the server closes may never be handed
        over: ``asyncio`` leaves its socket to the garbage collector. Those
        are out of reach, so only the ones that arrived are checked, and the
        collector runs here, where its complaint is expected.
        """
        handed_over: list[int] = []
        refusal = LiveConnections.refusal

        def spy(self: LiveConnections, host: str | None) -> str | None:
            handed_over.append(attempt)
            return refusal(self, host)

        monkeypatch.setattr(LiveConnections, "refusal", spy)
        for attempt in range(30):
            server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
            player = await connect(port_of(server))
            for _ in range(attempt % 6):
                await asyncio.sleep(0)
            server.close()
            async with asyncio.timeout(3):
                await server.wait_closed()
            await asyncio.sleep(0.01)
            assert attempt not in handed_over or await ended(player)
        assert handed_over
        gc.collect()

    async def test_a_connection_handed_over_after_the_close_is_dropped(
        self, connect: Connect, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        refusal = LiveConnections.refusal

        def late(self: LiveConnections, host: str | None) -> str | None:
            self.closed = True
            return refusal(self, host)

        monkeypatch.setattr(LiveConnections, "refusal", late)
        server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
        player = await connect(port_of(server))
        with pytest.raises((asyncio.IncompleteReadError, ConnectionError)):
            await player.frame()
        server.close()
        await server.wait_closed()

    async def test_a_stuck_identity_resolver_does_not_hold_the_close(
        self, connect: Connect
    ) -> None:
        asked = asyncio.Event()

        async def resolve(token: str) -> RoomIdentity | None:
            asked.set()
            await asyncio.Event().wait()
            return None

        registry = RoomRegistry(identity_resolver=resolve)
        server = await serve_game_rooms_tcp(registry, port=0)
        player = await connect(port_of(server))
        await player.send({"type": "create", "token": "x"})
        await asked.wait()
        server.close()
        async with asyncio.timeout(3):
            await server.wait_closed()
        assert await ended(player)

    async def test_the_seat_waits_when_only_the_tcp_server_closes(
        self, connect: Connect
    ) -> None:
        """Players of another transport hear about it as after any drop."""
        registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=5))
        first = await serve_game_rooms_tcp(registry, port=0)
        second = await serve_game_rooms_tcp(registry, port=0)
        stays, drops = await connect(port_of(second)), await connect(port_of(first))
        welcome = await drops.join(await stays.create())
        first.close()
        await first.wait_closed()
        gone = await stays.until("player_disconnected")
        assert gone["player_id"] == welcome["player_id"]
        again = await connect(port_of(second))
        await again.send(
            {
                "type": "resume",
                "code": welcome["room"]["code"],
                "player_id": welcome["player_id"],
                "resume_token": welcome["resume_token"],
            }
        )
        assert (await again.until("welcome"))["resumed"] is True
        second.close()
        await second.wait_closed()


class TestServerObject:
    async def test_it_is_an_asyncio_server(self) -> None:
        server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
        assert isinstance(server, asyncio.Server)
        assert server.get_loop() is asyncio.get_running_loop()
        assert server.is_serving()
        await server.start_serving()
        assert len(server.sockets) == 1
        assert str(port_of(server)) in repr(server)
        server.close()
        server.close()
        await server.wait_closed()
        assert not server.is_serving()
        assert server.sockets == ()
        with pytest.raises(RuntimeError, match="closed"):
            await server.serve_forever()

    async def test_serving_forever_twice_is_refused(self) -> None:
        """The refusal belongs to the second caller: the first keeps serving."""
        server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
        serving = asyncio.create_task(server.serve_forever())
        await asyncio.sleep(0.01)
        with pytest.raises(RuntimeError, match="already"):
            await server.serve_forever()
        assert server.is_serving()
        serving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await serving

    async def test_clients_can_be_dropped_without_closing(
        self, connect: Connect
    ) -> None:
        """``close_clients`` and ``abort_clients`` of Python 3.13, on every version."""
        server: Any = await serve_game_rooms_tcp(RoomRegistry(), port=0)
        for drop in (server.close_clients, server.abort_clients):
            player = await connect(port_of(server))
            await player.create()
            drop()
            assert await ended(player)
            assert server.is_serving()
        server.close()
        await server.wait_closed()
