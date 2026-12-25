"""Smoke test of an installed wheel, run by ``make smoke`` in a clean venv.

Run it with ``python -I`` from the venv the wheel went into, so the checkout
is not on ``sys.path`` and every import resolves from the installed copy.

Checks, in order: FastAPI, Starlette, SQLAlchemy and Alembic are refused at
import and none of them is installed; ``import tempest_rooms`` loads no
submodule; every module of the wheel imports; every lazy name resolves; the
TCP server opens a port and seats a player in a room, still with no framework
imported.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import pkgutil
import sys
from collections.abc import Sequence
from types import ModuleType

BLOCKED: frozenset[str] = frozenset({"fastapi", "starlette", "sqlalchemy", "alembic"})
"""Top-level packages refused at import and required to be absent."""

MIN_MODULES: int = 9
"""Fewest modules the wheel must carry (the 0.1.0 count, measured)."""


class Refuse(importlib.abc.MetaPathFinder):
    """Meta-path finder that refuses every :data:`BLOCKED` package."""

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        """Refuse a blocked package, let anything else through.

        Args:
            fullname (str): Dotted name being imported.
            path (Sequence[str] | None): Parent package path.
            target (ModuleType | None): Module being reloaded.

        Returns:
            importlib.machinery.ModuleSpec | None: Always ``None`` for
            packages that are not blocked.

        Raises:
            ImportError: When ``fullname`` is under a blocked package.
        """
        if fullname.split(".", 1)[0] in BLOCKED:
            raise ImportError(f"blocked framework import: {fullname}")
        return None


async def create_a_room() -> int:
    """Serve rooms on a free TCP port and create one as a client.

    Returns:
        int: The slot the server gave the player.
    """
    from tempest_rooms import (
        FRAME_JSON,
        RoomRegistry,
        encode_frame,
        read_frame,
        serve_game_rooms_tcp,
    )

    server = await serve_game_rooms_tcp(RoomRegistry(), port=0)
    port: int = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(encode_frame(FRAME_JSON, json.dumps({"type": "create"}).encode()))
    await writer.drain()
    message: dict[str, object] = {}
    while message.get("type") != "welcome":
        _, payload = await asyncio.wait_for(read_frame(reader), timeout=5)
        message = json.loads(payload)
    writer.close()
    server.close()
    await server.wait_closed()
    slot = message["slot"]
    assert isinstance(slot, int), message
    return slot


def main() -> None:
    """Run every check and print the version.

    Raises:
        AssertionError: When a check fails.
    """
    assert all(importlib.util.find_spec(name) is None for name in BLOCKED), (
        "a framework is installed with the base wheel"
    )
    sys.meta_path.insert(0, Refuse())

    import tempest_rooms

    loaded = [name for name in sys.modules if name.startswith("tempest_rooms.")]
    assert loaded == [], f"the root import loaded {loaded}"

    modules = [
        info.name
        for info in pkgutil.walk_packages(
            tempest_rooms.__path__, prefix="tempest_rooms."
        )
    ]
    for name in modules:
        importlib.import_module(name)
    assert len(modules) >= MIN_MODULES, modules
    missing = [
        name for name in tempest_rooms.__all__ if not hasattr(tempest_rooms, name)
    ]
    assert missing == [], missing

    assert asyncio.run(create_a_room()) == 0, "the host is not in slot 0"
    leaked = sorted(BLOCKED & {name.split(".", 1)[0] for name in sys.modules})
    assert leaked == [], f"framework imported: {leaked}"
    print("Smoke OK (base) · version =", tempest_rooms.__version__)


if __name__ == "__main__":
    main()
