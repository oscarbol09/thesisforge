"""Local Zotero / RIS / BibTeX connector for ThesisForge.

Provides three modes of operation:
1. Read directly from the Zotero SQLite local database (zotero.sqlite).
2. Consume the Better BibTeX local API (http://localhost:23119/api).
3. Parse standard export files: .bib (BibTeX), .ris, JSON CSL.

Returns normalized :class:`~thesisforge.models.AcademicSearchResultDTO` entries
ready for ingestion into the aggregator or direct ChromaDB indexing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import httpx

from thesisforge.models import AcademicSearchResultDTO

# ---------------------------------------------------------------------------
# Helpers / normalisation
# ---------------------------------------------------------------------------


def _normalize_doi(doi: str | None) -> str | None:
    """Normalize DOI for strict comparison (lower-case, strip prefixes)."""
    if not doi:
        return None
    cleaned = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned.replace(prefix, "")
    return cleaned.strip()


def _normalize_title(title: str) -> str:
    """Normalize title for fuzzy deduplication."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", title.lower())).strip()


def _normalize_authors(raw: Any) -> list[str]:
    """Normalize author strings into a simple 'Last, First' list.

    Accepts many forms: ['Given Family', 'Family, Given', 'Given Family; Given Family']
    """
    if isinstance(raw, list):
        result: list[str] = []
        for item in raw:
            if isinstance(item, dict):
                given = item.get("given", "") or ""
                family = item.get("family", "") or ""
                if family:
                    result.append(f"{family.strip()}, {given.strip()}".strip(", "))
                elif given:
                    result.append(given.strip())
            elif isinstance(item, str):
                for author in item.split(";"):
                    author = author.strip()
                    if author:
                        result.append(author)
        return result
    if isinstance(raw, str):
        authors = [a.strip() for a in raw.split(";") if a.strip()]
        normalized: list[str] = []
        for author in authors:
            normalized.extend(a.strip() for a in author.split(" and ") if a.strip())
        return normalized
    return []


# ---------------------------------------------------------------------------
# Parser: BibTeX (.bib)
# ---------------------------------------------------------------------------


def _parse_bibtex_entry(raw_text: str) -> list[dict[str, Any]]:
    """Parse a single BibTeX entry from raw text.

    Returns a list of dicts with keys: title, authors, year, doi, url, abstract, medium, citation_key
    or an empty list if the entry cannot be parsed.
    """
    # Remove comments
    text = re.sub(r"%[^\n]*", "", raw_text)
    # Find individual entries @...
    entries = re.findall(r"@(\w+)\s*\{([^,]+),\s*(.*?)^\}", text, re.DOTALL | re.MULTILINE)

    results: list[dict[str, Any]] = []
    for _entry_type, _key, body in entries:
        fields: dict[str, Any] = {}
        # Parse comma-separated fields
        field_items = re.findall(r"(\w+)\s*=\s*(\{([^}]*)\}|([^\s,;]+))", body)
        for field_name, _field_val, quoted, unquoted in field_items:
            val = quoted if quoted else unquoted
            fields[field_name.lower()] = val

        # Normalise known fields
        title = fields.get("title", "")
        authors_raw = fields.get("author", "")
        year = fields.get("year", "")
        doi = fields.get("doi", "")
        url = fields.get("url", "")
        abstract = fields.get("abstract", "")

        # Parse authors
        authors = _normalize_authors(authors_raw) if authors_raw else []

        if not title:
            continue

        results.append(
            {
                "title": title.strip(),
                "authors": authors,
                "year": int(year) if year and year.isdigit() else None,
                "doi": _normalize_doi(doi) if doi else None,
                "url": url.strip() if url else None,
                "abstract": abstract.strip() if abstract else None,
            }
        )

    return results


