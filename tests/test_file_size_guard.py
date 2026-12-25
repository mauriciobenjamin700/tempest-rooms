"""Guard: no hand-written ``.py`` file passes 1000 lines.

The same ceiling ``tempest-fastapi-sdk`` enforces (``tests/test_file_size_
guard.py`` there, #1064): a file that size is hard to change and to review.
This package starts under it, so there is no allowlist; a file that grows
past the ceiling is split by responsibility. Generated modules (``Do not
edit by hand`` in the module docstring) are exempt.

Blind spot: line count, not bytes -- a long line does not count twice.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT: Path = Path(__file__).resolve().parent.parent

MAX_LINES: int = 1000
"""Ceiling per file."""

SCANNED: tuple[str, ...] = ("tempest_rooms", "tests", "scripts")
"""Directories whose ``.py`` files are counted."""

GENERATED_MARKER: str = "Do not edit by hand"


def oversized(root: Path) -> list[str]:
    """List every scanned file above :data:`MAX_LINES`.

    Args:
        root (Path): Repository root.

    Returns:
        list[str]: ``path: N lines`` per offender, sorted.
    """
    found: list[str] = []
    for directory in SCANNED:
        for path in sorted((root / directory).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if GENERATED_MARKER in (ast.get_docstring(ast.parse(text)) or ""):
                continue
            count = len(text.splitlines())
            if count > MAX_LINES:
                found.append(f"{path.relative_to(root).as_posix()}: {count} lines")
    return found


def test_no_file_passes_the_ceiling() -> None:
    """Every package, test and script file stays at or under 1000 lines."""
    assert oversized(ROOT) == []


def test_the_guard_fires_one_line_above(tmp_path: Path) -> None:
    """1001 lines fail, 1000 pass, a generated module is exempt."""
    package = tmp_path / "tempest_rooms"
    package.mkdir()
    for directory in ("tests", "scripts"):
        (tmp_path / directory).mkdir()
    (package / "big.py").write_text("x = 1\n" * (MAX_LINES + 1), encoding="utf-8")
    (package / "edge.py").write_text("x = 1\n" * MAX_LINES, encoding="utf-8")
    (package / "gen.py").write_text(
        '"""Generated. Do not edit by hand."""\n' + "x = 1\n" * 2000,
        encoding="utf-8",
    )
    assert oversized(tmp_path) == [f"tempest_rooms/big.py: {MAX_LINES + 1} lines"]
