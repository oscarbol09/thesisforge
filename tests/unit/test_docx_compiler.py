"""Unit tests for APA 7 DOCX Compiler."""

import io
import zipfile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches

from thesisforge.export.docx_compiler import APA7DocxCompiler
from thesisforge.models import (
    AcademicLevel,
    CitationDTO,
    CitationStyle,
    ExportOptionsDTO,
    ProjectPhase,
    ProjectStateDTO,
    SectionDraftDTO,
    SectionStatus,
)


def test_docx_compiler_page_geometry_and_margins():
    """Verify standard 1-inch margins and page setup."""
    compiler = APA7DocxCompiler()
    project = ProjectStateDTO(
        id="proj-exp-01",
        title="Impacto de la IA en Educación",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
    )
    doc = compiler.compile(project)

    for section in doc.sections:
        assert section.top_margin == Inches(1.0)
        assert section.bottom_margin == Inches(1.0)
        assert section.left_margin == Inches(1.0)
        assert section.right_margin == Inches(1.0)


def test_docx_compiler_cover_page_and_metadata():
    """Verify APA 7 Title page rendering and document core properties."""
    compiler = APA7DocxCompiler()
    options = ExportOptionsDTO(
        author_name="Valeria Mendoza",
        institution_name="Universidad Nacional",
        faculty_or_program="Facultad de Ingeniería",
        advisor_name="Dra. Carmen Soto",
        city_and_country="Lima, Perú",
        year=2026,
    )
    project = ProjectStateDTO(
        id="proj-exp-02",
        title="Modelos de Lenguaje en Investigación Académica",
        area_of_study="Ciencias de la Computación",
        academic_level=AcademicLevel.MAESTRIA,
        phase=ProjectPhase.DRAFTING,
    )

    doc = compiler.compile(project, options)

    assert doc.core_properties.title == "Modelos de Lenguaje en Investigación Académica"
    assert doc.core_properties.author == "Valeria Mendoza"
    assert doc.core_properties.subject == "Ciencias de la Computación"

    all_text = [p.text for p in doc.paragraphs]
    assert any("Modelos de Lenguaje en Investigación Académica" in t for t in all_text)
    assert any("Valeria Mendoza" in t for t in all_text)
    assert any("Universidad Nacional" in t for t in all_text)
    assert any("Asesor: Dra. Carmen Soto" in t for t in all_text)
    assert any("Lima, Perú, 2026" in t for t in all_text)


def test_docx_compiler_markdown_elements_and_headings():
    """Verify parsing of headings, paragraphs, lists, and blockquotes."""
    compiler = APA7DocxCompiler()
    project = ProjectStateDTO(
        id="proj-exp-03",
        title="Validación de Tesis",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec_1_1",
                chapter_number=1,
                order_index=1,
                title="Planteamiento del Problema",
                content=(
                    "El problema central radica en la **dispersión metodológica**.\n\n"
                    "## Formulación del Problema\n\n"
                    "¿Cómo influye la fragmentación de fuentes?\n\n"
                    "> La investigación contemporánea demanda rigor sintáctico y trazabilidad probatoria.\n\n"
                    "- Primer factor de riesgo\n"
                    "- Segundo factor de riesgo\n\n"
                    "1. Paso analítico preliminar\n"
                    "2. Paso analítico confirmatorio\n"
                ),
                status=SectionStatus.APPROVED,
            )
        ],
    )

    doc = compiler.compile(project)
    paragraphs = doc.paragraphs

    headings = [p.text for p in paragraphs if p.text]
    assert any("Planteamiento del Problema" in h for h in headings)
    assert any("Formulación del Problema" in h for h in headings)
    assert any("El problema central radica en la dispersión metodológica." in h for h in headings)
    assert any("La investigación contemporánea demanda rigor" in h for h in headings)
    assert any("Primer factor de riesgo" in h for h in headings)
    assert any("Paso analítico preliminar" in h for h in headings)