def parse_bibtex_file(filepath: str | Path) -> list[AcademicSearchResultDTO]:
    """Parse a ``.bib`` file and return ``AcademicSearchResultDTO`` entries.

    Supports standard BibTeX entries @article, @book, @inproceedings, @phdthesis, etc.
    """
    text = Path(filepath).read_text(encoding="utf-8", errors="replace")
    raw_results = _parse_bibtex_entry(text)

    if not raw_results:
        return []

    dto_results: list[AcademicSearchResultDTO] = []
    for raw in raw_results:
        # Use .get() with explicit type conversion for mypy strict mode
        _title: str = str(raw.get("title", ""))
        _authors: list[str] = list(raw.get("authors", []) or [])
        _year: int | None = (
            int(raw["year"]) if raw.get("year") and str(raw["year"]).isdigit() else None
        )
        _doi: str | None = str(raw.get("doi")) if raw.get("doi") else None
        _url: str | None = str(raw.get("url")) if raw.get("url") else None
        _abstract: str | None = str(raw.get("abstract")) if raw.get("abstract") else None

        dto = AcademicSearchResultDTO(
            paper_id=f"bibtex:{_title[:40].lower().replace(' ', '-')}",
            title=_title,
            authors=_authors,
            year=_year,
            doi=_doi,
            url=_url,
            abstract=_abstract,
            source="bibtex",
            open_access_pdf=None,
            citation_count=None,
        )
        dto_results.append(dto)

    return dto_results


# ---------------------------------------------------------------------------
# Parser: RIS (.ris)
# ---------------------------------------------------------------------------


def _parse_ris_file(filepath: str | Path) -> list[AcademicSearchResultDTO]:
    """Parse a ``.ris`` file and return ``AcademicSearchResultDTO`` entries.

    RIS fields handled: TY, AU, TI, PY, AB, DO, UR, PB, VL, IS, PB, N1 (notes/abstract)
    """
    text = Path(filepath).read_text(encoding="utf-8", errors="replace")

    entries: list[dict[str, list[str]]] = []
    current: dict[str, list[str]] | None = None

    for line in text.splitlines():
        line = line.rstrip()
        # Tagged lines are 4 characters: tag + value
        if len(line) >= 4 and line[:4] in {
            "TY  ",
            "AU  ",
            "TI  ",
            "PY  ",
            "AB  ",
            "DO  ",
            "UR  ",
            "PB  ",
            "VL  ",
            "IS  ",
            "N1  ",
        }:
            tag = line[:4].strip()
            value = line[4:].strip()
            if value.startswith("- "):
                value = value[2:].strip()
            if current is None:
                current = {}
            if tag not in current:
                current[tag] = []
            current[tag].append(value)
        elif line.strip() == "ER  " or line.strip() == "":
            if current:
                entries.append(current)
                current = None
        else:
            # Continuation / other tags – ignore gracefully
            pass

    if current:
        entries.append(current)

    def first(entry: dict[str, list[str]], tag: str) -> str:
        values = entry.get(tag, [])
        return values[0] if values else ""

    dto_results: list[AcademicSearchResultDTO] = []
    for entry in entries:
        title = first(entry, "TI")
        authors_raw = entry.get("AU", [])
        year_raw = first(entry, "PY")
        doi_raw = first(entry, "DO")
        url_raw = first(entry, "UR")
        abstract_raw = first(entry, "AB")

        authors = _normalize_authors(authors_raw) if authors_raw else []

        if not title:
            continue

        dto = AcademicSearchResultDTO(
            paper_id=f"ris:{title[:40].lower().replace(' ', '-')}",
            title=title,
            authors=authors or [],
            year=int(year_raw) if year_raw.isdigit() else None,
            doi=_normalize_doi(doi_raw) if doi_raw else None,
            url=url_raw.strip() if url_raw else None,
            abstract=abstract_raw.strip() if abstract_raw else None,
            source="ris",
            open_access_pdf=None,
            citation_count=None,
        )
        dto_results.append(dto)

    return dto_results


# ---------------------------------------------------------------------------
# Parser: JSON CSL (Citation Style Language)
# ---------------------------------------------------------------------------


