---
description: "For users of tempest_fastapi_sdk.rooms: where each module came from, what stayed in the SDK (the WebSocket endpoint) and what changed."
---

# Coming from tempest-fastapi-sdk

The core of `tempest_fastapi_sdk.rooms` lives here now. If your service is
FastAPI and uses the SDK, **change no import**: the design is for the SDK to
depend on `tempest-rooms` and keep exporting the same names, as the same
objects (`tempest_fastapi_sdk.rooms.RoomRegistry is
tempest_rooms.RoomRegistry`).

Install `tempest-rooms` directly when the server only speaks TCP and does not
need FastAPI.

## Where each module came from

| In the SDK | Here |
| --- | --- |
| `from tempest_fastapi_sdk.rooms import X` | `from tempest_rooms import X` |
| `tempest_fastapi_sdk.rooms.<module>` | `tempest_rooms.<module>` |

The modules that came: `registry`, `session`, `tcp`, `policy`, `errors` and
`snapshots`.

## What stayed in the SDK

| Stayed in the SDK | Why |
| --- | --- |
| `make_game_room_router`, `WebSocketRoomPeer`, `peer_address`, `DEFAULT_GAME_ROOM_PATH`, `UNAUTHORIZED_CLOSE_CODE` | FastAPI WebSocket endpoint |
| `make_jwt_room_identity_resolver` | uses the SDK's `JWTUtils` |

## TCP and WebSocket in the same room

The registry is the meeting point. Once the SDK depends on this package, a
player on TCP and another in the browser share the room:

```python
# docs-example: skip (needs tempest-fastapi-sdk)
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from tempest_fastapi_sdk.rooms import make_game_room_router
from tempest_fastapi_sdk.settings import WebSocketSettings

from tempest_rooms import RoomRegistry, serve_game_rooms_tcp

registry = RoomRegistry()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the TCP port next to the WebSocket endpoint, same rooms."""
    tcp = await serve_game_rooms_tcp(registry, host="127.0.0.1", port=47200)
    yield
    tcp.close()
    await tcp.wait_closed()


app = FastAPI(lifespan=lifespan)
app.include_router(make_game_room_router(registry, settings=WebSocketSettings()))
```

`tcp.close()` also ends the connections of whoever is playing, so shutting the
service down does not wait for anyone to leave.

!!! warning "Only after the switch in the SDK"
    The suite runs this block with a stand-in FastAPI and SDK
    (`tests/rooms/test_documented_servers.py`), because neither is a dependency of
    this package. While your SDK version still carries its own copy of `rooms`,
    import everything from `tempest_fastapi_sdk.rooms`: a `RoomError` raised by
    one package is not caught by the other's `except RoomError`.

## What changed

- **The logger names.** `tempest_fastapi_sdk.rooms.registry` and
  `tempest_fastapi_sdk.rooms.tcp` are now `tempest_rooms.registry` and
  `tempest_rooms.tcp`. If you set levels by name, switch the prefix.
- **`heartbeat_seconds` has to be above zero.** With `0`, the server sent
  `ping` without a pause; now `serve_game_rooms_tcp` raises `ValueError`.
- **The TCP server's `close()`** also ends the open connections, instead of only
  refusing new ones.

Names, error codes and messages are the SDK's, and signatures only gained
optional parameters, such as `ssl=` and `max_connections=` of
`serve_game_rooms_tcp`.

## Recap

- In the SDK, the imports do not change.
- Outside FastAPI, replace `tempest_fastapi_sdk.rooms` with `tempest_rooms`.
- The WebSocket endpoint and the JWT resolver stayed in the SDK.
- The loggers changed prefix.
