"""Game rooms over raw TCP, for a client that does not speak WebSocket.

Same protocol as a WebSocket room, framed for a byte stream, because a
stream has no message boundaries and the room server must know where one
message ends to relay it whole::

    [u32 length, big-endian][u8 kind][payload: length bytes]

``kind`` :data:`FRAME_JSON` (``0``) carries a UTF-8 JSON control message;
``kind`` :data:`FRAME_BINARY` (``1``) carries a binary relay frame,
``[u8 slot][payload]``. ``length`` counts the payload only.

The server pings with ``{"type": "ping"}`` every ``heartbeat_seconds``; any
inbound frame proves the client alive (a ``{"type": "pong"}`` gets no reply),
and a client silent for ``heartbeat_timeout_seconds`` is closed. Sockets get
``TCP_NODELAY``: a lockstep game sends a small frame every tick, and Nagle's
algorithm would hold it back waiting for more.

A raw stream has no close code, so the server says why in a message first, in
two cases: ``{"type": "close", "code": 4409, "reason": "replaced"}`` to a
connection whose player came back on another one, and ``4429``
(``"too many attempts"``) to one that used up its ``max_failed_joins``. Any
other ending is the end of the stream alone: silence, a frame over
``max_frame_bytes``, a client that stopped reading, a connection over a limit,
and the server closing.

This runs alone in an ``asyncio`` program, or next to an ASGI application
(from its lifespan) sharing the same registry. Pass ``ssl`` to serve in TLS.
Behind a proxy every client has the proxy's address, so the limits per client
address treat all of them as one.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import socket
import struct
from ssl import SSLContext
from typing import Any, Final

from tempest_common.lifecycle import spawn_background

from tempest_rooms._codec import decode_message
from tempest_rooms._delivery import CLOSE_TIMEOUT_SECONDS
from tempest_rooms._server import LiveConnections, RoomServer, hang_up, let_go
from tempest_rooms.errors import BadRequestError
from tempest_rooms.registry import RoomRegistry
from tempest_rooms.session import RoomSession, hello_message, ping_message

logger: logging.Logger = logging.getLogger(__name__)

FRAME_HEADER: Final[struct.Struct] = struct.Struct("!IB")
"""``[u32 payload length][u8 kind]``, big-endian."""

FRAME_JSON: Final[int] = 0
"""Frame kind of a UTF-8 JSON control message."""

FRAME_BINARY: Final[int] = 1
"""Frame kind of a binary relay frame."""

DEFAULT_MAX_FRAME_BYTES: Final[int] = 65_536
"""Largest payload :func:`serve_game_rooms_tcp` accepts by default."""

DEFAULT_MAX_READ_BYTES: Final[int] = 6 * DEFAULT_MAX_FRAME_BYTES + 1024
"""Largest payload :func:`read_frame` accepts by default: 394 240 bytes.

It is above what the server accepts because a message grows on the way out.
The server decodes a JSON message and encodes it again, in ASCII, before
relaying it: ``"é"`` goes from two bytes to the six of ``\\u00e9``, an emoji
from four to twelve, and U+007F, the worst case, from one to six. So the text
of the largest message a server with the default limit takes comes out at most
six times larger, and the 1024 bytes hold the
``{"type":"message","from":...,"data":...}`` around it. A binary frame never
grows.

A server started with another ``max_frame_bytes`` needs
``6 * max_frame_bytes + 1024`` on the reading side.
"""

_IPV6_CLIENT_PREFIX: Final[int] = 64
"""Bits of an IPv6 address that tell clients apart; the client picks the rest."""

TLS_HANDSHAKE_TIMEOUT_SECONDS: Final[float] = 10.0
"""How long a client may take to finish the TLS handshake; ``asyncio`` gives 60.

A connection is handed over, and counted, only after the handshake, so until
then nothing else limits it.
"""

DRAIN_TIMEOUT_SECONDS: Final[float] = 5.0
"""How long a client may leave its connection full before it is dropped.

