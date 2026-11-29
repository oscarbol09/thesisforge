"""Regression tests for forwarding academic search date ranges."""

from unittest.mock import AsyncMock

import httpx
import pytest

from thesisforge import __version__
from thesisforge.rag.clients.aggregator import AcademicSearchAggregator
from thesisforge.rag.clients.arxiv import ArxivClient
from thesisforge.rag.clients.crossref import CrossRefClient
from thesisforge.rag.resources import RAGServiceResources


@pytest.mark.asyncio
async def test_search_forwards_dates_to_each_selected_provider():
    arxiv = AsyncMock(spec=ArxivClient)
    crossref = AsyncMock(spec=CrossRefClient)
    arxiv.search.return_value = []
    crossref.search.return_value = []
    aggregator = AcademicSearchAggregator(
        semantic_scholar=AsyncMock(), arxiv=arxiv, crossref=crossref
    )
    await aggregator.search("RAG", sources=["arxiv", "crossref"], year_start=2021, year_end=2024)
    for provider in (arxiv, crossref):
        provider.search.assert_awaited_once_with("RAG", limit=10, year_start=2021, year_end=2024)


@pytest.mark.asyncio
async def test_crossref_uses_inclusive_dates_and_separate_cache(monkeypatch):
    cache = AsyncMock()
    cache.get.return_value = None
    client = CrossRefClient(mailto="library@example.invalid", cache=cache)
    request = AsyncMock(return_value={"message": {"items": []}})
    monkeypatch.setattr(client, "request_json", request)
    await client.search("query", year_start=2020, year_end=2023)
    params = request.await_args.kwargs["params"]
    assert params["filter"] == "from-pub-date:2020-01-01,until-pub-date:2023-12-31"
    assert params["mailto"] == "library@example.invalid"
    assert client.user_agent.startswith(f"ThesisForge/{__version__} ")
    first_key = cache.get.await_args.args[-1]
    await client.search("query", year_end=2020)
    assert cache.get.await_args.args[-1] != first_key


@pytest.mark.asyncio
async def test_arxiv_groups_query_expression_before_date_filter(monkeypatch):
    client = ArxivClient()
    response = httpx.Response(
        200,
        text='<feed xmlns="http://www.w3.org/2005/Atom"/>',
        request=httpx.Request("GET", client.base_url),
    )
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(client, "request_safe", request)
    monkeypatch.setattr("thesisforge.rag.clients.arxiv.assert_safe_academic_url_async", AsyncMock())
    await client.search("graph OR ti:network", category="cs.NI", year_start=2022, year_end=2024)
    assert request.await_args.kwargs["params"]["search_query"] == (
        "(cat:cs.NI AND all:graph OR ti:network) AND submittedDate:[202201010000 TO 202412312359]"
    )
    assert client.user_agent.startswith(f"ThesisForge/{__version__} ")


@pytest.mark.asyncio
async def test_rag_resources_use_configured_polite_contact(in_memory_db):
    resources = RAGServiceResources(
        in_memory_db, "", True, None, crossref_mailto="library@example.invalid"
    )
    try:
        assert resources.crossref.mailto == "library@example.invalid"
        assert resources.openalex.email == "library@example.invalid"
    finally:
        await resources.close()
