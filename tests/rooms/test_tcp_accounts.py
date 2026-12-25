"""What a TCP server with an ``identity_resolver`` asks of a connection.

The token comes in the ``create`` or ``join`` message, so the connection is
already open when it is read, and ``max_failed_joins`` is what keeps one
connection from trying tokens without end.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from tempest_rooms import (
    RoomIdentity,
    RoomPolicy,
    RoomRegistry,
    RoomSession,
    serve_game_rooms_tcp,
)
from tests.rooms.tcp_player import TcpPlayer


class Accounts:
    """An ``identity_resolver`` that keeps the tokens it was asked about."""

    def __init__(self) -> None:
        self.valid: dict[str, RoomIdentity] = {
            "ana-token": RoomIdentity(player_id="ana", name="Ana"),
            "bia-token": RoomIdentity(player_id="bia", name="Bia"),
        }
        self.asked: list[str] = []

    async def __call__(self, token: str) -> RoomIdentity | None:
        self.asked.append(token)
        return self.valid.get(token)


@pytest.fixture
def accounts() -> Accounts:
    return Accounts()


@pytest.fixture
async def port(accounts: Accounts) -> AsyncIterator[int]:
    registry = RoomRegistry(identity_resolver=accounts)
    async with await serve_game_rooms_tcp(registry, port=0) as server:
        yield server.sockets[0].getsockname()[1]


async def refusal(player: TcpPlayer, **message: Any) -> tuple[str, str]:
    """Send a message the server refuses; return the ``code`` and ``request``."""
    await player.send(message)
    error = await player.until("error")
    return error["code"], error["request"]


async def assert_closed_for_too_many_attempts(player: TcpPlayer) -> None:
    """Read the goodbye and the end of the stream."""
    assert await player.until("close") == {
        "type": "close",
        "code": 4429,
        "reason": "too many attempts",
    }
    with pytest.raises(asyncio.IncompleteReadError):
        await player.frame()
    await player.close()


@pytest.mark.parametrize("kind", ["create", "join"])
async def test_the_sixth_token_is_not_looked_at(
    port: int, accounts: Accounts, kind: str
) -> None:
    player = await TcpPlayer.open(port)
    guesses = [f"guess-{number}" for number in range(5)]
    for guess in guesses:
        assert await refusal(player, type=kind, code="ABCD", token=guess) == (
            "unauthorized",
            kind,
        )
    assert await refusal(player, type=kind, code="ABCD", token="ana-token") == (
        "too_many_attempts",
        kind,
    )
    await assert_closed_for_too_many_attempts(player)
    assert accounts.asked == guesses


async def test_no_token_counts_as_a_wrong_one(port: int, accounts: Accounts) -> None:
    player = await TcpPlayer.open(port)
    for token in ({}, {"token": None}, {"token": 7}, {"token": ""}, {"token": []}):
        assert (await refusal(player, type="create", **token))[0] == "unauthorized"
    assert (await refusal(player, type="create"))[0] == "too_many_attempts"
    await assert_closed_for_too_many_attempts(player)
    assert accounts.asked == []


async def test_wrong_tokens_and_wrong_codes_add_up(port: int) -> None:
    host, player = await TcpPlayer.open(port), await TcpPlayer.open(port)
    code = await host.create(token="ana-token")
    wrong = "AAAA" if code != "AAAA" else "BBBB"
    for _ in range(3):
        assert (await refusal(player, type="create"))[0] == "unauthorized"
    for _ in range(2):
        assert await refusal(player, type="join", code=wrong, token="bia-token") == (
            "room_not_found",
            "join",
        )
    assert (await refusal(player, type="join", code=code))[0] == "too_many_attempts"
    await assert_closed_for_too_many_attempts(player)
    await host.close()


async def test_a_new_token_after_a_refused_one_is_accepted(port: int) -> None:
    """A client renews an expired token and goes on, on the same connection."""
    player = await TcpPlayer.open(port)
    for _ in range(4):
        await refusal(player, type="create", token="expired")
    await player.create(token="ana-token")
    await player.close()


async def test_the_limit_can_be_disabled(accounts: Accounts) -> None:
    registry = RoomRegistry(
        RoomPolicy(max_failed_joins=None), identity_resolver=accounts
    )
    async with await serve_game_rooms_tcp(registry, port=0) as server:
        player = await TcpPlayer.open(server.sockets[0].getsockname()[1])
        for _ in range(20):
            assert (await refusal(player, type="create"))[0] == "unauthorized"
        await player.create(token="ana-token")
        await player.close()


async def test_the_token_is_read_once(port: int, accounts: Accounts) -> None:
    """An account stays signed in after its token expires, as the docs say."""
    host, guest = await TcpPlayer.open(port), await TcpPlayer.open(port)
    code = await host.create(token="ana-token")
    await guest.join(code, token="bia-token")
    accounts.valid.clear()
    await host.send({"type": "send", "data": "still here"})
    assert (await guest.until("message"))["from"] == "ana"
    await host.send({"type": "leave"})
    await host.until("left")
    await host.send({"type": "create"})
    seat = await host.until("welcome")
    await host.close()
    back = await TcpPlayer.open(port)
    await back.send(
        {
            "type": "resume",
            "code": seat["room"]["code"],
            "player_id": seat["player_id"],
            "resume_token": seat["resume_token"],
        }
    )
    assert (await back.until("welcome"))["resumed"] is True
    assert accounts.asked == ["ana-token", "bia-token"]
    await back.close()
    await guest.close()


async def test_a_connection_that_never_sends_a_token_stays_open(
    accounts: Accounts,
) -> None:
    registry = RoomRegistry(identity_resolver=accounts)
    async with await serve_game_rooms_tcp(
        registry, port=0, heartbeat_seconds=1, heartbeat_timeout_seconds=1.5
    ) as server:
        player = await TcpPlayer.open(server.sockets[0].getsockname()[1])
        for _ in range(4):
            await asyncio.sleep(0.5)
            await player.send({"type": "echo", "t": 1})
            assert (await player.until("echo"))["t"] == 1
        await player.close()


async def test_an_identity_from_the_handshake_is_not_asked_again(
    accounts: Accounts,
) -> None:
    """A transport that reads the token first (a WebSocket) hands the account over."""

    class Peer:
        """A connection that keeps the last control message."""

        def __init__(self) -> None:
            self.last: dict[str, Any] = {}

        async def send_json(self, message: dict[str, Any], /) -> None:
            self.last = message

        async def send_bytes(self, data: bytes, /) -> None:
            return None

        async def close(self, code: int, reason: str, /) -> None:
            return None

    peer = Peer()
    session = RoomSession(
        RoomRegistry(identity_resolver=accounts),
        peer,
        identity=RoomIdentity(player_id="ana", name="Ana"),
    )
    for _ in range(8):
        await session.handle_json({"type": "create"})
        assert peer.last["type"] == "welcome"
        await session.handle_json({"type": "leave"})
    assert (accounts.asked, session.failed_joins) == ([], 0)
