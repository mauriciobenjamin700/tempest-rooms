---
description: "Use to configure the room server: RoomPolicy, per-owner, wrong-code and connection limits, accounts with identity_resolver, a player who stopped reading and the single process."
---

# Rules, limits and accounts

`RoomRegistry` holds the rooms; `RoomPolicy` states the rules they all follow.

| Field | Default | What it does |
| --- | --- | --- |
| `max_players` | `4` | Seats per room, from 2 to 254 |
| `protocol_version` | `None` | Version every client announces; another is refused with `version_mismatch` |
| `reconnect_grace_seconds` | `10.0` | How long a dropped player's seat waits; `0` frees it at once |
| `messages_per_second` / `burst` | `120.0` / `240` | Relay rate per player, `send` and binary together |
| `control_messages_per_second` / `control_burst` | `120.0` / `240` | Rate per connection of everything else: `echo`, `pong`, `create`, `start` and any refused frame |
| `max_rooms` | `1000` | Rooms open on the server |
| `code_length` | `4` | Characters in the code, from 4 to 12 |
| `lock_when_playing` | `True` | Refuses `join` while the room is `playing` (`resume` goes through) |
| `allowed_message_types` | `None` | List of the `data.type` values `send` accepts |
| `max_name_length` | `24` | Characters kept of the name |

Over one of the two rates, the message is dropped and the connection stays
open. The sender gets `rate_limited` once a second at most for each rate, and
nothing for the ones in between. The default for control is twice what a client
spends when it measures its latency with an `echo` on every frame of a 60 fps
game, and the burst takes 3 s of that client held back by the network, all at
once. The cases are in `tests/rooms/test_control_rate.py`.

## Per-owner limits

Without a limit, one client alone would open the `max_rooms` rooms, or guess
codes until it landed in someone's room. Both are charged to an **owner**: the
account, when there is an `identity_resolver`; otherwise the `client_key` the
transport passes. The TCP server passes the client's address and, over IPv6,
its `/64` network: whoever has one of those picks the rest of the address, and
would show up as a new owner on every connection.

