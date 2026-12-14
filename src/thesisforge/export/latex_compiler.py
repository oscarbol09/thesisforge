"""Modular LaTeX compiler producing Overleaf-ready ZIP archives."""

from __future__ import annotations

import io
import re
import zipfile

from thesisforge.exceptions import ExportError
from thesisforge.export.bibtex_exporter import (
    determine_entry_type,
    escape_latex,
    extract_first_author_lastname,
    format_authors_bibtex,
    slugify_ascii,
)
from thesisforge.models import CitationDTO, ExportOptionsDTO, ProjectStateDTO, SectionDraftDTO

# TeX reserves these characters outside math mode; braces and backslashes are
# escaped as well so user drafts cannot inject commands into generated .tex files.
TEX_ESCAPES: dict[str, str] = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}

INLINE_MARKDOWN = re.compile(
    r"(\*\*\*[^*\n]+\*\*\*|\*\*[^*\n]+\*\*|\*[^*\n]+\*|"
    r"___[^_\n]+___|__[^_\n]+__|`[^`\n]+`)"
)

HEADING_COMMANDS = ("subsection", "subsubsection", "paragraph", "subparagraph")


def escape_tex(text: str | None) -> str:
    """Escape reserved TeX characters in plain text."""
    if not text:
        return ""
    return "".join(TEX_ESCAPES.get(char, char) for char in text)


def _unique_citekey(author: str, year: int | None, used: set[str]) -> str:
    """Build a stable AuthorYear key and disambiguate collisions with a letter suffix."""
    base = f"{author}{year if year is not None else 'nodate'}"
    if base not in used:
        used.add(base)
        return base

    index = 0
    while True:
        suffix = ""
        remainder = index
        while True:
            suffix = chr(ord("a") + remainder % 26) + suffix
            remainder = remainder // 26 - 1
            if remainder < 0:
                break
        candidate = f"{base}{suffix}"
        if candidate not in used:
            used.add(candidate)
            return candidate
        index += 1


def _heading_command(level: int) -> str:
    """Map markdown heading depth to a command appropriate inside a chapter file."""
    return HEADING_COMMANDS[min(level, len(HEADING_COMMANDS)) - 1]


