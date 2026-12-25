"""Guard: no public function or method takes a bare ``Any`` parameter.

Ported from ``tempest-fastapi-sdk`` (``tests/test_public_any_param_guard.py``
there, #842). A bare ``Any`` parameter disables checks at every call site.
Positional-only, positional and keyword-only parameters are checked;
``*args: Any`` / ``**kwargs: Any`` passthrough is not. Private names,
generated modules and non-bare containers are out of scope. Exceptions go in
:data:`ALLOWED_ANY_PARAMS` with a reason; a stale entry fails.

Blind spot: ``Any`` reached through an untyped import, and nested ``Any``.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.test_public_any_return_guard import (
    GENERATED_MARKER,
    is_bare_any,
    package_sources,
)

ALLOWED_ANY_PARAMS: dict[str, str] = {}
"""Explicitly permitted bare ``Any`` parameters, ``path::qualname(param)``."""


class _Visitor(ast.NodeVisitor):
    """Collect public parameters annotated bare ``Any``."""

    def __init__(self, rel_path: str) -> None:
        """Start a scan of one module.

        Args:
            rel_path (str): Repository-relative path.
        """
        self._rel_path: str = rel_path
        self._scope: list[str] = []
        self.findings: list[str] = []

    def _visit_fn(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """Record bare ``Any`` parameters of a public function.

        Args:
            node (ast.FunctionDef | ast.AsyncFunctionDef): The function.
        """
        if not node.name.startswith("_"):
            qualname = ".".join([*self._scope, node.name])
            for arg in [
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            ]:
                if is_bare_any(arg.annotation):
                    self.findings.append(f"{self._rel_path}::{qualname}({arg.arg})")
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


def find_public_any_params(sources: dict[str, str]) -> list[str]:
    """Return every public parameter annotated bare ``Any``.

    Args:
        sources (dict[str, str]): Path to source text.

    Returns:
        list[str]: Sorted ``path::qualname(param)`` entries.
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


def test_no_public_any_param_outside_allowlist() -> None:
    """Every public parameter names a real type."""
    found = set(find_public_any_params(package_sources()))
    assert sorted(found - set(ALLOWED_ANY_PARAMS)) == []


def test_allowlist_has_no_stale_entries() -> None:
    """Every allowlist entry still exists and carries a reason."""
    found = set(find_public_any_params(package_sources()))
    assert sorted(set(ALLOWED_ANY_PARAMS) - found) == []
    assert all(reason.strip() for reason in ALLOWED_ANY_PARAMS.values())


def test_guard_fires_on_every_parameter_kind(tmp_path: Path) -> None:
    """Positional-only, normal, keyword-only and string ``Any`` are caught."""
    sources = {
        "tempest_rooms/x.py": (
            "from typing import Any\n"
            "def a(x: Any, /) -> None: ...\n"
            "def b(x: Any) -> None: ...\n"
            "def c(*, x: Any) -> None: ...\n"
            'def d(x: "Any") -> None: ...\n'
            "def e(*args: Any, **kwargs: Any) -> None: ...\n"
            "def _f(x: Any) -> None: ...\n"
            "def g(x: dict[str, Any]) -> None: ...\n"
        )
    }
    assert find_public_any_params(sources) == [
        "tempest_rooms/x.py::a(x)",
        "tempest_rooms/x.py::b(x)",
        "tempest_rooms/x.py::c(x)",
        "tempest_rooms/x.py::d(x)",
    ]
