"""The TCP server object, and the connections it answers for.

``asyncio`` leaves live connections open when a server closes, and then waits
for each of them: with one player in a room, ``serve_forever()`` would ignore
Ctrl+C for as long as the player stayed.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter
from collections.abc import Generator
from typing import Any

from tempest_rooms._delivery import CLOSE_TIMEOUT_SECONDS


def hang_up(writer: asyncio.StreamWriter) -> None:
    """Close a stream without waiting for a client that stopped reading.

    A graceful close drains the write buffer first, so bytes nobody reads keep
    the socket open for as long as the client holds its end. With something
    still pending the stream is aborted instead. A stream already closing is
    left alone: closing a TLS one twice breaks its transport.

    Args:
        writer (asyncio.StreamWriter): The stream.
    """
    if writer.transport.get_write_buffer_size():
        writer.transport.abort()
    elif not writer.transport.is_closing():
        writer.close()


async def let_go(writer: asyncio.StreamWriter) -> None:
    """Hang up and make sure the socket is released.

    TLS has a goodbye of its own and a buffer under it that
    ``get_write_buffer_size()`` does not show, so a client that answers the
    goodbye and stops reading keeps the socket open. Whatever is left after
    :data:`~tempest_rooms._delivery.CLOSE_TIMEOUT_SECONDS` is dropped.

    Args:
        writer (asyncio.StreamWriter): The stream.
    """
    hang_up(writer)
    try:
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_TIMEOUT_SECONDS):
                await writer.wait_closed()
    finally:
        writer.transport.abort()


class LiveConnections:
    """The connections one TCP server is serving, and how many it may serve.

    Attributes:
        limit (int | None): Connections served at once.
        limit_per_host (int | None): Connections served at once per client.
        closed (bool): Whether the server closed; a connection that was still
            being accepted then is refused.
    """

    def __init__(
        self, *, limit: int | None = None, limit_per_host: int | None = None
    ) -> None:
        """Start with no connection.

        Args:
            limit (int | None): Connections served at once; ``None`` sets no
                limit.
            limit_per_host (int | None): The same, for each client address.
        """
        self.limit: int | None = limit
        self.limit_per_host: int | None = limit_per_host
        self.closed: bool = False
        self._live: dict[asyncio.Task[Any], asyncio.StreamWriter] = {}
        self._per_host: Counter[str] = Counter()

    def refusal(self, host: str | None) -> str | None:
        """Tell why one more connection cannot be served.

        Args:
            host (str | None): Who the connection is charged to; ``None``
                counts only towards the total.

        Returns:
            str | None: The reason, or ``None`` when there is room for it.
        """
        if self.closed:
            return "the server is closing"
        if self.limit is not None and len(self._live) >= self.limit:
            return f"max_connections ({self.limit}) reached"
        cap = self.limit_per_host
        if host is not None and cap is not None and self._per_host[host] >= cap:
            return f"max_connections_per_host ({cap}) reached"
        return None

    @contextlib.contextmanager
    def serving(
        self, writer: asyncio.StreamWriter, host: str | None
    ) -> Generator[None]:
        """Keep a connection on the books while its handler runs.

        Args:
            writer (asyncio.StreamWriter): The connection of the current task.
            host (str | None): Who it is charged to.

        Yields:
            None: The connection holds its place until the block ends.
        """
        task = asyncio.current_task()
        assert task is not None
        self._live[task] = writer
        if host is not None:
            self._per_host[host] += 1
        try:
            yield
        finally:
            del self._live[task]
            if host is not None:
                self._per_host[host] -= 1
                if not self._per_host[host]:
                    del self._per_host[host]

    def close(self) -> None:
        """Hang up on every connection.

        Each handler finds its stream ended, as if the client had left, so
        the seats are given up the usual way.
        """
        for writer in list(self._live.values()):
            hang_up(writer)

    def abort(self) -> None:
        """Drop every connection, with whatever was still on its way out."""
        for writer in list(self._live.values()):
            writer.transport.abort()

    async def finished(self) -> None:
        """Wait for the handlers, then cancel the ones that are stuck.

        A handler may be waiting for something that is not its stream, such as
        an identity resolver that never answers.
        """
        if not self._live:
            return
        _, stuck = await asyncio.wait(self._live, timeout=CLOSE_TIMEOUT_SECONDS)
        for task in stuck:
            task.cancel()


class RoomServer(asyncio.Server):
    """The listening server, whose ``close()`` also ends the connections.

    It wraps the event loop's own server instead of changing it, because
    uvloop's is an extension type that refuses a new ``close``; and it is an
    :class:`asyncio.Server` on every loop, although nothing of the base class
    runs here.
    """

    def __init__(self, server: asyncio.Server, connections: LiveConnections) -> None:
        """Wrap a listening server.

        Args:
            server (asyncio.Server): What the event loop returned.
            connections (LiveConnections): The connections it accepted.
        """
        self._server: asyncio.Server = server
        self._connections: LiveConnections = connections

    @property
    def sockets(self) -> tuple[Any, ...]:
        """Return the listening sockets.

        Returns:
            tuple[Any, ...]: One per address, empty once closed.
        """
        return tuple(self._server.sockets)

    def get_loop(self) -> asyncio.AbstractEventLoop:
        """Return the event loop of the server.

        Returns:
            asyncio.AbstractEventLoop: The loop.
        """
        return self._server.get_loop()

    def is_serving(self) -> bool:
        """Tell whether new connections are accepted.

        Returns:
            bool: ``False`` once closed.
        """
        return self._server.is_serving()

    async def start_serving(self) -> None:
        """Accept connections; the server already does when it is returned."""
        await self._server.start_serving()

    async def serve_forever(self) -> None:
        """Serve until cancelled or closed, then end every connection.

        Runs in a task of its own so that a cancellation is noticed here
        first: the wrapped server answers it by waiting for its connections,
        which nobody would have ended.

        Raises:
            asyncio.CancelledError: When cancelled, and when :meth:`close` is
                called meanwhile.
            RuntimeError: When the server is closed, or already serving
                forever.
        """
        serving = asyncio.ensure_future(self._server.serve_forever())
        try:
            await asyncio.wait({serving})
        except asyncio.CancelledError:
            self.close()
            await self.wait_closed()
            raise
        await serving

    def close(self) -> None:
        """Stop listening and hang up on every player.

        A player sees the stream end, with no ``close`` message, and their
        seat waits for a ``resume`` as after any drop.
        """
        self._connections.closed = True
        self._server.close()
        self._connections.close()

    def close_clients(self) -> None:
        """Hang up on every player and keep listening."""
        self._connections.close()

    def abort_clients(self) -> None:
        """Drop every player at once and keep listening."""
        self._connections.abort()

    async def wait_closed(self) -> None:
        """Wait until the server closed and every connection ended."""
        await self._server.wait_closed()
        await self._connections.finished()


__all__: list[str] = ["LiveConnections", "RoomServer", "hang_up", "let_go"]
