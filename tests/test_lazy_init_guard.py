"""Guard: the lazy ``tempest_rooms`` root resolves the names it promises, lazily.

The root keeps a ``_LAZY_ATTRIBUTES`` map and loads a name's submodule on
first access (``tempest_common.lazy.load_lazy_attribute``). Three things
drift silently: a name added to ``__all__`` and not to the map
(``AttributeError`` at the consumer), a ``TYPE_CHECKING`` import that the
map does not have (the checker sees a name the runtime cannot load), and a
root that starts importing submodules eagerly again (every caller pays for
``asyncio`` and the registry). All three are checked here.

Blind spot: the ``TYPE_CHECKING`` imports are compared by name and module,
not by what the module defines under that name.
"""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import tempest_rooms

INIT: Path = Path(tempest_rooms.__file__)
"""The lazy ``__init__``."""

NOT_LAZY: frozenset[str] = frozenset({"__version__"})
"""Names in ``__all__`` defined in the ``__init__`` itself."""


def type_checking_imports(path: Path) -> dict[str, str]:
    """Read the ``TYPE_CHECKING`` block's ``from x import Y as Y`` lines.

    Args:
        path (Path): The ``__init__.py``.

    Returns:
        dict[str, str]: Exported name -> module, as the block writes them.
    """
    found: dict[str, str] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for statement in node.body:
                if isinstance(statement, ast.ImportFrom) and statement.module:
                    for alias in statement.names:
                        found[alias.asname or alias.name] = statement.module
    return found


def test_all_and_the_map_agree() -> None:
    """Every exported name is in the map, and the map exports nothing extra."""
    assert set(tempest_rooms.__all__) - NOT_LAZY == set(tempest_rooms._LAZY_ATTRIBUTES)


def test_the_checker_block_and_the_map_agree() -> None:
    """The ``TYPE_CHECKING`` imports name the same modules the map loads."""
    assert type_checking_imports(INIT) == tempest_rooms._LAZY_ATTRIBUTES


def test_every_name_is_the_object_its_submodule_defines() -> None:
    """``tempest_rooms.X`` is the object the defining module exports."""
    mapping: dict[str, str] = tempest_rooms._LAZY_ATTRIBUTES
    drifted = [
        name
        for name in mapping
        if getattr(tempest_rooms, name)
        is not getattr(importlib.import_module(mapping[name]), name)
    ]
    assert drifted == []


def test_importing_the_package_loads_no_submodule() -> None:
    """A bare ``import tempest_rooms`` loads no module of the package."""
    code = (
        "import json, sys\n"
        "import tempest_rooms\n"
        "print(json.dumps(sorted(m for m in sys.modules "
        "if m.startswith('tempest_rooms.'))))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(completed.stdout) == []


def test_a_submodule_is_still_an_attribute() -> None:
    """``tempest_rooms.registry`` resolves as the eager imports left it."""
    assert tempest_rooms.registry is importlib.import_module("tempest_rooms.registry")


def test_an_unknown_name_raises_attribute_error() -> None:
    """A name neither exported nor a submodule is an ``AttributeError``."""
    with pytest.raises(AttributeError):
        tempest_rooms.DoesNotExist  # noqa: B018


def test_the_guard_fires_on_a_name_missing_from_the_map(tmp_path: Path) -> None:
    """A ``TYPE_CHECKING`` import with no map entry is caught."""
    init = tmp_path / "__init__.py"
    init.write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from pkg.a import A as A\n"
        "    from pkg.b import B as B\n",
        encoding="utf-8",
    )
    assert type_checking_imports(init) != {"A": "pkg.a"}
