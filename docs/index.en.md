---
description: "What tempest-rooms is: a framework-free multiplayer room server with room codes, a host, reconnection and JSON or binary relay over TCP."
---

# tempest-rooms

**Multiplayer game rooms without a web framework.**

An online game needs a meeting point: players join a **room** by a short code,
know who the host is and exchange messages with low latency. `tempest-rooms`
is that server. It **does not simulate the game**: it groups the players,
relays their messages and handles what every online game would write the same
way.

- The sender of every message is the one the server knows, never a field the
  client sends.
- A room has a player limit, refuses newcomers during a match and checks the
  protocol version.
- When the host leaves, another player takes over and everyone is told.
- A dropped player keeps the seat for a grace window and comes back with
  `resume`, in the same slot.
- There are limits on the rate per player and per connection, rooms per owner,
  wrong codes and, on the TCP server, connections.

The package uses the stdlib and `tempest-common`. It imports no FastAPI,
Starlette or SQLAlchemy: a plain `asyncio` process serves the rooms.

```python
import asyncio
import json

from tempest_rooms import (
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    read_frame,
    serve_game_rooms_tcp,
)


async def main() -> None:
    registry = RoomRegistry(RoomPolicy(max_players=4))
    server = await serve_game_rooms_tcp(registry, port=0)
    port: int = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    _, hello = await read_frame(reader)
    print(json.loads(hello)["type"])  # hello

    request = json.dumps({"type": "create", "name": "Ana"}).encode()
    writer.write(encode_frame(FRAME_JSON, request))
    await writer.drain()
    _, payload = await read_frame(reader)
    welcome = json.loads(payload)
    print(welcome["type"], welcome["slot"], len(welcome["room"]["code"]))  # welcome 0 4
    print(registry.room_count)  # 1

    writer.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
```

The example opens the server on a free port, connects a client and creates a
room: the creator sits in slot `0`, with a 4-character code.

!!! info "Coming from `tempest-fastapi-sdk`?"
    Change no import: the design is for the SDK to depend on `tempest-rooms` and
    keep exporting the same names from `tempest_fastapi_sdk.rooms`. The
    WebSocket endpoint stays there. See
    [Coming from tempest-fastapi-sdk](from-sdk.md).

## What is in it

Every public name is exported from the `tempest_rooms` root:

| Theme | Main names |
| --- | --- |
| [TCP server](recipes/tcp-server.md) | `serve_game_rooms_tcp`, `encode_frame`, `read_frame`, `FRAME_JSON`, `FRAME_BINARY` |
| [The protocol](protocol.md) | `RoomSession`, `hello_message`, `ping_message`, `BROADCAST_SLOT` |
| [Rules, limits and accounts](limits.md) | `RoomPolicy`, `RoomRegistry`, `RoomIdentity`, `IdentityResolver` |
| [Another transport](transport.md) | `RoomPeer`, `RoomSession` |

## Where to start

1. [Installation](installation.md).
2. The [TCP server](recipes/tcp-server.md) recipe, from server to client.
3. [The protocol](protocol.md), to write your game's client.
4. [Rules, limits and accounts](limits.md), before opening it to the internet.

## Recap

- `RoomRegistry` holds the rooms; `RoomPolicy` states the rules.
- `serve_game_rooms_tcp` serves the protocol over TCP, without a framework.
- Authority over the game stays with the clients.
