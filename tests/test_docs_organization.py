"""Guard: the bilingual site is complete and both navs list every page.

The rule from ``tempest-fastapi-sdk`` (``tests/test_docs_organization.py``
there), cut to this package's size: every page lives twice
(``docs/<page>.md`` for PT-BR and ``docs/<page>.en.md`` for EN-US), the
PT-BR ``nav:`` and the EN ``nav:`` of the i18n plugin both list every page
exactly once, the entries under ``Guia``/``Guide`` and ``Receitas``/
``Recipes`` are in alphabetical order of their label, and the reference
section opens with ``Índice``/``Index`` followed by the module pages in
alphabetical order. A missing mirror falls back to the PT
page silently under ``fallback_to_default``, which is why it is checked
here instead of left to the build.

Blind spot: anchors of links between pages -- ``mkdocs build --strict``
covers those.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT: Path = Path(__file__).resolve().parent.parent
DOCS: Path = ROOT / "docs"
EXCLUDED: frozenset[str] = frozenset({"CLAUDE.md"})

NavEntry = str | dict[str, "NavEntry"] | list["NavEntry"]


class _Loader(yaml.SafeLoader):
    """Safe loader that tolerates the ``!!python/name`` tags MkDocs allows."""


_Loader.add_multi_constructor(
    "tag:yaml.org,2002:python/name:",
    lambda _loader, suffix, _node: suffix,
)


def load_config() -> dict[str, object]:
    """Read ``mkdocs.yml``.

    Returns:
        dict[str, object]: The parsed configuration.
    """
    data = yaml.load((ROOT / "mkdocs.yml").read_text(encoding="utf-8"), _Loader)
    assert isinstance(data, dict)
    return data


def nav_files(nav: NavEntry) -> list[str]:
    """Flatten a nav into the page paths it lists.

    Args:
        nav (NavEntry): A ``nav:`` value.

    Returns:
        list[str]: Page paths, in nav order.
    """
    if isinstance(nav, str):
        return [nav]
    if isinstance(nav, dict):
        return [path for value in nav.values() for path in nav_files(value)]
    return [path for item in nav for path in nav_files(item)]


def section(nav: list[NavEntry], label: str) -> list[str]:
    """Return the labels inside one top-level nav section.

    Args:
        nav (list[NavEntry]): The nav.
        label (str): The section label.

    Returns:
        list[str]: The child labels, in order.
    """
    for item in nav:
        if isinstance(item, dict) and label in item:
            children = item[label]
            assert isinstance(children, list)
            return [next(iter(child)) for child in children if isinstance(child, dict)]
    raise AssertionError(f"no nav section {label!r}")


def pt_pages(docs: Path) -> list[str]:
    """List the PT-BR pages (files without the ``.en`` suffix).

    Args:
        docs (Path): The docs directory.

    Returns:
        list[str]: Docs-relative paths, sorted.
    """
    return sorted(
        page.relative_to(docs).as_posix()
        for page in docs.rglob("*.md")
        if not page.name.endswith(".en.md") and page.name not in EXCLUDED
    )


def missing_mirrors(docs: Path) -> list[str]:
    """List pages present in one language only.

    Args:
        docs (Path): The docs directory.

    Returns:
        list[str]: One message per orphan page.
    """
    problems: list[str] = []
    for page in pt_pages(docs):
        if not (docs / page.replace(".md", ".en.md")).is_file():
            problems.append(f"{page}: no .en.md mirror")
    for english in sorted(docs.rglob("*.en.md")):
        pt = english.with_name(english.name.replace(".en.md", ".md"))
        if not pt.is_file():
            problems.append(f"{english.relative_to(docs).as_posix()}: no PT-BR page")
    return problems


def _english_nav(config: dict[str, object]) -> list[NavEntry]:
    """Pull the EN ``nav`` out of the i18n plugin settings.

    Args:
        config (dict[str, object]): The parsed ``mkdocs.yml``.

    Returns:
        list[NavEntry]: The EN nav.
    """
    plugins = config["plugins"]
    assert isinstance(plugins, list)
    for plugin in plugins:
        if isinstance(plugin, dict) and "i18n" in plugin:
            for language in plugin["i18n"]["languages"]:
                if language["locale"] == "en":
                    nav = language["nav"]
                    assert isinstance(nav, list)
                    return nav
    raise AssertionError("no EN nav in the i18n plugin")


def test_every_page_has_both_languages() -> None:
    """``<page>.md`` and ``<page>.en.md`` come in pairs."""
    assert missing_mirrors(DOCS) == []


def test_the_pt_nav_lists_every_page_once() -> None:
    """The top-level ``nav:`` holds each PT page exactly once."""
    nav = load_config()["nav"]
    assert isinstance(nav, list)
    assert sorted(nav_files(nav)) == pt_pages(DOCS)


def test_the_en_nav_lists_every_page_once() -> None:
    """The i18n plugin's EN ``nav`` holds each page exactly once."""
    assert sorted(nav_files(_english_nav(load_config()))) == pt_pages(DOCS)


def test_sections_are_in_alphabetical_order() -> None:
    """``Guia``/``Guide`` and ``Receitas``/``Recipes`` sort by their label."""
    config = load_config()
    nav = config["nav"]
    assert isinstance(nav, list)
    english = _english_nav(config)
    for pt_label, en_label in (("Guia", "Guide"), ("Receitas", "Recipes")):
        pt = section(nav, pt_label)
        en = section(english, en_label)
        assert pt == sorted(pt, key=str.casefold), pt_label
        assert en == sorted(en, key=str.casefold), en_label


def test_reference_opens_with_its_index_then_sorts() -> None:
    """The reference section is ``Índice``/``Index`` and then A-Z modules."""
    config = load_config()
    nav = config["nav"]
    assert isinstance(nav, list)
    for labels, index_label in (
        (section(nav, "Referência"), "Índice"),
        (section(_english_nav(config), "Reference"), "Index"),
    ):
        assert labels[0] == index_label
        assert labels[1:] == sorted(labels[1:], key=str.casefold)


def test_the_guard_fires_on_a_missing_mirror(tmp_path: Path) -> None:
    """A page without ``.en.md``, and an ``.en.md`` without its page, fail."""
    (tmp_path / "a.md").write_text("# a\n", encoding="utf-8")
    (tmp_path / "b.en.md").write_text("# b\n", encoding="utf-8")
    assert missing_mirrors(tmp_path) == [
        "a.md: no .en.md mirror",
        "b.en.md: no PT-BR page",
    ]


def test_nav_flattening_sees_nested_sections() -> None:
    """A page two levels deep is still counted."""
    nav: list[NavEntry] = [{"A": "a.md"}, {"B": [{"C": "c.md"}, "d.md"]}]
    assert nav_files(nav) == ["a.md", "c.md", "d.md"]
