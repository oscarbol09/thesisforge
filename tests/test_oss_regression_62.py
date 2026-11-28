"""Regression coverage for the citation, drafting, and PDF contracts in issue #62."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from tests.fakes import FakeLLMRouter
from thesisforge.api.app import create_app
from thesisforge.api.deps import get_draft_service, get_rag_service
from thesisforge.drafting.service import DraftService
from thesisforge.models import ProjectStateDTO
from thesisforge.rag.parser import SentenceAwareChunker
from thesisforge.repository.database import DatabaseManager
from thesisforge.repository.project_repository import ProjectRepository


@pytest.mark.asyncio
async def test_delete_missing_citation_returns_404_without_writing(
    sample_project: ProjectStateDTO,
) -> None:
    citation_id = sample_project.validated_citations[0].id
    repo = SimpleNamespace(
        get_project=AsyncMock(return_value=sample_project),
        update_project=AsyncMock(),
    )
    app = create_app()
    app.dependency_overrides[get_rag_service] = lambda: SimpleNamespace(repo=repo)
    url = f"/api/literature/projects/{sample_project.id}/citations"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.delete(f"{url}/missing-citation")
        assert missing.status_code == 404
        assert "missing-citation" in missing.json()["detail"]
        repo.update_project.assert_not_awaited()
        assert [citation.id for citation in sample_project.validated_citations] == [citation_id]

        deleted = await client.delete(f"{url}/{citation_id}")

    assert deleted.status_code == 200
    assert deleted.json() == {"status": "deleted", "citation_id": citation_id}
    assert sample_project.validated_citations == []
    repo.update_project.assert_awaited_once_with(sample_project)


@pytest.mark.asyncio
async def test_generation_passes_custom_prompt_as_delimited_guidance(
    in_memory_db: DatabaseManager, sample_project: ProjectStateDTO
) -> None:
    repo = ProjectRepository(in_memory_db, "local")
    await repo.create_project(sample_project)
    llm = FakeLLMRouter()
    service = DraftService(in_memory_db, repo, llm)
    app = create_app()
    app.dependency_overrides[get_draft_service] = lambda: service
    section_id = sample_project.sections[1].section_id
    instructions = "Incluye ejemplos concretos."
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            f"/api/drafting/projects/{sample_project.id}/sections/{section_id}/generate",
            json={
                "user_instructions": instructions,
                "custom_prompt": "Explica los resultados con p < 0.05 & su contexto.",
            },
        )

    assert response.status_code == 200
    _, prompt = llm.recorded_prompts[-1]
    assert instructions in prompt
    assert (
        "<user_input>Explica los resultados con p &lt; 0.05 &amp; su contexto.</user_input>"
        in prompt
    )


@pytest.mark.parametrize("overlap", [0, 100])
def test_chunk_offsets_include_page_whitespace_and_overlap(overlap: int) -> None:
    first = "Alpha " + "word " * 39 + "end."
    shared = "Shared " + "word " * 9 + "end."
    last = "Omega " + "word " * 39 + "end."
    page = f"{first}\n\n{shared}  {last}"

    chunks = SentenceAwareChunker(target_chunk_size=300, chunk_overlap=overlap).chunk_text(
        page, project_id="project", document_id="paper"
    )

    second_start = page.index(shared if overlap else last)
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == [
        (0, page.index(shared) + len(shared)),
        (second_start, len(page)),
    ]
    assert [chunk.text for chunk in chunks] == [
        f"{first} {shared}",
        f"{shared} {last}" if overlap else last,
    ]
