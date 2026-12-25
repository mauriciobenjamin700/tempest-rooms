"""The tasks nobody awaits: held until they end, and named when they fail.

The grace window of a dropped player and the TCP pinger run on their own.
``asyncio`` keeps a weak reference to a task, and reports the exception of an
unawaited one only when it is collected, without saying which task it was.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import weakref
from collections.abc import Callable
from typing import Any

import pytest

from tempest_rooms import (
    Room,
    RoomMember,
    RoomPolicy,
    RoomRegistry,
    serve_game_rooms_tcp,
    tcp,
)
from tests.rooms.tcp_player import TcpPlayer

LOGGER = "tempest_common.lifecycle"
"""Where ``spawn_background`` reports a failure."""


class QuietPeer:
    """A connection that takes everything."""

    async def send_json(self, message: dict[str, Any], /) -> None:
        return None

    async def send_bytes(self, data: bytes, /) -> None:
        return None

    async def close(self, code: int, reason: str, /) -> None:
        return None


class StuckPeer(QuietPeer):
    """A connection whose ``player_left`` never finishes going out."""

    def __init__(self) -> None:
        self.stuck: bool = False

    async def send_json(self, message: dict[str, Any], /) -> None:
        if message["type"] == "player_left":
            self.stuck = True
            await asyncio.get_running_loop().create_future()


async def until(condition: Callable[[], object]) -> None:
    """Wait up to three seconds for a condition."""
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.005)


def failures(caplog: pytest.LogCaptureFixture) -> list[tuple[object, str]]:
    """Return the label and exception type of each reported task."""
    return [
        (record.__dict__["background_task"], record.exc_info[0].__name__)
        for record in caplog.records
        if record.name == LOGGER and record.exc_info and record.exc_info[0]
    ]


async def port_and_server(**options: Any) -> tuple[int, asyncio.Server]:
    """Start a server on a free port."""
    server = await serve_game_rooms_tcp(RoomRegistry(), port=0, **options)
    return server.sockets[0].getsockname()[1], server


class TestGraceWindow:
    async def test_a_failure_is_logged_with_its_label(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def broken(
            self: RoomRegistry, room: Room, member: RoomMember, host: str | None
        ) -> None:
            raise ValueError("boom")

        monkeypatch.setattr(RoomRegistry, "_announce_removal", broken)
        registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=0.01))
        peer = QuietPeer()
        room, member = await registry.create(peer)
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            await registry.disconnect(room, member, peer)
            await until(lambda: failures(caplog))
        assert failures(caplog) == [("tempest-rooms grace window", "ValueError")]

    async def test_it_survives_the_garbage_collector(self) -> None:
        """Past the window, the seat no longer points at the task."""
        registry = RoomRegistry(
            RoomPolicy(reconnect_grace_seconds=0.01), send_timeout=None
        )
        host, guest = StuckPeer(), QuietPeer()
        room, _ = await registry.create(host)
        _, member = await registry.join(room.code, guest)
        await registry.disconnect(room, member, guest)
        assert member.grace_task is not None
        task = weakref.ref(member.grace_task)
        await until(lambda: host.stuck)
        assert member.grace_task is None
        gc.collect()
        running = task()
        assert running is not None
        running.cancel()
        await asyncio.wait({running}, timeout=3)
        assert running.cancelled()

    async def test_a_resume_cancels_it_without_a_word(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=30))
        peer = QuietPeer()
        room, member = await registry.create(peer)
        await registry.disconnect(room, member, peer)
        task = member.grace_task
        assert task is not None
        await registry.resume(
            room.code, member.player_id, member.resume_token, QuietPeer()
        )
        await asyncio.wait({task}, timeout=3)
        assert task.cancelled()
        assert member.connected
        assert failures(caplog) == []


class TestPinger:
    async def test_a_failure_is_logged_and_the_connection_goes_on(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken() -> dict[str, Any]:
            raise ValueError("boom")

        monkeypatch.setattr(tcp, "ping_message", broken)
        port, server = await port_and_server(heartbeat_seconds=0.02)
        player = await TcpPlayer.open(port)
        with caplog.at_level(logging.ERROR, logger=LOGGER):
            await until(lambda: failures(caplog))
        assert failures(caplog) == [("tempest-rooms ping", "ValueError")]
        assert len(await player.create()) == 4
        server.close()
        await server.wait_closed()

    @pytest.mark.parametrize("leaving", ["client", "server"])
    async def test_an_ordinary_ending_logs_nothing(
        self,
        caplog: pytest.LogCaptureFixture,
        leaving: str,
    ) -> None:
        """Whoever hangs up, the pinger ends with the connection."""
        port, server = await port_and_server(heartbeat_seconds=0.001)
        players = [await TcpPlayer.open(port) for _ in range(10)]
        for player in players:
            await player.until("ping")
        if leaving == "client":
            for player in players:
                player.writer.transport.abort()
        else:
            server.close()
        await until(lambda: not pingers())
        server.close()
        await server.wait_closed()
        assert failures(caplog) == []

    async def test_a_ping_the_client_never_reads_logs_nothing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """The write that times out has already dropped the connection."""

        class Dropped(tcp.TCPRoomPeer):
            """A peer whose write finds the client gone."""

            async def send_json(self, message: dict[str, Any], /) -> None:
                self.writer.transport.abort()
                raise ConnectionAbortedError("the client stopped reading")

        port, server = await port_and_server()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await tcp._ping(Dropped(writer), 0.001)
        assert writer.is_closing()
        server.close()
        await server.wait_closed()
        assert failures(caplog) == []
        del reader


def pingers() -> list[asyncio.Task[Any]]:
    """Return the pingers still running."""
    return [t for t in asyncio.all_tasks() if t.get_name() == "tempest-rooms ping"]
