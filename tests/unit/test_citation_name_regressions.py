"""Regression tests for corporate authors and international BibTeX keys."""

import pytest

from thesisforge.export.bibtex_exporter import generate_citekey
from thesisforge.models import CitationDTO
from thesisforge.rag.apa_formatter import APA7Formatter


@pytest.mark.parametrize(
    ("author", "reference", "surname"),
    [
        ("World Health Organization", "World Health Organization", "World Health Organization"),
        (
            "Organización Mundial de la Salud",
            "Organización Mundial de la Salud",
            "Organización Mundial de la Salud",
        ),
        ("Ludwig van Beethoven", "van Beethoven, L.", "van Beethoven"),
        ("Maria de la Cruz", "de la Cruz, M.", "de la Cruz"),
    ],
)
def test_apa_preserves_corporate_authors_and_particles(author, reference, surname):
    citation = CitationDTO(title="Methods in research", authors=[author], year=2024)
    assert APA7Formatter.format_reference_entry(citation).startswith(f"{reference} (2024).")
    assert APA7Formatter.format_parenthetical(citation) == f"({surname}, 2024)"


@pytest.mark.parametrize(
    ("title", "year", "expected"),
    [
        ("Educación y diseño", 1781, "garcia1781educacion"),
        ("Análisis metodológico", None, "garcianodateanalisis"),
        ("Análisis metodológico", 1, "garcia1analisis"),
    ],
)
def test_bibtex_keys_preserve_normalized_words_and_historical_years(title, year, expected):
    assert generate_citekey(["Ana García"], year, title, set()) == expected
