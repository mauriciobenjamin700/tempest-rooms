"""Guard: no public function or method returns bare ``Any``.

Ported from ``tempest-fastapi-sdk`` (``tests/test_public_any_return_guard.py``
there, #839). An explicit ``-> Any`` tells every type checker to stop checking
the caller. Read with ``ast`` so nothing is imported. Private names (leading
``_``), generated modules (``Do not edit by hand``) and non-bare containers
(``dict[str, Any]``) are out of scope. Exceptions go in
:data:`ALLOWED_ANY_RETURNS` with a reason; a stale entry fails.

Blind spot: a return that resolves to ``Any`` indirectly (an untyped
third-party import) is outside AST scope.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
PACKAGE: Path = REPO_ROOT / "tempest_rooms"
GENERATED_MARKER: str = "Do not edit by hand"

ALLOWED_ANY_RETURNS: dict[str, str] = {}
"""Explicitly permitted ``-> Any`` returns, keyed by ``path::qualname``."""


def is_bare_any(node: ast.expr | None) -> bool:
    """Return ``True`` when ``node`` is a bare ``Any`` annotation.

    Args:
        node (ast.expr | None): The annotation node.

    Returns:
        bool: ``True`` for ``Any``, ``typing.Any`` or a string of either.
    """
    if node is None:
        return False
    if isinstance(node, ast.Name):
        return node.id == "Any"
    if isinstance(node, ast.Attribute):
        return node.attr == "Any"
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip() in {"Any", "typing.Any"}
    return False


class _Visitor(ast.NodeVisitor):
    """Collect public functions returning bare ``Any``."""

    def __init__(self, rel_path: str) -> None:
        """Start a scan of one module.

        Args:
            rel_path (str): Repository-relative path.
        """
        self._rel_path: str = rel_path
        self._scope: list[str] = []
        self.findings: list[str] = []

    def _visit_fn(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """Record ``node`` when public and returning ``Any``.

        Args:
            node (ast.FunctionDef | ast.AsyncFunctionDef): The function.
        """
        if not node.name.startswith("_") and is_bare_any(node.returns):
            self.findings.append(
                f"{self._rel_path}::{'.'.join([*self._scope, node.name])}"
            )
        self._scope.append(node.name)
        self.generic_visit(node)
        self._scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Track the class scope.

        Args:
            node (ast.ClassDef): The class.
        """
        self._scope.append(node.name)
        self.generic_visit(node)
        self._scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Inspect a function.

        Args:
            node (ast.FunctionDef): The function.
        """
        self._visit_fn(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """Inspect an async function.

        Args:
            node (ast.AsyncFunctionDef): The function.
        """
        self._visit_fn(node)


def find_public_any_returns(sources: dict[str, str]) -> list[str]:
    """Return every ``path::qualname`` with a public ``-> Any``.

    Args:
        sources (dict[str, str]): Path to source text.

    Returns:
        list[str]: Sorted offenders.
    """
    hits: list[str] = []
    for path, text in sources.items():
        tree = ast.parse(text, filename=path)
        if GENERATED_MARKER in (ast.get_docstring(tree) or ""):
            continue
        visitor = _Visitor(path)
        visitor.visit(tree)
        hits.extend(visitor.findings)
    return sorted(hits)


def package_sources() -> dict[str, str]:
    """Read every source file of the package.

    Returns:
        dict[str, str]: Repository-relative path to text.
    """
    return {
        path.relative_to(REPO_ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE.rglob("*.py"))
    }


def test_no_public_any_return_outside_allowlist() -> None:
    """Every public function has a concrete return."""
    found = set(find_public_any_returns(package_sources()))
    assert sorted(found - set(ALLOWED_ANY_RETURNS)) == []


def test_allowlist_has_no_stale_entries() -> None:
    """Every allowlist entry still exists and carries a reason."""
    found = set(find_public_any_returns(package_sources()))
    assert sorted(set(ALLOWED_ANY_RETURNS) - found) == []
    assert all(reason.strip() for reason in ALLOWED_ANY_RETURNS.values())


def test_guard_fires_on_historical_violations() -> None:
    """The shapes that shipped in the SDK before #839 are caught."""
    sources: dict[str, str] = {
        "tempest_rooms/enums/base.py": (
            "from typing import Any\n"
            "class _EnumHelpers:\n"
            "    @classmethod\n"
            "    def from_value(cls, value: Any) -> Any:\n"
            "        return value\n"
        ),
        "tempest_rooms/x.py": (
            "import typing\n"
            "async def run() -> typing.Any:\n"
            "    return None\n"
            'def fetch() -> "Any":\n'
            "    return None\n"
            "def _private() -> Any:\n"
            "    return None\n"
            "def mapping() -> dict[str, Any]:\n"
            "    return {}\n"
        ),
        "tempest_rooms/gen.py": (
            '"""Generated. Do not edit by hand."""\n'
            "from typing import Any\n"
            "def fetch() -> Any:\n"
            "    return None\n"
        ),
    }
    assert find_public_any_returns(sources) == [
        "tempest_rooms/enums/base.py::_EnumHelpers.from_value",
        "tempest_rooms/x.py::fetch",
        "tempest_rooms/x.py::run",
    ]


def test_consumer_surfaces_infer_concrete_types() -> None:
    """mypy infers concrete types where a consumer calls the package."""
    snippet = """
from tempest_rooms import FRAME_JSON, RoomRegistry, encode_frame


registry = RoomRegistry()
reveal_type(encode_frame(FRAME_JSON, b"{}"))
reveal_type(registry.get("ABCD"))
reveal_type(registry.room_count)
"""
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "consumer_probe.py"
        probe.write_text(snippet, encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "mypy",
                "--config-file",
                str(REPO_ROOT / "pyproject.toml"),
                "--no-error-summary",
                "--cache-dir",
                str(Path(tmp) / "cache"),
                str(probe),
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
    output = proc.stdout + proc.stderr
    assert "error:" not in output, output
    revealed = [
        line.split('Revealed type is "', 1)[1].rsplit('"', 1)[0]
        for line in output.splitlines()
        if 'Revealed type is "' in line
    ]
    assert revealed == [
        "bytes",
        "tempest_rooms.registry.Room | None",
        "int",
    ]
