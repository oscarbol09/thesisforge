"""Tests for numeric citation indexing used by IEEE and Vancouver exports."""

import pytest

from thesisforge.export.numeric_citations import (
    build_numeric_citation_plan,
    deduplicate_citations,
)
from thesisforge.models import CitationDTO, CitationStyle, ExportOptionsDTO
from thesisforge.rag.ieee_formatter import IEEEFormatter
from thesisforge.rag.vancouver_formatter import VancouverFormatter


@pytest.fixture
def sample_citations() -> tuple[CitationDTO, CitationDTO]:
    turing = CitationDTO(
        id="cit-turing",
        title="Computing Machinery",
        authors=["Alan Turing"],
        year=1950,
        journal="Mind",
    )
    shannon = CitationDTO(
        id="cit-shannon",
        title="Mathematical Theory of Communication",
        authors=["Claude Shannon"],
        year=1948,
        journal="Bell System Technical Journal",
    )
    return turing, shannon


def test_ieee_indices_follow_order_of_appearance(sample_citations) -> None:
    """Numbers follow the text, not the order of the validated citations list."""
    turing, shannon = sample_citations

    plan = build_numeric_citation_plan(
        ["Según (Turing, 1950) y luego (Shannon, 1948)."],
        [shannon, turing],
        CitationStyle.IEEE,
    )

    assert plan.section_contents == ["Según [1] y luego [2]."]
    assert [c.id for c, _ in plan.numbered_citations] == ["cit-turing", "cit-shannon"]
    assert [n for _, n in plan.numbered_citations] == [1, 2]


def test_vancouver_indices_use_parentheses(sample_citations) -> None:
    """Vancouver replaces parenthetical citations with (n) instead of [n]."""
    turing, shannon = sample_citations

    plan = build_numeric_citation_plan(
        ["(Turing, 1950); (Shannon, 1948)."],
        [shannon, turing],
        CitationStyle.VANCOUVER,
    )

    assert plan.section_contents == ["(1); (2)."]
    assert [n for _, n in plan.numbered_citations] == [1, 2]


def test_repeated_citation_reuses_index_and_preserves_page(sample_citations) -> None:
    """A citation cited twice gets one number and keeps its page locator."""
    turing, shannon = sample_citations

    plan = build_numeric_citation_plan(
        ["(Turing, 1950, p. 12) y (Turing, 1950) y (Shannon, 1948)."],
        [turing, shannon],
        CitationStyle.IEEE,
    )

    assert plan.section_contents == ["[1, p. 12] y [1] y [2]."]
    assert len(plan.numbered_citations) == 2


def test_uncited_references_are_appended_in_original_order(sample_citations) -> None:
    """References never cited in the text still get a number after the cited ones."""
    turing, _ = sample_citations
    extra = CitationDTO(
        id="cit-extra",
        title="Never Cited",
        authors=["Grace Hopper"],
        year=1980,
    )

    plan = build_numeric_citation_plan(
        ["(Turing, 1950)."],
        [extra, turing],
        CitationStyle.VANCOUVER,
    )

    assert [c.id for c, _ in plan.numbered_citations] == ["cit-turing", "cit-extra"]
    assert [n for _, n in plan.numbered_citations] == [1, 2]


def test_indices_are_global_across_sections(sample_citations) -> None:
    """Numbering continues across chapters instead of restarting per section."""
    turing, shannon = sample_citations

    plan = build_numeric_citation_plan(
        ["(Turing, 1950).", "(Shannon, 1948) y (Turing, 1950)."],
        [turing, shannon],
        CitationStyle.IEEE,
    )

    assert plan.section_contents == ["[1].", "[2] y [1]."]


def test_bibliography_render_ieee_and_vancouver(sample_citations) -> None:
    """Formatted entries carry the assigned number and follow citation order."""
    turing, shannon = sample_citations

    ieee_plan = build_numeric_citation_plan(
        ["(Turing, 1950) y (Shannon, 1948)."],
        [shannon, turing],
        CitationStyle.IEEE,
    )
    ieee_entries = [
        IEEEFormatter.format_reference_entry(c, number=n) for c, n in ieee_plan.numbered_citations
    ]
    assert ieee_entries[0].startswith('[1] A. Turing, "Computing Machinery,"')
    assert ieee_entries[1].startswith('[2] C. Shannon, "Mathematical Theory')

    van_plan = build_numeric_citation_plan(
        ["(Turing, 1950) y (Shannon, 1948)."],
        [shannon, turing],
        CitationStyle.VANCOUVER,
    )
    van_entries = [
        VancouverFormatter.format_reference_entry(c, number=n)
        for c, n in van_plan.numbered_citations
    ]
    assert van_entries[0].startswith("1. Turing A. Computing Machinery.")
    assert van_entries[1].startswith("2. Shannon C. Mathematical Theory")


def test_deduplicate_citations_uses_doi_or_metadata() -> None:
    """Duplicate references must not consume two numeric indices."""
    original = CitationDTO(
        id="cit-01",
        authors=["García, M."],
        year=2023,
        title="Inteligencia Artificial y Educación",
        doi="10.1000/12345",
    )
    duplicate = CitationDTO(
        id="cit-02",
        authors=["García, M."],
        year=2023,
        title="Inteligencia Artificial y Educación",
        doi="https://doi.org/10.1000/12345",
    )
    other = CitationDTO(id="cit-03", authors=["Smith, J."], year=2024, title="Machine Learning")

    result = deduplicate_citations([original, duplicate, other])

    assert [c.id for c in result] == ["cit-01", "cit-03"]


def test_export_options_default_to_apa7() -> None:
    """Existing exports keep APA 7 as the implicit default."""
    assert ExportOptionsDTO().citation_style is CitationStyle.APA7
    assert CitationStyle("apa7") is CitationStyle.APA7
    assert CitationStyle("ieee") is CitationStyle.IEEE
    assert CitationStyle("vancouver") is CitationStyle.VANCOUVER


def test_apa7_style_is_rejected_by_numeric_planner() -> None:
    """The numeric planner is only meaningful for IEEE and Vancouver."""
    with pytest.raises(ValueError, match="IEEE or Vancouver"):
        build_numeric_citation_plan(["(Turing, 1950)."], [], CitationStyle.APA7)
