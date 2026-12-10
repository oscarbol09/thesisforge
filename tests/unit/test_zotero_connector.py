"""Unit tests for the Zotero / RIS / BibTeX local connector."""

import json

import pytest

from thesisforge.models import AcademicSearchResultDTO
from thesisforge.rag.clients.zotero import (
    ZoteroRISConnector,
    _normalize_authors,
    _normalize_doi,
    _normalize_title,
    _parse_csl_json_file,
    _parse_ris_file,
    parse_bibtex_file,
)

# ---------------------------------------------------------------------------
# _normalize_doi
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doi, expected",
    [
        ("10.1234/test", "10.1234/test"),
        ("https://doi.org/10.1234/test", "10.1234/test"),
        ("http://doi.org/10.1234/test", "10.1234/test"),
        ("doi:10.1234/test", "10.1234/test"),
        ("10.1234/TEST", "10.1234/test"),  # lowercased
        (None, None),
        ("", None),
    ],
)
def test_normalize_doi(doi, expected):
    assert _normalize_doi(doi) == expected


# ---------------------------------------------------------------------------
# _normalize_title
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, expected",
    [
        (
            "Deep Residual Learning for Image Recognition",
            "deep residual learning for image recognition",
        ),
        ("", ""),
        ("  Title with   extra   spaces  ", "title with extra spaces"),
        ("Title with special chars: ;,.", "title with special chars"),
    ],
)
def test_normalize_title(title, expected):
    assert _normalize_title(title) == expected


# ---------------------------------------------------------------------------
# _normalize_authors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "authors, expected",
    [
        (["Given Family", "Other Person"], ["Given Family", "Other Person"]),
        ("Smith, John; Doe, Jane", ["Smith, John", "Doe, Jane"]),
        (["Given Family; Other Person"], ["Given Family", "Other Person"]),
        (None, []),
        ([], []),
    ],
)
def test_normalize_authors(authors, expected):
    result = _normalize_authors(authors)
    assert result == expected


# ---------------------------------------------------------------------------
# parse_bibtex_file
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_parse_bibtex_file_basic():
    """Test basic BibTeX file parsing."""
    bibtex_text = """@article{test2023,
  title = {Test Article Title},
  author = {Smith, John and Doe, Jane},
  year = {2023},
  doi = {10.1234/test}
}"""
    dto_results = parse_bibtex_file(
        __import__("tempfile").NamedTemporaryFile(mode="w", suffix=".bib", delete=False).name
    )

    # We'll test with a temp file approach instead
    import os
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".bib", delete=False) as f:
        f.write(bibtex_text)
        f.flush()
        results = parse_bibtex_file(f.name)
        os.unlink(f.name)

    assert len(results) == 1
    assert results[0].title == "Test Article Title"
    assert "Smith, John" in results[0].authors
    assert results[0].year == 2023
    assert results[0].doi == "10.1234/test"
    assert results[0].source == "bibtex"


# ---------------------------------------------------------------------------
# _parse_ris_file
# ---------------------------------------------------------------------------


def test_parse_ris_file_basic():
    """Test basic RIS file parsing."""
    ris_text = """TY  - JOUR
AU  - Smith, John
TI  - Test Research Paper
PY  - 2023
JO  - Journal Name
AB  - This is an abstract note.
DO  - 10.1234/test
UR  - http://example.com
ER  """

    import os
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".ris", delete=False) as f:
        f.write(ris_text)
        f.flush()
        results = _parse_ris_file(f.name)
        os.unlink(f.name)

    assert len(results) == 1
    assert results[0].title == "Test Research Paper"
    assert "Smith, John" in results[0].authors
    assert results[0].year == 2023
    assert results[0].doi == "10.1234/test"
    assert results[0].source == "ris"


# ---------------------------------------------------------------------------
# _parse_csl_json_file
# ---------------------------------------------------------------------------


