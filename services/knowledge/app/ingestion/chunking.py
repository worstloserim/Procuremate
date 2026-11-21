"""Sections into chunks: Markdown headings first, then about CHUNK_SIZE_CHARS with overlap."""
from dataclasses import dataclass

from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

from app.ingestion.extractors import Section


@dataclass(frozen=True)
class ChunkDraft:
    index: int
    text: str
    section_title: str | None
    page_number: int | None


def _markdown_parts(section: Section) -> list[Section]:
    splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=[("#", "h1"), ("##", "h2"), ("###", "h3")], strip_headers=False
    )
    parts = []
    for doc in splitter.split_text(section.text):
        meta = doc.metadata
        title = meta.get("h3") or meta.get("h2") or meta.get("h1") or section.title
        parts.append(Section(text=doc.page_content, title=title, page=section.page))
    return parts or [section]


def chunk_sections(
    file_type: str, sections: list[Section], *, size: int, overlap: int
) -> list[ChunkDraft]:
    splitter = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=overlap)
    drafts: list[ChunkDraft] = []
    for section in sections:
        parts = _markdown_parts(section) if file_type == "md" else [section]
        for part in parts:
            for piece in splitter.split_text(part.text):
                if piece.strip():
                    drafts.append(ChunkDraft(len(drafts), piece.strip(), part.title, part.page))
    return drafts
