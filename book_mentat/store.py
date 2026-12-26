"""Hybrid storage layer: SQLite manifest + FTS5 BM25 index + optional ChromaDB vectors."""

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import DocumentRecord, SearchFilter, SearchHit, TextChunk

logger = logging.getLogger(__name__)

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does",
    "for", "from", "give", "how", "i", "in", "is", "it", "list", "me", "of",
    "on", "or", "please", "show", "tell", "that", "the", "their", "them",
    "there", "these", "this", "to", "was", "were", "what", "when", "where",
    "which", "who", "why", "with", "you",
}


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^\w-]+", "_", (name or "library").strip()).strip("_")
    return cleaned or "library"


def _tokenize_query(query: str) -> List[str]:
    """Extract clean alphanumeric tokens for safe FTS5 querying."""
    tokens = re.findall(r"[A-Za-z0-9_]+", query)
    meaningful = [t for t in tokens if len(t) > 1 and t.lower() not in _STOPWORDS]
    return meaningful if meaningful else [t for t in tokens if t]


def _build_fts_query(tokens: List[str], operator: str = "AND") -> str:
    if not tokens:
        return ""
    quoted = [f'"{t}"' for t in tokens]
    return f" {operator} ".join(quoted)


def _filter_sql(filters: Optional[SearchFilter], table_alias: str = "d") -> Tuple[str, List[Any]]:
    if not filters or filters.is_empty():
        return "", []
    clauses: List[str] = []
    params: List[Any] = []
    if filters.author:
        clauses.append(f"LOWER({table_alias}.authors_text) LIKE ?")
        params.append(f"%{filters.author.strip().lower()}%")
    if filters.series:
        clauses.append(f"LOWER(COALESCE({table_alias}.series, '')) LIKE ?")
        params.append(f"%{filters.series.strip().lower()}%")
    if filters.tag:
        clauses.append(f"LOWER({table_alias}.tags_text) LIKE ?")
        params.append(f"%{filters.tag.strip().lower()}%")
    if filters.title:
        clauses.append(f"LOWER({table_alias}.title) LIKE ?")
        params.append(f"%{filters.title.strip().lower()}%")
    if filters.source_type:
        clauses.append(f"LOWER({table_alias}.source_type) = ?")
        params.append(filters.source_type.strip().lower())
    if filters.year_min is not None:
        clauses.append(f"{table_alias}.year >= ?")
        params.append(filters.year_min)
    if filters.year_max is not None:
        clauses.append(f"{table_alias}.year <= ?")
        params.append(filters.year_max)
    return (" AND ".join(clauses)), params


