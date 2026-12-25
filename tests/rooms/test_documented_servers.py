"""The servers the docs guard leaves out, run as written with a player connected.

They are out of that guard because they serve until interrupted, need a
certificate, or need FastAPI and ``tempest-fastapi-sdk``.
"""

from __future__ import annotations

import asyncio
import signal
import socket
import ssl
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.rooms.certificates import make_certificate, trusting
from tests.rooms.tcp_player import TcpPlayer
from tests.test_docs_examples_guard import ROOT, all_blocks


def documented(page: str, holding: str) -> tuple[str, int]:
    """Return a server the docs guard skips, on a free port of this machine.

    Args:
        page (str): Page path, relative to the repository root.
        holding (str): Text only the wanted block holds.

    Returns:
        tuple[str, int]: The source, with the documented address and port
        replaced, and the port.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    [source] = [
        source
        for _, source in all_blocks([ROOT / page], ROOT)
        if source.startswith("# docs-example: skip") and holding in source
    ]
    assert source.count("port=47200") == 1
    source = source.replace("port=47200", f"port={port}")
    return source.replace("0.0.0.0", "127.0.0.1"), port


async def reach(port: int, context: ssl.SSLContext | None = None) -> TcpPlayer:
    """Connect to a server that is still starting."""
    name = None if context is None else "localhost"
    async with asyncio.timeout(20):
        while True:
            try:
                reader, writer = await asyncio.open_connection(
                    "127.0.0.1", port, ssl=context, server_hostname=name
                )
            except OSError:
                await asyncio.sleep(0.05)
            else:
                return TcpPlayer(reader, writer)


async def ended(player: TcpPlayer) -> bool:
    """Read what is left of a stream; tell whether it ended."""
    try:
        while True:
            await player.frame()
    except (asyncio.IncompleteReadError, ConnectionError):
        return True
    except TimeoutError:
        return False


@pytest.fixture
def terminal_sigint() -> Iterator[None]:
    """Give a child process the SIGINT it has when started from a terminal.

    A shell script starts a background job (``make check &``) with SIGINT
    ignored, and every child inherits that: the server under test would never
    see Ctrl+C. While this process handles the signal, a child it starts gets
    the default action back.
    """
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, previous)


@pytest.mark.usefixtures("terminal_sigint")
@pytest.mark.parametrize("language", ["", ".en"])
@pytest.mark.parametrize("server", ["server.py", "server_tls.py"])
async def test_ctrl_c_ends_the_recipe_server(
    tmp_path: Path, server: str, language: str
) -> None:
    encrypted = server == "server_tls.py"
    source, port = documented(
        f"docs/recipes/tcp-server{language}.md",
        holding="needs a certificate" if encrypted else "serves until interrupted",
    )
    script = tmp_path / server
    script.write_text(source, encoding="utf-8")
    context = trusting(make_certificate(tmp_path)) if encrypted else None
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(script), cwd=tmp_path, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        player = await reach(port, context)
        await player.create(version="6")
        process.send_signal(signal.SIGINT)
        async with asyncio.timeout(10):
            await process.wait()
        assert await ended(player)
        player.writer.transport.abort()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.parametrize("language", ["", ".en"])
async def test_the_lifespan_ends_with_a_player_connected(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """Run with stand-ins: neither FastAPI nor the SDK is installed here."""

    class FastAPI:
        def __init__(self, *, lifespan: Callable[[Any], Any]) -> None:
            self.lifespan = lifespan

        def include_router(self, router: object) -> None:
            return None

    stand_ins: dict[str, dict[str, object]] = {
        "fastapi": {"FastAPI": FastAPI},
        "tempest_fastapi_sdk": {},
        "tempest_fastapi_sdk.rooms": {
            "make_game_room_router": lambda registry, *, settings: None
        },
        "tempest_fastapi_sdk.settings": {"WebSocketSettings": object},
    }
    for name, members in stand_ins.items():
        module = ModuleType(name)
        vars(module).update(members)
        monkeypatch.setitem(sys.modules, name, module)
    source, port = documented(f"docs/from-sdk{language}.md", holding="lifespan")
    namespace: dict[str, Any] = {"__name__": "documented_app"}
    exec(compile(source, "from-sdk", "exec"), namespace)
    app = namespace["app"]
    async with asyncio.timeout(5):
        async with app.lifespan(app):
            player = await reach(port)
            await player.create()
    assert await ended(player)
    player.writer.transport.abort()