def test_docx_compiler_table_sanitization_and_borders():
    """Verify table extraction, border configuration, and formula injection sanitization (CWE-1236)."""
    compiler = APA7DocxCompiler()
    project = ProjectStateDTO(
        id="proj-exp-04",
        title="Estudio Cuantitativo",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec_2_1",
                chapter_number=2,
                order_index=1,
                title="Operacionalización de Variables",
                content=(
                    "| Variable | Indicador | Fórmula Peligrosa |\n"
                    "|---|---|---|\n"
                    "| Rendimiento | Promedio | =SUM(A1:A10) |\n"
                    r"| Asistencia | Porcentaje | @cmd\|' /C calc'!A0 |"
                    "\n"
                    "| Control | Constante | +100 |\n"
                ),
                status=SectionStatus.APPROVED,
            )
        ],
    )

    doc = compiler.compile(project)
    assert len(doc.tables) >= 1
    table = doc.tables[0]

    # Verify cells content and sanitization
    # Row 0 (Header)
    assert table.cell(0, 0).text == "Variable"
    assert table.cell(0, 1).text == "Indicador"
    assert table.cell(0, 2).text == "Fórmula Peligrosa"

    # Row 1: =SUM(A1:A10) must be sanitized with prepended apostrophe
    assert table.cell(1, 2).text == "'=SUM(A1:A10)"

    # Row 2: @cmd... must be sanitized with prepended apostrophe
    assert table.cell(2, 2).text == "'@cmd|' /C calc'!A0"

    # Row 3: +100 is a safe numeric literal
    assert table.cell(3, 2).text == "+100"


def test_docx_compiler_references_apa7_format():
    """Verify references section rendering with hanging indent and sorting."""
    compiler = APA7DocxCompiler()
    citations = [
        CitationDTO(
            id="cit-02",
            authors=["Zúñiga, F."],
            year=2024,
            title="Ética en la Investigación Tecnológica",
            journal="Revista de Informática y Sociedad",
            doi="10.1016/j.ris.2024.01",
            apa_formatted="Zúñiga, F. (2024). Ética en la Investigación Tecnológica. Revista de Informática y Sociedad, 12(1), 45-60. https://doi.org/10.1016/j.ris.2024.01",
        ),
        CitationDTO(
            id="cit-01",
            authors=["Alvarado, M.", "Benítez, R."],
            year=2023,
            title="Métodos Cuantitativos Avanzados",
            journal="Editorial Científica",
            doi="10.1000/182",
        ),
    ]

    project = ProjectStateDTO(
        id="proj-exp-05",
        title="Tesis con Referencias",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        validated_citations=citations,
    )

    doc = compiler.compile(project, ExportOptionsDTO(include_references=True))

    paragraphs = doc.paragraphs
    assert any(p.text == "Referencias" for p in paragraphs)

    ref_texts = [p.text for p in paragraphs if "Alvarado" in p.text or "Zúñiga" in p.text]
    assert len(ref_texts) == 2
    assert "Alvarado" in ref_texts[0]
    assert "Zúñiga" in ref_texts[1]


def test_docx_compiler_to_bytes_roundtrip():
    """Verify compilation to in-memory bytes and re-opening with python-docx."""
    compiler = APA7DocxCompiler()
    project = ProjectStateDTO(
        id="proj-exp-06",
        title="Tesis en Memoria",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
    )

    docx_bytes = compiler.compile_to_bytes(project)
    assert isinstance(docx_bytes, bytes)
    assert len(docx_bytes) > 0

    doc = Document(io.BytesIO(docx_bytes))
    assert doc.core_properties.title == "Tesis en Memoria"


