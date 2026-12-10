"""Multi-source concurrent academic literature aggregator with intelligent deduplication."""

import asyncio
import re

from thesisforge.core.logging import get_logger
from thesisforge.models import AcademicSearchResultDTO
from thesisforge.rag.clients.arxiv import ArxivClient
from thesisforge.rag.clients.crossref import CrossRefClient
from thesisforge.rag.clients.openalex import OpenAlexClient
from thesisforge.rag.clients.semantic_scholar import SemanticScholarClient

logger = get_logger(__name__)


def _normalize_doi(doi: str | None) -> str | None:
    """Normalize DOI string for strict comparison."""
    if not doi:
        return None
    cleaned = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned.replace(prefix, "")
    return cleaned.strip()


def _normalize_title(title: str) -> str:
    """Normalize title for fuzzy deduplication."""
    return re.sub(r"[^\w\s]", "", title.lower()).strip()


def _paper_signature(paper: AcademicSearchResultDTO) -> str:
    """Build the title/year/first-author fingerprint used for fuzzy deduplication."""
    norm_title = _normalize_title(paper.title)
    if not norm_title:
        return ""
    first_author = (
        re.sub(r"[^\w]", "", paper.authors[0].lower().split(",")[0]) if paper.authors else ""
    )
    year_str = str(paper.year) if paper.year else ""
    return f"{norm_title[:60]}:{year_str}:{first_author}"


def _metadata_score(paper: AcademicSearchResultDTO) -> tuple[int, int]:
    """Rank records by canonical identifier first and descriptive completeness second."""
    descriptive = (paper.venue, paper.abstract, paper.url, paper.open_access_pdf)
    filled = sum(1 for value in descriptive if value)
    filled += bool(paper.authors) + (paper.year is not None) + (paper.citation_count is not None)
    return (1 if paper.doi else 0, filled)


def _longer_text(first: str | None, second: str | None) -> str | None:
    """Keep the most detailed abstract when both records carry one."""
    if first is None:
        return second
    if second is None or len(first) >= len(second):
        return first
    return second


def _max_optional(first: int | None, second: int | None) -> int | None:
    """Keep the highest citation count reported by any source."""
    if first is None:
        return second
    if second is None:
        return first
    return max(first, second)


def _merge_records(
    left: AcademicSearchResultDTO, right: AcademicSearchResultDTO
) -> AcademicSearchResultDTO:
    """Merge two records of the same work, keeping the richer metadata from both."""
    base, extra = (
        (left, right) if _metadata_score(left) >= _metadata_score(right) else (right, left)
    )
    authors = base.authors if len(base.authors) >= len(extra.authors) else extra.authors
    return AcademicSearchResultDTO(
        paper_id=base.paper_id,
        title=base.title or extra.title,
        authors=authors,
        year=base.year if base.year is not None else extra.year,
        venue=base.venue or extra.venue,
        abstract=_longer_text(base.abstract, extra.abstract),
        doi=base.doi or extra.doi,
        url=base.url or extra.url,
        citation_count=_max_optional(base.citation_count, extra.citation_count),
        open_access_pdf=base.open_access_pdf or extra.open_access_pdf,
        source=base.source,
    )


class AcademicSearchAggregator:
    """Aggregates and deduplicates academic search results across Semantic Scholar, ArXiv, CrossRef, and OpenAlex."""

    def __init__(
        self,
        semantic_scholar: SemanticScholarClient,
        arxiv: ArxivClient,
        crossref: CrossRefClient,
        openalex: OpenAlexClient | None = None,
    ) -> None:
        self.semantic_scholar = semantic_scholar
        self.arxiv = arxiv
        self.crossref = crossref
        self.openalex = openalex or OpenAlexClient()

    async def search(
        self,
        query: str,
        limit_per_source: int = 10,
        sources: list[str] | None = None,
        year_start: int | None = None,
        year_end: int | None = None,
    ) -> list[AcademicSearchResultDTO]:
        """Query enabled academic sources concurrently and deduplicate the unified result set."""
        clean_query = query.strip()
        if not clean_query:
            return []

        enabled_sources = {
            s.lower() for s in (sources or ["semantic_scholar", "arxiv", "crossref", "openalex"])
        }

        tasks: list[asyncio.Task[list[AcademicSearchResultDTO]]] = []

        if "semantic_scholar" in enabled_sources:
            tasks.append(
                asyncio.create_task(
                    self.semantic_scholar.search(
                        clean_query,
                        limit=limit_per_source,
                        year_start=year_start,
                        year_end=year_end,
                    )
                )
            )

        if "arxiv" in enabled_sources:
            tasks.append(
                asyncio.create_task(
                    self.arxiv.search(
                        clean_query,
                        limit=limit_per_source,
                        year_start=year_start,
                        year_end=year_end,
                    )
                )
            )

        if "crossref" in enabled_sources:
            tasks.append(
                asyncio.create_task(
                    self.crossref.search(
                        clean_query,
                        limit=limit_per_source,
                        year_start=year_start,
                        year_end=year_end,
                    )
                )
            )

        if "openalex" in enabled_sources:
            tasks.append(
                asyncio.create_task(
                    self.openalex.search(
                        clean_query,
                        limit=limit_per_source,
                        year_start=year_start,
                        year_end=year_end,
                    )
                )
            )

        raw_results: list[list[AcademicSearchResultDTO] | BaseException] = await asyncio.gather(
            *tasks, return_exceptions=True
        )

        all_papers: list[AcademicSearchResultDTO] = []
        for res in raw_results:
            if isinstance(res, list):
                all_papers.extend(res)
            elif isinstance(res, Exception):
                logger.warning(
                    "Academic source query encountered an exception during aggregation.",
                    extra={"error": str(res)},
                )

        return self.deduplicate(all_papers)

    @classmethod
    def deduplicate(cls, papers: list[AcademicSearchResultDTO]) -> list[AcademicSearchResultDTO]:
        """Deduplicate by DOI or title/year/first author, merging metadata into one record.

        Duplicates are merged in place so the result keeps the position of the first
        occurrence while retaining the richer record's DOI, venue and abstract.
        """
        deduped: list[AcademicSearchResultDTO] = []
        doi_index: dict[str, int] = {}
        signature_index: dict[str, int] = {}

        for paper in papers:
            norm_doi = _normalize_doi(paper.doi) or None
            signature = _paper_signature(paper)

            match_index = doi_index.get(norm_doi) if norm_doi else None
            if match_index is None and signature:
                match_index = signature_index.get(signature)

            if match_index is None:
                deduped.append(paper)
                match_index = len(deduped) - 1
            else:
                deduped[match_index] = _merge_records(deduped[match_index], paper)

            if norm_doi:
                doi_index[norm_doi] = match_index
            if signature:
                signature_index[signature] = match_index

        return deduped
