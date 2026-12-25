"""Guard: every public re-export uses ``from x import Y as Y`` and resolves.

Same rule as ``tempest-fastapi-sdk`` (``tests/test_reexport_guard.py``
there): basedpyright and Pylance strict flag the plain form as "private
import usage", and the rule drifted to 794 violations there before a guard
read it. Scope is the names in ``__all__``; a helper an ``__init__.py``
imports for itself is not a re-export.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

PACKAGE_ROOT: Path = Path(__file__).resolve().parent.parent / "tempest_rooms"


def _init_files() -> list[Path]:
    """Collect every package ``__init__.py``.

    Returns:
        list[Path]: The files, sorted.
    """
    return sorted(PACKAGE_ROOT.rglob("__init__.py"))


def exported_names(tree: ast.Module) -> set[str]:
    """Read the names listed in the module's ``__all__``.

    Args:
        tree (ast.Module): The parsed module.

    Returns:
        set[str]: The exported names, empty without ``__all__``.
    """
    names: set[str] = set()
    for node in tree.body:
        target: ast.expr | None = None
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id != "__all__":
            continue
        if isinstance(node.value, ast.List):
            names |= {
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            }
    return names


def plain_reexports(path: Path) -> list[str]:
    """Find public re-exports written without an explicit alias.

    Args:
        path (Path): The ``__init__.py`` to inspect.

    Returns:
        list[str]: One ``file:line: name`` entry per violation.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    public = exported_names(tree)
    problems: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module == "__future__":
            continue
        for alias in node.names:
            if alias.asname is None and alias.name in public:
                problems.append(f"{path}:{alias.lineno}: {alias.name}")
    return problems


def _module_name(path: Path) -> str:
    """Turn an ``__init__.py`` path into its dotted module name.

    Args:
        path (Path): The file.

    Returns:
        str: The dotted name.
    """
    parts = path.relative_to(PACKAGE_ROOT.parent).with_suffix("").parts
    return ".".join(part for part in parts if part != "__init__")


@pytest.mark.parametrize("path", _init_files(), ids=_module_name)
def test_public_reexports_are_aliased(path: Path) -> None:
    """Every name in ``__all__`` is imported as ``Y as Y``."""
    assert plain_reexports(path) == []


@pytest.mark.parametrize("path", _init_files(), ids=_module_name)
def test_every_exported_name_resolves(path: Path) -> None:
    """``__all__`` never promises a name the module does not have."""
    module = importlib.import_module(_module_name(path))
    missing = [name for name in module.__all__ if not hasattr(module, name)]
    assert missing == []


@pytest.mark.parametrize("path", _init_files(), ids=_module_name)
def test_every_subpackage_declares_all(path: Path) -> None:
    """A subpackage without ``__all__`` exports nothing a checker can trust."""
    assert exported_names(ast.parse(path.read_text(encoding="utf-8")))


def test_the_guard_fires_on_the_shape_that_shipped(tmp_path: Path) -> None:
    """The plain form is caught, and the aliased form passes."""
    offender = tmp_path / "__init__.py"
    offender.write_text(
        'from pkg.mod import Thing\n\n__all__: list[str] = ["Thing"]\n',
        encoding="utf-8",
    )
    assert plain_reexports(offender)
    offender.write_text(
        'from pkg.mod import Thing as Thing\n\n__all__: list[str] = ["Thing"]\n',
        encoding="utf-8",
    )
    assert plain_reexports(offender) == []


def test_private_imports_are_left_alone(tmp_path: Path) -> None:
    """A helper imported for the module's own use is not a re-export."""
    path = tmp_path / "__init__.py"
    path.write_text(
        "from pkg.mod import helper\nfrom pkg.mod import Thing as Thing\n\n"
        '__all__: list[str] = ["Thing"]\n',
        encoding="utf-8",
    )
    assert plain_reexports(path) == []