def test_docx_compiler_removes_xml_invalid_controls_from_all_text_inputs():
    """DOCX XML must be valid while ordinary whitespace and Unicode survive export."""
    options = ExportOptionsDTO(
        author_name="Ana\x01 María\tLópez",
        institution_name="Universidad\x0b Nacional",
        faculty_or_program="Facultad\x0c de Ciencias",
        advisor_name="Dra.\x00 Núñez",
        include_table_of_contents=False,
    )
    project = ProjectStateDTO(
        id="proj-control-chars",
        title="Ciencia\x02, datos\x7f\x84\x86\x9f\u0085 café",
        area_of_study="Bioinformática\x0c",
        language="es\x07-ES",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec-control-chars",
                chapter_number=1,
                order_index=1,
                title="Resultados\x03 de José\tcon tab\rcontinuación LF\ncontinuados",
                content=(
                    "Texto\x00 válido\tcon tab y salto\r\n"
                    "| Campo | Valor |\n|---|---|\n| Medición | naïve\x0b |\n"
                ),
                status=SectionStatus.APPROVED,
            )
        ],
        validated_citations=[
            CitationDTO(
                id="citation-control-chars",
                authors=["Núñez, A."],
                year=2025,
                title="Estudio\x0e de café",
                apa_formatted="Núñez, A. (2025). Investigación\x1f sobre café.",
            )
        ],
    )

    docx_bytes = APA7DocxCompiler().compile_to_bytes(project, options)
    reopened = Document(io.BytesIO(docx_bytes))

    text = "\n".join(
        [p.text for p in reopened.paragraphs]
        + [cell.text for table in reopened.tables for row in table.rows for cell in row.cells]
    )
    assert "Ciencia, datos\u0085 café" in text
    assert "Resultados de José\tcon tab\ncontinuación LF\ncontinuados" in text
    assert "Texto válido\tcon tab y salto" in text
    assert "naïve" in text
    assert "Universidad Nacional" in text
    assert "Facultad de Ciencias" in text
    assert "Asesor: Dra. Núñez" in text
    assert "Investigación sobre café." in text
    assert reopened.core_properties.author == "Ana María\tLópez"
    assert reopened.core_properties.title == "Ciencia, datos\u0085 café"
    assert reopened.core_properties.subject == "Bioinformática"
    assert reopened.core_properties.language == "es-ES"
    assert (
        APA7DocxCompiler._sanitize_xml_text("A\tB\rC\nD\u0085 café \x7f\x80\x84\x86\x9f 🙂")
        == "A\tB\rC\nD\u0085 café  🙂"
    )

    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as archive:
        xml_parts = [
            archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name.endswith(".xml")
        ]
        for xml in xml_parts:
            assert not any(
                (
                    ord(char) < 0x20
                    and char not in "\t\n\r"
                    or 0x7F <= ord(char) <= 0x84
                    or 0x86 <= ord(char) <= 0x9F
                )
                for char in xml
            )
        assert any("\u0085" in xml for xml in xml_parts)


def test_docx_compiler_table_of_contents():
    """Verify Table of Contents generation with section entries."""
    compiler = APA7DocxCompiler()
    project = ProjectStateDTO(
        id="proj-exp-07",
        title="Tesis con Índice",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec_1",
                chapter_number=1,
                order_index=1,
                title="Introducción General",
                content="Contenido de introducción.",
                status=SectionStatus.APPROVED,
            ),
            SectionDraftDTO(
                section_id="sec_2",
                chapter_number=2,
                order_index=1,
                title="Marco Referencial",
                content="Contenido del marco.",
                status=SectionStatus.APPROVED,
            ),
        ],
        validated_citations=[CitationDTO(title="Estudio Fuente", authors=["Autor A"], year=2024)],
    )

    opts = ExportOptionsDTO(include_table_of_contents=True, include_references=True)
    doc = compiler.compile(project, opts)

    paragraphs = [p.text for p in doc.paragraphs]
    assert any("Tabla de Contenidos" in p for p in paragraphs)
    assert any("Capítulo 1. Introducción General" in p for p in paragraphs)
    assert any("Capítulo 2. Marco Referencial" in p for p in paragraphs)
    assert any("Referencias Bibliográficas" in p for p in paragraphs)


def test_docx_compiler_references_deduplication():
    """Verify identical or duplicated citations (same DOI or author/title/year) are deduplicated."""
    compiler = APA7DocxCompiler()
    citations = [
        CitationDTO(
            id="cit-01",
            authors=["García, M."],
            year=2023,
            title="Inteligencia Artificial y Educación",
            doi="10.1000/12345",
        ),
        CitationDTO(
            id="cit-02",
            authors=["García, M."],
            year=2023,
            title="Inteligencia Artificial y Educación",
            doi="https://doi.org/10.1000/12345",  # Duplicate with DOI URL prefix
        ),
        CitationDTO(
            id="cit-03",
            authors=["García, M."],
            year=2023,
            title="Inteligencia Artificial y Educación",  # Duplicate without DOI
        ),
        CitationDTO(
            id="cit-04",
            authors=["Smith, J."],
            year=2024,
            title="Machine Learning Applications",
            doi="10.1000/67890",
        ),
    ]

    project = ProjectStateDTO(
        id="proj-exp-08",
        title="Tesis con Duplicados",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        validated_citations=citations,
    )

    doc = compiler.compile(project, ExportOptionsDTO(include_references=True))
    ref_paragraphs = [p.text for p in doc.paragraphs if "García" in p.text or "Smith" in p.text]
    # García should only appear once despite 3 duplicate entries, Smith once = 2 total
    assert len(ref_paragraphs) == 2
    assert "García, M. (2023)" in ref_paragraphs[0]
    assert "Smith, J. (2024)" in ref_paragraphs[1]


