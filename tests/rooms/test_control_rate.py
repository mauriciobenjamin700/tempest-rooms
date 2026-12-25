"""The rate limit of what is not a relay, per connection.

``messages_per_second`` only covers relayed messages. Without a limit for the
rest, a host switching ``start`` and ``end`` would flood its guests with
``room_state``, and one connection sending ``echo`` without pause would take the
event loop from every other player.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tempest_rooms import (
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    RoomSession,
    serve_game_rooms_tcp,
)
from tests.rooms.tcp_player import TcpPlayer


class Clock:
    """A clock that only moves when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Player:
    """A connection that keeps what the server sends, and its session."""

    def __init__(self, registry: RoomRegistry) -> None:
        self.inbox: list[dict[str, Any]] = []
        self.frames: list[bytes] = []
        self.session = RoomSession(registry, self)

    async def send_json(self, message: dict[str, Any], /) -> None:
        self.inbox.append(message)

    async def send_bytes(self, data: bytes, /) -> None:
        self.frames.append(data)

    async def close(self, code: int, reason: str, /) -> None:
        return None

    async def say(self, **message: Any) -> list[dict[str, Any]]:
        """Send one control message; return what came back."""
        self.inbox.clear()
        await self.session.handle_json(message)
        return list(self.inbox)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def registry(clock: Clock) -> RoomRegistry:
    """Rooms where a connection has 5 control messages, and 10 more a second."""
    return RoomRegistry(
        RoomPolicy(control_messages_per_second=10, control_burst=5), clock=clock
    )


LIMITED: dict[str, Any] = {
    "type": "error",
    "code": "rate_limited",
    "message": "too many messages; slow down",
    "request": "echo",
}


async def test_the_excess_is_dropped_with_one_warning_a_second(
    registry: RoomRegistry, clock: Clock
) -> None:
    player = Player(registry)
    for number in range(5):
        assert await player.say(type="echo", t=number) == [
            {"type": "echo", "t": number}
        ]
    assert await player.say(type="echo") == [LIMITED]
    for _ in range(50):
        assert await player.say(type="echo") == []
    clock.now += 0.1
    assert await player.say(type="echo", t="back") == [{"type": "echo", "t": "back"}]
    assert await player.say(type="echo") == []
    clock.now += 100
    for _ in range(5):
        assert (await player.say(type="echo"))[0]["type"] == "echo"
    assert await player.say(type="echo") == [LIMITED]


async def test_the_host_cannot_flood_the_guests_with_state(
    registry: RoomRegistry,
) -> None:
    host, guest = Player(registry), Player(registry)
    code = (await host.say(type="create"))[0]["room"]["code"]
    await guest.say(type="join", code=code)
    guest.inbox.clear()
    for _ in range(100):
        await host.say(type="start")
        await host.say(type="end")
    assert [message["type"] for message in guest.inbox] == ["room_state"] * 4


async def test_relay_and_control_have_a_budget_and_a_warning_each(
    clock: Clock,
) -> None:
    registry = RoomRegistry(
        RoomPolicy(
            messages_per_second=1,
            burst=3,
            control_messages_per_second=1,
            control_burst=3,
        ),
        clock=clock,
    )
    host, guest = Player(registry), Player(registry)
    code = (await host.say(type="create"))[0]["room"]["code"]
    await guest.say(type="join", code=code)
    for _ in range(10):
        await host.say(type="echo")
    guest.inbox.clear()
    for number in range(3):
        assert await host.say(type="send", data=number) == []
    assert [message["data"] for message in guest.inbox] == [0, 1, 2]
    [limited] = await host.say(type="send", data=3)
    assert (limited["code"], limited["request"]) == ("rate_limited", "send")
    assert (await guest.say(type="echo"))[0]["type"] == "echo"


@pytest.mark.parametrize(
    "message",
    [
        {"type": "send", "data": 1},
        {"type": "send"},
        {"type": "dance"},
        {"type": 7},
        {"type": "resume", "code": "ABCD", "player_id": "x", "resume_token": "y"},
        {"type": "leave"},
    ],
    ids=["unseated", "incomplete", "unknown", "typeless", "resume", "leave"],
)
async def test_what_is_refused_costs_a_control_message(
    registry: RoomRegistry, message: dict[str, Any]
) -> None:
    player = Player(registry)
    answers = [await player.say(**message) for _ in range(30)]
    codes = [answer[0]["code"] for answer in answers if answer]
    assert len(codes) == 6
    assert codes[-1] == "rate_limited"
    assert "rate_limited" not in codes[:-1]