class SQLiteStore:
    """SQLite manifest + FTS5 full-text index for incremental ingestion and BM25 search."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                doc_id TEXT PRIMARY KEY,
                file_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                mtime REAL NOT NULL,
                size INTEGER NOT NULL,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                authors_text TEXT NOT NULL,
                series TEXT,
                series_index REAL,
                tags TEXT NOT NULL,
                tags_text TEXT NOT NULL,
                source_type TEXT NOT NULL,
                file_format TEXT NOT NULL,
                year INTEGER,
                doi TEXT,
                journal TEXT,
                calibre_id INTEGER,
                chunk_count INTEGER NOT NULL,
                indexed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chunk_id TEXT UNIQUE NOT NULL,
                doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                section_label TEXT,
                text TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_doc_id ON chunks(doc_id);
            CREATE INDEX IF NOT EXISTS idx_docs_source_type ON documents(source_type);

            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                chunk_id UNINDEXED,
                title,
                authors_text,
                series,
                tags_text,
                text,
                tokenize='porter unicode61'
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def get_fingerprint(self, doc_id: str) -> Optional[Tuple[str, float, int]]:
        row = self.conn.execute(
            "SELECT sha256, mtime, size FROM documents WHERE doc_id = ?",
            (doc_id,),
        ).fetchone()
        if not row:
            return None
        return row["sha256"], float(row["mtime"]), int(row["size"])

    def get_chunk_ids_for_doc(self, doc_id: str) -> List[str]:
        rows = self.conn.execute(
            "SELECT chunk_id FROM chunks WHERE doc_id = ?",
            (doc_id,),
        ).fetchall()
        return [r["chunk_id"] for r in rows]

    def delete_document(self, doc_id: str) -> List[str]:
        old_ids = self.get_chunk_ids_for_doc(doc_id)
        with self.conn:
            if old_ids:
                self.conn.executemany(
                    "DELETE FROM chunks_fts WHERE chunk_id = ?",
                    [(cid,) for cid in old_ids],
                )
            self.conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            self.conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
        return old_ids

    def upsert_document(self, doc: DocumentRecord, chunks: Sequence[TextChunk]) -> List[str]:
        """Insert or replace a document and its chunks; returns any replaced chunk IDs."""
        old_ids = self.get_chunk_ids_for_doc(doc.doc_id)
        authors_json = json.dumps(doc.authors, ensure_ascii=False)
        authors_text = ", ".join(doc.authors)
        tags_json = json.dumps(doc.tags, ensure_ascii=False)
        tags_text = ", ".join(doc.tags)
        indexed_at = datetime.now(timezone.utc).isoformat()

        with self.conn:
            if old_ids:
                self.conn.executemany(
                    "DELETE FROM chunks_fts WHERE chunk_id = ?",
                    [(cid,) for cid in old_ids],
                )
                self.conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc.doc_id,))

            self.conn.execute(
                """
                INSERT OR REPLACE INTO documents (
                    doc_id, file_path, sha256, mtime, size, title, authors, authors_text,
                    series, series_index, tags, tags_text, source_type, file_format,
                    year, doi, journal, calibre_id, chunk_count, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc.doc_id,
                    doc.file_path,
                    doc.sha256,
                    doc.mtime,
                    doc.size,
                    doc.title,
                    authors_json,
                    authors_text,
                    doc.series,
                    doc.series_index,
                    tags_json,
                    tags_text,
                    doc.source_type,
                    doc.file_format,
                    doc.year,
                    doc.doi,
                    doc.journal,
                    doc.calibre_id,
                    len(chunks),
                    indexed_at,
                ),
            )

            self.conn.executemany(
                """
                INSERT INTO chunks (chunk_id, doc_id, chunk_index, section_label, text)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (c.chunk_id, c.doc_id, c.chunk_index, c.section_label, c.text)
                    for c in chunks
                ],
            )

            self.conn.executemany(
                """
                INSERT INTO chunks_fts (chunk_id, title, authors_text, series, tags_text, text)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.chunk_id,
                        doc.title,
                        authors_text,
                        doc.series or "",
                        tags_text,
                        c.text,
                    )
                    for c in chunks
                ],
            )
        return old_ids

    @staticmethod
    def _row_to_chunk(row: sqlite3.Row) -> TextChunk:
        return TextChunk(
            chunk_id=row["chunk_id"],
            doc_id=row["doc_id"],
            text=row["text"],
            chunk_index=int(row["chunk_index"]),
            section_label=row["section_label"],
            title=row["title"],
            authors=json.loads(row["authors"]),
            series=row["series"],
            tags=json.loads(row["tags"]),
            source_type=row["source_type"],
            file_path=row["file_path"],
            year=row["year"],
            doi=row["doi"],
            journal=row["journal"],
        )

    def get_chunks_by_ids(self, chunk_ids: Sequence[str]) -> Dict[str, TextChunk]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        sql = f"""
            SELECT c.chunk_id, c.doc_id, c.chunk_index, c.section_label, c.text,
                   d.title, d.authors, d.series, d.tags, d.source_type, d.file_path,
                   d.year, d.doi, d.journal
            FROM chunks c
            JOIN documents d ON d.doc_id = c.doc_id
            WHERE c.chunk_id IN ({placeholders})
        """
        rows = self.conn.execute(sql, list(chunk_ids)).fetchall()
        return {row["chunk_id"]: self._row_to_chunk(row) for row in rows}

    def matching_doc_ids(self, filters: Optional[SearchFilter]) -> Optional[List[str]]:
        """Return doc_ids matching SearchFilter, or None if no filters are active."""
        if not filters or filters.is_empty():
            return None
        where_sql, params = _filter_sql(filters, table_alias="d")
        rows = self.conn.execute(
            f"SELECT d.doc_id FROM documents d WHERE {where_sql}",
            params,
        ).fetchall()
        return [r["doc_id"] for r in rows]

    def _run_fts_query(
        self,
        fts_expr: str,
        limit: int,
        filters: Optional[SearchFilter],
    ) -> List[Tuple[TextChunk, float]]:
        if not fts_expr:
            return []
        where_extra, filter_params = _filter_sql(filters, table_alias="d")
        where_clause = f"chunks_fts MATCH ?"
        params: List[Any] = [fts_expr]
        if where_extra:
            where_clause += f" AND {where_extra}"
            params.extend(filter_params)
        params.append(limit)

        sql = f"""
            SELECT c.chunk_id, c.doc_id, c.chunk_index, c.section_label, c.text,
                   d.title, d.authors, d.series, d.tags, d.source_type, d.file_path,
                   d.year, d.doi, d.journal,
                   bm25(chunks_fts, 1.5, 1.2, 1.2, 1.0, 2.0) AS rank_score
            FROM chunks_fts
            JOIN chunks c ON c.chunk_id = chunks_fts.chunk_id
            JOIN documents d ON d.doc_id = c.doc_id
            WHERE {where_clause}
            ORDER BY rank_score
            LIMIT ?
        """
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as e:
            logger.warning("FTS5 query failed (%s): %s", fts_expr, e)
            return []
        # SQLite bm25() returns negative scores where lower (more negative) is better; invert for display
        return [(self._row_to_chunk(row), -float(row["rank_score"])) for row in rows]

    def search_fts(
        self,
        query: str,
        limit: int = 20,
        filters: Optional[SearchFilter] = None,
    ) -> List[Tuple[TextChunk, float]]:
        """Run BM25 full-text search with AND precision first, falling back to OR recall."""
        tokens = _tokenize_query(query)
        if not tokens:
            return []

        and_results = self._run_fts_query(_build_fts_query(tokens, "AND"), limit, filters)
        if len(and_results) >= limit or len(tokens) == 1:
            return and_results

        or_results = self._run_fts_query(_build_fts_query(tokens, "OR"), limit, filters)
        seen = {c.chunk_id for c, _ in and_results}
        combined = list(and_results)
        for chunk, score in or_results:
            if chunk.chunk_id not in seen:
                combined.append((chunk, score))
                seen.add(chunk.chunk_id)
                if len(combined) >= limit:
                    break
        return combined

    def list_documents(
        self,
        filters: Optional[SearchFilter] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        where_sql, params = _filter_sql(filters, table_alias="d")
        sql = "SELECT * FROM documents d"
        if where_sql:
            sql += f" WHERE {where_sql}"
        sql += " ORDER BY d.title COLLATE NOCASE LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "doc_id": r["doc_id"],
                    "title": r["title"],
                    "authors": json.loads(r["authors"]),
                    "series": r["series"],
                    "tags": json.loads(r["tags"]),
                    "source_type": r["source_type"],
                    "file_format": r["file_format"],
                    "year": r["year"],
                    "doi": r["doi"],
                    "chunk_count": r["chunk_count"],
                    "file_path": r["file_path"],
                    "indexed_at": r["indexed_at"],
                }
            )
        return out

    def stats(self) -> Dict[str, Any]:
        doc_count = self.conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunk_count = self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        by_source = {
            r[0]: r[1]
            for r in self.conn.execute("SELECT source_type, COUNT(*) FROM documents GROUP BY source_type")
        }
        by_format = {
            r[0]: r[1]
            for r in self.conn.execute("SELECT file_format, COUNT(*) FROM documents GROUP BY file_format")
        }
        db_size = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {
            "documents": int(doc_count),
            "chunks": int(chunk_count),
            "by_source": by_source,
            "by_format": by_format,
            "db_path": str(self.db_path),
            "db_size_bytes": db_size,
        }


