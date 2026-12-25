# tempest-rooms

> **Docs:** [PT-BR](https://mauriciobenjamin700.github.io/tempest-rooms/) · [EN-US](https://mauriciobenjamin700.github.io/tempest-rooms/en/)

Framework-free multiplayer game rooms: a relay server with room codes, host
election, reconnection to the same slot, rate and abuse limits, and JSON or
binary relay over raw TCP, in TLS when you pass an `SSLContext`. It never
simulates the game: authority stays with the clients. No FastAPI, Starlette or
SQLAlchemy — a plain `asyncio` process serves the rooms.

## Install

```bash
uv add tempest-rooms
```

Python 3.12+. The only direct dependency is `tempest-common`; there is no extra.

## Example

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

## What is in it

Every public name is exported from the `tempest_rooms` root, lazily: `import
tempest_rooms` loads no submodule.

| Theme | Main names |
| --- | --- |
| Rooms and rules | `RoomRegistry`, `RoomPolicy`, `RoomIdentity`, `IdentityResolver` |
| TCP server and client | `serve_game_rooms_tcp`, `encode_frame`, `read_frame`, `FRAME_JSON`, `FRAME_BINARY` |
| Protocol without a transport | `RoomSession`, `RoomPeer`, `hello_message`, `ping_message` |
| Refusals | `RoomError` and its subclasses, each with a stable `code` |

## Coming from tempest-fastapi-sdk

This is the framework-free core of `tempest_fastapi_sdk.rooms`. A FastAPI
service that uses the SDK changes no import: the design is for the SDK to depend
on `tempest-rooms` and re-export the same objects. The WebSocket endpoint
(`make_game_room_router`) and the JWT identity resolver stay in the SDK. See
[Coming from tempest-fastapi-sdk](https://mauriciobenjamin700.github.io/tempest-rooms/en/from-sdk/).

## Development

```bash
make install     # uv sync with the docs group
make check       # ruff + format check + mypy --strict + pytest
make docs-build  # mkdocs build --strict, both locales
make smoke       # build the wheel, install it in a clean venv, serve a room
```

Releases run locally (`make release`, `make publish`, `make docs-deploy`);
nothing depends on GitHub Actions.

## License

MIT.
