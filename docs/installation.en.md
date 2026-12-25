---
description: "How to install tempest-rooms with uv or pip, what the base brings and how to check that no web framework came along."
---

# Installation

```bash
uv add tempest-rooms
```

or

```bash
pip install tempest-rooms
```

Python 3.12 or newer.

## What the base brings

| Package | What for |
| --- | --- |
| `tempest-common` | the constant-time comparison of the `resume_token`, the background tasks and the lazy package root |

The rest is the stdlib (`asyncio`, `socket`, `struct`). There is no extra.

## Checking the install

```python
import sys

import tempest_rooms
from tempest_rooms import RoomRegistry, serve_game_rooms_tcp

print(RoomRegistry().room_count)  # 0
print(callable(serve_game_rooms_tcp))  # True
print(sorted({"fastapi", "starlette", "sqlalchemy"} & set(sys.modules)))  # []
print(isinstance(tempest_rooms.__version__, str))  # True
```

The third line shows that no framework was imported to get the TCP server.

## Recap

- `uv add tempest-rooms`, no extra.
- The only direct dependency is `tempest-common`.
- The FastAPI WebSocket endpoint belongs to `tempest-fastapi-sdk`.
