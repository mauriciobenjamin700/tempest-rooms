"""What gets published carries no agent instructions and no private detail.

The sdist shipped ``CLAUDE.md`` (instructions for whoever edits this
repository, not for whoever installs the package), the metadata of both
distributions shipped the author's work e-mail, and the file itself carried a
path of the maintainer's machine and the place a credential is kept.

Blind spot: the guard reads ``pyproject.toml`` and the text files, not the
built archive. ``uv build`` and ``tar tzf`` on the result answer that.
"""

from __future__ import annotations

import pathlib
import re
import tomllib
from typing import Any

ROOT: pathlib.Path = pathlib.Path(__file__).resolve().parent.parent

PRIVATE: re.Pattern[str] = re.compile(r"/home/\w+|/Users/\w+|~/\.config\b")
"""A home directory, or where a machine keeps its configuration."""

SKIPPED_DIRECTORIES: frozenset[str] = frozenset({"site", "dist", "tests"})
"""Build output, and the guards that spell the patterns they look for."""


def project_table() -> dict[str, Any]:
    """Load ``pyproject.toml``.

    Returns:
        dict[str, Any]: The parsed file.
    """
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def private_mentions(root: pathlib.Path) -> list[str]:
    """List the lines that carry a detail of one machine.

    Args:
        root (pathlib.Path): Repository root.

    Returns:
        list[str]: ``<path>:<line>`` of every hit, sorted.
    """
    found: list[str] = []
    for path in sorted(root.rglob("*")):
        parts = path.relative_to(root).parts
        if parts[0] in SKIPPED_DIRECTORIES or any(p.startswith(".") for p in parts):
            continue
        if path.suffix not in {".md", ".py", ".toml", ".yml", ""} or not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        found.extend(
            f"{path.relative_to(root).as_posix()}:{number}"
            for number, line in enumerate(lines, start=1)
            if PRIVATE.search(line)
        )
    return found


class TestPublishedMetadata:
    """The distributions carry the package, and nothing private."""

    def test_agent_instructions_stay_out_of_both_distributions(self) -> None:
        targets = project_table()["tool"]["hatch"]["build"]["targets"]
        assert "CLAUDE.md" in targets["sdist"]["exclude"]
        assert "**/CLAUDE.md" in targets["wheel"]["exclude"]

    def test_the_author_is_a_name_without_an_email(self) -> None:
        authors: list[dict[str, str]] = project_table()["project"]["authors"]
        assert [sorted(author) for author in authors] == [["name"]]


class TestPrivateMentions:
    """No path of the maintainer's machine in the repository."""

    def test_the_repository_has_none(self) -> None:
        assert private_mentions(ROOT) == []

    def test_fires_on_a_home_path_and_on_a_configuration_directory(
        self, tmp_path: pathlib.Path
    ) -> None:
        (tmp_path / "CLAUDE.md").write_text(
            "see /home/someone/work\nread it from ~/.config/tool/x.env\nfine\n",
            encoding="utf-8",
        )
        assert private_mentions(tmp_path) == ["CLAUDE.md:1", "CLAUDE.md:2"]
