"""Local-First Project Portability: .thesisforge bundle export and import manager."""

import asyncio
import hashlib
import hmac
import io
import json
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from thesisforge import __version__
from thesisforge.core.logging import get_logger
from thesisforge.core.time import utc_now
from thesisforge.exceptions import ExportError, ProjectNotFoundError
from thesisforge.models import ProjectStateDTO
from thesisforge.repository.project_repository import ProjectRepository

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from thesisforge.repository.database import DatabaseManager

logger = get_logger(__name__)

MAX_ENTRY_BYTES = 15 * 1024 * 1024
MAX_TOTAL_BYTES = 30 * 1024 * 1024

MANIFEST_FILENAME = "manifest.json"
PROJECT_FILENAME = "project.json"
CHUNKS_FILENAME = "document_chunks.json"
INDEX_STATUS_FILENAME = "document_index_status.json"


class ProjectBundleManifest(BaseModel):
    """Integrity manifest for a .thesisforge portable research archive."""

    model_config = ConfigDict(extra="ignore")

    format_version: str = "1.0.0"
    app_version: str = __version__
    project_id: str
    title: str
    academic_level: str
    phase: str
    created_at: datetime = Field(default_factory=utc_now)
    project_sha256: str
    section_count: int = 0
    citation_count: int = 0
    chunk_count: int = 0
    index_status_count: int = 0
    chunks_sha256: str | None = None
    index_status_sha256: str | None = None
    signature_hmac_sha256: str | None = None


class _BundleChunkRow(BaseModel):
    """One document_chunks row serialized inside a bundle."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=300)
    project_id: str = Field(min_length=1, max_length=100)
    document_id: str = Field(min_length=1, max_length=100)
    chunk_index: int = Field(ge=0)
    page_number: int = Field(ge=1)
    section_name: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1)
    metadata_json: str = Field(min_length=2)
    created_at: str = Field(min_length=1)

    @field_validator("metadata_json")
    @classmethod
    def _validate_metadata_json(cls, value: str) -> str:
        try:
            metadata = json.loads(value)
        except json.JSONDecodeError as err:
            raise ValueError("metadata_json no contiene JSON válido.") from err
        if not isinstance(metadata, dict):
            raise ValueError("metadata_json debe codificar un objeto JSON.")
        return value


class _BundleIndexStatusRow(BaseModel):
    """One document_index_status row serialized inside a bundle."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(min_length=1, max_length=100)
    project_id: str = Field(min_length=1, max_length=100)
    status: Literal["pending", "indexed", "failed"]
    chunk_count: int = Field(ge=0)
    title: str = Field(default="", max_length=500)
    doi: str | None = Field(default=None, max_length=100)
    category: str = Field(default="general", max_length=100)
    error_msg: str | None = Field(default=None, max_length=4000)
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)


class VectorIndexRebuilder(Protocol):
    """Minimal contract for rebuilding a project's vector index from SQLite."""

    async def rebuild_chroma_from_sqlite(
        self, project_id: str, *, purge_existing: bool = False
    ) -> int: ...


@dataclass(frozen=True)
class _BundlePayload:
    project: ProjectStateDTO
    chunks: tuple[dict[str, Any], ...]
    index_statuses: tuple[dict[str, Any], ...]
    includes_document_state: bool


