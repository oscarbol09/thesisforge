"""FastAPI router for academic literature search, PDF ingestion, semantic RAG, and APA 7 citation."""

import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field

from thesisforge.api.deps import get_rag_service
from thesisforge.core.logging import get_logger
from thesisforge.exceptions import DocumentProcessingError
from thesisforge.models import (
    AcademicSearchResultDTO,
    CitationDTO,
    DocumentChunkDTO,
    EvidenceVerdictDTO,
    LiteratureCategory,
)
from thesisforge.rag.apa_formatter import APA7Formatter
from thesisforge.rag.clients.zotero import ZoteroRISConnector, _normalize_title
from thesisforge.rag.service import RAGService

logger = get_logger(__name__)

router = APIRouter(prefix="/api/literature", tags=["Literature & RAG"])


class VerifyDOIRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doi: str = Field(min_length=3, max_length=100)


class QueryContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str = Field(min_length=1)
    query: str = Field(min_length=3)
    top_k: int = Field(default=5, ge=1, le=20)
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    section_filter: str | None = None
    categories: list[LiteratureCategory] | None = None


class VerifyClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str = Field(min_length=1)
    claim: str = Field(min_length=5)
    top_k: int = Field(default=5, ge=1, le=20)


class APAFormatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parenthetical: str
    narrative: str
    reference_entry: str


@router.get("/search", response_model=list[AcademicSearchResultDTO])
async def search_literature(
    q: str = Query(..., min_length=2, description="Búsqueda de artículos científicos"),
    limit: int = Query(10, ge=1, le=50),
    source: list[str] | None = Query(
        None, description="Fuentes: semantic_scholar, arxiv, crossref, openalex"
    ),
    year_start: int | None = Query(None, ge=1900, le=2100),
    year_end: int | None = Query(None, ge=1900, le=2100),
    rag: RAGService = Depends(get_rag_service),
) -> list[AcademicSearchResultDTO]:
    """Search academic literature across multiple open access registries."""
    return await rag.search_literature(
        query=q,
        limit=limit,
        sources=source,
        year_start=year_start,
        year_end=year_end,
    )


@router.post("/verify-doi")
async def verify_doi(
    request: VerifyDOIRequest,
    rag: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Verify official DOI existence and retrieve registered bibliographic metadata."""
    is_valid = await rag.citation_guard.verify_doi(request.doi)
    resolved = await rag.crossref.resolve_doi(request.doi) if is_valid else None
    return {
        "doi": request.doi,
        "is_valid": is_valid,
        "metadata": resolved,
    }


MAX_PDF_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB limit


@router.post(
    "/index-pdf", status_code=status.HTTP_201_CREATED, response_model=list[DocumentChunkDTO]
)
async def index_pdf_file(
    project_id: str = Form(...),
    file: UploadFile = File(...),
    title: str | None = Form(None),
    doi: str | None = Form(None),
    category: LiteratureCategory = Form(LiteratureCategory.GENERAL),
    rag: RAGService = Depends(get_rag_service),
) -> list[DocumentChunkDTO]:
    """Upload and index a PDF research paper into the project's vector database with category isolation."""
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise DocumentProcessingError("El archivo debe ser un documento PDF válido (.pdf).")

    chunk_size = 1024 * 1024  # 1 MB chunk
    buffer = bytearray()
    while chunk := await file.read(chunk_size):
        buffer.extend(chunk)
        if len(buffer) > MAX_PDF_UPLOAD_BYTES:
            raise DocumentProcessingError(
                f"El archivo PDF excede el límite máximo permitido de {MAX_PDF_UPLOAD_BYTES // (1024 * 1024)} MB."
            )

    pdf_bytes = bytes(buffer)
    if not pdf_bytes:
        raise DocumentProcessingError("El archivo subido está vacío.")

    document_id = uuid.uuid4().hex[:10]
    doc_title = title or file.filename.rsplit(".", 1)[0]

    return await rag.index_pdf_document(
        project_id=project_id,
        document_id=document_id,
        pdf_bytes=pdf_bytes,
        title=doc_title,
        doi=doi,
        category=category,
    )


@router.post("/query-context", response_model=list[DocumentChunkDTO])
async def query_relevant_context(
    request: QueryContextRequest,
    rag: RAGService = Depends(get_rag_service),
) -> list[DocumentChunkDTO]:
    """Semantic vector search over indexed papers for drafting chapters."""
    return await rag.query_relevant_chunks(
        project_id=request.project_id,
        query=request.query,
        top_k=request.top_k,
        min_score=request.min_score,
        section_filter=request.section_filter,
        categories=request.categories,
    )


@router.post("/verify-claim", response_model=EvidenceVerdictDTO)
async def verify_claim_grounding(
    request: VerifyClaimRequest,
    rag: RAGService = Depends(get_rag_service),
) -> EvidenceVerdictDTO:
    """Verify that a drafted factual statement is substantiated by retrieved literature passages."""
    return await rag.verify_claim(
        project_id=request.project_id,
        claim=request.claim,
        top_k=request.top_k,
    )


@router.post("/format-apa", response_model=APAFormatResponse)
async def format_apa_citation(
    citation: CitationDTO,
) -> APAFormatResponse:
    """Convert citation metadata into APA 7 parenthetical, narrative, and bibliography formats."""
    return APAFormatResponse(
        parenthetical=APA7Formatter.format_parenthetical(citation),
        narrative=APA7Formatter.format_narrative(citation),
        reference_entry=APA7Formatter.format_reference_entry(citation),
    )


@router.post("/citations/{project_id}", response_model=CitationDTO)
async def add_citation_to_project(
    project_id: str,
    citation: CitationDTO,
    rag: RAGService = Depends(get_rag_service),
) -> CitationDTO:
    """Validate and register an academic citation into the master project state."""
    return await rag.add_citation_to_project(
        project_id=project_id,
        doi=citation.doi,
        title=citation.title,
        authors=citation.authors,
        year=citation.year,
        journal=citation.journal,
        abstract=citation.abstract,
        source=citation.source,
        url=citation.url,
        category=citation.category,
    )


@router.get("/projects/{project_id}/documents")
async def get_project_documents(
    project_id: str,
    category: str | None = Query(None, description="Filtrar por categoría académica"),
    rag: RAGService = Depends(get_rag_service),
) -> list[dict[str, Any]]:
    """Retrieve all indexed documents and their ChromaDB status for a project, optionally filtered by category."""
    return await rag.get_document_index_statuses(project_id, category_filter=category)


@router.delete("/projects/{project_id}/documents/{document_id}")
async def delete_project_document(
    project_id: str,
    document_id: str,
    rag: RAGService = Depends(get_rag_service),
) -> dict[str, str]:
    """Remove an indexed document and its chunks from ChromaDB and SQLite."""
    await rag.delete_document(project_id=project_id, document_id=document_id)
    return {"status": "deleted", "document_id": document_id}


@router.delete("/projects/{project_id}/citations/{citation_id}")
async def delete_project_citation(
    project_id: str,
    citation_id: str,
    rag: RAGService = Depends(get_rag_service),
) -> dict[str, str]:
    """Remove a bibliographic citation from the master project state."""
    project = await rag.repo.get_project(project_id)
    remaining_citations = [c for c in project.validated_citations if c.id != citation_id]
    if len(remaining_citations) == len(project.validated_citations):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No se encontró la cita '{citation_id}'.",
        )
    project.validated_citations = remaining_citations
    await rag.repo.update_project(project)
    return {"status": "deleted", "citation_id": citation_id}