def _parse_csl_json_file(filepath: str | Path) -> list[AcademicSearchResultDTO]:
    """Parse a JSON CSL file and return ``AcademicSearchResultDTO`` entries.

    CSL-JSON structure uses fields: title, author (list with given/family), issued.year,
    doi, url, abstract, type.
    """
    text = Path(filepath).read_text(encoding="utf-8", errors="replace")
    data = json.loads(text)

    # CSL-JSON may be a single dict or a list
    items = data if isinstance(data, list) else [data]

    dto_results: list[AcademicSearchResultDTO] = []
    for item in items:
        # Title
        title = item.get("title", "") or ""

        # Authors: CSL author objects have "given" and "family"
        authors_raw = item.get("author", [])
        authors: list[str] = []
        if isinstance(authors_raw, list):
            for auth in authors_raw:
                if isinstance(auth, dict):
                    given = (auth.get("given") or "").strip()
                    family = (auth.get("family") or "").strip()
                    if family:
                        authors.append(f"{family}, {given}".strip(", "))
                    elif given:
                        authors.append(given)
                elif isinstance(auth, str):
                    a = auth.strip()
                    if a:
                        authors.append(a)

        # Year
        year_raw = item.get("issued", {}).get("date-parts", [[None]])[0][0]
        year = int(year_raw) if year_raw and str(year_raw).isdigit() else None

        # DOI
        doi_raw = item.get("DOI") or item.get("doi") or ""
        doi = _normalize_doi(doi_raw) if doi_raw else None

        # URL
        url = (item.get("URL") or "").strip()

        # Abstract
        abstract = (item.get("abstract") or "").strip()

        if not title:
            continue

        dto = AcademicSearchResultDTO(
            paper_id=f"csl:{title[:40].lower().replace(' ', '-')}",
            title=title,
            authors=authors or [],
            year=year,
            doi=doi,
            url=url if url else None,
            abstract=abstract if abstract else None,
            source="csl-json",
            open_access_pdf=None,
            citation_count=None,
        )
        dto_results.append(dto)

    return dto_results


# ---------------------------------------------------------------------------
# Zotero SQLite reader
# ---------------------------------------------------------------------------


def _read_zotero_sqlite(db_path: str | Path) -> list[dict[str, Any]]:
    """Read all items from a Zotero SQLite database.

    Zotero stores items in the `items` table with columns:
    - uuid: item key
    - type: item type (article, book, etc.)
    - title
    - creators: JSON list of {firstName, lastName, creatorType}
    - date: JSON {year, month, day}
    - abstractNote
    - url
    - attachments: JSON list of file attachment info

    Returns a list of raw dicts one per item.
    """
    import aiosqlite

    db_path = Path(db_path)
    if not db_path.exists():
        return []

    results: list[dict[str, Any]] = []
    try:

        async def _reader() -> None:
            async with aiosqlite.connect(str(db_path)) as conn:
                await conn.execute("PRAGMA journal_mode=OFF")
                await conn.execute(
                    "SELECT uuid, type, title, creators, date, abstractNote, url, attachments FROM items"
                )
                await conn.execute("SELECT * FROM items")
                cursor = await conn.execute(
                    "SELECT uuid, type, title, creators, date, abstractNote, url, attachments FROM items"
                )
                rows = await cursor.fetchall()
                for row in rows:
                    (
                        uuid_val,
                        item_type,
                        title,
                        creators_json,
                        date_json,
                        abstract_note,
                        url,
                        attachments_json,
                    ) = row
                    try:
                        creators = json.loads(creators_json) if creators_json else []
                    except (json.JSONDecodeError, TypeError):
                        creators = []
                    try:
                        date_info = json.loads(date_json) if date_json else {}
                    except (json.JSONDecodeError, TypeError):
                        date_info = {}
                    try:
                        attachments = json.loads(attachments_json) if attachments_json else []
                    except (json.JSONDecodeError, TypeError):
                        attachments = []

                    # Build author string from creators
                    author_parts: list[str] = []
                    for creator in creators:
                        fname = (creator.get("firstName") or "").strip()
                        lname = (creator.get("lastName") or "").strip()
                        ctype = creator.get("creatorType", "author")
                        if lname:
                            if ctype == "author":
                                author_parts.append(f"{lname}, {fname}" if fname else lname)
                            else:
                                author_parts.append(f"{lname} ({fname})" if fname else lname)
                        elif fname:
                            author_parts.append(fname)

                    results.append(
                        {
                            "uuid": uuid_val,
                            "type": item_type,
                            "title": title or "",
                            "creators": creators,
                            "author_parts": author_parts,
                            "date": date_info,
                            "abstractNote": abstract_note or "",
                            "url": url or "",
                            "attachments": attachments,
                        }
                    )

        import asyncio

        asyncio.run(_reader())
    except Exception:
        # If aiosqlite is not available or DB is locked, fall back to none
        pass

    return results