class ProjectBundleService:
    """Service managing atomic serialization, SHA-256 integrity checksumming, and restoration of .thesisforge archives."""

    def __init__(
        self,
        project_repo: ProjectRepository,
        vector_index: VectorIndexRebuilder | None = None,
    ) -> None:
        self.repo = project_repo
        self.db: DatabaseManager = project_repo.db
        self.vector_index = vector_index

    async def export_bundle_bytes(
        self,
        project_id: str,
        signing_key: bytes | str | None = None,
    ) -> bytes:
        """Export project into an in-memory .thesisforge ZIP archive."""
        project = await self.repo.get_project(project_id)
        if not project:
            raise ProjectNotFoundError(f"El proyecto '{project_id}' no existe.")

        chunks, index_statuses = await self._read_document_state(project_id)
        # zipfile compression, JSON encoding and python-docx-free hashing are CPU/IO
        # bound; keep them out of the FastAPI event loop.
        return await asyncio.to_thread(
            self._build_bundle_bytes, project, chunks, index_statuses, signing_key
        )

    async def export_bundle_file(
        self,
        project_id: str,
        output_path: str | Path,
        signing_key: bytes | str | None = None,
    ) -> Path:
        """Export project bundle directly to a local disk file."""
        bundle_bytes = await self.export_bundle_bytes(project_id, signing_key=signing_key)
        return await asyncio.to_thread(
            self._write_bundle_bytes, Path(output_path), project_id, bundle_bytes
        )

    async def import_bundle_bytes(
        self,
        bundle_bytes: bytes,
        new_project_id: str | None = None,
        verification_key: bytes | str | None = None,
        overwrite: bool = False,
    ) -> ProjectStateDTO:
        """Validate integrity and restore a ProjectStateDTO from a .thesisforge archive.

        When ``overwrite`` is True an existing project with the same ID is replaced even
        if its stored optimistic-lock version is newer than the version in the bundle.
        The repository still scopes every write to the current owner.
        """
        if not bundle_bytes:
            raise ExportError("El archivo .thesisforge está vacío o no es un archivo ZIP válido.")

        try:
            payload = await asyncio.to_thread(
                self._parse_bundle_bytes, bundle_bytes, verification_key
            )
            project = payload.project
            source_project_id = project.id
            if new_project_id:
                project.id = new_project_id

            try:
                await self.repo.get_project(project.id)
            except ProjectNotFoundError:
                await self.repo.create_project(project)
            else:
                if overwrite:
                    await self.repo.overwrite_project(project)
                else:
                    await self.repo.update_project(project)

            if payload.includes_document_state:
                chunks, index_statuses = self._remap_document_state(
                    payload.chunks,
                    payload.index_statuses,
                    source_project_id=source_project_id,
                    target_project_id=project.id,
                )
                await self._restore_document_state(project.id, chunks, index_statuses)
                await self._rebuild_vectors(project.id)

            logger.info(
                "Imported .thesisforge project bundle successfully.",
                extra={"project_id": project.id, "title": project.title},
            )
            return project
        except ExportError:
            raise
        except Exception as err:
            raise ExportError(f"Error procesando el paquete de proyecto: {err}") from err

    async def import_bundle_file(
        self,
        file_path: str | Path,
        new_project_id: str | None = None,
        verification_key: bytes | str | None = None,
        overwrite: bool = False,
    ) -> ProjectStateDTO:
        """Import a project bundle from a local file system path."""
        path = Path(file_path)
        if not await asyncio.to_thread(path.is_file):
            raise ExportError(f"El archivo '{file_path}' no existe.")
        bundle_bytes = await asyncio.to_thread(path.read_bytes)
        return await self.import_bundle_bytes(
            bundle_bytes,
            new_project_id=new_project_id,
            verification_key=verification_key,
            overwrite=overwrite,
        )

    # ------------------------------------------------------------------
    # Synchronous bundle serialization (runs inside asyncio.to_thread)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_bundle_bytes(
        project: ProjectStateDTO,
        chunks: Sequence[Mapping[str, Any]],
        index_statuses: Sequence[Mapping[str, Any]],
        signing_key: bytes | str | None,
    ) -> bytes:
        project_json_str = project.model_dump_json(indent=2)
        project_bytes = project_json_str.encode("utf-8")
        project_sha256 = hashlib.sha256(project_bytes).hexdigest()

        chunks_bytes = json.dumps(
            [dict(row) for row in chunks], ensure_ascii=False, indent=2
        ).encode("utf-8")
        index_statuses_bytes = json.dumps(
            [dict(row) for row in index_statuses], ensure_ascii=False, indent=2
        ).encode("utf-8")

        sig: str | None = None
        if signing_key:
            raw_key = signing_key.encode("utf-8") if isinstance(signing_key, str) else signing_key
            sig = hmac.new(raw_key, project_bytes, hashlib.sha256).hexdigest()

        manifest = ProjectBundleManifest(
            project_id=project.id,
            title=project.title or "Proyecto de Tesis",
            academic_level=project.academic_level.value,
            phase=project.phase.value,
            project_sha256=project_sha256,
            section_count=len(project.sections),
            citation_count=len(project.validated_citations),
            chunk_count=len(chunks),
            index_status_count=len(index_statuses),
            chunks_sha256=hashlib.sha256(chunks_bytes).hexdigest(),
            index_status_sha256=hashlib.sha256(index_statuses_bytes).hexdigest(),
            signature_hmac_sha256=sig,
        )

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(MANIFEST_FILENAME, manifest.model_dump_json(indent=2))
            zf.writestr(PROJECT_FILENAME, project_json_str)
            for section in project.sections:
                clean_sec_name = f"{section.chapter_number:02d}_{section.section_id}.md"
                zf.writestr(f"sections/{clean_sec_name}", section.content or "")

            cits_data = [c.model_dump(mode="json") for c in project.validated_citations]
            zf.writestr("citations.json", json.dumps(cits_data, indent=2, ensure_ascii=False))
            zf.writestr(CHUNKS_FILENAME, chunks_bytes)
            zf.writestr(INDEX_STATUS_FILENAME, index_statuses_bytes)

        logger.info(
            "Exported .thesisforge project bundle.",
            extra={
                "project_id": project.id,
                "size_bytes": buffer.tell(),
                "signed": bool(sig),
                "chunk_count": len(chunks),
            },
        )
        return buffer.getvalue()

    @staticmethod
    def _write_bundle_bytes(target: Path, project_id: str, content: bytes) -> Path:
        if target.is_dir():
            target = target / f"{project_id}.thesisforge"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    # ------------------------------------------------------------------
    # Synchronous bundle parsing and validation (runs inside asyncio.to_thread)
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_bundle_bytes(
        bundle_bytes: bytes,
        verification_key: bytes | str | None,
    ) -> _BundlePayload:
        try:
            with zipfile.ZipFile(io.BytesIO(bundle_bytes), mode="r") as zf:
                return ProjectBundleService._parse_archive(zf, verification_key)
        except zipfile.BadZipFile as err:
            raise ExportError("El archivo no tiene un formato ZIP válido.") from err

    @staticmethod
    def _parse_archive(
        zf: zipfile.ZipFile,
        verification_key: bytes | str | None,
    ) -> _BundlePayload:
        infolist = zf.infolist()
        if len(infolist) > 100:
            raise ExportError(f"El paquete contiene demasiados archivos ({len(infolist)} > 100).")

        total_uncompressed = 0
        for info in infolist:
            # Prevent Zip-Slip directory traversal
            if ".." in info.filename or info.filename.startswith(("/", "\\")):
                raise ExportError("Ruta de archivo no permitida en el paquete ZIP.")
            # Prevent Zip-Bomb memory exhaustion
            if info.file_size > MAX_ENTRY_BYTES:
                raise ExportError(
                    f"El archivo '{info.filename}' excede el límite de 15 MB descomprimidos."
                )
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_TOTAL_BYTES:
                raise ExportError(
                    "El tamaño total descomprimido del paquete excede el límite de 30 MB."
                )

        # Headers are attacker-controlled: enforce the limits on the bytes actually
        # decompressed, reading in bounded steps (CWE-409).
        remaining = MAX_TOTAL_BYTES

        def read_entry(name: str) -> bytes:
            nonlocal remaining
            limit = min(MAX_ENTRY_BYTES, remaining)
            chunks: list[bytes] = []
            size = 0
            with zf.open(name) as fh:
                while chunk := fh.read(64 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ExportError(
                            f"El archivo '{name}' excede el límite de descompresión del paquete."
                        )
                    chunks.append(chunk)
            remaining -= size
            return b"".join(chunks)

        file_list = zf.namelist()
        if MANIFEST_FILENAME not in file_list or PROJECT_FILENAME not in file_list:
            raise ExportError(
                "El archivo no es un paquete .thesisforge válido (faltan manifest.json o project.json)."
            )

        manifest_raw = read_entry(MANIFEST_FILENAME).decode("utf-8")
        manifest = ProjectBundleManifest.model_validate_json(manifest_raw)

        if not manifest.format_version.startswith("1."):
            raise ExportError(
                f"Versión de formato no soportada en el paquete .thesisforge: '{manifest.format_version}'."
            )

        project_raw_bytes = read_entry(PROJECT_FILENAME)
        calculated_sha256 = hashlib.sha256(project_raw_bytes).hexdigest()

        if calculated_sha256 != manifest.project_sha256:
            raise ExportError(
                "Fallo de integridad: El checksum SHA-256 no coincide con el manifiesto "
                "(posible corrupción de archivo o manipulación no autorizada)."
            )

        # Cryptographic HMAC-SHA256 Authenticity Verification (TF-EXPORT-001-R1)
        if verification_key is not None:
            if not manifest.signature_hmac_sha256:
                raise ExportError(
                    "Fallo de autenticidad: El paquete no incluye una firma digital HMAC-SHA256 "
                    "pero se requirió validación criptográfica."
                )
            raw_vkey = (
                verification_key.encode("utf-8")
                if isinstance(verification_key, str)
                else verification_key
            )
            expected_signature = hmac.new(
                raw_vkey,
                project_raw_bytes,
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(expected_signature, manifest.signature_hmac_sha256):
                raise ExportError(
                    "Fallo de autenticidad: La firma digital HMAC-SHA256 del paquete es inválida "
                    "(clave de verificación incorrecta o contenido manipulado)."
                )

        project_dict = json.loads(project_raw_bytes.decode("utf-8"))
        project = ProjectStateDTO.model_validate(project_dict)

        # Validate structural coherence between manifest and project payload (TF-EXPORT-001)
        if manifest.project_id != project.id:
            raise ExportError(
                f"Incoherencia estructural en el paquete .thesisforge: "
                f"El manifiesto declara project_id '{manifest.project_id}' "
                f"pero project.json tiene '{project.id}'."
            )
        if manifest.title != (project.title or "Proyecto de Tesis"):
            raise ExportError(
                f"Incoherencia estructural en el paquete .thesisforge: "
                f"El manifiesto declara título '{manifest.title}' "
                f"pero project.json tiene '{project.title}'."
            )
        if manifest.academic_level != project.academic_level.value:
            raise ExportError(
                f"Incoherencia estructural en el paquete .thesisforge: "
                f"El manifiesto declara nivel académico '{manifest.academic_level}' "
                f"pero project.json tiene '{project.academic_level.value}'."
            )
        if manifest.phase != project.phase.value:
            raise ExportError(
                f"Incoherencia estructural en el paquete .thesisforge: "
                f"El manifiesto declara fase '{manifest.phase}' "
                f"pero project.json tiene '{project.phase.value}'."
            )
        if manifest.section_count != len(project.sections):
            raise ExportError(
                f"Incoherencia estructural en el paquete .thesisforge: "
                f"El manifiesto declara {manifest.section_count} secciones "
                f"pero project.json contiene {len(project.sections)}."
            )
        if manifest.citation_count != len(project.validated_citations):
            raise ExportError(
                f"Incoherencia estructural en el paquete .thesisforge: "
                f"El manifiesto declara {manifest.citation_count} citas "
                f"pero project.json contiene {len(project.validated_citations)}."
            )

        # Validate section file content consistency with canonical project.json
        for section in project.sections:
            sec_filename = f"sections/{section.chapter_number:02d}_{section.section_id}.md"
            if sec_filename in file_list:
                sec_raw = read_entry(sec_filename).decode("utf-8")
                if sec_raw != (section.content or ""):
                    raise ExportError(
                        f"Incoherencia de contenido en sección: '{sec_filename}' "
                        f"no coincide con el contenido canónico de project.json."
                    )

        chunks: tuple[dict[str, Any], ...] = ()
        index_statuses: tuple[dict[str, Any], ...] = ()
        includes_document_state = CHUNKS_FILENAME in file_list
        if includes_document_state:
            if INDEX_STATUS_FILENAME not in file_list:
                raise ExportError(
                    "El paquete .thesisforge incluye document_chunks.json pero le falta "
                    "document_index_status.json."
                )
            if not manifest.chunks_sha256 or not manifest.index_status_sha256:
                raise ExportError(
                    "El manifiesto no incluye los checksums SHA-256 del estado RAG "
                    "(document_chunks.json / document_index_status.json)."
                )

            chunks_raw = read_entry(CHUNKS_FILENAME)
            index_statuses_raw = read_entry(INDEX_STATUS_FILENAME)
            if hashlib.sha256(chunks_raw).hexdigest() != manifest.chunks_sha256:
                raise ExportError(
                    "Fallo de integridad: El checksum SHA-256 de 'document_chunks.json' "
                    "no coincide con el manifiesto."
                )
            if hashlib.sha256(index_statuses_raw).hexdigest() != manifest.index_status_sha256:
                raise ExportError(
                    "Fallo de integridad: El checksum SHA-256 de 'document_index_status.json' "
                    "no coincide con el manifiesto."
                )

            chunks = ProjectBundleService._parse_rows(
                chunks_raw, _BundleChunkRow, CHUNKS_FILENAME
            )
            index_statuses = ProjectBundleService._parse_rows(
                index_statuses_raw, _BundleIndexStatusRow, INDEX_STATUS_FILENAME
            )
            if len(chunks) != manifest.chunk_count:
                raise ExportError(
                    f"Incoherencia estructural en el paquete .thesisforge: "
                    f"El manifiesto declara {manifest.chunk_count} fragmentos "
                    f"pero document_chunks.json contiene {len(chunks)}."
                )
            if len(index_statuses) != manifest.index_status_count:
                raise ExportError(
                    f"Incoherencia estructural en el paquete .thesisforge: "
                    f"El manifiesto declara {manifest.index_status_count} estados de índice "
                    f"pero document_index_status.json contiene {len(index_statuses)}."
                )
            for chunk in chunks:
                if chunk["project_id"] != project.id:
                    raise ExportError(
                        "Incoherencia estructural en el paquete .thesisforge: "
                        "document_chunks.json contiene fragmentos de otro proyecto."
                    )
            for index_status in index_statuses:
                if index_status["project_id"] != project.id:
                    raise ExportError(
                        "Incoherencia estructural en el paquete .thesisforge: "
                        "document_index_status.json contiene estados de otro proyecto."
                    )
        elif INDEX_STATUS_FILENAME in file_list:
            raise ExportError(
                "El paquete .thesisforge incluye document_index_status.json pero le falta "
                "document_chunks.json."
            )
        elif manifest.chunk_count or manifest.index_status_count:
            raise ExportError(
                "El manifiesto declara estado RAG pero el paquete no incluye "
                "document_chunks.json ni document_index_status.json."
            )

        return _BundlePayload(
            project=project,
            chunks=chunks,
            index_statuses=index_statuses,
            includes_document_state=includes_document_state,
        )

    @staticmethod
    def _parse_rows(
        raw: bytes,
        model_type: type[BaseModel],
        filename: str,
    ) -> tuple[dict[str, Any], ...]:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise ExportError(f"El archivo '{filename}' no contiene JSON válido.") from err
        if not isinstance(data, list):
            raise ExportError(f"El archivo '{filename}' debe contener una lista JSON.")
        try:
            return tuple(model_type.model_validate(item).model_dump() for item in data)
        except ValidationError as err:
            raise ExportError(
                f"El archivo '{filename}' contiene registros con un formato inválido: {err}"
            ) from err

    # ------------------------------------------------------------------
    # Async SQLite persistence and vector index synchronization
    # ------------------------------------------------------------------

    async def _read_document_state(
        self, project_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        async with self.db.get_connection() as conn:
            chunk_cursor = await conn.execute(
                """
                SELECT id, project_id, document_id, chunk_index, page_number,
                       section_name, text, metadata_json, created_at
                FROM document_chunks
                WHERE project_id = ?
                ORDER BY document_id, chunk_index
                """,
                (project_id,),
            )
            chunks = [dict(row) for row in await chunk_cursor.fetchall()]

            status_cursor = await conn.execute(
                """
                SELECT document_id, project_id, status, chunk_count, title, doi,
                       category, error_msg, created_at, updated_at
                FROM document_index_status
                WHERE project_id = ?
                ORDER BY created_at, document_id
                """,
                (project_id,),
            )
            index_statuses = [dict(row) for row in await status_cursor.fetchall()]
        return chunks, index_statuses

    @staticmethod
    def _remap_document_state(
        chunks: Sequence[Mapping[str, Any]],
        index_statuses: Sequence[Mapping[str, Any]],
        source_project_id: str,
        target_project_id: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if source_project_id == target_project_id:
            return [dict(row) for row in chunks], [dict(row) for row in index_statuses]

        remapped_chunks: list[dict[str, Any]] = []
        for row in chunks:
            remapped = dict(row)
            remapped["project_id"] = target_project_id
            # Chunk IDs embed the source project ID, so a clone under a new ID needs
            # deterministic new keys to avoid collisions across repeated restores.
            remapped["id"] = uuid.uuid5(
                uuid.NAMESPACE_URL, f"thesisforge:{target_project_id}:{row['id']}"
            ).hex
            remapped_chunks.append(remapped)

        remapped_statuses: list[dict[str, Any]] = []
        for status in index_statuses:
            remapped_status = dict(status)
            remapped_status["project_id"] = target_project_id
            remapped_statuses.append(remapped_status)
        return remapped_chunks, remapped_statuses

    async def _restore_document_state(
        self,
        project_id: str,
        chunks: Sequence[Mapping[str, Any]],
        index_statuses: Sequence[Mapping[str, Any]],
    ) -> None:
        async with self.db.get_connection() as conn:
            await conn.execute(
                "DELETE FROM document_chunks WHERE project_id = ?",
                (project_id,),
            )
            await conn.execute(
                "DELETE FROM document_index_status WHERE project_id = ?",
                (project_id,),
            )
            for chunk in chunks:
                await conn.execute(
                    """
                    INSERT INTO document_chunks
                        (id, project_id, document_id, chunk_index, page_number,
                         section_name, text, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk["id"],
                        chunk["project_id"],
                        chunk["document_id"],
                        chunk["chunk_index"],
                        chunk["page_number"],
                        chunk["section_name"],
                        chunk["text"],
                        chunk["metadata_json"],
                        chunk["created_at"],
                    ),
                )
            for index_status in index_statuses:
                await conn.execute(
                    """
                    INSERT INTO document_index_status
                        (document_id, project_id, status, chunk_count, title, doi,
                         category, error_msg, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        index_status["document_id"],
                        index_status["project_id"],
                        index_status["status"],
                        index_status["chunk_count"],
                        index_status["title"],
                        index_status["doi"],
                        index_status["category"],
                        index_status["error_msg"],
                        index_status["created_at"],
                        index_status["updated_at"],
                    ),
                )
            await conn.commit()

    async def _rebuild_vectors(self, project_id: str) -> None:
        if self.vector_index is None:
            logger.warning(
                "RAG state restored without vector reindexing: no vector index configured.",
                extra={"project_id": project_id},
            )
            return
        await self.vector_index.rebuild_chroma_from_sqlite(project_id, purge_existing=True)