class ChromaVectorStore:
    """Thin ChromaDB wrapper storing pre-computed embeddings with metadata filtering."""

    def __init__(self, chroma_dir: Path, collection_name: str):
        import chromadb  # type: ignore

        self.chroma_dir = Path(chroma_dir)
        self.chroma_dir.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(self.chroma_dir))
        self.collection = self.client.get_or_create_collection(
            name=_safe_name(collection_name),
            metadata={"hnsw:space": "cosine"},
        )

    def count(self) -> int:
        return int(self.collection.count())

    def upsert_chunks(self, chunks: Sequence[TextChunk], embeddings: Sequence[List[float]]) -> None:
        if not chunks:
            return
        ids = [c.chunk_id for c in chunks]
        docs = [c.text for c in chunks]
        metadatas = [
            {
                "doc_id": c.doc_id,
                "title": c.title or "",
                "authors": ", ".join(c.authors),
                "series": c.series or "",
                "source_type": c.source_type or "book",
                "year": int(c.year) if c.year is not None else -1,
                "section_label": c.section_label or "",
            }
            for c in chunks
        ]
        self.collection.upsert(
            ids=ids,
            documents=docs,
            embeddings=list(embeddings),
            metadatas=metadatas,
        )

    def delete_chunk_ids(self, chunk_ids: Sequence[str]) -> None:
        if not chunk_ids:
            return
        try:
            self.collection.delete(ids=list(chunk_ids))
        except Exception as e:
            logger.warning("Failed to delete old chunk IDs from Chroma: %s", e)

    def query(
        self,
        query_embedding: List[float],
        limit: int = 20,
        where_doc_ids: Optional[List[str]] = None,
    ) -> List[Tuple[str, float]]:
        """Query nearest chunk IDs; returns [(chunk_id, similarity_score)]."""
        total = self.count()
        if total == 0:
            return []
        if where_doc_ids is not None and len(where_doc_ids) == 0:
            return []

        kwargs: Dict[str, Any] = {
            "query_embeddings": [query_embedding],
            "n_results": min(limit, total),
            "include": ["distances"],
        }
        if where_doc_ids is not None:
            if len(where_doc_ids) == 1:
                kwargs["where"] = {"doc_id": where_doc_ids[0]}
            else:
                kwargs["where"] = {"doc_id": {"$in": where_doc_ids}}

        res = self.collection.query(**kwargs)
        ids = (res.get("ids") or [[]])[0]
        distances = (res.get("distances") or [[]])[0]
        # Convert cosine distance to similarity
        return [(cid, 1.0 - float(dist)) for cid, dist in zip(ids, distances)]


