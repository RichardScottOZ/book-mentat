"""Tests for structure-aware text chunking."""

import pytest

from book_mentat.chunking import chunk_document, split_text
from book_mentat.models import DocumentRecord, DocumentSection


def test_split_text_preserves_paragraphs_and_overlap():
    text = (
        "First paragraph about starships.\n\n"
        "Second paragraph about lighthuggers and Nostalgia for Infinity.\n\n"
        "Third paragraph about the Inhibitors."
    )
    chunks = split_text(text, chunk_size=80, chunk_overlap=20)
    assert len(chunks) >= 2
    assert any("lighthuggers" in c for c in chunks)
    assert any("Inhibitors" in c for c in chunks)


def test_split_text_handles_very_long_single_paragraph():
    long_para = " ".join(f"word{i}" for i in range(200))
    chunks = split_text(long_para, chunk_size=120, chunk_overlap=20)
    assert len(chunks) > 5
    assert all(len(c) <= 130 for c in chunks)


def test_split_text_rejects_invalid_chunk_size():
    with pytest.raises(ValueError):
        split_text("hello", chunk_size=0)


def test_chunk_document_carries_section_and_book_metadata():
    doc = DocumentRecord(
        doc_id="abc123",
        file_path="/books/gap.epub",
        title="Absolution Gap",
        authors=["Alastair Reynolds"],
        series="Revelation Space",
        tags=["Sci-Fi"],
        year=2003,
        sections=[
            DocumentSection(text="Nostalgia for Infinity arrived at Hela.", label="Chapter 1", index=0),
            DocumentSection(text="Zodiacal Light was another lighthugger.", label="Chapter 2", index=1),
        ],
    )
    chunks = chunk_document(doc, chunk_size=500, chunk_overlap=50)
    assert len(chunks) == 2
    assert chunks[0].chunk_id == "abc123:0"
    assert chunks[0].section_label == "Chapter 1"
    assert chunks[1].chunk_id == "abc123:1"
    assert chunks[1].section_label == "Chapter 2"
    assert "Alastair Reynolds" in chunks[0].citation()
    assert "Chapter 1" in chunks[0].citation()
