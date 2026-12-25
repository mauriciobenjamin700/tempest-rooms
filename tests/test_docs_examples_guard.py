"""Guard: every Python example in ``docs/`` and the README runs and type-checks.

The pages promise output in trailing comments (``print(x)  # 1``). Those
comments were written from a run, and this guard keeps them honest: each
``python`` block is executed in a fresh interpreter, every ``print`` whose
line ends in ``# <expected>`` must print exactly that, and the blocks pass
``mypy --strict`` under this repository's configuration -- the examples are
what a consumer copies, so an annotation that the checker refuses is a defect
of the example.

A block whose **first line** is ``# docs-example: skip (<reason>)`` is left
out of both checks. It exists for a server that runs until interrupted and for
a block that imports ``tempest-fastapi-sdk``, which is not a dependency of this
repository.
The marker is deliberately narrow -- first line only, reason required -- and
the page that uses it says, in an admonition, that the block is not executed
and why.

Blind spot: prose around the blocks, output not written as a trailing
comment on a ``print`` line, every block carrying the skip marker
(``tests/rooms/test_documented_servers.py`` runs those), and
fences indented under a content tab or an admonition (the pattern anchors
at column zero).
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT: Path = Path(__file__).resolve().parent.parent

_BLOCK_RE: re.Pattern[str] = re.compile(
    r"^```python(?:[ \t][^\n]*)?\n(.*?)^```", re.S | re.M
)
_PRINT_RE: re.Pattern[str] = re.compile(r"^\s*print\(.*\)\s+#\s(.+)$")
_SKIP_RE: re.Pattern[str] = re.compile(r"^# docs-example: skip \((\S[^)]*)\)$")


def example_pages(root: Path) -> list[Path]:
    """List the files whose examples are checked: the README and ``docs/``.

    Args:
        root (Path): Repository root.

    Returns:
        list[Path]: The README first, then every docs page, sorted.
    """
    return [root / "README.md", *sorted((root / "docs").rglob("*.md"))]


def skip_reason(source: str) -> str | None:
    """Return why a block is not executed, or ``None`` when it is.

    Only the first line counts, and only in the exact form
    ``# docs-example: skip (<reason>)`` with a non-empty reason.

    Args:
        source (str): The block.

    Returns:
        str | None: The reason, or ``None`` for a block that must run.
    """
    first = source.split("\n", 1)[0].rstrip()
    match = _SKIP_RE.match(first)
    return match.group(1) if match else None


def all_blocks(pages: list[Path], root: Path) -> list[tuple[str, str]]:
    """Collect every ``python`` block of ``pages``, skipped ones included.

    Args:
        pages (list[Path]): Markdown files to scan.
        root (Path): Directory the ids are relative to.

    Returns:
        list[tuple[str, str]]: ``(id, source)`` pairs, ids ``path#n``.
    """
    found: list[tuple[str, str]] = []
    for page in pages:
        text = page.read_text(encoding="utf-8")
        for index, match in enumerate(_BLOCK_RE.finditer(text)):
            label = page.relative_to(root).as_posix()
            found.append((f"{label}#{index}", match.group(1)))
    return found


def blocks(pages: list[Path], root: Path) -> list[tuple[str, str]]:
    """Collect the ``python`` blocks of ``pages`` that must run.

    Args:
        pages (list[Path]): Markdown files to scan.
        root (Path): Directory the ids are relative to.

    Returns:
        list[tuple[str, str]]: ``(id, source)`` pairs, ids ``path#n``,
        without the blocks :func:`skip_reason` marks.
    """
    return [
        (block_id, source)
        for block_id, source in all_blocks(pages, root)
        if skip_reason(source) is None
    ]


def expected_output(source: str) -> list[str]:
    """Read the output a block promises in its ``print`` comments.

    Args:
        source (str): The block.

    Returns:
        list[str]: One expected line per commented ``print``.
    """
    return [
        match.group(1).strip()
        for line in source.splitlines()
        if (match := _PRINT_RE.match(line))
    ]


def run_block(source: str) -> list[str]:
    """Run a block and return its stdout lines.

    Args:
        source (str): The block.

    Returns:
        list[str]: The printed lines.
    """
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


BLOCKS: list[tuple[str, str]] = blocks(example_pages(ROOT), ROOT)


def test_the_docs_have_examples() -> None:
    """The scan is not vacuous: every module page carries a block."""
    pages = {block_id.split("#", 1)[0] for block_id, _ in BLOCKS}
    for name in (
        "installation",
        "limits",
        "protocol",
        "recipes/tcp-server",
        "transport",
    ):
        assert f"docs/{name}.md" in pages
        assert f"docs/{name}.en.md" in pages
    assert "README.md" in pages


@pytest.mark.parametrize(("block_id", "source"), BLOCKS, ids=[b for b, _ in BLOCKS])
def test_block_prints_what_it_promises(block_id: str, source: str) -> None:
    """The commented ``print`` lines appear, in order, in the real output."""
    promised = expected_output(source)
    printed = run_block(source)
    position = 0
    for line in promised:
        while position < len(printed) and printed[position] != line:
            position += 1
        assert position < len(printed), f"{block_id}: never printed {line!r}"
        position += 1


def test_blocks_pass_mypy_strict() -> None:
    """Every block type-checks under the repository's mypy configuration."""
    with tempfile.TemporaryDirectory() as tmp:
        paths: list[str] = []
        for index, (_, source) in enumerate(BLOCKS):
            path = Path(tmp) / f"block_{index}.py"
            path.write_text(source, encoding="utf-8")
            paths.append(str(path))
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "mypy",
                "--config-file",
                str(ROOT / "pyproject.toml"),
                "--cache-dir",
                str(Path(tmp) / "cache"),
                "--no-error-summary",
                *paths,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_titled_block_is_still_collected(tmp_path: Path) -> None:
    """``python title="x.py"`` fences are scanned like bare ``python`` ones."""
    page = tmp_path / "page.md"
    page.write_text(
        '```python title="first.py"\nprint(1)  # 1\n```\n\n'
        "```pythonic\nnot python\n```\n",
        encoding="utf-8",
    )
    assert [source for _, source in blocks([page], tmp_path)] == ["print(1)  # 1\n"]