async def test_a_type_the_room_does_not_allow_costs_a_control_message(
    clock: Clock,
) -> None:
    """It is refused before the relay's own limit looks at it."""
    registry = RoomRegistry(
        RoomPolicy(allowed_message_types=frozenset({"input"}), control_burst=5),
        clock=clock,
    )
    player = Player(registry)
    await player.say(type="create")
    answers = [await player.say(type="send", data={"type": "x"}) for _ in range(30)]
    codes = [answer[0]["code"] for answer in answers if answer]
    assert codes == ["message_not_allowed"] * 4 + ["rate_limited"]


async def test_frames_that_are_no_message_cost_a_control_message(
    registry: RoomRegistry,
) -> None:
    for frame in ("not json", "[]", '"text"', '{"a": NaN}'):
        player = Player(registry)
        for _ in range(30):
            await player.session.handle_text(frame)
        assert [message["code"] for message in player.inbox] == (
            ["bad_request"] * 5 + ["rate_limited"]
        )
    player = Player(registry)
    for _ in range(30):
        await player.session.handle_binary(b"\xff")
    assert [message["code"] for message in player.inbox] == (
        ["not_in_room"] * 5 + ["rate_limited"]
    )


async def test_pong_is_accepted_in_silence_and_counted(
    registry: RoomRegistry,
) -> None:
    player = Player(registry)
    for _ in range(5):
        assert await player.say(type="pong") == []
    [limited] = await player.say(type="pong")
    assert (limited["code"], limited["request"]) == ("rate_limited", "pong")


@pytest.mark.parametrize("message", [{"type": "echo"}, {"type": "send", "data": 1}])
async def test_a_dropped_message_gives_the_others_a_turn(
    clock: Clock, message: dict[str, Any]
) -> None:
    """A full read buffer is handled without a pause, unless the session makes one."""
    registry = RoomRegistry(RoomPolicy(burst=5, control_burst=5), clock=clock)
    player = Player(registry)
    await player.say(type="create")
    turns: list[None] = []

    async def neighbour() -> None:
        while True:
            turns.append(None)
            await asyncio.sleep(0)

    task = asyncio.create_task(neighbour())
    for _ in range(105):
        await player.session.handle_json(message)
    task.cancel()
    assert len(turns) >= 99


async def test_a_normal_client_never_meets_the_default(clock: Clock) -> None:
    """Ten minutes of a client that measures its round trip on every frame.

    It is the busiest client the protocol has a use for: 60 ``echo`` a second,
    a ``pong`` for every ``ping``, and the lobby messages of a match a minute.
    Once a minute the network holds three seconds of it and delivers them all
    at once.
    """
    registry = RoomRegistry(clock=clock)
    player = Player(registry)
    await player.say(type="create")
    answers: list[dict[str, Any]] = []
    held = 0
    for tick in range(600 * 60):
        clock.now += 1 / 60
        held += 1
        if tick % (60 * 60) >= 57 * 60:
            continue
        for _ in range(held):
            answers += await player.say(type="echo", t=tick)
        held = 0
        if tick % (15 * 60) == 0:
            answers += await player.say(type="pong")
        if tick % (60 * 60) == 0:
            answers += await player.say(type="start")
            answers += await player.say(type="end")
    assert {answer["type"] for answer in answers} == {"echo", "room_state"}
    assert len(answers) == 597 * 60 + 2 * 10


async def test_garbage_over_tcp_is_counted_too() -> None:
    registry = RoomRegistry(
        RoomPolicy(control_messages_per_second=0.001, control_burst=5)
    )
    async with await serve_game_rooms_tcp(registry, port=0) as server:
        for payload, kind in ((b"\xff\xfe", FRAME_JSON), (b"x", 9), (b"{", FRAME_JSON)):
            player = await TcpPlayer.open(server.sockets[0].getsockname()[1])
            await player.until("hello")
            for _ in range(30):
                await player.send_raw(payload, kind)
            codes = [(await player.until("error"))["code"] for _ in range(6)]
            assert codes == ["bad_request"] * 5 + ["rate_limited"]
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(player.frame(), 0.05)
            await player.close()


@pytest.mark.parametrize(
    "fields",
    [
        {"control_messages_per_second": 0},
        {"control_messages_per_second": -1},
        {"control_burst": 0},
    ],
)
def test_a_limit_nobody_could_follow_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="control_messages_per_second must be > 0"):
        RoomPolicy(**fields)
