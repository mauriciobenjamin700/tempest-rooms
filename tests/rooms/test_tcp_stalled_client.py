"""A client that stops reading does not outlive the limits of the TCP server.

A server that waits for the client to make room in its buffer waits for as long
as the client likes, in a place ``heartbeat_timeout_seconds`` does not look: a
client that asks for ``echo`` and never reads would keep its seat and its room.
And bytes still pending when the server decides to close would keep the socket
open until the client let go.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from tempest_rooms import (
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    serve_game_rooms_tcp,
    tcp,
)
from tests.rooms.tcp_player import TcpPlayer


class StalledClient:
    """A client with a tiny receive buffer that only reads when told to."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.loop = asyncio.get_running_loop()

    @classmethod
    @asynccontextmanager
    async def seated(
        cls, registry: RoomRegistry, port: int
    ) -> AsyncIterator[tuple[StalledClient, asyncio.StreamWriter]]:
        """Open a room; yield the client and the server's end of the connection."""
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.setblocking(False)
            client = cls(sock)
            await client.loop.sock_connect(sock, ("127.0.0.1", port))
            await client.send({"type": "create", "name": "Zumbi"})
            async with asyncio.timeout(5):
                while not registry.room_count:
                    await asyncio.sleep(0.01)
            [room] = registry._rooms.values()
            [member] = room.members.values()
            assert isinstance(member.peer, tcp.TCPRoomPeer)
            yield client, member.peer.writer

    async def send(self, message: dict[str, Any]) -> None:
        frame = encode_frame(FRAME_JSON, json.dumps(message).encode())
        await self.loop.sock_sendall(self.sock, frame)

    async def flood(self) -> None:
        """Ask for echoes without reading one, for as long as the server takes."""
        while True:
            await self.send({"type": "echo", "t": "x" * 60_000})

    async def fill(self) -> asyncio.Task[None]:
        """Ask for echoes until the server stops taking requests.

        Returns:
            asyncio.Task[None]: The request the server left halfway through.
        """
        while True:
            sending = asyncio.create_task(
                self.send({"type": "echo", "t": "x" * 60_000})
            )
            await asyncio.wait({sending}, timeout=0.2)
            if not sending.done():
                return sending
            sending.result()

    async def drain(self) -> int:
        """Read until the server closes or goes quiet; return the byte count."""
        total = 0
        with pytest.raises(TimeoutError):
            while True:
                async with asyncio.timeout(0.3):
                    chunk = await self.loop.sock_recv(self.sock, 1 << 20)
                if not chunk:
                    return total
                total += len(chunk)
        return total


@asynccontextmanager
async def serving(registry: RoomRegistry, **options: Any) -> AsyncIterator[int]:
    """Serve a registry on a free port."""
    async with await serve_game_rooms_tcp(registry, port=0, **options) as server:
        yield server.sockets[0].getsockname()[1]


async def closed(writer: asyncio.StreamWriter, within: float) -> None:
    """Wait until the server let go of its end of the connection."""
    sock = writer.get_extra_info("socket")
    async with asyncio.timeout(within):
        while sock.fileno() != -1:
            await asyncio.sleep(0.01)


class TestStalledClient:
    async def test_a_client_that_never_reads_is_dropped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tcp, "DRAIN_TIMEOUT_SECONDS", 0.3)
        registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=0), send_timeout=0.1)
        async with (
            serving(registry) as port,
            StalledClient.seated(registry, port) as (client, writer),
        ):
            with pytest.raises(ConnectionError):
                async with asyncio.timeout(5):
                    await client.flood()
            await closed(writer, within=1)
            assert registry.room_count == 0

    async def test_pending_bytes_do_not_keep_the_socket_open(self) -> None:
        """A few bytes pending never pause the server: only the close sees them."""
        registry = RoomRegistry(RoomPolicy(reconnect_grace_seconds=0))
        async with (
            serving(
                registry, heartbeat_seconds=1, heartbeat_timeout_seconds=1.1
            ) as port,
            StalledClient.seated(registry, port) as (client, writer),
        ):
            async with asyncio.timeout(5):
                while not writer.transport.get_write_buffer_size():
                    await client.send({"type": "echo", "t": "x" * 20_000})
                    await asyncio.sleep(0.001)
            await closed(writer, within=3)
            assert registry.room_count == 0

    @pytest.mark.parametrize("send_timeout", [2.0, None])
    async def test_a_longer_send_timeout_is_kept(
        self, monkeypatch: pytest.MonkeyPatch, send_timeout: float | None
    ) -> None:
        """Whoever asked the registry to wait longer is not cut short over TCP."""
        monkeypatch.setattr(tcp, "DRAIN_TIMEOUT_SECONDS", 0.1)
        registry = RoomRegistry(send_timeout=send_timeout)
        async with (
            serving(registry) as port,
            StalledClient.seated(registry, port) as (client, writer),
        ):
            sending = await client.fill()
            await asyncio.sleep(0.5)
            assert await client.drain() > 60_000
            await sending
            await client.send({"type": "echo", "t": "still here"})
            assert await client.drain() > 0
            assert not writer.is_closing()

    async def test_a_reader_gets_everything_before_the_close(self) -> None:
        """The abort is only for bytes nobody takes."""
        async with serving(
            RoomRegistry(), heartbeat_seconds=1, heartbeat_timeout_seconds=1.1
        ) as port:
            player = await TcpPlayer.open(port)
            for number in range(20):
                await player.send({"type": "echo", "t": [number, "x" * 60_000]})
            for number in range(20):
                assert (await player.until("echo"))["t"][0] == number
            with pytest.raises(asyncio.IncompleteReadError) as ended:
                while True:
                    await player.frame()
            assert ended.value.partial == b""
            await player.close()