class LatexCompiler:
    """Compile thesis projects into a modular LaTeX source tree for Overleaf."""

    def compile(
        self,
        project: ProjectStateDTO,
        options: ExportOptionsDTO | None = None,
    ) -> dict[str, str]:
        """Return the generated source files keyed by their relative ZIP paths."""
        opts = options or ExportOptionsDTO()
        sections = sorted(
            project.sections,
            key=lambda section: (section.chapter_number, section.order_index),
        )

        files: dict[str, str] = {}
        chapter_paths: list[str] = []
        for index, section in enumerate(sections, start=1):
            path = f"chapters/{index:02d}_{self._slug(section.title)}.tex"
            files[path] = self._render_chapter(section)
            chapter_paths.append(path)

        files["main.tex"] = self._render_main(project, opts, chapter_paths)
        files["references.bib"] = self._render_bibliography(project.validated_citations)
        return files

    def compile_to_bytes(
        self,
        project: ProjectStateDTO,
        options: ExportOptionsDTO | None = None,
    ) -> bytes:
        """Compile the project and return a UTF-8 LaTeX source bundle as ZIP bytes."""
        try:
            files = self.compile(project, options)
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, content in files.items():
                    archive.writestr(name, content.encode("utf-8"))
            return buffer.getvalue()
        except ExportError:
            raise
        except Exception as exc:
            raise ExportError(f"Error al compilar proyecto LaTeX: {exc}") from exc

    @staticmethod
    def _slug(title: str) -> str:
        """Derive a path-safe chapter filename fragment from a section title."""
        return slugify_ascii(title)[:60] or "seccion"

    @staticmethod
    def _inline_to_latex(text: str) -> str:
        """Convert inline markdown emphasis and code to LaTeX commands."""
        parts: list[str] = []
        for token in INLINE_MARKDOWN.split(text):
            if not token:
                continue
            if len(token) >= 6 and token[:3] == token[-3:] in ("***", "___"):
                parts.append(r"\textbf{\emph{" + escape_tex(token[3:-3]) + "}}")
            elif len(token) >= 4 and token[:2] == token[-2:] in ("**", "__"):
                parts.append(r"\textbf{" + escape_tex(token[2:-2]) + "}")
            elif len(token) >= 2 and token[0] == token[-1] in ("*", "_"):
                parts.append(r"\emph{" + escape_tex(token[1:-1]) + "}")
            elif len(token) >= 2 and token[0] == token[-1] == "`":
                parts.append(r"\texttt{" + escape_tex(token[1:-1]) + "}")
            else:
                parts.append(escape_tex(token))
        return "".join(parts)

    @staticmethod
    def _consume_display_math(lines: list[str], index: int) -> tuple[str, int]:
        """Read a $$...$$ block, inline or multi-line, and return its raw expression."""
        first = lines[index].strip()[2:]
        closed_at = first.find("$$")
        if closed_at >= 0:
            return first[:closed_at].strip(), index + 1

        body = [first.strip()] if first.strip() else []
        cursor = index + 1
        while cursor < len(lines):
            candidate = lines[cursor].strip()
            if "$$" in candidate:
                before = candidate.split("$$", 1)[0].strip()
                if before:
                    body.append(before)
                return "\n".join(body), cursor + 1
            if candidate:
                body.append(candidate)
            cursor += 1
        return "\n".join(body), cursor

    @staticmethod
    def _parse_table_row(line: str) -> list[str]:
        """Split a markdown table row, honoring escaped pipes inside cells."""
        inner = line.strip()
        if inner.startswith("|"):
            inner = inner[1:]
        if inner.endswith("|"):
            inner = inner[:-1]
        return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", inner)]

    @staticmethod
    def _render_table(rows: list[list[str]]) -> str:
        """Render a markdown table with booktabs rules and no vertical separators."""
        if not rows:
            return ""

        width = max(len(row) for row in rows)
        output = [
            r"\begin{table}[htbp]",
            r"\centering",
            f"\\begin{{tabular}}{{{'l' * width}}}",
            r"\toprule",
        ]
        for row_index, row in enumerate(rows):
            cells = [
                LatexCompiler._inline_to_latex(row[col] if col < len(row) else "")
                for col in range(width)
            ]
            if row_index == 0:
                cells = [r"\textbf{" + cell + "}" for cell in cells]
                output.append(" & ".join(cells) + r" \\")
                output.append(r"\midrule")
            else:
                output.append(" & ".join(cells) + r" \\")
        output.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}"])
        return "\n".join(output)

    @staticmethod
    def _starts_new_block(line: str) -> bool:
        """Check whether a line begins a markdown construct handled separately."""
        return bool(
            line.startswith(("#", "|", ">", "$$"))
            or re.match(r"^[-*]\s+", line)
            or re.match(r"^\d+\.\s+", line)
        )

    @staticmethod
    def markdown_to_latex(content: str) -> str:
        """Convert basic markdown into LaTeX body text."""
        lines = content.splitlines()
        index = 0
        blocks: list[str] = []

        while index < len(lines):
            line = lines[index].strip()
            if not line:
                index += 1
                continue

            if line.startswith("$$"):
                expression, index = LatexCompiler._consume_display_math(lines, index)
                blocks.append(r"\begin{equation}" + "\n" + expression + "\n" + r"\end{equation}")
                continue

            heading = re.match(r"^(#{1,6})\s+(.+)$", line)
            if heading:
                command = _heading_command(len(heading.group(1)))
                blocks.append(f"\\{command}{{{LatexCompiler._inline_to_latex(heading.group(2))}}}")
                index += 1
                continue

            if line.startswith("|") and line.endswith("|"):
                rows: list[list[str]] = []
                while index < len(lines):
                    row_line = lines[index].strip()
                    if not (row_line.startswith("|") and row_line.endswith("|")):
                        break
                    cells = LatexCompiler._parse_table_row(row_line)
                    if not all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells if cell):
                        rows.append(cells)
                    index += 1
                blocks.append(LatexCompiler._render_table(rows))
                continue

            if line.startswith(">"):
                quoted: list[str] = []
                while index < len(lines) and lines[index].strip().startswith(">"):
                    quoted.append(re.sub(r"^>\s*", "", lines[index].strip()))
                    index += 1
                blocks.append(
                    r"\begin{quote}"
                    + "\n"
                    + LatexCompiler._inline_to_latex(" ".join(quoted))
                    + "\n"
                    + r"\end{quote}"
                )
                continue

            ordered = bool(re.match(r"^\d+\.\s+", line))
            list_pattern = r"^\d+\.\s+(.+)$" if ordered else r"^[-*]\s+(.+)$"
            items: list[str] = []
            while index < len(lines):
                item = re.match(list_pattern, lines[index].strip())
                if not item:
                    break
                items.append(item.group(1))
                index += 1
            if items:
                environment = "enumerate" if ordered else "itemize"
                rendered_items = "\n".join(
                    f"\\item {LatexCompiler._inline_to_latex(item)}" for item in items
                )
                blocks.append(f"\\begin{{{environment}}}\n{rendered_items}\n\\end{{{environment}}}")
                continue

            paragraph = [line]
            index += 1
            while (
                index < len(lines)
                and lines[index].strip()
                and not LatexCompiler._starts_new_block(lines[index].strip())
            ):
                paragraph.append(lines[index].strip())
                index += 1
            blocks.append(LatexCompiler._inline_to_latex(" ".join(paragraph)))

        return "\n\n".join(block for block in blocks if block)

    def _render_chapter(self, section: SectionDraftDTO) -> str:
        """Render one section draft as a standalone chapter source file."""
        body = self.markdown_to_latex(section.content)
        chapter = f"\\section{{{escape_tex(section.title)}}}\n"
        return chapter + f"\n{body}\n" if body else chapter

    def _render_bibliography(self, citations: list[CitationDTO]) -> str:
        """Render validated citations as BibTeX entries with stable AuthorYear keys."""
        if not citations:
            return "% ThesisForge LaTeX export — no validated citations.\n"

        used_keys: set[str] = set()
        entries: list[str] = []
        for citation in citations:
            key = _unique_citekey(
                extract_first_author_lastname(citation.authors),
                citation.year,
                used_keys,
            )
            entry_type = determine_entry_type(citation.journal, citation.source, citation.doi)
            fields: list[tuple[str, str]] = [
                ("title", "{{" + escape_latex(citation.title or "Sin título") + "}}"),
                ("author", format_authors_bibtex(citation.authors)),
            ]
            if citation.year:
                fields.append(("year", str(citation.year)))
            if citation.journal:
                venue_field = (
                    "booktitle"
                    if entry_type == "inproceedings"
                    else "publisher"
                    if entry_type == "book"
                    else "journal"
                )
                fields.append((venue_field, escape_latex(citation.journal)))
            if citation.doi:
                clean_doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", citation.doi.strip())
                fields.append(("doi", clean_doi))
            if citation.url:
                fields.append(("url", citation.url.strip()))

            rendered_fields = "\n".join(f"  {name} = {{{value}}}," for name, value in fields)
            entries.append(f"@{entry_type}{{{key},\n{rendered_fields}\n}}")

        header = "% ThesisForge LaTeX bibliography — Overleaf / BibLaTeX\n\n"
        return header + "\n\n".join(entries) + "\n"

    def _render_main(
        self,
        project: ProjectStateDTO,
        options: ExportOptionsDTO,
        chapter_paths: list[str],
    ) -> str:
        """Render the root document with its preamble, cover and chapter inputs."""
        language = "spanish" if project.language.lower().startswith("es") else "english"
        babel_option = f"{language},es-tabla" if language == "spanish" else language

        lines = [
            r"\documentclass[11pt,a4paper,oneside]{article}",
            "",
            "% Standard packages for Overleaf and TeX Live",
            r"\usepackage[utf8]{inputenc}",
            r"\usepackage[T1]{fontenc}",
            f"\\usepackage[{babel_option}]{{babel}}",
            r"\usepackage{csquotes}",
            r"\usepackage{amsmath}",
            r"\usepackage{booktabs}",
            r"\usepackage[backend=biber,style=apa,sorting=nyt]{biblatex}",
            r"\addbibresource{references.bib}",
            r"\usepackage[hidelinks]{hyperref}",
            "",
        ]

        if options.include_cover_page:
            lines.extend(
                [
                    f"\\title{{{escape_tex(project.title or 'Tesis de Grado')}}}",
                    f"\\author{{{escape_tex(options.author_name or 'Investigador')}}}",
                    (
                        f"\\date{{{escape_tex(str(options.year))}}}"
                        if options.year
                        else r"\date{\today}"
                    ),
                    "",
                ]
            )

        lines.extend([r"\begin{document}", ""])
        if options.include_cover_page:
            lines.append(r"\maketitle")
            cover_lines = []
            if options.institution_name:
                cover_lines.append(escape_tex(options.institution_name))
            if options.faculty_or_program:
                cover_lines.append(escape_tex(options.faculty_or_program))
            if options.advisor_name:
                cover_lines.append(f"Asesor: {escape_tex(options.advisor_name)}")
            if options.city_and_country and options.year:
                cover_lines.append(
                    f"{escape_tex(options.city_and_country)}, {escape_tex(str(options.year))}"
                )
            elif options.city_and_country:
                cover_lines.append(escape_tex(options.city_and_country))
            if cover_lines:
                lines.extend([r"\begin{center}", *cover_lines, r"\end{center}"])
            lines.append("")

        if options.include_table_of_contents:
            lines.extend([r"\tableofcontents", r"\newpage", ""])
        if chapter_paths:
            lines.append("% Chapter drafts")
            lines.extend(f"\\input{{{path}}}" for path in chapter_paths)
            lines.append("")
        if options.include_references and project.validated_citations:
            lines.extend([r"\nocite{*}", r"\printbibliography", ""])
        lines.append(r"\end{document}")
        return "\n".join(lines) + "\n"
