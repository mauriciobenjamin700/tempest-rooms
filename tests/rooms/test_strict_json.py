"""What is not JSON, or cannot be written as JSON again, stays with its sender.

``json.loads`` takes ``NaN`` and ``Infinity`` and turns ``1e999`` into an
infinity, and ``json.dumps`` writes them back: the other players of the room
would receive a message that ``JSON.parse`` refuses. A frame nested too deeply
raises ``RecursionError`` instead of ``ValueError``. The protocol promises
``bad_request`` for all of them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from tempest_rooms import (
    BadRequestError,
    RoomPolicy,
    RoomRegistry,
    RoomSession,
    serve_game_rooms_tcp,
)
from tests.rooms.tcp_player import TcpPlayer

NOT_JSON: dict[str, str] = {
    "relayed NaN": '{"type":"send","data":NaN}',
    "relayed infinity": '{"type":"send","data":{"x":-Infinity}}',
    "relayed overflow": '{"type":"send","data":{"x":[1e999]}}',
    "relayed negative overflow": '{"type":"send","data":-1e999}',
    "echoed NaN": '{"type":"echo","t":NaN}',
    "echoed overflow": '{"type":"echo","t":1e999}',
    "unclosed nesting": "[" * 65_000,
}
"""Frames a strict parser refuses, or that nest past what CPython decodes."""


class RecordingPeer:
    """A connection that keeps the control messages it is sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, message: dict[str, Any], /) -> None:
        self.sent.append(message)

    async def send_bytes(self, data: bytes, /) -> None:
        return None

    async def close(self, code: int, reason: str, /) -> None:
        self.sent.append({"type": "close", "code": code})


@pytest.fixture
async def port() -> AsyncIterator[int]:
    """Serve rooms on a free port."""
    server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


async def seated_pair() -> tuple[RecordingPeer, RecordingPeer, RoomSession]:
    """Seat two players on in-memory connections; return the guest's session."""
    registry = RoomRegistry()
    host, guest = RecordingPeer(), RecordingPeer()
    await RoomSession(registry, host).handle_json({"type": "create"})
    session = RoomSession(registry, guest)
    code = host.sent[-1]["room"]["code"]
    await session.handle_json({"type": "join", "code": code})
    host.sent.clear()
    guest.sent.clear()
    return host, guest, session


def nested(depth: int) -> list[Any]:
    """Build a list nested ``depth`` levels deep."""
    value: list[Any] = []
    for _ in range(depth):
        value = [value]
    return value


class TestOverTcp:
    @pytest.mark.parametrize("name", NOT_JSON)
    async def test_only_the_sender_hears_about_it(self, port: int, name: str) -> None:
        host, guest = await TcpPlayer.open(port), await TcpPlayer.open(port)
        await guest.join(await host.create())
        await host.until("player_joined")
        await guest.send_raw(NOT_JSON[name].encode())
        await guest.send({"type": "echo", "t": "still here"})
        _, answer = await guest.frame()
        assert (answer["type"], answer["code"]) == ("error", "bad_request")
        assert (await guest.until("echo"))["t"] == "still here"
        await guest.send({"type": "send", "data": "fine"})
        _, relayed = await host.frame()
        assert (relayed["type"], relayed["data"]) == ("message", "fine")
        await host.close()
        await guest.close()

    async def test_valid_json_nested_past_the_limit_keeps_the_connection(
        self, port: int
    ) -> None:
        """CPython 3.12 and 3.13 refuse this frame; 3.14 may decode it."""
        guest = await TcpPlayer.open(port)
        await guest.create()
        nesting = "[" * 32_700 + "]" * 32_700
        await guest.send_raw(f'{{"type":"send","data":{nesting}}}'.encode())
        await guest.send({"type": "echo", "t": "still here"})
        assert (await guest.until("echo"))["t"] == "still here"
        await guest.close()

    async def test_large_and_tiny_numbers_still_pass(self, port: int) -> None:
        host, guest = await TcpPlayer.open(port), await TcpPlayer.open(port)
        await guest.join(await host.create())
        numbers = [1.7976931348623157e308, 5e-324, -0.0, 10**300, 0.1]
        await guest.send({"type": "send", "data": numbers})
        assert (await host.until("message"))["data"] == numbers
        await host.close()
        await guest.close()


class TestOnAnyTransport:
    """The rule lives in the session and the registry, not in the TCP server."""

    @pytest.mark.parametrize("name", NOT_JSON)
    async def test_handle_text_answers_bad_request(self, name: str) -> None:
        host, guest, session = await seated_pair()
        await session.handle_text(NOT_JSON[name])
        assert [message["code"] for message in guest.sent] == ["bad_request"]
        assert host.sent == []

    @pytest.mark.parametrize("value", [float("nan"), float("-inf"), nested(200_000)])
    @pytest.mark.parametrize("field", [("send", "data"), ("echo", "t")])
    async def test_handle_json_refuses_what_it_could_not_write(
        self, field: tuple[str, str], value: object
    ) -> None:
        """A transport may decode the frame itself, with a laxer decoder."""
        host, guest, session = await seated_pair()
        kind, key = field
        await session.handle_json({"type": kind, key: value})
        [error] = guest.sent
        assert (error["code"], error["request"]) == ("bad_request", kind)
        assert host.sent == []

    async def test_relay_json_raises_for_a_direct_caller(self) -> None:
        registry = RoomRegistry(RoomPolicy())
        host, guest = RecordingPeer(), RecordingPeer()
        room, _ = await registry.create(host)
        _, member = await registry.join(room.code, guest)
        host.sent.clear()
        with pytest.raises(BadRequestError):
            await registry.relay_json(room, member, {"x": float("inf")})
        assert host.sent == []
