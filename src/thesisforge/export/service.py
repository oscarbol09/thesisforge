"""Export service coordinating document compilation for thesis projects."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from thesisforge.exceptions import ConfigurationError, ExportError, ProjectNotFoundError
from thesisforge.export.bibtex_exporter import BibTeXExporter
from thesisforge.export.docx_compiler import APA7DocxCompiler
from thesisforge.export.latex_compiler import LatexCompiler
from thesisforge.models import ExportFormat, ExportOptionsDTO, ProjectStateDTO
from thesisforge.repository.project_repository import ProjectRepository

if TYPE_CHECKING:
    from thesisforge.repository.database import DatabaseManager


class ExportService:
    """Service responsible for compiling projects into distributable academic documents."""

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        project_repo: ProjectRepository | None = None,
        compiler: APA7DocxCompiler | None = None,
        bibtex_exporter: BibTeXExporter | None = None,
        latex_compiler: LatexCompiler | None = None,
        owner_id: str = "local",
    ) -> None:
        self.db = db_manager
        self.project_repo = project_repo or (
            ProjectRepository(db_manager, owner_id) if db_manager else None
        )
        self.compiler = compiler or APA7DocxCompiler()
        self.bibtex_exporter = bibtex_exporter or BibTeXExporter()
        self.latex_compiler = latex_compiler or LatexCompiler()

    async def compile_project_docx(
        self,
        project_id: str,
        options: ExportOptionsDTO | None = None,
    ) -> bytes:
        """Fetch project from repository and compile to DOCX bytes."""
        if not self.project_repo:
            raise ConfigurationError("ProjectRepository no está inicializado en ExportService.")

        project = await self.project_repo.get_project(project_id)
        if not project:
            raise ProjectNotFoundError(
                f"Proyecto con ID '{project_id}' no encontrado para exportación."
            )

        # python-docx performs CPU-heavy XML generation; keep the event loop responsive.
        return await asyncio.to_thread(self.compile_project_state_docx, project, options)

    def compile_project_state_docx(
        self,
        project: ProjectStateDTO,
        options: ExportOptionsDTO | None = None,
    ) -> bytes:
        """Compile a ProjectStateDTO instance directly into APA 7 DOCX bytes."""
        opts = options or ExportOptionsDTO()
        if opts.format != ExportFormat.DOCX:
            raise ExportError(
                f"Formato de exportación no soportado por este compilador: {opts.format}"
            )

        return self.compiler.compile_to_bytes(project, opts)

    async def compile_project_latex(
        self,
        project_id: str,
        options: ExportOptionsDTO | None = None,
    ) -> bytes:
        """Fetch project from repository and compile to a LaTeX source ZIP."""
        if not self.project_repo:
            raise ConfigurationError("ProjectRepository no está inicializado en ExportService.")

        project = await self.project_repo.get_project(project_id)
        if not project:
            raise ProjectNotFoundError(
                f"Proyecto con ID '{project_id}' no encontrado para exportación LaTeX."
            )

        # ZIP compression and markdown conversion are CPU-bound; keep the event loop free.
        return await asyncio.to_thread(self.compile_project_state_latex, project, options)

    def compile_project_state_latex(
        self,
        project: ProjectStateDTO,
        options: ExportOptionsDTO | None = None,
    ) -> bytes:
        """Compile a ProjectStateDTO instance into Overleaf-ready ZIP bytes."""
        opts = options or ExportOptionsDTO()
        if opts.format != ExportFormat.LATEX:
            raise ExportError(
                f"Formato de exportación no soportado por este compilador: {opts.format}"
            )

        return self.latex_compiler.compile_to_bytes(project, opts)

    async def save_project_docx(
        self,
        project_id: str,
        output_path: str | Path,
        options: ExportOptionsDTO | None = None,
    ) -> Path:
        """Compile and save thesis document to a local filesystem destination."""
        target_path = Path(output_path)
        docx_bytes = await self.compile_project_docx(project_id, options)
        await asyncio.to_thread(self._write_bytes, target_path, docx_bytes)
        return target_path

    async def compile_project_bibtex(self, project_id: str) -> str:
        """Fetch project from repository and compile validated citations into BibTeX (.bib) format."""
        if not self.project_repo:
            raise ConfigurationError("ProjectRepository no está inicializado en ExportService.")

        project = await self.project_repo.get_project(project_id)
        if not project:
            raise ProjectNotFoundError(
                f"Proyecto con ID '{project_id}' no encontrado para exportación BibTeX."
            )

        return self.compile_project_state_bibtex(project)

    def compile_project_state_bibtex(self, project: ProjectStateDTO) -> str:
        """Compile a ProjectStateDTO instance into a standardized BibTeX (.bib) string."""
        return self.bibtex_exporter.export_project_bibliography(project)

    async def save_project_bibtex(
        self,
        project_id: str,
        output_path: str | Path,
    ) -> Path:
        """Compile and save BibTeX bibliography to a local destination file."""
        target_path = Path(output_path)
        bib_text = await self.compile_project_bibtex(project_id)
        await asyncio.to_thread(self._write_text, target_path, bib_text)
        return target_path

    @staticmethod
    def _write_bytes(target: Path, content: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    @staticmethod
    def _write_text(target: Path, content: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
