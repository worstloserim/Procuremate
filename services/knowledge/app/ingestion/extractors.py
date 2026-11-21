"""Text out of PDF, DOCX, Markdown and TXT, keeping page numbers and headings."""
import io
from dataclasses import dataclass

from docx import Document as DocxDocument
from pypdf import PdfReader


class IngestError(Exception):
    """A problem with the file itself. The version is marked failed with this message."""


@dataclass(frozen=True)
class Section:
    text: str
    title: str | None = None
    page: int | None = None


def extract_pdf(raw: bytes) -> list[Section]:
    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as error:  # pypdf raises many different types for broken files
        raise IngestError("The PDF could not be read.") from error
    sections = []
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            sections.append(Section(text=text, page=number))
    return sections


def extract_docx(raw: bytes) -> list[Section]:
    try:
        doc = DocxDocument(io.BytesIO(raw))
    except Exception as error:
        raise IngestError("The DOCX file could not be read.") from error
    sections: list[Section] = []
    title: str | None = None
    lines: list[str] = []

    def flush() -> None:
        body = "\n".join(line for line in lines if line.strip()).strip()
        if body:
            sections.append(Section(text=body, title=title))
        lines.clear()

    for paragraph in doc.paragraphs:
        style = (paragraph.style.name or "") if paragraph.style is not None else ""
        if style.lower().startswith("heading") and paragraph.text.strip():
            flush()
            title = paragraph.text.strip()
        else:
            lines.append(paragraph.text)
    flush()

    for table in doc.tables:  # tables carry many finance figures, so keep their text
        rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
        body = "\n".join(r for r in rows if r.strip(" |"))
        if body:
            sections.append(Section(text=body, title="Table"))
    return sections


def extract_plain(raw: bytes) -> list[Section]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise IngestError("The text file is not UTF-8.") from error
    return [Section(text=text)] if text.strip() else []


EXTRACTORS = {"pdf": extract_pdf, "docx": extract_docx, "md": extract_plain, "txt": extract_plain}


def extract(file_type: str, raw: bytes) -> list[Section]:
    return EXTRACTORS[file_type](raw)
