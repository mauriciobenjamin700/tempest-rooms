"""A raw TCP client of the framed room protocol, shared by the TCP tests."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from tempest_rooms import FRAME_BINARY, FRAME_JSON, encode_frame, read_frame


class TcpPlayer:
    """A raw TCP client speaking the framed room protocol."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.reader = reader
        self.writer = writer

    @classmethod
    async def open(cls, port: int) -> TcpPlayer:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        return cls(reader, writer)

    async def send(self, message: dict[str, Any]) -> None:
        await self.send_raw(json.dumps(message).encode())

    async def send_raw(self, payload: bytes, kind: int = FRAME_JSON) -> None:
        """Send one frame as is, valid or not."""
        self.writer.write(encode_frame(kind, payload))
        await self.writer.drain()

    async def send_bytes(self, data: bytes) -> None:
        await self.send_raw(data, FRAME_BINARY)

    async def create(self, **fields: Any) -> str:
        """Open a room and return its code."""
        await self.send({"type": "create", **fields})
        code: str = (await self.until("welcome"))["room"]["code"]
        return code

    async def join(self, code: str, **fields: Any) -> dict[str, Any]:
        """Enter a room and return the ``welcome``."""
        await self.send({"type": "join", "code": code, **fields})
        return await self.until("welcome")

    async def frame(self) -> tuple[int, Any]:
        kind, payload = await asyncio.wait_for(read_frame(self.reader), timeout=5)
        return kind, json.loads(payload) if kind == FRAME_JSON else payload

    async def until(self, kind: str) -> dict[str, Any]:
        while True:
            frame_kind, message = await self.frame()
            if frame_kind == FRAME_JSON and message["type"] == kind:
                return dict(message)

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


__all__: list[str] = ["TcpPlayer"]
