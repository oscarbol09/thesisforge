"""High-level RAG orchestrator integrating literature search, parsing, vector index, and citation validation."""

import asyncio
import json
from collections.abc import Sequence
from urllib.parse import urlsplit

from thesisforge.core.logging import get_logger
from thesisforge.core.time import format_iso_utc, utc_now
from thesisforge.exceptions import DocumentProcessingError
from thesisforge.llm.router import LLMRouter
from thesisforge.models import (
    AcademicSearchResultDTO,
    CitationDTO,
    DocumentChunkDTO,
    EvidenceVerdictDTO,
    LiteratureCategory,
)
from thesisforge.rag.apa_formatter import APA7Formatter
from thesisforge.rag.citation_guard import CitationGuard
from thesisforge.rag.clients.aggregator import AcademicSearchAggregator
from thesisforge.rag.clients.semantic_scholar import SemanticScholarClient
from thesisforge.rag.parser import PDFDocumentParser
from thesisforge.rag.prisma import PRISMAFlowReport
from thesisforge.rag.resources import RAGServiceResources
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.project_repository import ProjectRepository

logger = get_logger(__name__)


def _citation_text(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _publication_locator(url: str | None) -> tuple[str, str] | None:
    try:
        parts = urlsplit(url or "")
        host = parts.hostname
    except ValueError:
        return None
    path = parts.path.rstrip("/")
    if host and parts.scheme in {"http", "https"} and path:
        return host.removeprefix("www."), path
    return None


def _same_citation_without_doi(left: CitationDTO, right: CitationDTO) -> bool:
    title = _citation_text(left.title)
    author = _citation_text(left.authors[0]) if left.authors else ""
    if not title or not author or not right.authors:
        return False
    if (title, author, left.year) != (
        _citation_text(right.title),
        _citation_text(right.authors[0]),
        right.year,
    ):
        return False

    left_journal, right_journal = _citation_text(left.journal), _citation_text(right.journal)
    if left_journal and right_journal and left_journal != right_journal:
        return False

    left_url, right_url = _publication_locator(left.url), _publication_locator(right.url)
    # Different paths on the same site may identify separate works. Across sites,
    # the links may simply point to copies of the same publication.
    return not (left_url and right_url and left_url[0] == right_url[0] and left_url != right_url)


class RAGService:
    """Unified service for academic search, PDF parsing, semantic vector indexing, and evidence verification."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        project_repo: ProjectRepository,
        llm_router: LLMRouter | None = None,
        persist_dir: str = "data/chroma",
        is_memory: bool = False,
        candidate_threshold: float = 0.25,
        support_threshold: float = 0.40,
        embedding_provider: str | None = None,
        resources: RAGServiceResources | None = None,
        semantic_scholar_api_key: str | None = None,
    ) -> None:
        self.db = db_manager
        self.repo = project_repo
        self.llm = llm_router
        self._owns_resources = resources is None
        if resources is None:
            resources = RAGServiceResources(
                db_manager=db_manager,
                persist_directory=persist_dir,
                is_memory=is_memory,
                embedding_provider=embedding_provider,
            )
        self.resources = resources
        self.cache = resources.cache
        self._owns_semantic_scholar = semantic_scholar_api_key is not None
        if self._owns_semantic_scholar:
            self.semantic_scholar = SemanticScholarClient(
                api_key=semantic_scholar_api_key,
                cache=resources.cache,
            )
        else:
            self.semantic_scholar = resources.semantic_scholar
        self.arxiv = resources.arxiv
        self.crossref = resources.crossref
        self.openalex = resources.openalex
        self.aggregator = AcademicSearchAggregator(
            semantic_scholar=self.semantic_scholar,
            arxiv=self.arxiv,
            crossref=self.crossref,
            openalex=self.openalex,
        )

        # Vector Store & Parser
        self.vector_store = resources.vector_store
        self.parser = PDFDocumentParser()
        self.citation_guard = CitationGuard(
            crossref_client=self.crossref,
            llm_router=self.llm,
            candidate_threshold=candidate_threshold,
            support_threshold=support_threshold,
        )

    async def close(self) -> None:
        """Close request-scoped clients and any resources owned by this service."""
        try:
            if self._owns_semantic_scholar:
                await self.semantic_scholar.close()
        finally:
            if self._owns_resources:
                await self.resources.close()

    # ------------------------------------------------------------------
    # Internal helpers: document_index_status lifecycle
    # ------------------------------------------------------------------

    async def _upsert_index_status(
        self,
        project_id: str,
        document_id: str,
        status: str,
        chunk_count: int = 0,
        title: str = "",
        doi: str | None = None,
        category: str = "general",
        error_msg: str | None = None,
    ) -> None:
        """Write or update a row in document_index_status.

        Allowed status values: 'pending' | 'indexed' | 'failed'.
        Keeps ChromaDB state auditable and reconstructible from SQLite.
        """
        now_str = format_iso_utc(utc_now())
        async with self.db.get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO document_index_status
                    (document_id, project_id, status, chunk_count, title, doi, category, error_msg,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id, project_id) DO UPDATE SET
                    status      = excluded.status,
                    chunk_count = excluded.chunk_count,
                    title       = excluded.title,
                    doi         = excluded.doi,
                    category    = excluded.category,
                    error_msg   = excluded.error_msg,
                    updated_at  = excluded.updated_at
                """,
                (
                    document_id,
                    project_id,
                    status,
                    chunk_count,
                    title,
                    doi,
                    category,
                    error_msg,
                    now_str,
                    now_str,
                ),
            )
            await conn.commit()

    async def get_document_index_statuses(
        self, project_id: str, category_filter: str | None = None
    ) -> list[dict[str, object]]:
        """Return indexing status for every document in a project.

        Useful for the UI to show PENDING / INDEXED / FAILED badges per document,
        optionally filtered by category cluster.
        """
        # Validate ownership to prevent IDOR enumerating other tenants' documents
        await self.repo.get_project(project_id)

        query = """
            SELECT document_id, status, chunk_count, title, doi, category, error_msg,
                   created_at, updated_at
            FROM document_index_status
            WHERE project_id = ?
        """
        params: list[object] = [project_id]
        if category_filter:
            query += " AND category = ?"
            params.append(category_filter)
        query += " ORDER BY created_at DESC"

        async with self.db.get_connection() as conn:
            cursor = await conn.execute(query, tuple(params))
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def rebuild_chroma_from_sqlite(
        self, project_id: str, *, purge_existing: bool = False
    ) -> int:
        """Re-index all INDEXED documents for a project from SQLite into ChromaDB.

        Use after a Chroma data-loss event or after restoring a project bundle.
        When ``purge_existing`` is True the project's collection is removed first so
        stale vectors from a replaced project state cannot survive the rebuild.
        Returns the total number of chunks re-indexed. Documents whose status is
        PENDING are skipped; FAILED documents are retried from their stored chunks.
        """
        await self.repo.get_project(project_id)
        if purge_existing:
            await self.vector_store.delete_project_collection(project_id)
        # Fetch all chunk rows for this project from SQLite
        async with self.db.get_connection() as conn:
            cursor = await conn.execute(
                """
                SELECT dc.id, dc.project_id, dc.document_id, dc.chunk_index,
                       dc.page_number, dc.section_name, dc.text, dc.metadata_json,
                       dc.created_at
                FROM document_chunks dc
                INNER JOIN document_index_status dis
                    ON dc.document_id = dis.document_id
                    AND dc.project_id = dis.project_id
                WHERE dc.project_id = ? AND dis.status IN ('indexed', 'failed')
                ORDER BY dc.document_id, dc.chunk_index
                """,
                (project_id,),
            )
            rows = await cursor.fetchall()

        if not rows:
            logger.info(
                "No indexed or recoverable documents found in SQLite for Chroma rebuild.",
                extra={"project_id": project_id},
            )
            return 0

        chunks: list[DocumentChunkDTO] = []
        for row in rows:
            meta = json.loads(str(row["metadata_json"]))
            chunks.append(
                DocumentChunkDTO(
                    id=str(row["id"]),
                    project_id=str(row["project_id"]),
                    document_id=str(row["document_id"]),
                    chunk_index=int(row["chunk_index"]),
                    page_number=int(row["page_number"]),
                    section_name=str(row["section_name"]),
                    text=str(row["text"]),
                    title=meta.get("title", ""),
                    doi=meta.get("doi"),
                    authors=meta.get("authors", []),
                    year=meta.get("year"),
                    char_start=meta.get("char_start", 0),
                    char_end=meta.get("char_end", 0),
                )
            )

        indexed_count = await self.vector_store.add_chunks(project_id=project_id, chunks=chunks)

        # Mark all recovered documents as 'indexed'. Update only lifecycle fields so
        # title/doi/category restored from a bundle are not wiped by the rebuild.
        chunk_counts: dict[str, int] = {}
        for chunk in chunks:
            chunk_counts[chunk.document_id] = chunk_counts.get(chunk.document_id, 0) + 1
        now_str = format_iso_utc(utc_now())
        async with self.db.get_connection() as conn:
            for doc_id, chunk_count in chunk_counts.items():
                await conn.execute(
                    """
                    UPDATE document_index_status
                    SET status = 'indexed', chunk_count = ?, error_msg = NULL, updated_at = ?
                    WHERE project_id = ? AND document_id = ?
                    """,
                    (chunk_count, now_str, project_id, doc_id),
                )
            await conn.commit()

        logger.info(
            "ChromaDB rebuilt from SQLite.",
            extra={"project_id": project_id, "chunk_count": indexed_count},
        )
        return indexed_count

    # ------------------------------------------------------------------
    # Core API
    # ------------------------------------------------------------------

    async def search_literature(
        self,
        query: str,
        limit: int = 10,
        sources: list[str] | None = None,
        year_start: int | None = None,
        year_end: int | None = None,
    ) -> list[AcademicSearchResultDTO]:
        """Search academic sources with automatic caching and deduplication."""
        return await self.aggregator.search(
            query=query,
            limit_per_source=limit,
            sources=sources,
            year_start=year_start,
            year_end=year_end,
        )

    async def index_pdf_document(
        self,
        project_id: str,
        document_id: str,
        pdf_bytes: bytes,
        title: str = "",
        doi: str | None = None,
        authors: list[str] | None = None,
        year: int | None = None,
        category: LiteratureCategory | str = LiteratureCategory.GENERAL,
    ) -> list[DocumentChunkDTO]:
        """Extract text from PDF, chunk into sentence-aware units, and index into SQLite and ChromaDB.

        Lifecycle written to document_index_status:
            PENDING  → set before any I/O (survives crashes)
            INDEXED  → set after both SQLite and Chroma succeed
            FAILED   → set on any error, with error_msg populated
        """
        # Ensure project exists
        await self.repo.get_project(project_id)

        cat_str = category.value if hasattr(category, "value") else str(category)

        # Mark as PENDING so the UI knows indexing is in progress
        await self._upsert_index_status(
            project_id=project_id,
            document_id=document_id,
            status="pending",
            title=title,
            doi=doi,
            category=cat_str,
        )

        try:
            chunks = await asyncio.to_thread(
                self.parser.parse_pdf_bytes,
                pdf_bytes=pdf_bytes,
                project_id=project_id,
                document_id=document_id,
                title=title,
                doi=doi,
                authors=authors,
                year=year,
                category=category,
            )
        except Exception as err:
            await self._upsert_index_status(
                project_id=project_id,
                document_id=document_id,
                status="failed",
                title=title,
                doi=doi,
                category=cat_str,
                error_msg=f"PDF parsing failed: {err}",
            )
            raise DocumentProcessingError(
                f"No se pudo procesar el documento PDF '{document_id}': {err}"
            ) from err

        if not chunks:
            await self._upsert_index_status(
                project_id=project_id,
                document_id=document_id,
                status="failed",
                title=title,
                doi=doi,
                category=cat_str,
                error_msg="PDF yielded zero extractable text chunks.",
            )
            raise DocumentProcessingError(
                "No se pudieron extraer fragmentos de texto válidos del documento PDF."
            )

        # 1. Clean and persist chunks in SQLite in an atomic transaction (TF-DATA-001-R1)
        sql_insert = """
            INSERT OR REPLACE INTO document_chunks (
                id, project_id, document_id, chunk_index, page_number,
                section_name, text, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            async with self.db.get_connection() as conn:
                await conn.execute(
                    "DELETE FROM document_chunks WHERE project_id = ? AND document_id = ?",
                    (project_id, document_id),
                )
                for chunk in chunks:
                    meta = {
                        "title": chunk.title,
                        "doi": chunk.doi,
                        "authors": chunk.authors,
                        "year": chunk.year,
                        "category": cat_str,
                        "char_start": chunk.char_start,
                        "char_end": chunk.char_end,
                    }
                    await conn.execute(
                        sql_insert,
                        (
                            chunk.id,
                            chunk.project_id,
                            chunk.document_id,
                            chunk.chunk_index,
                            chunk.page_number,
                            chunk.section_name,
                            chunk.text,
                            json.dumps(meta, ensure_ascii=False),
                            format_iso_utc(chunk.created_at),
                        ),
                    )
                await conn.commit()
        except Exception as err:
            await self._upsert_index_status(
                project_id=project_id,
                document_id=document_id,
                status="failed",
                chunk_count=len(chunks),
                title=title,
                doi=doi,
                category=cat_str,
                error_msg=f"SQLite persist failed: {err}",
            )
            raise DocumentProcessingError(
                f"Error almacenando fragmentos en SQLite para '{document_id}': {err}"
            ) from err

        # 2. Update ChromaDB vector store: purge old document vectors and index new ones
        await self.vector_store.delete_document(project_id, document_id)
        try:
            await self.vector_store.add_chunks(project_id=project_id, chunks=chunks)
        except Exception as err:
            # SQLite chunks are persisted; mark FAILED so rebuild_chroma_from_sqlite
            # can recover by re-indexing the already-stored chunks.
            await self._upsert_index_status(
                project_id=project_id,
                document_id=document_id,
                status="failed",
                chunk_count=len(chunks),
                title=title,
                doi=doi,
                category=cat_str,
                error_msg=f"ChromaDB index failed: {err}",
            )
            logger.error(
                "ChromaDB indexing failed after SQLite persist.",
                extra={"project_id": project_id, "document_id": document_id, "error": str(err)},
            )
            raise DocumentProcessingError(
                f"Error indexando vectores en ChromaDB para '{document_id}': {err}"
            ) from err

        # Both SQLite and ChromaDB succeeded → mark INDEXED

        await self._upsert_index_status(
            project_id=project_id,
            document_id=document_id,
            status="indexed",
            chunk_count=len(chunks),
            title=title,
            doi=doi,
            category=cat_str,
        )

        # Update master project state: record indexed document ID and auto-register citation
        project = await self.repo.get_project(project_id)
        if document_id not in project.indexed_documents:
            project.indexed_documents.append(document_id)

        first_chunk = chunks[0] if chunks else None
        cit_title = (
            title or (first_chunk.title if first_chunk else "") or f"Documento PDF ({document_id})"
        )
        cit_authors = authors or (
            first_chunk.authors if first_chunk and first_chunk.authors else ["Documento Indexado"]
        )
        cit_year = year if year is not None else (first_chunk.year if first_chunk else None)

        pdf_cit = CitationDTO(
            id=document_id,
            title=cit_title,
            authors=cit_authors,
            year=cit_year,
            doi=doi,
            journal="Archivo PDF Local (ChromaDB)",
            abstract=f"Documento cargado e indexado localmente ({len(chunks)} fragmentos semánticos).",
            source="local_pdf",
        )
        pdf_cit.apa_formatted = APA7Formatter.format_reference_entry(pdf_cit)

        # Update or append citation for document_id in project state
        replaced = False
        for idx, existing_cit in enumerate(project.validated_citations):
            if existing_cit.id == document_id:
                project.validated_citations[idx] = pdf_cit
                replaced = True
                break
        if not replaced:
            existing_keys = {
                (c.doi.lower() if c.doi else (c.title.lower() if c.title else c.id))
                for c in project.validated_citations
            }
            cand_key = doi.lower() if doi else (cit_title.lower() if cit_title else document_id)
            if cand_key not in existing_keys:
                project.validated_citations.append(pdf_cit)

        await self.repo.update_project(project)
        logger.info(
            "Indexed PDF document and registered project citation.",
            extra={"project_id": project_id, "document_id": document_id, "chunks": len(chunks)},
        )

        return chunks

    async def delete_document(self, project_id: str, document_id: str) -> bool:
        """Remove an indexed document from ChromaDB, SQLite chunk tables, and project state."""
        # 0. Validate ownership to prevent IDOR
        project = await self.repo.get_project(project_id)

        # 1. Delete from ChromaDB
        await self.vector_store.delete_document(project_id=project_id, document_id=document_id)

        # 2. Delete from SQLite document_chunks and document_index_status
        async with self.db.get_connection() as conn:
            await conn.execute(
                "DELETE FROM document_chunks WHERE project_id = ? AND document_id = ?",
                (project_id, document_id),
            )
            await conn.execute(
                "DELETE FROM document_index_status WHERE project_id = ? AND document_id = ?",
                (project_id, document_id),
            )
            await conn.commit()

        # 3. Update project master state
        if document_id in project.indexed_documents:
            project.indexed_documents.remove(document_id)
        project.validated_citations = [
            c for c in project.validated_citations if c.id != document_id
        ]
        await self.repo.update_project(project)
        logger.info(
            "Deleted document and removed from project state.",
            extra={"project_id": project_id, "document_id": document_id},
        )
        return True

    async def query_relevant_chunks(
        self,
        project_id: str,
        query: str,
        top_k: int = 5,
        min_score: float = 0.0,
        section_filter: str | None = None,
        categories: Sequence[LiteratureCategory | str] | None = None,
    ) -> list[DocumentChunkDTO]:
        """Retrieve top semantic chunks matching a research question or topic."""
        await self.repo.get_project(project_id)
        return await self.vector_store.query_chunks(
            project_id=project_id,
            query=query,
            top_k=top_k,
            min_score=min_score,
            section_filter=section_filter,
            categories=categories,
        )

    async def add_citation_to_project(
        self,
        project_id: str,
        doi: str | None = None,
        title: str | None = None,
        authors: list[str] | None = None,
        year: int | None = None,
        journal: str | None = None,
        abstract: str | None = None,
        source: str = "manual",
        url: str | None = None,
        category: LiteratureCategory = LiteratureCategory.GENERAL,
    ) -> CitationDTO:
        """Validate and append an academic citation to the project state."""
        project = await self.repo.get_project(project_id)

        if doi:
            for existing in project.validated_citations:
                if existing.doi and existing.doi.casefold() == doi.casefold():
                    return existing

        # Resolve metadata only for a new DOI.
        if doi:
            is_valid_doi = await self.citation_guard.verify_doi(doi)
            if is_valid_doi:
                resolved = await self.crossref.resolve_doi(doi)
                if resolved:
                    title = resolved.title or title
                    authors = resolved.authors or (authors or [])
                    year = resolved.year or year
                    journal = resolved.venue or journal

        cit = CitationDTO(
            doi=doi,
            title=title or None,
            authors=authors or [],
            year=year,
            journal=journal,
            abstract=abstract,
            source=source,
            url=url,
            category=category,
        )
        cit.apa_formatted = APA7Formatter.format_reference_entry(cit)

        if not doi:
            for existing in project.validated_citations:
                if not existing.doi and _same_citation_without_doi(existing, cit):
                    return existing

        project.validated_citations.append(cit)
        await self.repo.update_project(project)

        return cit

    async def verify_claim(
        self,
        project_id: str,
        claim: str,
        top_k: int = 5,
    ) -> EvidenceVerdictDTO:
        """Verify if a generated claim has grounding in the indexed project literature."""
        await self.repo.get_project(project_id)
        chunks = await self.query_relevant_chunks(
            project_id=project_id,
            query=claim,
            top_k=top_k,
        )
        return await self.citation_guard.verify_claim_evidence(
            claim=claim,
            retrieved_chunks=chunks,
        )

    async def build_prisma_flow(
        self,
        project_id: str,
        query: str = "",
        search_results: list[AcademicSearchResultDTO] | None = None,
        excluded_screening: int = 0,
        screening_reasons: dict[str, int] | None = None,
    ) -> PRISMAFlowReport:
        """Construct a formal PRISMA 2020 Flow Report from academic searches and indexed documents."""
        project = await self.repo.get_project(project_id)
        report = PRISMAFlowReport(
            project_id=project_id,
            query_string=query or project.topic or "Revisión Sistemática",
        )

        # Count by source
        if search_results:
            source_breakdown: dict[str, int] = {}
            for res in search_results:
                src = res.source or "semantic_scholar"
                source_breakdown[src] = source_breakdown.get(src, 0) + 1
            for src_name, count in source_breakdown.items():
                report.record_database_search(src_name, count)

            total_found = len(search_results)
            # Deduplicate by title/DOI
            seen = set()
            duplicates = 0
            for r in search_results:
                key = (r.doi or r.title).lower()
                if key in seen:
                    duplicates += 1
                else:
                    seen.add(key)
            report.record_deduplication(duplicates)

            screened = max(0, total_found - duplicates)
            report.record_screening(
                screened=screened,
                excluded=excluded_screening,
                reasons=screening_reasons or {"fuera_de_alcance": excluded_screening},
            )
        else:
            # Derive from project's validated citations
            report.is_exploratory_synthesis = True
            val_cits = project.validated_citations
            report.record_database_search("citas_indexadas_proyecto", len(val_cits))
            report.record_deduplication(0)
            report.record_screening(len(val_cits), 0)

        # Eligibility & Included from indexed literature
        included_ids = [
            id_val for c in project.validated_citations if (id_val := c.doi or c.title or c.id)
        ]
        report.record_eligibility(
            sought=len(project.validated_citations),
            not_retrieved=0,
            assessed=len(project.validated_citations),
            excluded=0,
            included_ids=included_ids,
        )

        # Persist in project state
        project.prisma_flow = report.to_dict()
        await self.repo.update_project(project)

        logger.info(
            "Built PRISMA 2020 flow report.",
            extra={
                "project_id": project_id,
                "included_count": report.included.new_studies_included,
            },
        )
        return report
