---
description: "The tempest-rooms protocol: JSON control messages, binary frames with a slot, stable error codes, reconnection and the host."
---

# The protocol

The protocol is the same on every transport. A **control** message is a JSON
object, always with a `type`. A **binary** frame is game bytes, which the server
relays unread, with one slot byte in front.

## Client → server

| `type` | Fields | What it does |
| --- | --- | --- |
| `create` | `name?`, `version?`, `token?` | Opens a room, with you as the host in slot 0 |
| `join` | `code`, `name?`, `version?`, `token?` | Joins a room (code in any case) |
| `resume` | `code`, `player_id`, `resume_token` | Returns to your seat after a drop |
| `send` | `data`, `to?` | Relays `data` to everyone else, or only to player `to` |
| `start` / `end` | — | The host puts the room in `playing` / back to `lobby` |
| `leave` | — | Leaves the room at once, freeing the slot |
| `echo` | `t?` | The server returns `t`: measure the RTT with it |
| `pong` | — | The answer to `ping`: gets no reply |
| *(binary)* | `[u8 destination slot][bytes]` | `0xFF` (`BROADCAST_SLOT`) = everyone else |

## Server → client

| `type` | When |
| --- | --- |
| `hello` | On connect: version, room size, grace window, ping cadence |
| `welcome` | After `create`/`join`/`resume`: `player_id`, `resume_token`, `slot`, `resumed`, `room` |
| `left` | Reply to your `leave`: `code` of the room you left |
| `player_joined` / `player_left` | Someone joined / left (or the grace window ended) |
| `player_disconnected` / `player_reconnected` | Someone dropped / came back |
| `host_changed` | The host left and another took over (the connected one in the lowest slot): `host_id` |
| `room_state` | The room moved to `playing` or `lobby`: `state` |
| `message` | A relayed message: `from` + `data` |
| `echo` | Reply to your `echo`, with the same `t` |
| `error` | A refusal: stable `code`, readable `message` and `request` (the refused `type`) |
| `ping` | The server's sign of life: answer `{"type": "pong"}` when idle |
| `close` | TCP only, before ending a connection whose player came back on another one (`4409`) or that ran out of attempts (`4429`): `code` and `reason`. Outside those two cases, the connection ends with no notice |
| *(binary)* | `[u8 sender slot][bytes]` |

## A refusal does not drop the connection

```python
import asyncio
from typing import Any

from tempest_rooms import RoomRegistry, RoomSession


class LastMessage:
    """A connection that keeps the last control message."""

    def __init__(self) -> None:
        self.message: dict[str, Any] = {}

    async def send_json(self, message: dict[str, Any], /) -> None:
        self.message = message

    async def send_bytes(self, data: bytes, /) -> None:
        return None

    async def close(self, code: int, reason: str, /) -> None:
        return None


async def main() -> None:
    peer = LastMessage()
    session = RoomSession(RoomRegistry(), peer)
    await session.handle_json({"type": "send", "data": {"x": 1}})
    print(peer.message["code"], peer.message["request"])  # not_in_room send
    await session.handle_json({"type": "create"})
    print(peer.message["type"])  # welcome


asyncio.run(main())
```

The client dispatches on `code`, never on the text of `message`:
`room_not_found`, `room_full`, `room_in_match`, `server_full`,
`too_many_rooms`, `too_many_attempts`, `version_mismatch`, `not_host`,
`not_in_room`, `already_in_room`, `player_not_found`, `resume_rejected`,
`rate_limited`, `message_not_allowed`, `unauthorized`, `bad_request`. Each is a
subclass of `RoomError`.

The exception is `too_many_attempts` on the connection that used up its wrong
codes and tokens: it closes with `4429` (see
[Per-owner limits](limits.md#per-owner-limits)).

`rate_limited` arrives once a second at most for each of the
[two rates](limits.md). The other messages over the rate are dropped with no
reply, so do not wait for one per `echo` of a burst.

!!! info "JSON as the standard has it"
    `NaN` and `Infinity` are not JSON, and a number that does not fit a 64-bit
    float (`1e999`) would turn into an infinity on its way out. All three are
    refused with `bad_request` to whoever sent them, and the other players
    receive nothing. The same goes for JSON nested deeper than the interpreter
    decodes: about 10 thousand levels on CPython 3.12 and 3.13. The cases are in
    `tests/rooms/test_strict_json.py`.

## Reconnection

`welcome` carries `player_id` and `resume_token`. Keep both, and the room code,
until the match ends. If the connection drops, open another one and send:

```json
{"type": "resume", "code": "3PJN", "player_id": "a288dacbb8b60115", "resume_token": "…"}
```

Within `reconnect_grace_seconds` you come back in the **same slot**, with
`"resumed": true`, and the others get `player_reconnected`. After that the seat
is freed (`player_left`) and `resume` answers `resume_rejected`. If the old
connection is still open, it is closed with `4409` (`REPLACED_CLOSE_CODE`).

## Recap

- Control is JSON with a `type`; game bytes carry a slot in front.
- The sender (`from` or the slot) is always filled in by the server.
- Handle the error's `code`; the connection stays open.
- Keep `player_id` and `resume_token` to come back after a drop.
