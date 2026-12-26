"""High-level BookMentat orchestration engine for ingestion, hybrid search, and RAG Q&A."""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from .chunking import chunk_document
from .config import load_config
from .embeddings import BaseEmbeddingClient, CrossEncoderReranker, create_embedding_client
from .llm import BaseLLMClient, create_llm_client
from .loaders import (
    DEFAULT_EXTENSIONS,
    discover_calibre_entries,
    discover_directory_entries,
    discover_paper_mentat_entries,
    file_fingerprint,
    load_document,
    make_doc_id,
)
from .models import QueryResult, SearchFilter, SearchHit
from .store import ChromaVectorStore, SQLiteStore, _safe_name, reciprocal_rank_fusion

logger = logging.getLogger(__name__)


class BookMentat:
    """Orchestrates incremental ingestion, hybrid FTS5 + Chroma retrieval, and cited RAG Q&A."""

    def __init__(
        self,
        config_path: Optional[str] = None,
        config_overrides: Optional[Dict[str, Any]] = None,
        embedding_client: Optional[BaseEmbeddingClient] = None,
        vector_store: Optional[Any] = None,
        llm_client: Optional[BaseLLMClient] = None,
        reranker: Optional[Any] = None,
    ):
        self.config = load_config(config_path, overrides=config_overrides)
        self.data_dir = Path(self.config["data_dir"])
        self.collection_name = str(self.config.get("collection", "library"))
        self.sqlite = SQLiteStore(self.data_dir / f"{_safe_name(self.collection_name)}.db")

        self._embedding_client = embedding_client
        self._vector_store = vector_store
        self._llm_client = llm_client
        self._reranker = reranker
        self._vector_init_attempted = vector_store is not None
        self._embedding_init_attempted = embedding_client is not None

    def close(self) -> None:
        self.sqlite.close()

    def __enter__(self) -> "BookMentat":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ── Lazy component initialization ─────────────────────────────────

    def _get_vector_store(self) -> Optional[Any]:
        if not self.config.get("enable_vector_search", True):
            return None
        if not self._vector_init_attempted:
            self._vector_init_attempted = True
            try:
                self._vector_store = ChromaVectorStore(
                    self.data_dir / "chroma",
                    self.collection_name,
                )
            except ImportError:
                logger.info("chromadb not installed; continuing with SQLite FTS5 full-text search")
                self._vector_store = None
            except Exception as e:
                logger.warning("ChromaDB initialization failed (%s); falling back to FTS5", e)
                self._vector_store = None
        return self._vector_store

    def _get_embedding_client(self) -> Optional[BaseEmbeddingClient]:
        if not self.config.get("enable_vector_search", True):
            return None
        if not self._embedding_init_attempted:
            self._embedding_init_attempted = True
            try:
                self._embedding_client = create_embedding_client(self.config)
            except Exception as e:
                logger.warning("Embedding client setup failed (%s); falling back to FTS5", e)
                self._embedding_client = None
        return self._embedding_client

    def _get_reranker(self) -> Optional[Any]:
        if self._reranker is not None:
            return self._reranker
        model_name = (self.config.get("reranker_model") or "").strip()
        if not model_name:
            return None
        try:
            self._reranker = CrossEncoderReranker(model_name)
        except Exception as e:
            logger.warning("Failed to load reranker %s: %s", model_name, e)
            self._reranker = None
        return self._reranker

    def _get_llm_client(self) -> BaseLLMClient:
        if self._llm_client is None:
            self._llm_client = create_llm_client(self.config)
        return self._llm_client

    # ── Ingestion ─────────────────────────────────────────────────────

    @staticmethod
    def _detect_ingest_mode(target: Path) -> str:
        if target.is_dir():
            if (target / "metadata.db").exists():
                return "calibre"
            if any(p.name.startswith("results_") and p.suffix == ".json" for p in target.glob("*.json")):
                return "paper_mentat"
            if (target / ".seen_papers.json").exists():
                return "paper_mentat"
        return "directory"

    def ingest(
        self,
        path: Union[str, Path],
        mode: str = "auto",
        force: bool = False,
        source_type: str = "book",
    ) -> Dict[str, Any]:
        """Incrementally ingest a file, folder, Calibre library, or paper-mentat results folder."""
        target = Path(path)
        if not target.exists():
            raise FileNotFoundError(f"Path not found: {target}")

        resolved_mode = self._detect_ingest_mode(target) if mode == "auto" else mode
        extensions = self.config.get("supported_extensions", list(DEFAULT_EXTENSIONS))

        if resolved_mode == "calibre":
            entries = discover_calibre_entries(target, preferred_formats=extensions)
        elif resolved_mode == "paper_mentat":
            entries = discover_paper_mentat_entries(target)
        elif resolved_mode == "directory":
            entries = discover_directory_entries(target, extensions=extensions, source_type=source_type)
        else:
            raise ValueError(f"Unknown ingest mode: {resolved_mode}")

        chunk_size = int(self.config.get("chunk_size", 1000))
        chunk_overlap = int(self.config.get("chunk_overlap", 150))
        vector_store = self._get_vector_store()
        embedder = self._get_embedding_client() if vector_store is not None else None

        indexed = 0
        skipped = 0
        failed = 0
        chunks_added = 0
        vector_indexed = 0
        errors: List[str] = []

        for file_path, meta_override in entries:
            doc_id = make_doc_id(file_path)
            try:
                if not force:
                    existing_fp = self.sqlite.get_fingerprint(doc_id)
                    if existing_fp is not None:
                        stat = file_path.stat()
                        # Fast path: unchanged mtime + size
                        if existing_fp[1] == stat.st_mtime and existing_fp[2] == stat.st_size:
                            skipped += 1
                            continue
                        # Content hash check if only mtime changed
                        sha, _, _ = file_fingerprint(file_path)
                        if existing_fp[0] == sha:
                            skipped += 1
                            continue

                doc = load_document(file_path, metadata_override=meta_override)
                chunks = chunk_document(doc, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
                if not chunks:
                    logger.warning("No extractable text in %s; skipping", file_path)
                    skipped += 1
                    continue

                old_ids = self.sqlite.upsert_document(doc, chunks)
                if vector_store is not None and embedder is not None:
                    try:
                        if old_ids:
                            vector_store.delete_chunk_ids(old_ids)
                        embeddings = embedder.embed_texts([c.text for c in chunks])
                        vector_store.upsert_chunks(chunks, embeddings)
                        vector_indexed += len(chunks)
                    except Exception as e:
                        logger.warning(
                            "Vector indexing failed for %s (%s); document remains searchable via FTS5",
                            file_path,
                            e,
                        )

                indexed += 1
                chunks_added += len(chunks)
            except Exception as e:
                failed += 1
                msg = f"{file_path}: {e}"
                logger.warning("Failed to ingest %s", msg)
                errors.append(msg)

        return {
            "mode": resolved_mode,
            "discovered": len(entries),
            "indexed": indexed,
            "skipped": skipped,
            "failed": failed,
            "chunks_added": chunks_added,
            "vector_indexed": vector_indexed,
            "errors": errors,
        }

    # ── Retrieval & Q&A ───────────────────────────────────────────────

    def search(
        self,
        query: str,
        top_k: Optional[int] = None,
        filters: Optional[SearchFilter] = None,
        mode: str = "hybrid",
    ) -> Tuple[List[SearchHit], str]:
        """Retrieve relevant chunks using hybrid FTS5 + vector search (with graceful FTS5 fallback)."""
        k = int(top_k if top_k is not None else self.config.get("top_k", 6))
        rrf_k = int(self.config.get("rrf_k", 60))
        candidate_limit = max(k * 4, 20)

        fts_hits = (
            self.sqlite.search_fts(query, limit=candidate_limit, filters=filters)
            if mode in ("hybrid", "fts")
            else []
        )

        vector_hits: List[Tuple[Any, float]] = []
        used_vector = False
        if mode in ("hybrid", "vector"):
            vector_store = self._get_vector_store()
            embedder = self._get_embedding_client() if vector_store is not None else None
            if vector_store is not None and embedder is not None and vector_store.count() > 0:
                try:
                    where_doc_ids = self.sqlite.matching_doc_ids(filters)
                    q_vec = embedder.embed_query(query)
                    raw_vec = vector_store.query(q_vec, limit=candidate_limit, where_doc_ids=where_doc_ids)
                    chunk_map = self.sqlite.get_chunks_by_ids([cid for cid, _ in raw_vec])
                    for cid, sim in raw_vec:
                        if cid in chunk_map:
                            vector_hits.append((chunk_map[cid], sim))
                    used_vector = True
                except Exception as e:
                    logger.warning("Vector search unavailable (%s); falling back to FTS5", e)
                    if mode == "vector":
                        fts_hits = self.sqlite.search_fts(query, limit=candidate_limit, filters=filters)

        if used_vector and mode == "hybrid":
            actual_mode = "hybrid"
        elif used_vector and mode == "vector":
            actual_mode = "vector"
        else:
            actual_mode = "fts"

        reranker = self._get_reranker()
        fusion_k = max(k * 3, 15) if reranker is not None else k
        fused = reciprocal_rank_fusion(fts_hits, vector_hits, rrf_k=rrf_k, top_k=fusion_k)

        if reranker is not None and fused:
            fused = reranker.rerank(query, fused, top_k=k)
        else:
            fused = fused[:k]

        return fused, actual_mode

    def query(
        self,
        query: str,
        top_k: Optional[int] = None,
        filters: Optional[SearchFilter] = None,
        mode: str = "hybrid",
        search_only: bool = False,
    ) -> QueryResult:
        """Search the library and optionally synthesize a cited answer via the configured LLM."""
        hits, actual_mode = self.search(query, top_k=top_k, filters=filters, mode=mode)
        if search_only or not hits:
            return QueryResult(query=query, answer=None, hits=hits, mode=actual_mode)

        llm = self._get_llm_client()
        max_ctx = int(self.config.get("max_context_chars", 12000))
        answer = llm.answer(query, hits, max_context_chars=max_ctx)
        return QueryResult(
            query=query,
            answer=answer,
            hits=hits,
            model=getattr(llm, "model", None),
            mode=actual_mode,
        )

    # ── Inspection ────────────────────────────────────────────────────

    def list_documents(
        self,
        filters: Optional[SearchFilter] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        return self.sqlite.list_documents(filters=filters, limit=limit)

    def status(self) -> Dict[str, Any]:
        info = self.sqlite.stats()
        info["collection"] = self.collection_name
        vector_store = self._get_vector_store()
        info["vector_enabled"] = vector_store is not None
        info["vector_chunks"] = vector_store.count() if vector_store is not None else 0
        return info