def reciprocal_rank_fusion(
    fts_hits: Sequence[Tuple[TextChunk, float]],
    vector_hits: Sequence[Tuple[TextChunk, float]],
    rrf_k: int = 60,
    top_k: int = 6,
) -> List[SearchHit]:
    """Fuse ranked FTS5 and vector search hits via Reciprocal Rank Fusion."""
    scores: Dict[str, float] = {}
    chunks_by_id: Dict[str, TextChunk] = {}
    fts_ranks: Dict[str, int] = {}
    vec_ranks: Dict[str, int] = {}

    for rank, (chunk, _) in enumerate(fts_hits, start=1):
        cid = chunk.chunk_id
        chunks_by_id[cid] = chunk
        fts_ranks[cid] = rank
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)

    for rank, (chunk, _) in enumerate(vector_hits, start=1):
        cid = chunk.chunk_id
        chunks_by_id[cid] = chunk
        vec_ranks[cid] = rank
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)

    ranked_ids = sorted(scores.keys(), key=lambda cid: scores[cid], reverse=True)[:top_k]
    return [
        SearchHit(
            chunk=chunks_by_id[cid],
            score=scores[cid],
            fts_rank=fts_ranks.get(cid),
            vector_rank=vec_ranks.get(cid),
        )
        for cid in ranked_ids
    ]
