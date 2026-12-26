"""Structure-aware text chunking with overlap and section metadata preservation."""

import re
from typing import List

from .models import DocumentRecord, TextChunk


def _split_long_paragraph(text: str, chunk_size: int, chunk_overlap: int) -> List[str]:
    """Split a single long paragraph on sentence or word boundaries with overlap."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks: List[str] = []
    current = ""

    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if not current:
            if len(sent) <= chunk_size:
                current = sent
            else:
                # Hard word-boundary split for very long sentences without punctuation
                step = max(chunk_size - chunk_overlap, 1)
                start = 0
                while start < len(sent):
                    end = min(start + chunk_size, len(sent))
                    if end < len(sent):
                        space = sent.rfind(" ", start, end)
                        if space > start + chunk_size // 2:
                            end = space
                    piece = sent[start:end].strip()
                    if piece:
                        chunks.append(piece)
                    if end >= len(sent):
                        break
                    start = max(end - chunk_overlap, start + 1)
        elif len(current) + 1 + len(sent) <= chunk_size:
            current = f"{current} {sent}"
        else:
            chunks.append(current)
            tail = current[-chunk_overlap:].strip() if chunk_overlap > 0 else ""
            current = f"{tail} {sent}".strip() if tail and len(tail) + 1 + len(sent) <= chunk_size else sent

    if current:
        chunks.append(current)
    return chunks


def split_text(text: str, chunk_size: int = 1000, chunk_overlap: int = 150) -> List[str]:
    """Split text into overlapping chunks respecting paragraph boundaries."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    overlap = max(0, min(chunk_overlap, chunk_size // 2))

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n+", cleaned) if p.strip()]
    chunks: List[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > chunk_size:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_long_paragraph(para, chunk_size, overlap))
            continue

        if not current:
            current = para
        elif len(current) + 2 + len(para) <= chunk_size:
            current = f"{current}\n\n{para}"
        else:
            chunks.append(current)
            tail = current[-overlap:].strip() if overlap > 0 else ""
            if tail and len(tail) + 2 + len(para) <= chunk_size:
                current = f"{tail}\n\n{para}"
            else:
                current = para

    if current:
        chunks.append(current)
    return chunks


def chunk_document(
    doc: DocumentRecord,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
) -> List[TextChunk]:
    """Convert a DocumentRecord's sections into indexed TextChunks with full metadata."""
    chunks: List[TextChunk] = []
    chunk_idx = 0
    for section in doc.sections:
        for piece in split_text(section.text, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
            chunks.append(
                TextChunk(
                    chunk_id=f"{doc.doc_id}:{chunk_idx}",
                    doc_id=doc.doc_id,
                    text=piece,
                    chunk_index=chunk_idx,
                    section_label=section.label,
                    title=doc.title,
                    authors=list(doc.authors),
                    series=doc.series,
                    tags=list(doc.tags),
                    source_type=doc.source_type,
                    file_path=doc.file_path,
                    year=doc.year,
                    doi=doc.doi,
                    journal=doc.journal,
                )
            )
            chunk_idx += 1
    return chunks
