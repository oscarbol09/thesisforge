"""Unit tests for the modular LaTeX / Overleaf compiler."""

import io
import re
import zipfile

import pytest

from thesisforge.exceptions import ExportError
from thesisforge.export.latex_compiler import LatexCompiler, escape_tex
from thesisforge.models import (
    CitationDTO,
    ExportFormat,
    ExportOptionsDTO,
    ProjectStateDTO,
    SectionDraftDTO,
)


def _project() -> ProjectStateDTO:
    return ProjectStateDTO(
        id="proj-latex-01",
        title="Modelos de Lenguaje y Educación",
        language="es",
        sections=[
            SectionDraftDTO(
                section_id="sec-1",
                chapter_number=1,
                order_index=0,
                title="Introducción",
                content="Texto con **negrita** y *cursiva*.",
            ),
            SectionDraftDTO(
                section_id="sec-2",
                chapter_number=2,
                order_index=0,
                title="Marco Teórico & Estado del Arte",
                content="Segundo capítulo con 50% de avance.",
            ),
        ],
        validated_citations=[
            CitationDTO(
                title="Attention Is All You Need",
                authors=["Ashish Vaswani", "Noam Shazeer"],
                year=2017,
                journal="NeurIPS",
            ),
        ],
    )


def test_compile_returns_valid_zip_with_modular_structure():
    compiler = LatexCompiler()
    options = ExportOptionsDTO(format=ExportFormat.LATEX)

    archive = compiler.compile_to_bytes(_project(), options)

    assert isinstance(archive, bytes)
    assert zipfile.is_zipfile(io.BytesIO(archive))
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert bundle.testzip() is None
        names = bundle.namelist()
        assert "main.tex" in names
        assert "references.bib" in names
        chapters = [
            name for name in names if name.startswith("chapters/") and name.endswith(".tex")
        ]
        assert len(chapters) == 2

        main_tex = bundle.read("main.tex").decode("utf-8")
        inputs = re.findall(r"\\input\{(chapters/[^}]+)\}", main_tex)
        assert len(inputs) == 2
        assert all(chapter_input in names for chapter_input in inputs)


def test_preamble_declares_required_packages_and_bibliography():
    compiler = LatexCompiler()
    options = ExportOptionsDTO(format=ExportFormat.LATEX, author_name="Ana Gómez", year=2026)

    files = compiler.compile(_project(), options)
    main_tex = files["main.tex"]

    assert r"\usepackage[spanish" in main_tex
    assert r"\usepackage{csquotes}" in main_tex
    assert r"\usepackage{amsmath}" in main_tex
    assert r"\usepackage{booktabs}" in main_tex
    assert r"\usepackage[backend=biber" in main_tex
    assert r"\addbibresource{references.bib}" in main_tex
    assert r"\usepackage[hidelinks]{hyperref}" in main_tex
    assert r"\begin{document}" in main_tex
    assert r"\maketitle" in main_tex
    assert r"\tableofcontents" in main_tex
    assert r"\nocite{*}" in main_tex
    assert r"\printbibliography" in main_tex
    assert r"\end{document}" in main_tex
    assert "Ana Gómez" in main_tex
    assert "2026" in main_tex


def test_export_options_can_suppress_cover_toc_and_references():
    compiler = LatexCompiler()
    options = ExportOptionsDTO(
        format=ExportFormat.LATEX,
        include_cover_page=False,
        include_table_of_contents=False,
        include_references=False,
    )

    main_tex = compiler.compile(_project(), options)["main.tex"]

    assert r"\maketitle" not in main_tex
    assert r"\tableofcontents" not in main_tex
    assert r"\printbibliography" not in main_tex


def test_escape_tex_covers_all_reserved_characters():
    raw = r"50% & $100 #1 a_b {c} ^d ~e \f"

    escaped = escape_tex(raw)

    for token in (
        r"\%",
        r"\&",
        r"\$",
        r"\#",
        r"\_",
        r"\{",
        r"\}",
        r"\textasciicircum{}",
        r"\textasciitilde{}",
        r"\textbackslash{}",
    ):
        assert token in escaped
    assert escape_tex(None) == ""


def test_markdown_conversion_handles_inline_styles_lists_tables_and_equations():
    content = (
        "El **modelo** propuesto usa *atención*.\n\n"
        "- Primera limitación\n"
        "- Segunda limitación\n\n"
        "1. Recopilar datos\n"
        "2. Entrenar modelo\n\n"
        "| Métrica | Valor |\n"
        "| --- | --- |\n"
        "| Precisión | 95% |\n\n"
        "$$E = mc^2$$\n"
    )

    latex = LatexCompiler.markdown_to_latex(content)

    assert r"\textbf{modelo}" in latex
    assert r"\emph{atención}" in latex
    assert r"\begin{itemize}" in latex
    assert r"\item Primera limitación" in latex
    assert r"\begin{enumerate}" in latex
    assert r"\item Recopilar datos" in latex
    assert r"\begin{table}[htbp]" in latex
    assert r"\begin{tabular}{ll}" in latex
    assert r"\toprule" in latex
    assert r"\midrule" in latex
    assert r"\bottomrule" in latex
    assert "95\\%" in latex
    assert r"\begin{equation}" in latex
    assert "E = mc^2" in latex
    assert r"\end{equation}" in latex


def test_bibliography_uses_stable_author_year_keys():
    compiler = LatexCompiler()
    project = _project()

    first = compiler.compile(project)["references.bib"]
    second = compiler.compile(project)["references.bib"]

    assert first == second
    assert re.search(r"@\w+\{vaswani2017,", first)
    assert "Attention Is All You Need" in first

    collision_project = _project()
    collision_project.validated_citations.append(
        CitationDTO(
            title="A Second Paper from the Same Author",
            authors=["Vaswani, A."],
            year=2017,
            journal="ICLR",
        )
    )
    collided = compiler.compile(collision_project)["references.bib"]
    assert re.search(r"@\w+\{vaswani2017a,", collided)


def test_chapter_filenames_are_slugified_and_path_safe():
    project = _project()
    project.sections[0].title = "../../etc/passwd & más"

    files = LatexCompiler().compile(project)

    chapter_names = [name for name in files if name.startswith("chapters/")]
    assert len(chapter_names) == 2
    for name in chapter_names:
        assert ".." not in name
        assert "/" not in name.removeprefix("chapters/")
        assert re.fullmatch(r"chapters/\d{2}_[a-z0-9_]+\.tex", name)


def test_compile_to_bytes_wraps_unexpected_errors(monkeypatch: pytest.MonkeyPatch):
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk unavailable")

    monkeypatch.setattr("thesisforge.export.latex_compiler.zipfile.ZipFile", fail)

    with pytest.raises(ExportError, match="LaTeX"):
        LatexCompiler().compile_to_bytes(_project())