def test_the_guard_fires_on_a_wrong_promise() -> None:
    """A block promising ``2`` for ``print(1)`` is caught."""
    source = "print(1)  # 2\n"
    assert expected_output(source) == ["2"]
    assert run_block(source) == ["1"]


def test_the_skip_marker_is_first_line_only_and_needs_a_reason(tmp_path: Path) -> None:
    """Only ``# docs-example: skip (<reason>)`` on line one skips a block."""
    page = tmp_path / "page.md"
    page.write_text(
        "```python\n# docs-example: skip (needs Django)\nimport django\n```\n\n"
        "```python\nprint(1)  # 1\n```\n\n"
        "```python\nx: int = 1\n# docs-example: skip (needs Django)\n```\n\n"
        "```python\n# docs-example: skip ()\nprint(2)  # 2\n```\n\n"
        "```python\n# docs-example: skip\nprint(3)  # 3\n```\n",
        encoding="utf-8",
    )
    found = all_blocks([page], tmp_path)
    assert [skip_reason(source) for _, source in found] == [
        "needs Django",
        None,
        None,
        None,
        None,
    ]
    kept = blocks([page], tmp_path)
    assert [block_id for block_id, _ in kept] == [
        "page.md#1",
        "page.md#2",
        "page.md#3",
        "page.md#4",
    ]
    assert run_block(kept[0][1]) == ["1"]


def test_only_the_known_blocks_are_skipped() -> None:
    """The endless servers and the block needing the SDK, each with a reason."""
    skipped = {
        block_id.split("#", 1)[0]
        for block_id, source in all_blocks(example_pages(ROOT), ROOT)
        if skip_reason(source) is not None
    }
    assert skipped == {
        "docs/from-sdk.md",
        "docs/from-sdk.en.md",
        "docs/recipes/tcp-server.md",
        "docs/recipes/tcp-server.en.md",
    }