def _compile_section_content(
    content: str,
    citations: list[CitationDTO] | None = None,
    options: ExportOptionsDTO | None = None,
):
    project = ProjectStateDTO(
        id="proj-docx-regression",
        title="DOCX Regression",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec-docx-regression",
                chapter_number=1,
                order_index=1,
                title="Regression Cases",
                content=content,
                status=SectionStatus.APPROVED,
            )
        ],
        validated_citations=citations or [],
    )
    return APA7DocxCompiler().compile(project, options)


def test_docx_compiler_preserves_ordered_numbers_and_prefix_font():
    options = ExportOptionsDTO(font_name="Arial", font_size_pt=13)
    doc = _compile_section_content(
        "1. First item\n2. Second item\n3. Third item",
        options=options,
    )

    items = [p for p in doc.paragraphs if p.text.endswith("item")]
    assert [p.text for p in items] == [
        "1.  First item",
        "2.  Second item",
        "3.  Third item",
    ]
    assert all(p.runs[0].font.name == "Arial" for p in items)
    assert all(p.runs[0].font.size.pt == 13 for p in items)


def test_docx_compiler_preserves_underscores_outside_markdown_emphasis():
    doc = _compile_section_content(
        "Use mi_variable_test and https://example.org/path_name?source_id=1, "
        "but keep _important_ emphasized."
    )
    paragraph = next(p for p in doc.paragraphs if "mi_variable_test" in p.text)

    assert "mi_variable_test" in paragraph.text
    assert "https://example.org/path_name?source_id=1" in paragraph.text
    assert not any(run.italic and run.text in {"variable", "name?source"} for run in paragraph.runs)
    assert any(run.text == "important" and run.italic for run in paragraph.runs)


def test_docx_compiler_renders_fenced_code_as_a_monospaced_block():
    doc = _compile_section_content(
        "Before code.\n```python\ndef example(value):\n    return value + 1\n```\nAfter code."
    )
    code = next((p for p in doc.paragraphs if "def example" in p.text), None)

    assert code is not None
    assert any(p.text == "Before code." for p in doc.paragraphs)
    assert code.text == "def example(value):\n    return value + 1"
    assert code.paragraph_format.left_indent == Inches(0.5)
    assert all(run.font.name == "Consolas" for run in code.runs)
    assert any(p.text == "After code." for p in doc.paragraphs)


def test_docx_compiler_renders_block_equations_centered_without_delimiters():
    doc = _compile_section_content("Before equation.\n$$\nE = mc^2\nF = ma\n$$\nAfter equation.")
    equation = next((p for p in doc.paragraphs if "E = mc^2" in p.text), None)

    assert equation is not None
    assert any(p.text == "Before equation." for p in doc.paragraphs)
    assert equation.text == "E = mc^2\nF = ma"
    assert equation.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert any(p.text == "After equation." for p in doc.paragraphs)


def test_docx_compiler_sorts_and_formats_fallback_references_by_surname():
    citations = [
        CitationDTO(
            authors=["Ashish Zúñiga"],
            year=2024,
            title="A Study of Z",
            journal="Journal Z",
        ),
        CitationDTO(
            authors=["Zara Vaswani"],
            year=2017,
            title="Attention Is All You Need",
            journal="Journal V",
        ),
    ]
    options = ExportOptionsDTO(include_references=True)
    doc = _compile_section_content("Body text.", citations, options)
    references = [p for p in doc.paragraphs if " (2017)." in p.text or " (2024)." in p.text]

    assert len(references) == 2
    assert references[0].text.startswith("Vaswani, Z. (2017). Attention Is All You Need.")
    assert references[1].text.startswith("Zúñiga, A. (2024). A Study of Z.")
    assert any(run.text == "Journal V" and run.italic for run in references[0].runs)


