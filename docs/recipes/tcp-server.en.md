---
description: "Use when the game client speaks raw TCP: runs the room server in plain asyncio, without a framework, and shows the client in Python and on Android."
---

# TCP server

This recipe runs a room server in an `asyncio` process, without a web
framework, and connects two players to it. Read [The protocol](../protocol.md)
for the full list of messages.

## Why frames, not loose bytes

TCP is a byte stream with no message boundaries, and the server does not know
your game's protocol. It still needs to know where a message ends, to relay it
whole. So every message travels in a frame:

```text
[u32 length, big-endian][u8 kind][payload: length bytes]
```

| Kind | Constant | Payload |
| --- | --- | --- |
| `0` | `FRAME_JSON` | control message, UTF-8 JSON |
| `1` | `FRAME_BINARY` | binary relay: `[u8 slot][game bytes]` |

`length` counts the payload only. A frame above `max_frame_bytes` (64 KiB by
default) closes the connection before the server reads its body.

!!! info "A message may arrive larger than it left"
    The server decodes the JSON message and encodes it again in ASCII before
    relaying it: an `é` goes from 2 to 6 bytes, and in the worst case the text
    gets 6 times larger. That is why `read_frame` takes 394,240 bytes by default
    (`DEFAULT_MAX_READ_BYTES`, 6 × 64 KiB + 1024) and not 64 KiB. If you raise
    the server's `max_frame_bytes`, pass `6 * max_frame_bytes + 1024` to
    `read_frame`. A binary frame does not grow.

## The server

```python title="server.py"
# docs-example: skip (serves until interrupted)
import asyncio

from tempest_rooms import RoomPolicy, RoomRegistry, serve_game_rooms_tcp


async def main() -> None:
    """Serve the rooms until the process is interrupted."""
    registry = RoomRegistry(RoomPolicy(max_players=4, protocol_version="6"))
    server = await serve_game_rooms_tcp(
        registry,
        host="127.0.0.1",
        port=47200,
        max_connections=500,
        max_connections_per_host=32,
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
```

Run it with `python server.py`. `Ctrl+C` ends it right away, even with people
playing: the server's `close()` stops accepting connections and ends the open
ones.