A registry with a longer ``send_timeout`` promised that player more time, so
:func:`serve_game_rooms_tcp` waits for the longer of the two; with
``send_timeout=None`` it waits as long as it tolerates silence.
"""


class FrameTooLargeError(ValueError):
    """A frame announced a payload above the limit of the side reading it."""


def encode_frame(kind: int, payload: bytes) -> bytes:
    """Frame one message for the TCP protocol.

    Args:
        kind (int): :data:`FRAME_JSON` or :data:`FRAME_BINARY`.
        payload (bytes): The message.

    Returns:
        bytes: ``header + payload``.
    """
    return FRAME_HEADER.pack(len(payload), kind) + payload


async def read_frame(
    reader: asyncio.StreamReader, *, max_frame_bytes: int = DEFAULT_MAX_READ_BYTES
) -> tuple[int, bytes]:
    """Read one frame.

    Args:
        reader (asyncio.StreamReader): The stream.
        max_frame_bytes (int): Largest payload accepted. The default,
            :data:`DEFAULT_MAX_READ_BYTES`, is for a client: it takes every
            message another player can make a server with the default limits
            send. The server passes its own, smaller, limit.

    Returns:
        tuple[int, bytes]: ``(kind, payload)``.

    Raises:
        asyncio.IncompleteReadError: When the stream ends mid-frame.
        FrameTooLargeError: When the header announces more than
            ``max_frame_bytes``; nothing more is read.
    """
    header = await reader.readexactly(FRAME_HEADER.size)
    length, kind = FRAME_HEADER.unpack(header)
    if length > max_frame_bytes:
        raise FrameTooLargeError(f"frame of {length} bytes over {max_frame_bytes}")
    return kind, await reader.readexactly(length)


class TCPRoomPeer:
    """A :class:`~tempest_rooms.RoomPeer` over a TCP stream.

    Attributes:
        writer (asyncio.StreamWriter): The stream.
    """

    def __init__(
        self,
        writer: asyncio.StreamWriter,
        *,
        drain_timeout: float = DRAIN_TIMEOUT_SECONDS,
    ) -> None:
        """Wrap a stream.

        Args:
            writer (asyncio.StreamWriter): The stream.
            drain_timeout (float): Seconds a write waits for a client that
                stopped reading before the connection is dropped.
        """
        self.writer: asyncio.StreamWriter = writer
        self._drain_timeout: float = drain_timeout
        self._lock: asyncio.Lock = asyncio.Lock()

    async def _write(self, frame: bytes) -> None:
        """Write one frame whole, never interleaved with another.

        The wait for a full connection is bounded here, and not only in the
        registry's broadcasts, because the session's own replies go through
        no other limit: unbounded, a client that asks for ``echo`` and never
        reads would keep its handler here, out of reach of the heartbeat
        timeout.

        Args:
            frame (bytes): The framed message.

        Raises:
            ConnectionAbortedError: When the client left the connection full
                for ``drain_timeout``; the connection is gone by then.
        """
        async with self._lock:
            self.writer.write(frame)
            try:
                async with asyncio.timeout(self._drain_timeout):
                    await self.writer.drain()
            except TimeoutError:
                self.writer.transport.abort()
                raise ConnectionAbortedError("the client stopped reading") from None

    async def send_json(self, message: dict[str, Any], /) -> None:
        """Send one control message.

        Args:
            message (dict[str, Any]): The message.
        """
        payload = json.dumps(message, separators=(",", ":")).encode()
        await self._write(encode_frame(FRAME_JSON, payload))

    async def send_text(self, text: str, /) -> None:
        """Send one control message already encoded as JSON text.

        Args:
            text (str): The JSON text.
        """
        await self._write(encode_frame(FRAME_JSON, text.encode()))

    async def send_bytes(self, data: bytes, /) -> None:
        """Send one binary relay frame.

        Args:
            data (bytes): The frame.
        """
        await self._write(encode_frame(FRAME_BINARY, data))

    async def close(self, code: int, reason: str, /) -> None:
        """Say why, then close the stream.

        Sends ``{"type": "close", "code": code, "reason": reason}`` as a JSON
        frame, because a raw stream has no close code of its own, and then
        closes; a write failure is ignored, the stream closes anyway. When
        the write buffer still holds data (the client stopped reading, or
        the caller cancelled the wait for the goodbye), the stream is
        aborted instead: the goodbye could only arrive after that data, and
        a graceful close would wait for the buffer to drain.

        Args:
            code (int): Close code, sent in a ``{"type": "close"}`` message.
            reason (str): Short reason.
        """
        if self.writer.transport.get_write_buffer_size():
            self.writer.transport.abort()
            return
        try:
            with contextlib.suppress(Exception):
                await self.send_json({"type": "close", "code": code, "reason": reason})
        finally:
            hang_up(self.writer)


async def serve_game_rooms_tcp(
    registry: RoomRegistry,
    *,
    host: str = "127.0.0.1",
    port: int = 47_200,
    heartbeat_seconds: float = 15.0,
    heartbeat_timeout_seconds: float = 45.0,
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
    max_connections: int | None = None,
    max_connections_per_host: int | None = None,
    ssl: SSLContext | None = None,
) -> asyncio.Server:
    """Start a TCP game room server.

    Args:
        registry (RoomRegistry): The rooms; share it with another
            transport (``make_game_room_router`` of ``tempest-fastapi-sdk``)
            to put TCP and WebSocket players in the same rooms. With an
            ``identity_resolver``, the token comes in ``create`` or ``join``
            and is read until one is accepted: a connection opens without
            one, and goes on after it expires.
        host (str): Interface to bind; ``"0.0.0.0"`` to accept phones on the
            network.
        port (int): TCP port; ``0`` picks a free one (read it from
            ``server.sockets[0].getsockname()``).
        heartbeat_seconds (float): How often the server pings, above 0.
        heartbeat_timeout_seconds (float): Silence tolerated before closing.
            A client that sends but stopped reading is dropped too, once its
            connection stays full for :data:`DRAIN_TIMEOUT_SECONDS`.
        max_frame_bytes (int): Largest payload accepted; a larger header
            closes the connection.
        max_connections (int | None): Connections served at once; one more is
            dropped before ``hello``. With ``None`` the only limit is the
            file descriptors of the process, and one client can hold them
            all.
        max_connections_per_host (int | None): The same, for each client
            address, or ``/64`` network over IPv6. Leave it ``None`` behind a
            proxy, whose address is the one every client arrives with.
        ssl (SSLContext | None): Serve in TLS with this context, made with
            ``ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)`` and the
            certificate in ``load_cert_chain``. ``None`` serves in clear. Both
            connection limits count a connection once its handshake is done,
            and it has :data:`TLS_HANDSHAKE_TIMEOUT_SECONDS` for that.

    Returns:
        asyncio.Server: The listening server; ``close()`` it on shutdown. That
        also ends the live connections, so ``wait_closed()`` returns, and
        ``serve_forever()`` ends on Ctrl+C, with players connected.

    Raises:
        ValueError: When the heartbeat interval is not above zero, the
            timeout is not above it, or a connection limit is below one.
    """
    if not heartbeat_seconds > 0:
        raise ValueError("heartbeat_seconds must be above 0")
    if heartbeat_timeout_seconds <= heartbeat_seconds:
        raise ValueError("heartbeat_timeout_seconds must exceed heartbeat_seconds")
    for name, limit in (
        ("max_connections", max_connections),
        ("max_connections_per_host", max_connections_per_host),
    ):
        if limit is not None and limit < 1:
            raise ValueError(f"{name} must be at least 1 or None")
    patience = registry.send_timeout
    if patience is None:
        patience = heartbeat_timeout_seconds
    drain_timeout = max(DRAIN_TIMEOUT_SECONDS, patience)
    connections = LiveConnections(
        limit=max_connections, limit_per_host=max_connections_per_host
    )

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Serve one connection, or drop it when there is no place for it.

        Args:
            reader (asyncio.StreamReader): Inbound stream.
            writer (asyncio.StreamWriter): Outbound stream.
        """
        client_key = _client_key(writer)
        reason = connections.refusal(client_key)
        if reason is not None:
            logger.info("refusing TCP room connection: %s", reason)
            writer.transport.abort()
            return
        with connections.serving(writer, client_key):
            await play(reader, writer, client_key)

    async def play(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        client_key: str | None,
    ) -> None:
        """Run the room protocol on one connection until it ends.

        Args:
            reader (asyncio.StreamReader): Inbound stream.
            writer (asyncio.StreamWriter): Outbound stream.
            client_key (str | None): Who a guest is charged as.
        """
        raw = writer.get_extra_info("socket")
        if raw is not None:
            with contextlib.suppress(OSError):
                raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        peer = TCPRoomPeer(writer, drain_timeout=drain_timeout)
        session = RoomSession(registry, peer, client_key=client_key)
        pinger = spawn_background(
            _ping(peer, heartbeat_seconds), label="tempest-rooms ping"
        )
        try:
            await peer.send_json(hello_message(registry, heartbeat_seconds))
            while True:
                kind, payload = await asyncio.wait_for(
                    read_frame(reader, max_frame_bytes=max_frame_bytes),
                    timeout=heartbeat_timeout_seconds,
                )
                await _dispatch(session, kind, payload)
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        except FrameTooLargeError as error:
            logger.info("closing TCP room connection: %s", error)
        finally:
            pinger.cancel()
            try:
                await session.close()
            finally:
                await let_go(writer)

    server = await asyncio.start_server(
        handle,
        host,
        port,
        ssl=ssl,
        ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT_SECONDS if ssl else None,
        ssl_shutdown_timeout=CLOSE_TIMEOUT_SECONDS if ssl else None,
    )
    return RoomServer(server, connections)