def test_parse_csl_json_file_basic():
    """Test basic JSON CSL file parsing."""
    csl_json = json.dumps(
        {
            "title": "CSL Test Paper",
            "author": [{"given": "John", "family": "Smith"}],
            "issued": {"date-parts": [[2023]]},
            "doi": "10.1234/test",
            "url": "http://example.com",
            "abstract": "This is a CSL test abstract.",
        }
    )

    import os
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write(csl_json)
        f.flush()
        results = _parse_csl_json_file(f.name)
        os.unlink(f.name)

    assert len(results) == 1
    assert results[0].title == "CSL Test Paper"
    assert "Smith, John" in results[0].authors  # normalized as "Smith, John"
    assert results[0].year == 2023
    assert results[0].doi == "10.1234/test"
    assert results[0].source == "csl-json"


# ---------------------------------------------------------------------------
# ZoteroRISConnector integration tests (mocked)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connector_import_bibtex_file():
    """Test ZoteroRISConnector imports from a BibTeX file."""
    import os
    import tempfile

    bibtex_text = """@article{test2023,
  title = {Another Test Article},
  author = {Brown, Alice},
  year = {2022},
  doi = {10.5678/example}
}"""

    connector = ZoteroRISConnector()
    with tempfile.NamedTemporaryFile(mode="w", suffix=".bib", delete=False) as f:
        f.write(bibtex_text)
        f.flush()
        results = await connector.import_literature(source="bibtex", filepath=f.name)
        os.unlink(f.name)

    assert len(results) == 1
    assert results[0].title == "Another Test Article"
    assert results[0].year == 2022
    assert results[0].doi == "10.5678/example"
    assert results[0].source == "bibtex"


@pytest.mark.asyncio
async def test_connector_import_ris_file():
    """Test ZoteroRISConnector imports from a RIS file."""
    import os
    import tempfile

    ris_text = """TY  - JOUR
AU  - Lee, Kevin
TI  - RIS Format Test
PY  - 2021
DO  - 10.9876/test
UR  - http://ris.example.com
ER  """

    connector = ZoteroRISConnector()
    with tempfile.NamedTemporaryFile(mode="w", suffix=".ris", delete=False) as f:
        f.write(ris_text)
        f.flush()
        results = await connector.import_literature(source="ris", filepath=f.name)
        os.unlink(f.name)

    assert len(results) == 1
    assert results[0].title == "RIS Format Test"
    assert results[0].year == 2021
    assert results[0].doi == "10.9876/test"
    assert results[0].source == "ris"


@pytest.mark.asyncio
async def test_connector_import_csl_json_file():
    """Test ZoteroRISConnector imports from a JSON CSL file."""
    import os
    import tempfile

    csl_json = json.dumps(
        {
            "title": "CSL JSON Test",
            "author": [{"given": "Emma", "family": "Wilson"}],
            "issued": {"date-parts": [[2020]]},
            "doi": "10.1111/test",
        }
    )

    connector = ZoteroRISConnector()
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write(csl_json)
        f.flush()
        results = await connector.import_literature(source="csl-json", filepath=f.name)
        os.unlink(f.name)

    assert len(results) == 1
    assert results[0].title == "CSL JSON Test"
    assert results[0].year == 2020
    assert results[0].doi == "10.1111/test"
    assert results[0].source == "csl-json"


# ---------------------------------------------------------------------------
# DTO type validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dto_type_validation():
    """Test that imported results are valid AcademicSearchResultDTO instances."""
    import os
    import tempfile

    bibtex_text = """@article{test2023,
  title = {DTO Validation Test},
  author = {Test, Author},
  year = {2021},
  doi = {10.abcdef/test}
}"""

    connector = ZoteroRISConnector()
    with tempfile.NamedTemporaryFile(mode="w", suffix=".bib", delete=False) as f:
        f.write(bibtex_text)
        f.flush()
        results = await connector.import_literature(source="bibtex", filepath=f.name)
        os.unlink(f.name)

    assert len(results) == 1
    dto = results[0]
    assert isinstance(dto, AcademicSearchResultDTO)
    assert dto.paper_id is not None
    assert dto.title == "DTO Validation Test"
    assert dto.year == 2021
    assert dto.doi == "10.abcdef/test"
    assert dto.source == "bibtex"