The two `max_connections` keep one client alone from taking the whole server.
Without them there is no cap; [Open connections](../limits.md#open-connections)
shows how to pick the values.

What it does on every connection:

- turns on **`TCP_NODELAY`**: a lockstep game sends a small frame every tick,
  and Nagle's algorithm would hold that frame back waiting for more data;
- sends `{"type": "ping"}` every `heartbeat_seconds` (15 s by
  default); any frame from the client counts as a sign of life, and
  `{"type": "pong"}` gets no reply;
- closes a client silent for `heartbeat_timeout_seconds` (45 s); their seat
  waits for the `resume`;
- refuses an unknown frame kind or invalid JSON with `error` (`bad_request`),
  without closing.

The `ping` and the reconnection window run in the background. If one of them
fails for a reason other than the connection dropping, the error is logged at
`ERROR` by the `tempest_common.lifecycle` logger, labelled `tempest-rooms ping`
or `tempest-rooms grace window`. The cases are in
`tests/rooms/test_background_tasks.py`.

Raw TCP has no close code, so the server tries to say why first with
`{"type": "close", "code": ..., "reason": ...}`, in two cases: `4409` when the
player came back on another connection, `4429` when this one used up its
[mistakes in the code and in the token](../limits.md#per-owner-limits). In the
others the connection ends with no notice: silence, a frame over
`max_frame_bytes`, a client that stopped reading, a connection over the cap and
the server closing. The cases are in `tests/rooms/test_tcp_endings.py`.

!!! tip "Phones on the network"
    `127.0.0.1` only accepts connections from the machine itself. For phones to
    reach the server, use `host="0.0.0.0"` on a network you control.

## TLS, to open it to the internet

`server.py` talks in the clear: whoever is on the path reads the room code, the
token and the game. Pass an `SSLContext` and the process itself speaks TLS:

```python title="server_tls.py"
# docs-example: skip (needs a certificate)
import asyncio
import ssl

from tempest_rooms import RoomPolicy, RoomRegistry, serve_game_rooms_tcp


async def main() -> None:
    """Serve the rooms in TLS until the process is interrupted."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain("fullchain.pem", "privkey.pem")
    server = await serve_game_rooms_tcp(
        RoomRegistry(RoomPolicy(max_players=4, protocol_version="6")),
        host="0.0.0.0",
        port=47200,
        max_connections=500,
        max_connections_per_host=32,
        ssl=context,
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
```

`fullchain.pem` and `privkey.pem` are the files of your certificate, with the
names certbot uses. The client connects by the name in the certificate, and the
rest of the protocol does not change:
`asyncio.open_connection("rooms.example.com", 47200, ssl=True)`.

!!! tip "Renew the certificate without dropping the rooms"
    Call `context.load_cert_chain(...)` again when the files change. New
    connections get the new certificate, and whoever is playing goes on.

!!! warning "A proxy in front hides the clients"
    With a TCP proxy terminating TLS (nginx `stream`, HAProxy), every player
    arrives with its address and shares the same limits. Prefer `ssl=`; if the
    proxy is mandatory, read [Behind a proxy](../limits.md#behind-a-proxy)
    first.

## Two players in a room

The example below is complete: it opens the server on a free port and plays
both devices.

```python title="players.py"
import asyncio
import json
from typing import Any

from tempest_rooms import (
    FRAME_BINARY,
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    read_frame,
    serve_game_rooms_tcp,
)


class Player:
    """One TCP player speaking the framed room protocol."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.reader = reader
        self.writer = writer

    async def send(self, message: dict[str, Any]) -> None:
        """Send a control message."""
        self.writer.write(encode_frame(FRAME_JSON, json.dumps(message).encode()))
        await self.writer.drain()

    async def send_bytes(self, data: bytes) -> None:
        """Send a binary relay frame."""
        self.writer.write(encode_frame(FRAME_BINARY, data))
        await self.writer.drain()

    async def until(self, kind: str) -> dict[str, Any]:
        """Read frames until a control message of ``kind`` arrives."""
        while True:
            frame_kind, payload = await read_frame(self.reader)
            if frame_kind == FRAME_JSON:
                message: dict[str, Any] = json.loads(payload)
                if message["type"] == kind:
                    return message

    async def binary(self) -> bytes:
        """Read frames until a binary one arrives."""
        while True:
            frame_kind, payload = await read_frame(self.reader)
            if frame_kind == FRAME_BINARY:
                return payload


async def main() -> None:
    """Two devices meet over TCP and swap one tick of input."""
    registry = RoomRegistry(RoomPolicy(max_players=4, protocol_version="6"))
    server = await serve_game_rooms_tcp(registry, port=0)
    port: int = server.sockets[0].getsockname()[1]

    host = Player(*await asyncio.open_connection("127.0.0.1", port))
    guest = Player(*await asyncio.open_connection("127.0.0.1", port))
    await host.send({"type": "create", "name": "Ana", "version": "6"})
    code: str = (await host.until("welcome"))["room"]["code"]
    await guest.send({"type": "join", "code": code, "name": "Bia", "version": "6"})
    print("guest in slot", (await guest.until("welcome"))["slot"])  # guest in slot 1

    tick, bits = (7).to_bytes(4, "big"), (16).to_bytes(2, "big")
    await guest.send_bytes(bytes([0]) + tick + bits)
    received = await host.binary()
    print("host received", received.hex(" "))  # host received 01 00 00 00 07 00 10

    host.writer.close()
    guest.writer.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
```

The guest sent tick 7's input to slot `0` (the host), and the host received it
with the first byte swapped for the sender's slot (`01`).

!!! tip "The same client is a test double"
    The `Player` class is a fake guest to test the game without a second
    device.

## On Android

The channel wraps each game message in a frame and opens each frame received.
The suite does not run this snippet:

```kotlin
class RoomChannel(host: String, port: Int) {
    private val socket = Socket().apply {
        tcpNoDelay = true
        connect(InetSocketAddress(host, port), 5_000)
    }
    private val input = DataInputStream(BufferedInputStream(socket.getInputStream()))
    private val output = DataOutputStream(BufferedOutputStream(socket.getOutputStream()))

    @Synchronized
    fun sendControl(json: String) = writeFrame(0, json.toByteArray(Charsets.UTF_8))

    // A game message for one slot (0xFF = everyone else).
    @Synchronized
    fun sendGame(toSlot: Int, message: ByteArray) =
        writeFrame(1, byteArrayOf(toSlot.toByte()) + message)

    private fun writeFrame(kind: Int, payload: ByteArray) {
        output.writeInt(payload.size)   // big-endian, as the server expects
        output.writeByte(kind)
        output.write(payload)
        output.flush()
    }

    // Blocks until the next frame: (kind, payload).
    fun readFrame(): Pair<Int, ByteArray> {
        val size = input.readInt()
        val kind = input.readUnsignedByte()
        val payload = ByteArray(size).also { input.readFully(it) }
        return kind to payload
    }
}
```

A kind `1` frame carries `[sender slot][game message]`. A kind `0` frame is
control: keep `player_id`, `resume_token` and the code from `welcome`, handle
`player_disconnected` and answer `ping` with `pong` while the game sits in a
menu. When the connection ends mid-match, open another one and try the `resume`,
except after a `close` with `4409`: the player is already on another connection.

With the server in TLS, only the socket changes:

```kotlin
private val socket = (SSLSocketFactory.getDefault().createSocket() as SSLSocket).apply {
    tcpNoDelay = true
    connect(InetSocketAddress(host, port), 5_000)
    sslParameters = sslParameters.apply { endpointIdentificationAlgorithm = "HTTPS" }
    startHandshake()
}
```

!!! warning "Keep the `endpointIdentificationAlgorithm` line"
    Without it, `SSLSocket` checks that the certificate is valid, but not that
    it belongs to **your** server: it takes the one of any other name.

## Recap

- `serve_game_rooms_tcp(registry, ...)` serves the rooms in plain `asyncio`.
- Every message goes in a frame `[u32 length][u8 kind][payload]`.
- `TCP_NODELAY`, ping and drop on silence come built in.
- Over the internet, pass `ssl=`: the process speaks TLS with no proxy in front.
- `encode_frame` and `read_frame` build a client in a few lines.