@router.post("/prisma-flow/{project_id}")
async def build_prisma_flow(
    project_id: str,
    query: str = Query("", description="Consulta temática de búsqueda"),
    excluded_screening: int = Query(0, ge=0),
    rag: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Generate or update the PRISMA 2020 Systematic Review Flow Report for the project."""
    report = await rag.build_prisma_flow(
        project_id=project_id,
        query=query,
        excluded_screening=excluded_screening,
    )
    return report.to_dict()


@router.post("/import", response_model=list[AcademicSearchResultDTO])
async def import_literature(
    source: str = Form(
        ..., description="Fuente de importación: sqlite, better-api, bibtex, ris, csl-json"
    ),
    filepath: str | None = Form(None, description="Ruta al archivo .bib, .ris o JSON CSL"),
    project_id: str = Form(..., description="ID del proyecto"),
    rag: RAGService = Depends(get_rag_service),
) -> list[AcademicSearchResultDTO]:
    """Import literature from local sources (Zotero SQLite, Better BibTeX API, BibTeX, RIS, CSL-JSON).

    Supported sources:
    - ``sqlite``: Read from the Zotero SQLite database specified in the connector config.
    - ``better-api``: Consume the Better BibTeX local API (http://localhost:23119/api).
    - ``bibtex``: Parse a ``.bib`` (BibTeX) file.
    - ``ris``: Parse a ``.ris`` file.
    - ``csl-json``: Parse a JSON CSL file.

    The imported entries are returned as ``AcademicSearchResultDTO`` objects ready
    for aggregator ingestion or ChromaDB indexing.
    """
    connector = ZoteroRISConnector()
    results = await connector.import_literature(source=source, filepath=filepath)

    # Upsert imported documents into the project's literature state
    if results and project_id:
        try:
            project = await rag.repo.get_project(project_id)
            for dto in results:
                # Check if already linked by DOI or title+year+first author
                already_linked = False
                if dto.doi:
                    for existing in project.validated_citations:
                        if existing.doi and existing.doi.casefold() == dto.doi.casefold():
                            already_linked = True
                            break
                if not already_linked and dto.title and dto.year:
                    # Check by title + year + first author
                    norm_title = _normalize_title(dto.title)
                    first_author = (
                        re.sub(r"[^\w]", "", dto.authors[0].lower().split(",")[0])
                        if dto.authors
                        else ""
                    )
                    year_str = str(dto.year) if dto.year else ""
                    signature = f"{norm_title[:60]}:{year_str}:{first_author}"
                    for existing in project.validated_citations:
                        existing_norm = _normalize_title(existing.title or "")
                        existing_first = (
                            re.sub(r"[^\w]", "", existing.authors[0].lower().split(",")[0])
                            if existing.authors
                            else ""
                        )
                        existing_year = str(existing.year) if existing.year else ""
                        existing_sig = f"{existing_norm[:60]}:{existing_year}:{existing_first}"
                        if signature == existing_sig:
                            already_linked = True
                            break
                if not already_linked:
                    # Convert to CitationDTO and add
                    from thesisforge.models import CitationDTO

                    cit = CitationDTO(
                        id=dto.paper_id,
                        title=dto.title,
                        authors=dto.authors,
                        year=dto.year,
                        doi=dto.doi,
                        journal=None,
                        abstract=dto.abstract,
                        source=dto.source,
                        url=dto.url,
                    )
                    cit.apa_formatted = ""  # will be formatted later if needed
                    if cit not in project.validated_citations:
                        project.validated_citations.append(cit)
            await rag.repo.update_project(project)
        except Exception as err:
            logger.warning(
                "Failed to upsert imported literature into project %s: %s",
                project_id,
                err,
                extra={"project_id": project_id},
            )

    return results
