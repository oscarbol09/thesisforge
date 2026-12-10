"""Unit tests for aggregator deduplication and metadata enrichment."""

from thesisforge.models import AcademicSearchResultDTO
from thesisforge.rag.clients.aggregator import AcademicSearchAggregator


def test_crossref_record_enriches_preprint_arriving_first() -> None:
    """A formal record arriving after its preprint must keep its DOI and venue."""
    preprint = AcademicSearchResultDTO(
        paper_id="arxiv-1",
        title="Attention Is All You Need",
        authors=["Vaswani, Ashish", "Shazeer, Noam"],
        year=2017,
        abstract="Short preprint abstract.",
        url="https://arxiv.org/abs/1706.03762",
        source="arxiv",
    )
    published = AcademicSearchResultDTO(
        paper_id="crossref-1",
        title="Attention Is All You Need",
        authors=["Vaswani, Ashish", "Shazeer, Noam"],
        year=2017,
        venue="Advances in Neural Information Processing Systems",
        abstract="A longer peer-reviewed abstract describing the Transformer architecture.",
        doi="10.48550/arXiv.1706.03762",
        url="https://doi.org/10.48550/arXiv.1706.03762",
        open_access_pdf="https://papers.nips.cc/paper/7181.pdf",
        citation_count=1000,
        source="crossref",
    )

    merged = AcademicSearchAggregator.deduplicate([preprint, published])

    assert len(merged) == 1
    record = merged[0]
    assert record.doi == "10.48550/arXiv.1706.03762"
    assert record.venue == "Advances in Neural Information Processing Systems"
    assert record.abstract == published.abstract
    assert record.open_access_pdf == "https://papers.nips.cc/paper/7181.pdf"
    assert record.citation_count == 1000


def test_preprint_arriving_later_enriches_published_record() -> None:
    """A later preprint must enrich the published record without losing its DOI."""
    published = AcademicSearchResultDTO(
        paper_id="crossref-1",
        title="Attention Is All You Need",
        authors=["Vaswani, Ashish", "Shazeer, Noam"],
        year=2017,
        venue="Advances in Neural Information Processing Systems",
        abstract="Peer-reviewed abstract.",
        doi="10.48550/arXiv.1706.03762",
        source="crossref",
    )
    preprint = AcademicSearchResultDTO(
        paper_id="arxiv-1",
        title="Attention Is All You Need",
        authors=["Vaswani, Ashish", "Shazeer, Noam"],
        year=2017,
        abstract="A longer preprint abstract with additional implementation details.",
        url="https://arxiv.org/abs/1706.03762",
        open_access_pdf="https://arxiv.org/pdf/1706.03762",
        source="arxiv",
    )

    merged = AcademicSearchAggregator.deduplicate([published, preprint])

    assert len(merged) == 1
    record = merged[0]
    assert record.doi == "10.48550/arXiv.1706.03762"
    assert record.venue == "Advances in Neural Information Processing Systems"
    assert record.abstract == preprint.abstract
    assert record.open_access_pdf == "https://arxiv.org/pdf/1706.03762"


def test_duplicate_doi_merges_missing_metadata() -> None:
    """Records sharing a normalized DOI must be merged even if their titles differ."""
    preprint = AcademicSearchResultDTO(
        paper_id="arxiv-2",
        title="Deduplicating Academic Records",
        authors=["Doe, Jane"],
        year=2020,
        doi="10.1000/ABC.123",
        source="arxiv",
    )
    published = AcademicSearchResultDTO(
        paper_id="crossref-2",
        title="Deduplicating Academic Records: Extended Version",
        authors=["Doe, Jane"],
        year=2020,
        venue="Journal of Information Science",
        doi="https://doi.org/10.1000/abc.123",
        url="https://example.org/articles/123",
        open_access_pdf="https://example.org/articles/123.pdf",
        source="crossref",
    )

    merged = AcademicSearchAggregator.deduplicate([preprint, published])

    assert len(merged) == 1
    record = merged[0]
    assert record.doi is not None
    assert record.doi.lower().removeprefix("https://doi.org/") == "10.1000/abc.123"
    assert record.venue == "Journal of Information Science"
    assert record.url == "https://example.org/articles/123"
    assert record.open_access_pdf == "https://example.org/articles/123.pdf"


def test_normalized_title_signature_merges_records_without_doi() -> None:
    """Case and punctuation differences must not create duplicate entries."""
    preprint = AcademicSearchResultDTO(
        paper_id="arxiv-3",
        title="Deduplicating Academic Records: A Practical Guide",
        authors=["Doe, Jane"],
        year=2022,
        source="arxiv",
    )
    published = AcademicSearchResultDTO(
        paper_id="crossref-3",
        title="deduplicating academic records a practical guide?",
        authors=["Doe, Jane", "Roe, Richard"],
        year=2022,
        venue="Journal of Information Science",
        abstract="A practical guide to merging duplicate academic records.",
        url="https://example.org/articles/456",
        source="crossref",
    )

    merged = AcademicSearchAggregator.deduplicate([preprint, published])

    assert len(merged) == 1
    record = merged[0]
    assert record.venue == "Journal of Information Science"
    assert record.abstract == published.abstract
    assert record.authors == ["Doe, Jane", "Roe, Richard"]


def test_deduplication_preserves_first_seen_order() -> None:
    """Merged results keep the position of their first occurrence."""
    alpha = AcademicSearchResultDTO(
        paper_id="alpha-1", title="Alpha Study", authors=["Doe, Jane"], year=2021
    )
    beta = AcademicSearchResultDTO(
        paper_id="beta-1", title="Beta Study", authors=["Roe, Richard"], year=2022
    )
    alpha_duplicate = AcademicSearchResultDTO(
        paper_id="alpha-2",
        title="Alpha Study",
        authors=["Doe, Jane"],
        year=2021,
        venue="Journal of Alpha",
        doi="10.1000/alpha",
    )
    gamma = AcademicSearchResultDTO(
        paper_id="gamma-1", title="Gamma Study", authors=["Poe, Edgar"], year=2023
    )

    merged = AcademicSearchAggregator.deduplicate([alpha, beta, alpha_duplicate, gamma])

    assert [paper.title for paper in merged] == ["Alpha Study", "Beta Study", "Gamma Study"]
    assert merged[0].venue == "Journal of Alpha"
