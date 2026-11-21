import io

import docx
import pytest
from pypdf import PdfWriter

from app.ingestion.chunking import chunk_sections
from app.ingestion.extractors import IngestError, Section, extract


def docx_bytes() -> bytes:
    document = docx.Document()
    document.add_heading("Travel Policy", level=1)
    document.add_paragraph("Employees may book economy class flights.")
    document.add_heading("Hotels", level=2)
    document.add_paragraph("The hotel limit is Rs 5,000 per night.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "City", "Limit"
    table.cell(1, 0).text, table.cell(1, 1).text = "Mumbai", "Rs 6,500"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_docx_keeps_headings_and_table_text():
    sections = extract("docx", docx_bytes())
    titles = [s.title for s in sections]
    assert "Hotels" in titles
    assert any("Rs 5,000" in s.text and s.title == "Hotels" for s in sections)
    assert any("Mumbai | Rs 6,500" in s.text for s in sections)  # table text kept


def test_empty_pdf_has_no_text():
    # Design test 2: a scanned or empty PDF has no extractable text
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    assert extract("pdf", buffer.getvalue()) == []


def test_broken_pdf_gives_a_readable_error():
    with pytest.raises(IngestError):
        extract("pdf", b"%PDF-1.7 this is not really a pdf")


def test_non_utf8_text_is_refused():
    with pytest.raises(IngestError):
        extract("txt", "Rs 5,000".encode("utf-16"))


def test_markdown_headings_become_section_titles():
    md = "# Travel\n\nGeneral rules.\n\n## Hotels\n\nThe hotel limit is Rs 5,000 per night.\n"
    chunks = chunk_sections("md", extract("md", md.encode()), size=2000, overlap=200)
    assert any(c.section_title == "Hotels" and "5,000" in c.text for c in chunks)


def test_long_text_is_split_into_overlapping_chunks():
    text = " ".join(f"word{i}" for i in range(2000))
    chunks = chunk_sections("txt", [Section(text=text, page=3)], size=2000, overlap=200)
    assert len(chunks) > 1
    assert all(len(c.text) <= 2000 for c in chunks)
    assert all(c.page_number == 3 for c in chunks)  # page number kept on every piece
    assert [c.index for c in chunks] == list(range(len(chunks)))