def _client_key(writer: asyncio.StreamWriter) -> str | None:
    """Return who a connection is charged as: its address, or its IPv6 network.

    An IPv6 customer is given a ``/64`` or more and picks the rest of the
    address, so one customer could show up as a new client on every
    connection. An IPv4 client reported by an IPv6 socket
    (``::ffff:203.0.113.7``) is charged as IPv4: all of them share the first
    64 bits.

    Args:
        writer (asyncio.StreamWriter): Outbound stream.

    Returns:
        str | None: The IPv4 address or the first address of the ``/64``;
        ``None`` when the transport has no address (a Unix socket).
    """
    peername = writer.get_extra_info("peername")
    if not (isinstance(peername, tuple) and peername and isinstance(peername[0], str)):
        return None
    host = peername[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    network = ipaddress.IPv6Network((int(address), _IPV6_CLIENT_PREFIX), strict=False)
    return str(network.network_address)


async def _dispatch(session: RoomSession, kind: int, payload: bytes) -> None:
    """Hand one frame to the session.

    Args:
        session (RoomSession): The connection's session.
        kind (int): The frame kind.
        payload (bytes): The frame payload.
    """
    if kind == FRAME_BINARY:
        await session.handle_binary(payload)
        return
    if kind != FRAME_JSON:
        await session.handle_invalid(f"unknown frame kind {kind}")
        return
    try:
        message = decode_message(payload.decode())
    except BadRequestError as error:
        await session.handle_invalid(error.message)
    except ValueError:
        await session.handle_invalid("frame is not UTF-8 JSON")
    else:
        await session.handle_json(message)


async def _ping(peer: TCPRoomPeer, interval: float) -> None:
    """Ping the client every ``interval`` seconds until cancelled.

    A write that fails because the connection is going away ends the pings
    quietly: the read loop is the one that reports the drop. Any other failure
    goes up, to be logged under the label of the task.

    Args:
        peer (TCPRoomPeer): The connection.
        interval (float): Seconds between pings.

    Raises:
        Exception: Whatever the write raised with the connection still open.
    """
    try:
        while True:
            await asyncio.sleep(interval)
            await peer.send_json(ping_message())
    except Exception:
        if not peer.writer.is_closing():
            raise


__all__: list[str] = [
    "DEFAULT_MAX_FRAME_BYTES",
    "DEFAULT_MAX_READ_BYTES",
    "FRAME_BINARY",
    "FRAME_HEADER",
    "FRAME_JSON",
    "FrameTooLargeError",
    "TCPRoomPeer",
    "encode_frame",
    "read_frame",
    "serve_game_rooms_tcp",
]
