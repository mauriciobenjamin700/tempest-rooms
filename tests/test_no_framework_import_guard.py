"""Guard: no module of the package imports a web framework or an ORM.

``tempest-rooms`` exists so a game server that only speaks TCP can run without
installing FastAPI or SQLAlchemy (issue #1239 of ``tempest-fastapi-sdk``). A
single ``from fastapi import ...`` anywhere -- at module level, or transitively
through another package module or a dependency -- puts them back on every
consumer.

Each module is imported in a fresh interpreter whose ``sys.meta_path`` starts
with a finder that refuses :data:`BLOCKED`, so an installed copy in the dev
environment cannot hide the import. The proof that it fires runs the same
probe against a synthetic module that imports ``fastapi``.

The finder also records every attempt, so a module-level
``try: import fastapi / except ImportError`` -- which swallows the refusal --
still fails: the attempt alone is the defect.

Blind spot: an import inside a function body runs only when the function is
called; the probe imports modules, it does not call them.
``tests/rooms/test_tcp_without_framework.py`` covers the TCP path by serving a
room with the same packages refused.
"""

from __future__ import annotations

import pkgutil
import subprocess
import sys
from pathlib import Path

import pytest

import tempest_rooms

ROOT: Path = Path(__file__).resolve().parent.parent

BLOCKED: tuple[str, ...] = (
    "fastapi",
    "starlette",
    "sqlalchemy",
    "alembic",
    "tempest_fastapi_sdk",
)
"""Top-level packages the probe refuses to import."""

PROBE: str = """
import importlib, importlib.abc, sys

BLOCKED = {blocked!r}

ATTEMPTS = []

class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".", 1)[0] in BLOCKED:
            ATTEMPTS.append(name)
            raise ImportError(f"blocked framework import: {{name}}")
        return None

sys.meta_path.insert(0, Refuse())
importlib.import_module({module!r})
leaked = sorted(m for m in sys.modules if m.split(".", 1)[0] in BLOCKED)
assert not leaked, leaked
assert not ATTEMPTS, f"blocked framework import attempted: {{ATTEMPTS}}"
"""
"""Script run in the child interpreter; ``{module}`` is the one to import."""


def package_modules() -> list[str]:
    """List every module of the package, subpackages included.

    Returns:
        list[str]: Dotted names, sorted.
    """
    names: list[str] = ["tempest_rooms"]
    names.extend(
        info.name
        for info in pkgutil.walk_packages(
            tempest_rooms.__path__, prefix="tempest_rooms."
        )
    )
    return sorted(names)


def probe(
    module: str, *, extra_path: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Import ``module`` in a child interpreter with the frameworks blocked.

    Args:
        module (str): Dotted module name.
        extra_path (Path | None): Directory prepended to ``PYTHONPATH``.

    Returns:
        subprocess.CompletedProcess[str]: The finished child.
    """
    paths: list[str] = [str(ROOT)]
    if extra_path is not None:
        paths.insert(0, str(extra_path))
    return subprocess.run(
        [sys.executable, "-c", PROBE.format(blocked=BLOCKED, module=module)],
        env={"PYTHONPATH": ":".join(paths), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_walk_finds_every_subpackage() -> None:
    """The scan is not vacuous: every subpackage is in it."""
    modules = set(package_modules())
    for sub in (
        "_delivery",
        "errors",
        "policy",
        "registry",
        "session",
        "snapshots",
        "tcp",
    ):
        assert f"tempest_rooms.{sub}" in modules


@pytest.mark.parametrize("module", package_modules())
def test_module_imports_without_frameworks(module: str) -> None:
    """Every module imports with every :data:`BLOCKED` package refused."""
    result = probe(module)
    assert result.returncode == 0, result.stderr


def test_the_guard_fires_on_a_framework_import(tmp_path: Path) -> None:
    """A module that does ``from fastapi import FastAPI`` fails the probe."""
    (tmp_path / "offender.py").write_text(
        "from fastapi import FastAPI\n", encoding="utf-8"
    )
    result = probe("offender", extra_path=tmp_path)
    assert result.returncode != 0
    assert "blocked framework import: fastapi" in result.stderr


def test_the_guard_fires_on_a_swallowed_import(tmp_path: Path) -> None:
    """A module-level ``try`` around the import still fails the probe."""
    (tmp_path / "hedged.py").write_text(
        "try:\n    import fastapi\nexcept ImportError:\n    fastapi = None\n",
        encoding="utf-8",
    )
    result = probe("hedged", extra_path=tmp_path)
    assert result.returncode != 0
    assert "blocked framework import attempted: ['fastapi']" in result.stderr


def test_the_guard_fires_on_the_rooms_package_of_the_sdk(tmp_path: Path) -> None:
    """``tempest_fastapi_sdk.rooms`` as it was: the TCP server behind FastAPI.

    Its ``__init__`` imported ``rooms.websocket``, so a caller of
    ``serve_game_rooms_tcp`` paid for FastAPI. A package written that way
    fails here even when the module asked for is framework-free.
    """
    package = tmp_path / "fixture_rooms"
    package.mkdir()
    (package / "__init__.py").write_text(
        "from fixture_rooms.websocket import router as router\n", encoding="utf-8"
    )
    (package / "tcp.py").write_text("import asyncio\n", encoding="utf-8")
    (package / "websocket.py").write_text(
        "from fastapi import APIRouter\n\nrouter = APIRouter()\n", encoding="utf-8"
    )
    result = probe("fixture_rooms.tcp", extra_path=tmp_path)
    assert result.returncode != 0
    assert "blocked framework import: fastapi" in result.stderr


def test_the_guard_fires_on_a_transitive_import(tmp_path: Path) -> None:
    """A module importing a module that imports SQLAlchemy fails too."""
    (tmp_path / "inner.py").write_text("import sqlalchemy.orm\n", encoding="utf-8")
    (tmp_path / "outer.py").write_text("import inner\n", encoding="utf-8")
    result = probe("outer", extra_path=tmp_path)
    assert result.returncode != 0
    assert "blocked framework import: sqlalchemy" in result.stderr