def zotero_sqlite_to_dto(items: list[dict[str, Any]]) -> list[AcademicSearchResultDTO]:
    """Convert raw Zotero SQLite items to ``AcademicSearchResultDTO``."""
    dto_results: list[AcademicSearchResultDTO] = []

    for item in items:
        title = item.get("title", "") or ""
        if not title:
            continue

        authors = item.get("author_parts") or []

        date_info = item.get("date", {})
        year_raw = date_info.get("year")
        year = int(year_raw) if year_raw and str(year_raw).isdigit() else None

        doi_raw = item.get("doi")  # may be stored separately; for now we'll keep None
        doi = _normalize_doi(doi_raw) if doi_raw else None

        url = (item.get("url") or "").strip()
        abstract = (item.get("abstractNote") or "").strip()

        # Try to find PDF attachment path
        pdf_path = None
        attachments = item.get("attachments", [])
        for att in attachments:
            # Better BibTeX or Zotero attachments may have a "path" or "location"
            loc = att.get("location", {}) or {}
            att_path = (loc.get("directory") or "") + "/" + (loc.get("fileName") or "")
            if att_path:
                pdf_path = att_path
                break

        dto = AcademicSearchResultDTO(
            paper_id=f"zotero:{item.get('uuid', '')}",
            title=title,
            authors=authors or [],
            year=year,
            doi=doi,
            url=url if url else None,
            abstract=abstract if abstract else None,
            source="zotero",
            open_access_pdf=pdf_path,
            citation_count=None,
        )
        dto_results.append(dto)

    return dto_results


# ---------------------------------------------------------------------------
# Better BibTeX local API client
# ---------------------------------------------------------------------------


