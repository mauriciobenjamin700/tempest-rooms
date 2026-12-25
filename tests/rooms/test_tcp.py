"""serve_game_rooms_tcp: framing, relay, heartbeat and replacement."""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import AsyncIterator
from typing import Any

import pytest

from tempest_rooms import (
    BROADCAST_SLOT,
    DEFAULT_MAX_FRAME_BYTES,
    DEFAULT_MAX_READ_BYTES,
    FRAME_BINARY,
    FRAME_JSON,
    REPLACED_CLOSE_CODE,
    RoomIdentity,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    ping_message,
    serve_game_rooms_tcp,
)
from tests.rooms.tcp_player import TcpPlayer


class SilentPeer:
    """A connection that throws away what the server sends."""

    async def send_json(self, message: dict[str, Any], /) -> None:
        return None

    async def send_bytes(self, data: bytes, /) -> None:
        return None

    async def close(self, code: int, reason: str, /) -> None:
        return None


@pytest.fixture
async def tcp_port() -> AsyncIterator[tuple[RoomRegistry, int]]:
    registry = RoomRegistry(RoomPolicy(protocol_version="6", reconnect_grace_seconds=5))
    server = await serve_game_rooms_tcp(
        registry, port=0, heartbeat_seconds=0.2, heartbeat_timeout_seconds=0.6
    )
    port = server.sockets[0].getsockname()[1]
    try:
        yield registry, port
    finally:
        server.close()
        await server.wait_closed()


