"""Map APA author-year citations to numeric indices for IEEE and Vancouver exports."""

from __future__ import annotations

import re
from dataclasses import dataclass

from thesisforge.models import CitationDTO, CitationStyle
from thesisforge.rag.apa_formatter import APA7Formatter
from thesisforge.rag.ieee_formatter import IEEEFormatter
from thesisforge.rag.vancouver_formatter import VancouverFormatter

_PARENTHETICAL_CITATION = re.compile(
    r"\((?P<authors>[^()]+?),\s*(?P<year>\d{4}|s\.f\.)"
    r"(?:,\s*pp?\.\s*(?P<page>[\d,\-–]+))?\)"
)


@dataclass(frozen=True)
class NumericCitationPlan:
    """Transformed section bodies and references ordered by first appearance."""

    section_contents: list[str]
    numbered_citations: list[tuple[CitationDTO, int]]


def deduplicate_citations(citations: list[CitationDTO]) -> list[CitationDTO]:
    """Collapse references that share a DOI or author/title/year metadata."""
    seen_dois: set[str] = set()
    seen_meta: set[str] = set()
    unique: list[CitationDTO] = []

    for citation in citations:
        first_author = citation.authors[0].strip().lower() if citation.authors else ""
        clean_title = re.sub(r"[^\w\s]", "", (citation.title or "").strip().lower())
        meta_key = f"{first_author}:{clean_title}:{citation.year}"

        clean_doi: str | None = None
        if citation.doi and citation.doi.strip():
            clean_doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", citation.doi.strip().lower())

        if (clean_doi and clean_doi in seen_dois) or meta_key in seen_meta:
            continue
        if clean_doi:
            seen_dois.add(clean_doi)
        seen_meta.add(meta_key)
        unique.append(citation)

    return unique


def _citation_keys(citations: list[CitationDTO]) -> dict[tuple[str, str], CitationDTO]:
    """Map each citation's APA parenthetical text to the corresponding reference."""
    keys: dict[tuple[str, str], CitationDTO] = {}
    for citation in citations:
        core = APA7Formatter.format_parenthetical(citation)[1:-1]
        authors, _, year = core.rpartition(", ")
        keys.setdefault((authors, year), citation)
    return keys


def _format_in_text(style: CitationStyle, number: int, page: str | None) -> str:
    if style is CitationStyle.IEEE:
        return IEEEFormatter.format_in_text(number=number, page=page)
    return VancouverFormatter.format_in_text(number=number, page=page)


def build_numeric_citation_plan(
    section_contents: list[str],
    citations: list[CitationDTO],
    style: CitationStyle,
) -> NumericCitationPlan:
    """Replace author-year citations with numbers assigned by order of appearance."""
    if style not in (CitationStyle.IEEE, CitationStyle.VANCOUVER):
        raise ValueError("build_numeric_citation_plan requires IEEE or Vancouver style")

    unique_citations = deduplicate_citations(citations)
    keys = _citation_keys(unique_citations)
    numbers: dict[str, int] = {}
    ordered: list[CitationDTO] = []

    def number_for(citation: CitationDTO) -> int:
        if citation.id not in numbers:
            numbers[citation.id] = len(ordered) + 1
            ordered.append(citation)
        return numbers[citation.id]

    def replace(match: re.Match[str]) -> str:
        citation = keys.get((match.group("authors"), match.group("year")))
        if citation is None:
            return match.group(0)
        return _format_in_text(style, number_for(citation), match.group("page"))

    transformed = [_PARENTHETICAL_CITATION.sub(replace, text) for text in section_contents]

    for citation in unique_citations:
        number_for(citation)

    numbered = [(citation, numbers[citation.id]) for citation in ordered]
    return NumericCitationPlan(section_contents=transformed, numbered_citations=numbered)