class BetterBibTeXLocalAPI:
    """Client for the Better BibTeX local HTTP API (http://localhost:23119/api)."""

    def __init__(self, base_url: str = "http://localhost:23119/api", timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self.timeout)
        return self._http

    async def close(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()
            self._http = None

    async def _get(
        self, endpoint: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        http = await self._get_client()
        try:
            resp = await http.get(
                f"{self.base_url}/{endpoint}",
                params=params,
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                return cast("dict[str, Any]", resp.json())
        except Exception:
            pass
        return None

    async def get_items(
        self, item_types: list[str] | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Fetch items from Better BibTeX local API.

        Args:
            item_types: filter by types (e.g., ["article", "book"]). None means all.
            limit: maximum number of items to return.

        Returns:
            List of item dicts with BibTeX-encoded metadata.
        """
        params: dict[str, Any] = {"limit": limit}
        if item_types:
            params["type"] = ",".join(item_types)
        data = await self._get("items", params=params)
        if not data:
            return []
        # Better BibTeX returns a dict with a "items" key or a list directly
        items = data.get("items", data) if isinstance(data, dict) else data
        return items or []

    async def get_item_bibtex(self, item_key: str) -> str | None:
        """Get the BibTeX entry for a specific item key."""
        http = await self._get_client()
        try:
            resp = await http.get(
                f"{self.base_url}/items/{item_key}",
                params={"format": "bibtex"},
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                return str(resp.text)
        except Exception:
            pass
        return None

    async def search_items(
        self, query: str, item_types: list[str] | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Search items via the local Better BibTeX API."""
        params = {"q": query, "limit": limit}
        if item_types:
            params["type"] = ",".join(item_types)
        data = await self._get("search", params=params)
        if not data:
            return []
        items = data.get("items", data) if isinstance(data, dict) else data
        return items or []


# ---------------------------------------------------------------------------
# Main Connector Class
# ---------------------------------------------------------------------------


class ZoteroRISConnector:
    """High-connector for local Zotero / RIS / BibTeX ingestion.

    Supports three data sources:
    1. Zotero SQLite database (path to ``...``/zotero.sqlite``).
    2. Better BibTeX local API at ``http://localhost:23119/api``.
    3. Standard export files: ``.bib``, ``.ris``, JSON CSL.

    Each source returns a list of ``AcademicSearchResultDTO`` ready for
    aggregator ingestion or direct ChromaDB indexing.
    """

    def __init__(self, sqlite_path: str | Path | None = None, better_api_url: str | None = None):
        self.sqlite_path = Path(sqlite_path) if sqlite_path else None
        self.better_api_url = better_api_url or "http://localhost:23119/api"
        self._better_client: BetterBibTeXLocalAPI | None = None

    async def _get_better_client(self) -> BetterBibTeXLocalAPI:
        if self._better_client is None:
            self._better_client = BetterBibTeXLocalAPI(base_url=self.better_api_url)
        return self._better_client

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def from_sqlite(self) -> list[AcademicSearchResultDTO]:
        """Read all literature items from the local Zotero SQLite database.

        Returns:
            List of ``AcademicSearchResultDTO`` entries.
        """
        if not self.sqlite_path or not self.sqlite_path.exists():
            return []

        items = _read_zotero_sqlite(self.sqlite_path)
        return zotero_sqlite_to_dto(items)

    async def from_better_api(self) -> list[AcademicSearchResultDTO]:
        """Fetch items from the Better BibTeX local API.

        Requires the Better BibTeX connector add-on installed in Zotero and
        the local API server running at the configured ``base_url``.

        Returns:
            List of ``AcademicSearchResultDTO`` entries.
        """
        client = await self._get_better_client()
        items = await client.get_items(limit=500)
        return zotero_sqlite_to_dto(items)  # reuse the same DTO builder

    async def from_bibtex_file(self, filepath: str | Path) -> list[AcademicSearchResultDTO]:
        """Parse a ``.bib`` (BibTeX) file and return DTOs.

        Args:
            filepath: path to a ``.bib`` file.

        Returns:
            List of ``AcademicSearchResultDTO`` entries.
        """
        return parse_bibtex_file(filepath)

    async def from_ris_file(self, filepath: str | Path) -> list[AcademicSearchResultDTO]:
        """Parse a ``.ris`` file and return DTOs.

        Args:
            filepath: path to a ``.ris`` file.

        Returns:
            List of ``AcademicSearchResultDTO`` entries.
        """
        return _parse_ris_file(filepath)

    async def from_csl_json_file(self, filepath: str | Path) -> list[AcademicSearchResultDTO]:
        """Parse a JSON CSL file and return DTOs.

        Args:
            filepath: path to a JSON CSL file.

        Returns:
            List of ``AcademicSearchResultDTO`` entries.
        """
        return _parse_csl_json_file(filepath)

    async def import_literature(self, source: str, **kwargs: Any) -> list[AcademicSearchResultDTO]:
        """Import literature from the given source.

        Args:
            source: One of ``"sqlite"``, ``"better-api"``, ``"bibtex"``, ``"ris"``, ``"csl-json"``.
            **kwargs: Source-specific arguments. For ``"bibtex"``: ``filepath``.
                      For ``"ris"``: ``filepath``. For ``"csl-json"``: ``filepath``.
                      For ``"sqlite"``: no extra args. For ``"better-api"``: no extra args.

        Returns:
            List of ``AcademicSearchResultDTO`` entries.
        """
        source = source.lower()
        if source == "sqlite":
            return await self.from_sqlite()
        if source == "better-api":
            return await self.from_better_api()
        if source == "bibtex":
            filepath = kwargs.get("filepath")
            if not filepath:
                raise ValueError("Se requiere el parámetro 'filepath' para importación BibTeX.")
            return await self.from_bibtex_file(filepath)
        if source == "ris":
            filepath = kwargs.get("filepath")
            if not filepath:
                raise ValueError("Se requiere el parámetro 'filepath' para importación RIS.")
            return await self.from_ris_file(filepath)
        if source == "csl-json":
            filepath = kwargs.get("filepath")
            if not filepath:
                raise ValueError("Se requiere el parámetro 'filepath' para importación JSON CSL.")
            return await self.from_csl_json_file(filepath)

        raise ValueError(
            f"Fuente de importación no reconocida: {source!r}. Use: sqlite, better-api, bibtex, ris, csl-json."
        )

    async def close(self) -> None:
        """Close any owned HTTP clients."""
        if self._better_client:
            await self._better_client.close()
            self._better_client = None