| Field | Default | What it does |
| --- | --- | --- |
| `max_rooms_per_owner` | `8` | Rooms open per owner; beyond it, `create` answers `too_many_rooms` |
| `max_failed_joins` | `5` | Mistakes per connection, in the code and in the [token](#an-account-instead-of-a-guest); the next attempt answers `too_many_attempts` and the connection closes with `4429` |
| `max_failed_joins_per_owner` | `20` | Wrong codes per owner within `failed_join_window_seconds` (`60`), across its connections |

```python
import asyncio
from typing import Any

from tempest_rooms import RoomPolicy, RoomRegistry, RoomSession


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
    registry = RoomRegistry(RoomPolicy(max_rooms_per_owner=1))
    first, second = LastMessage(), LastMessage()
    await RoomSession(registry, first, client_key="203.0.113.7").handle_json(
        {"type": "create"}
    )
    print(first.message["type"])  # welcome
    await RoomSession(registry, second, client_key="203.0.113.7").handle_json(
        {"type": "create"}
    )
    print(second.message["code"])  # too_many_rooms


asyncio.run(main())
```

A room counts for whoever created it until it closes, even after they left and
the other players stayed.

`None` turns each limit off. The cases are in
`tests/rooms/test_abuse_limits.py`.

## Open connections

The per-owner limits count rooms and wrong codes. A connection that only answers
`pong` spends neither: without a cap, one client alone opens connections until
the process runs out of file descriptors, and nobody else gets in. The cap is an
argument of `serve_game_rooms_tcp`:

| Argument | Default | What it does |
| --- | --- | --- |
| `max_connections` | `None` | Connections at once on the server |
| `max_connections_per_host` | `None` | Connections at once per address, or per `/64` network over IPv6 |

```python
import asyncio
import json

from tempest_rooms import RoomRegistry, read_frame, serve_game_rooms_tcp


async def main() -> None:
    """Connect twice from one address to a server that takes one."""
    server = await serve_game_rooms_tcp(
        RoomRegistry(), port=0, max_connections=500, max_connections_per_host=1
    )
    port: int = server.sockets[0].getsockname()[1]
    first, first_writer = await asyncio.open_connection("127.0.0.1", port)
    _, hello = await read_frame(first)
    print(json.loads(hello)["type"])  # hello
    second, second_writer = await asyncio.open_connection("127.0.0.1", port)
    print(await second.read())  # b''
    first_writer.close()
    second_writer.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
```

A connection over the cap closes right away, without `hello`. The reason goes to
the `tempest_rooms.tcp` log, at `INFO`, without the client's address.

To pick the values:

- **`max_connections`**: stay a few hundred below the file descriptor limit of
  the process (`ulimit -n`), because a refused connection holds one for a
  moment. systemd gives 1024 to a service that does not change `LimitNOFILE`;
  with it, `500` takes a burst of hundreds of refused connections.
- **`max_connections_per_host`**: `32` is the 8 rooms of 4 players the defaults
  let one owner open. Leave some slack: whoever lost the network comes back on
  a new connection, and the old one keeps its place until the server notices
  the silence (`heartbeat_timeout_seconds`, 45 s). Mobile carriers put many
  customers behind one IPv4; if they are your audience, raise the value.

The cases are in `tests/rooms/test_tcp_connection_limits.py`.

!!! warning "With `ssl=`, the cap only applies after the handshake"
    A connection counts once it finishes the TLS handshake. Until then it holds
    a file descriptor, for 10 s at most, and neither cap sees it: a client that
    opens connections and stays mute can still exhaust the process. Also limit
    new connections per address in the machine's firewall.

## Behind a proxy

The way to open the TCP server to the internet is `ssl=`
([recipe](recipes/tcp-server.md#tls-to-open-it-to-the-internet)), with no proxy:
the server sees the address of each client, and the limits tell them apart.

With a TCP proxy in front, every guest arrives with its address and they become
**a single owner**. With the defaults:

- the whole server opens 8 rooms, and the ninth gets `too_many_rooms`;
- 20 wrong codes from one client shut `join` for everyone, even for whoever has
  the right code, for up to 60 s, and that client can do it again;
- `max_connections_per_host` counts everybody together.

If the proxy is mandatory:

1. **Require an account**, with `identity_resolver`. The owner becomes the
   account, and the per-owner limits tell the players apart again.
2. **Pass `max_connections_per_host=None`** and limit the connections per
   address in the proxy, which is what sees the client.

!!! warning "Lifting the limits alone does not solve it"
    With `None` in `max_rooms_per_owner` and `max_failed_joins_per_owner` and
    no account required, one client alone opens the 1000 rooms of `max_rooms`,
    and the next player gets `server_full`.

The server does not read the PROXY header (`send-proxy` in HAProxy,
`proxy_protocol` in nginx): with it on, every connection closes at the first
frame.

## An account instead of a guest

With no configuration, every player is a guest: the server draws the
`player_id` and uses the name the client sent. To require an account, pass an
`identity_resolver`: an async function that trades the token for a
`RoomIdentity`, or `None` when it is not valid.

```python
import asyncio

from tempest_rooms import RoomIdentity, RoomRegistry, UnauthorizedError

ACCOUNTS: dict[str, RoomIdentity] = {
    "secret-of-ana": RoomIdentity(player_id="42", name="Ana"),
}


async def resolve(token: str) -> RoomIdentity | None:
    """Return the account a token belongs to, or ``None``."""
    return ACCOUNTS.get(token)


async def main() -> None:
    registry = RoomRegistry(identity_resolver=resolve)
    print(registry.requires_identity)  # True
    identity = await registry.identify("secret-of-ana")
    print(identity)  # RoomIdentity(player_id='42', name='Ana')
    try:
        await registry.identify("guess")
    except UnauthorizedError as error:
        print(error.code)  # unauthorized


asyncio.run(main())
```

The same player joining the room again takes their seat over, and the old
connection closes with `4409`.

Over TCP, the token goes in the `token` field of `create` or `join`; when it is
missing or invalid, the answer is `error` with `unauthorized`. The server reads
the token until it accepts one. From then on the connection belongs to that
account, and no other token is read:

- **The connection opens without a token, and stays open.** Whoever never sends
  one enters no room, but takes a connection: the cap for that is
  [`max_connections`](#open-connections).
- **The token expiring does not end the connection.** Whoever came in with a
  one-minute token plays past it, opens another room without sending a token and
  comes back with `resume` after a drop.
- **A refused token counts towards `max_failed_joins`**, next to the wrong codes.
  A new connection starts the count again. If your resolver queries a database,
  also limit new connections per address in the firewall.

The cases are in `tests/rooms/test_tcp_accounts.py`.

!!! danger "A token of what kind?"
    If your authentication signs the access token, the refresh token and the
    pending second-factor token with the same secret, check the token's type in
    the resolver. Decoding it and returning the `sub` lets in someone who has
    not passed the second factor yet. On FastAPI,
    `make_jwt_room_identity_resolver` from `tempest-fastapi-sdk` already makes
    that check.

## A player who stopped reading

A phone that froze without closing the connection stops reading, the buffer
fills up and the next write would hang. `RoomRegistry` writes to everyone
concurrently and bounds each write by `send_timeout` (`5.0` seconds by
default). A player over it **leaves the room at once**, with no grace window:
the others get `player_left` and, if it was the host, `host_changed`. Their
connection is closed with `1013` (`SLOW_CONSUMER_CLOSE_CODE`), which a TCP
client does not get: the notice would sit behind the data it did not read, so
it only sees the connection end. The cases are in
`tests/rooms/test_send_timeout.py` and `tests/rooms/test_tcp_endings.py`.
`RoomRegistry(send_timeout=None)` waits for as long as the write takes.

The TCP server also bounds what it answers itself (`welcome`, `echo`, `ping`):
whoever leaves the connection full for 5 seconds is disconnected, even while
still sending, and their seat waits for the `resume`, as after any drop. When
`send_timeout` is longer than that, `send_timeout` applies; when it is `None`,
`heartbeat_timeout_seconds` does. The cases are in
`tests/rooms/test_tcp_stalled_client.py`.

## One process

!!! warning "Rooms live in one process's memory"
    Every player of a room must reach the **same replica**: run one replica, or
    split by room code. Restarting the process ends the open rooms.

## Recap

- `RoomPolicy` holds the limits of the room, the server and the owner.
- `max_connections` and `max_connections_per_host` cap the TCP server; without
  them, one client takes every connection.
- With an `identity_resolver`, the room requires an account; without it,
  everyone is a guest.
- Over the internet, use the TCP server's `ssl=`; behind a proxy, require an
  account.
- Whoever stops reading leaves the room without holding the others.
