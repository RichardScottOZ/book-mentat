"""Tests for SQLiteStore, hybrid RRF fusion, incremental ingestion, and BookMentat engine."""

import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from book_mentat.embeddings import BaseEmbeddingClient
from book_mentat.engine import BookMentat
from book_mentat.llm import BaseLLMClient
from book_mentat.models import SearchFilter, SearchHit, TextChunk


class _FakeEmbedder(BaseEmbeddingClient):
    """Deterministic keyword-projection embedder for offline hybrid search tests."""

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        out: List[List[float]] = []
        for t in texts:
            low = t.lower()
            out.append(
                [
                    1.0 if "spaceship" in low or "lighthugger" in low or "starship" in low else 0.0,
                    1.0 if "wish" in low or "spell" in low else 0.0,
                    1.0 if "mineral" in low or "geology" in low else 0.0,
                ]
            )
        return out


class _FakeVectorStore:
    """In-memory vector store implementing ChromaVectorStore's interface."""

    def __init__(self) -> None:
        self._items: Dict[str, Tuple[str, List[float]]] = {}
        self.last_where_doc_ids: Optional[List[str]] = None

    def count(self) -> int:
        return len(self._items)

    def upsert_chunks(self, chunks: Sequence[TextChunk], embeddings: Sequence[List[float]]) -> None:
        for c, emb in zip(chunks, embeddings):
            self._items[c.chunk_id] = (c.doc_id, emb)

    def delete_chunk_ids(self, chunk_ids: Sequence[str]) -> None:
        for cid in chunk_ids:
            self._items.pop(cid, None)

    def query(
        self,
        query_embedding: List[float],
        limit: int = 20,
        where_doc_ids: Optional[List[str]] = None,
    ) -> List[Tuple[str, float]]:
        self.last_where_doc_ids = where_doc_ids
        allowed = set(where_doc_ids) if where_doc_ids is not None else None
        scored: List[Tuple[str, float]] = []
        for cid, (doc_id, emb) in self._items.items():
            if allowed is not None and doc_id not in allowed:
                continue
            dot = sum(a * b for a, b in zip(query_embedding, emb))
            scored.append((cid, dot))
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:limit]


class _FakeLLM(BaseLLMClient):
    model = "fake-llama"

    def answer(self, query: str, hits: Sequence[SearchHit], max_context_chars: int = 12000) -> str:
        return f"Answered '{query}' using {len(hits)} sources [1]."


def _write_epub(path: Path, title: str, author: str, body: str, subject: str = "Sci-Fi") -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>",
        )
        zf.writestr(
            "content.opf",
            f'<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator><dc:subject>{subject}</dc:subject>"
            f"</metadata>"
            f'<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            f'<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr("c1.xhtml", f"<html><body><h1>Chapter 1</h1><p>{body}</p></body></html>")


def test_incremental_ingest_skip_and_update(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    doc1 = books / "guide.md"
    doc1.write_text("# Traveller Rules\nCharacters have Strength, Dexterity, Endurance, and Intelligence.\n", encoding="utf-8")

    data_dir = tmp_path / "data"
    with BookMentat(config_overrides={"data_dir": str(data_dir), "enable_vector_search": False}) as mentat:
        first = mentat.ingest(books)
        assert first["indexed"] == 1
        assert first["skipped"] == 0

        # Second run with unchanged file skips immediately
        second = mentat.ingest(books)
        assert second["indexed"] == 0
        assert second["skipped"] == 1

        # Modify file -> cleanly re-indexed without duplicating chunks
        doc1.write_text(
            "# Traveller Rules\nCharacters also have Education and Social Standing attributes.\n",
            encoding="utf-8",
        )
        third = mentat.ingest(books)
        assert third["indexed"] == 1
        assert mentat.status()["documents"] == 1

        res = mentat.query("Social Standing attributes", search_only=True)
        assert res.mode == "fts"
        assert len(res.hits) == 1
        assert "Social Standing" in res.hits[0].chunk.text


def test_hybrid_search_metadata_filters_and_llm_citations(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    _write_epub(
        books / "reynolds.epub",
        title="Absolution Gap",
        author="Alastair Reynolds",
        body="Nostalgia for Infinity and Zodiacal Light are famous lighthugger ships.",
        subject="Space Opera",
    )
    _write_epub(
        books / "rpg.epub",
        title="Arcane Grimoire",
        author="Gary Gygax",
        body="Wish is a 9th-level spell capable of reshaping reality.",
        subject="RPG",
    )

    vec_store = _FakeVectorStore()
    embedder = _FakeEmbedder()
    llm = _FakeLLM()

    with BookMentat(
        config_overrides={"data_dir": str(tmp_path / "data"), "enable_vector_search": True},
        embedding_client=embedder,
        vector_store=vec_store,
        llm_client=llm,
    ) as mentat:
        stats = mentat.ingest(books)
        assert stats["indexed"] == 2
        assert stats["vector_indexed"] == 2

        # Punctuation-safe FTS5 + vector hybrid query with author filter
        result = mentat.query(
            "What lighthugger ships appear in Absolution Gap?",
            filters=SearchFilter(author="Reynolds"),
        )
        assert result.mode == "hybrid"
        assert result.model == "fake-llama"
        assert result.answer is not None and "[1]" in result.answer
        assert len(result.hits) == 1
        assert result.hits[0].chunk.title == "Absolution Gap"
        assert result.hits[0].fts_rank == 1
        assert result.hits[0].vector_rank == 1
        assert vec_store.last_where_doc_ids is not None and len(vec_store.last_where_doc_ids) == 1

        # Tag filter isolates RPG book
        rpg_hits, _ = mentat.search("Wish spell level?", filters=SearchFilter(tag="rpg"))
        assert len(rpg_hits) == 1
        assert rpg_hits[0].chunk.title == "Arcane Grimoire"

        # Status & listing
        st = mentat.status()
        assert st["documents"] == 2
        assert st["vector_enabled"] is True
        assert st["vector_chunks"] == 2
        assert len(mentat.list_documents(filters=SearchFilter(author="Gygax"))) == 1