class TestTcp:
    async def test_hello_create_join_and_binary_relay(
        self, tcp_port: tuple[RoomRegistry, int]
    ) -> None:
        _, port = tcp_port
        host, guest = await TcpPlayer.open(port), await TcpPlayer.open(port)
        hello = await host.until("hello")
        assert (hello["protocol_version"], hello["heartbeat_seconds"]) == ("6", 0.2)
        await host.send({"type": "create", "name": "Ana", "version": "6"})
        code = (await host.until("welcome"))["room"]["code"]
        await guest.send({"type": "join", "code": code, "version": "6"})
        assert (await guest.until("welcome"))["slot"] == 1
        await guest.send_bytes(bytes([BROADCAST_SLOT]) + struct.pack("!ih", 7, 16))
        while True:
            kind, payload = await host.frame()
            if kind == FRAME_BINARY:
                break
        assert payload == b"\x01" + struct.pack("!ih", 7, 16)
        await host.close()
        await guest.close()

    async def test_server_pings_and_drops_a_silent_client(
        self, tcp_port: tuple[RoomRegistry, int]
    ) -> None:
        registry, port = tcp_port
        player = await TcpPlayer.open(port)
        await player.send({"type": "create", "version": "6"})
        welcome = await player.until("welcome")
        assert (await player.until("ping")) == ping_message() == {"type": "ping"}
        with pytest.raises(asyncio.IncompleteReadError):
            await player.until("error")
        room = registry.get(welcome["room"]["code"])
        assert room is not None
        assert room.members[welcome["player_id"]].connected is False

    async def test_oversized_frame_closes_the_connection(
        self, tcp_port: tuple[RoomRegistry, int]
    ) -> None:
        _, port = tcp_port
        player = await TcpPlayer.open(port)
        await player.until("hello")
        player.writer.write(struct.pack("!IB", 10_000_000, FRAME_BINARY))
        await player.writer.drain()
        with pytest.raises(asyncio.IncompleteReadError):
            while True:
                await player.frame()

    @pytest.mark.parametrize(
        "unit", ["ção ", "x", "\x7f"], ids=["accents", "ascii", "six-fold"]
    )
    async def test_the_largest_message_accepted_is_read_with_the_defaults(
        self, tcp_port: tuple[RoomRegistry, int], unit: str
    ) -> None:
        """A relay grows on the way out, and ``read_frame`` still takes it.

        The server encodes a message again, in ASCII, so an accent goes from
        two bytes to six and U+007F from one to six. With the default of the
        way in, one message the server takes would make ``read_frame`` raise in
        every other player of the room.
        """
        _, port = tcp_port
        host, guest = await TcpPlayer.open(port), await TcpPlayer.open(port)
        name = "Conceição de Araújo"
        await host.send({"type": "create", "name": name, "version": "6"})
        code = (await host.until("welcome"))["room"]["code"]
        await guest.send({"type": "join", "code": code, "name": name, "version": "6"})
        players = (await guest.until("welcome"))["room"]["players"]
        assert [player["name"] for player in players] == [name, name]

        head, tail = b'{"type":"send","data":"', b'"}'
        room = DEFAULT_MAX_FRAME_BYTES - len(head) - len(tail)
        data = unit * (room // len(unit.encode()))
        guest.writer.write(encode_frame(FRAME_JSON, head + data.encode() + tail))
        await guest.writer.drain()
        assert (await host.until("message"))["data"] == data
        await host.close()
        await guest.close()

    async def test_a_full_room_of_emoji_names_fits_the_default(self) -> None:
        """The welcome lists every player, so it grows with the room."""
        registry = RoomRegistry(RoomPolicy(max_players=254))
        name = "\U0001f600" * registry.policy.max_name_length
        room, _ = await registry.create(SilentPeer(), name=name)
        for _ in range(253):
            await registry.join(room.code, SilentPeer(), name=name)
        snapshot = json.dumps(room.snapshot(), separators=(",", ":"))
        assert DEFAULT_MAX_FRAME_BYTES < len(snapshot) < DEFAULT_MAX_READ_BYTES - 1024

    async def test_bad_frames_are_refused_without_closing(
        self, tcp_port: tuple[RoomRegistry, int]
    ) -> None:
        _, port = tcp_port
        player = await TcpPlayer.open(port)
        await player.until("hello")
        player.writer.write(encode_frame(7, b"x") + encode_frame(FRAME_JSON, b"{"))
        await player.writer.drain()
        assert (await player.until("error"))["message"] == "unknown frame kind 7"
        assert (await player.until("error"))["message"] == "frame is not UTF-8 JSON"
        await player.send({"type": "echo", "t": 1})
        assert (await player.until("echo"))["t"] == 1
        await player.close()

    async def test_unhashable_relayed_type_is_refused_without_closing(self) -> None:
        """A list or object ``data.type`` is a refused type, not a dropped link.

        The allow-list check tested membership directly, so an unhashable
        ``type`` raised ``TypeError`` out of the session and the server closed
        the connection without answering (#1038).
        """
        registry = RoomRegistry(RoomPolicy(allowed_message_types=frozenset({"move"})))
        server = await serve_game_rooms_tcp(registry, port=0)
        port = server.sockets[0].getsockname()[1]
        try:
            player = await TcpPlayer.open(port)
            await player.send({"type": "create"})
            await player.until("welcome")
            for kind in (["move"], {"name": "move"}):
                await player.send({"type": "send", "data": {"type": kind}})
                error = await player.until("error")
                assert (error["code"], error["request"]) == (
                    "message_not_allowed",
                    "send",
                )
            await player.send({"type": "echo", "t": 1})
            assert (await player.until("echo"))["t"] == 1
            await player.close()
        finally:
            server.close()
            await server.wait_closed()

    async def test_token_is_read_from_the_create_message(self) -> None:
        async def resolve(token: str) -> RoomIdentity | None:
            return RoomIdentity("user-7", "Ana") if token == "good" else None

        registry = RoomRegistry(identity_resolver=resolve)
        server = await serve_game_rooms_tcp(registry, port=0)
        port = server.sockets[0].getsockname()[1]
        try:
            player = await TcpPlayer.open(port)
            await player.send({"type": "create"})
            assert (await player.until("error"))["code"] == "unauthorized"
            await player.send({"type": "create", "token": "good"})
            assert (await player.until("welcome"))["player_id"] == "user-7"
            await player.close()
        finally:
            server.close()
            await server.wait_closed()

    async def test_replaced_connection_gets_a_close_frame_then_eof(
        self, tcp_port: tuple[RoomRegistry, int]
    ) -> None:
        _, port = tcp_port
        first = await TcpPlayer.open(port)
        await first.send({"type": "create", "version": "6"})
        seat = await first.until("welcome")
        second = await TcpPlayer.open(port)
        await second.send(
            {
                "type": "resume",
                "code": seat["room"]["code"],
                "player_id": seat["player_id"],
                "resume_token": seat["resume_token"],
            }
        )
        assert (await second.until("welcome"))["resumed"] is True
        assert await first.until("close") == {
            "type": "close",
            "code": REPLACED_CLOSE_CODE,
            "reason": "replaced",
        }
        with pytest.raises(asyncio.IncompleteReadError):
            while True:
                await first.frame()
        await second.close()

    def test_timeout_must_exceed_the_heartbeat(self) -> None:
        with pytest.raises(ValueError, match="exceed"):
            asyncio.run(
                serve_game_rooms_tcp(
                    RoomRegistry(), heartbeat_seconds=5, heartbeat_timeout_seconds=5
                )
            )

    @pytest.mark.parametrize("seconds", [0, -1, float("nan")])
    def test_a_ping_without_a_pause_is_refused(self, seconds: float) -> None:
        """``0`` would ping one client as fast as the event loop turns."""
        with pytest.raises(ValueError, match="above 0"):
            asyncio.run(
                serve_game_rooms_tcp(RoomRegistry(), port=0, heartbeat_seconds=seconds)
            )
