"""The TCP server serves a whole match with every web framework refused.

``tests/test_no_framework_import_guard.py`` proves the modules import; this
one runs the server, because an import inside a function body would only show
up when the function is called. The child interpreter refuses FastAPI,
Starlette, uvicorn, websockets, SQLAlchemy and the SDK, so a copy installed in
the dev environment cannot hide a dependency on them.
"""

from __future__ import annotations

import subprocess
import sys

REFUSED: tuple[str, ...] = (
    "fastapi",
    "starlette",
    "uvicorn",
    "websockets",
    "sqlalchemy",
    "tempest_fastapi_sdk",
)
"""Top-level packages the child refuses to import."""

MATCH: str = """
import asyncio, importlib.abc, json, sys

REFUSED = {refused!r}


class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".", 1)[0] in REFUSED:
            raise ImportError(f"refused: {{name}}")
        return None


sys.meta_path.insert(0, Refuse())

from tempest_rooms import (
    FRAME_BINARY,
    FRAME_JSON,
    RoomPolicy,
    RoomRegistry,
    encode_frame,
    read_frame,
    serve_game_rooms_tcp,
)


async def until(reader, kind):
    while True:
        frame, payload = await asyncio.wait_for(read_frame(reader), timeout=5)
        if frame == FRAME_BINARY:
            if kind == "binary":
                return payload
            continue
        message = json.loads(payload)
        if message["type"] == kind:
            return message


def control(writer, **message):
    writer.write(encode_frame(FRAME_JSON, json.dumps(message).encode()))


async def main():
    registry = RoomRegistry(RoomPolicy(max_players=2))
    server = await serve_game_rooms_tcp(registry, port=0)
    port = server.sockets[0].getsockname()[1]
    host_in, host_out = await asyncio.open_connection("127.0.0.1", port)
    guest_in, guest_out = await asyncio.open_connection("127.0.0.1", port)
    control(host_out, type="create", name="Ana")
    welcome = await until(host_in, "welcome")
    code = welcome["room"]["code"]
    control(guest_out, type="join", code=code, name="Bia")
    seat = await until(guest_in, "welcome")
    guest_out.write(encode_frame(FRAME_BINARY, bytes([0]) + b"tick"))
    print((await until(host_in, "binary")).hex())
    guest_out.close()
    await until(host_in, "player_disconnected")
    back_in, back_out = await asyncio.open_connection("127.0.0.1", port)
    control(
        back_out,
        type="resume",
        code=code,
        player_id=seat["player_id"],
        resume_token=seat["resume_token"],
    )
    again = await until(back_in, "welcome")
    print(again["slot"], again["resumed"])
    host_out.close()
    back_out.close()
    server.close()
    await server.wait_closed()


asyncio.run(main())
print(sorted(name for name in REFUSED if name in sys.modules))
"""
"""Create, join, relay, drop and resume over TCP; ``{refused}`` is filled in."""


def run(source: str) -> subprocess.CompletedProcess[str]:
    """Run ``source`` in an isolated child interpreter.

    Args:
        source (str): The program.

    Returns:
        subprocess.CompletedProcess[str]: The finished child.
    """
    return subprocess.run(
        [sys.executable, "-I", "-c", source],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_a_match_over_tcp_needs_no_framework() -> None:
    """Relay stamps the sender slot, a dropped guest resumes in slot 1."""
    result = run(MATCH.format(refused=REFUSED))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["01" + b"tick".hex(), "1 True", "[]"]


def test_importing_the_server_loads_no_framework() -> None:
    """The check of issue #1239, verbatim in spirit: an isolated import."""
    result = run(
        "import sys\n"
        "from tempest_rooms import serve_game_rooms_tcp\n"
        f"print([m for m in {REFUSED!r} if m in sys.modules])\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_the_refusal_fires() -> None:
    """The child really refuses a framework, installed or not."""
    source = MATCH.format(refused=REFUSED).replace(
        "asyncio.run(main())", "import fastapi"
    )
    result = run(source)
    assert result.returncode != 0
    assert "refused: fastapi" in result.stderr
