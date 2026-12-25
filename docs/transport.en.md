---
description: "Use to serve tempest-rooms over another transport (a queue, another library's WebSocket): implement RoomPeer and hand the frames to RoomSession."
---

# Another transport

The TCP server is a thin adapter. The protocol lives in `RoomSession`, which
does not know what a socket is. To serve the same rooms over something else you
write two ends:

- a **`RoomPeer`**: three methods for the server to talk to the client
  (`send_json`, `send_bytes`, `close`);
- a read loop that hands every frame to the **`RoomSession`** (`handle_text` or
  `handle_json` for control, `handle_binary` for bytes) and calls `close()`
  when the connection drops.

```python
import asyncio
from typing import Any

from tempest_rooms import RoomRegistry, RoomSession


class QueuePeer:
    """A connection that delivers to a queue instead of a socket."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[dict[str, Any] | bytes] = asyncio.Queue()

    async def send_json(self, message: dict[str, Any], /) -> None:
        await self.inbox.put(message)

    async def send_bytes(self, data: bytes, /) -> None:
        await self.inbox.put(data)

    async def close(self, code: int, reason: str, /) -> None:
        await self.inbox.put({"type": "close", "code": code, "reason": reason})

    async def control(self) -> dict[str, Any]:
        """Return the next control message."""
        message = await self.inbox.get()
        assert isinstance(message, dict)
        return message


async def main() -> None:
    registry = RoomRegistry()
    ana, bia = QueuePeer(), QueuePeer()
    host = RoomSession(registry, ana, client_key="ana")
    guest = RoomSession(registry, bia, client_key="bia")

    await host.handle_text('{"type": "create", "name": "Ana"}')
    code: str = (await ana.control())["room"]["code"]
    await guest.handle_json({"type": "join", "code": code, "name": "Bia"})
    print((await bia.control())["slot"])  # 1
    print((await ana.control())["type"])  # player_joined

    await guest.handle_binary(bytes([0]) + b"tick")
    print(await ana.inbox.get())  # b'\x01tick'

    await guest.close()
    print((await ana.control())["type"])  # player_disconnected


asyncio.run(main())
```

The guest sent `00` + `tick` (destination: slot `0`) and the host received
`01` + `tick`: the server swaps the first byte for the sender's slot.

!!! tip "The same peer is a test double"
    With `QueuePeer` you test the game's client against the real server,
    without a port and without a network.

## What the transport has to do

- **Send the `hello`** on connect: `hello_message(registry,
  heartbeat_seconds)`.
- **Send the `ping`** at the cadence the `hello` announced: `ping_message()`.
  `RoomSession` does not drop a silent client: that deadline belongs to the
  transport.
- **Hand every frame to `RoomSession`**, `pong` included: it gets no reply, but
  counts towards the connection's [control rate](limits.md). A frame that cannot
  be decoded goes to `handle_invalid(reason)`.
- **End the connection in the peer's `close(code, reason)`**. The codes are
  `4409` (the player came back on another connection), `4429` (ran out of
  attempts) and `1013` (stopped reading).
- **Cap the frame size** before reading the body.
- **Pass `client_key`** (the client's address, for one): it is who the
  [per-owner limits](limits.md#per-owner-limits) are charged to when there is
  no account. Without it, a guest is charged to nobody.

!!! info "One encoding per message"
    If the peer also has `async def send_text(self, text: str, /)`, a notice to
    the whole room is encoded to JSON once and delivered through it. Without
    the method, the `dict` arrives through `send_json`.

## Recap

- `RoomPeer` talks to the client, `RoomSession` listens.
- `hello`, `ping`, the silence deadline and the maximum size belong to the
  transport.
- Every transport sharing a `RoomRegistry` shares the rooms.