def _numeric_citation_project(citations: list[CitationDTO]) -> ProjectStateDTO:
    return ProjectStateDTO(
        id="proj-numeric-styles",
        title="Estilos Numéricos",
        academic_level=AcademicLevel.PREGRADO,
        phase=ProjectPhase.DRAFTING,
        sections=[
            SectionDraftDTO(
                section_id="sec-numeric",
                chapter_number=1,
                order_index=1,
                title="Marco Teórico",
                content="Según (Turing, 1950) y luego (Shannon, 1948).",
                status=SectionStatus.APPROVED,
            )
        ],
        validated_citations=citations,
    )


def test_docx_compiler_ieee_renders_indices_and_bibliography() -> None:
    """IEEE output replaces author-year citations with [n] and orders references by use."""
    turing = CitationDTO(
        id="cit-turing",
        title="Computing Machinery",
        authors=["Alan Turing"],
        year=1950,
        journal="Mind",
    )
    shannon = CitationDTO(
        id="cit-shannon",
        title="Mathematical Theory of Communication",
        authors=["Claude Shannon"],
        year=1948,
        journal="Bell System Technical Journal",
    )
    options = ExportOptionsDTO(citation_style=CitationStyle.IEEE, include_references=True)

    doc = APA7DocxCompiler().compile(_numeric_citation_project([shannon, turing]), options)
    texts = [p.text for p in doc.paragraphs]

    assert any("Según [1] y luego [2]." in text for text in texts)
    assert not any("(Turing, 1950)" in text for text in texts)
    references = [p.text for p in doc.paragraphs if p.text.startswith("[")]
    assert len(references) == 2
    assert references[0].startswith('[1] A. Turing, "Computing Machinery,"')
    assert references[1].startswith('[2] C. Shannon, "Mathematical Theory')
    assert "Referencias" in texts


def test_docx_compiler_vancouver_renders_indices_and_bibliography() -> None:
    """Vancouver output replaces author-year citations with (n) and numbers references."""
    turing = CitationDTO(
        id="cit-turing",
        title="Computing Machinery",
        authors=["Alan Turing"],
        year=1950,
        journal="Mind",
    )
    shannon = CitationDTO(
        id="cit-shannon",
        title="Mathematical Theory of Communication",
        authors=["Claude Shannon"],
        year=1948,
        journal="Bell System Technical Journal",
    )
    options = ExportOptionsDTO(citation_style=CitationStyle.VANCOUVER, include_references=True)

    doc = APA7DocxCompiler().compile(_numeric_citation_project([shannon, turing]), options)
    texts = [p.text for p in doc.paragraphs]

    assert any("Según (1) y luego (2)." in text for text in texts)
    assert not any("(Turing, 1950)" in text for text in texts)
    references = [
        p.text for p in doc.paragraphs if p.text.startswith("1.") or p.text.startswith("2.")
    ]
    assert len(references) == 2
    assert references[0].startswith("1. Turing A. Computing Machinery.")
    assert references[1].startswith("2. Shannon C. Mathematical Theory")


def test_docx_compiler_default_apa7_keeps_parenthetical_and_alphabetical_order() -> None:
    """The default style keeps APA 7 author-year citations and alphabetical references."""
    turing = CitationDTO(
        id="cit-turing",
        title="Computing Machinery",
        authors=["Alan Turing"],
        year=1950,
        journal="Mind",
    )
    shannon = CitationDTO(
        id="cit-shannon",
        title="Mathematical Theory of Communication",
        authors=["Claude Shannon"],
        year=1948,
        journal="Bell System Technical Journal",
    )

    doc = APA7DocxCompiler().compile(
        _numeric_citation_project([turing, shannon]),
        ExportOptionsDTO(include_references=True),
    )
    texts = [p.text for p in doc.paragraphs]

    assert any("Según (Turing, 1950) y luego (Shannon, 1948)." in text for text in texts)
    assert next(i for i, t in enumerate(texts) if "Shannon, C." in t) < next(
        i for i, t in enumerate(texts) if "Turing, A." in t
    )
