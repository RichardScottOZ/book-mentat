"""Embedding clients (Ollama, OpenAI, SentenceTransformers) and optional cross-encoder reranker."""

import logging
import os
from typing import Any, Dict, List, Optional, Sequence

import requests

from .models import SearchHit

logger = logging.getLogger(__name__)


class BaseEmbeddingClient:
    """Common interface for embedding providers."""

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> List[float]:
        result = self.embed_texts([text])
        if not result:
            raise RuntimeError("Embedding provider returned empty embeddings")
        return result[0]


class OllamaEmbeddingClient(BaseEmbeddingClient):
    """Calls Ollama's /api/embed endpoint (with /api/embeddings fallback for older servers)."""

    def __init__(self, config: Dict[str, Any]):
        self.base_url = str(config.get("ollama_base_url", "http://localhost:11434")).rstrip("/")
        self.model = str(config.get("embedding_model", "nomic-embed-text"))
        self.batch_size = max(1, int(config.get("embedding_batch_size", 32)))
        self.timeout = int(config.get("ollama_timeout", 120))
        self.ssl_verify = config.get("ssl_verify", True)
        self.session = requests.Session()
        self.session.verify = self.ssl_verify

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        items = list(texts)
        if not items:
            return []
        all_embeddings: List[List[float]] = []
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            resp = self.session.post(
                f"{self.base_url}/api/embed",
                json={"model": self.model, "input": batch},
                timeout=self.timeout,
            )
            if resp.status_code == 404:
                # Fallback for older Ollama versions that only expose /api/embeddings
                for text in batch:
                    legacy = self.session.post(
                        f"{self.base_url}/api/embeddings",
                        json={"model": self.model, "prompt": text},
                        timeout=self.timeout,
                    )
                    legacy.raise_for_status()
                    all_embeddings.append(legacy.json()["embedding"])
                continue
            resp.raise_for_status()
            data = resp.json()
            embeddings = data.get("embeddings")
            if not isinstance(embeddings, list) or len(embeddings) != len(batch):
                raise ValueError("Unexpected Ollama /api/embed response shape")
            all_embeddings.extend(embeddings)
        return all_embeddings


class OpenAIEmbeddingClient(BaseEmbeddingClient):
    """Calls OpenAI-compatible /v1/embeddings endpoint."""

    def __init__(self, config: Dict[str, Any]):
        self.api_key = config.get("openai_api_key") or os.environ.get("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError("openai_api_key is required for OpenAI embeddings (or set OPENAI_API_KEY)")
        self.base_url = str(config.get("openai_base_url", "https://api.openai.com/v1")).rstrip("/")
        self.model = str(config.get("embedding_model", "text-embedding-3-small"))
        self.batch_size = max(1, int(config.get("embedding_batch_size", 32)))
        self.timeout = int(config.get("openai_timeout", 60))
        self.session = requests.Session()
        self.session.verify = config.get("ssl_verify", True)

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        items = list(texts)
        if not items:
            return []
        all_embeddings: List[List[float]] = []
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            resp = self.session.post(
                f"{self.base_url}/embeddings",
                headers=headers,
                json={"model": self.model, "input": batch},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            rows = sorted(resp.json()["data"], key=lambda r: r["index"])
            all_embeddings.extend(r["embedding"] for r in rows)
        return all_embeddings


class SentenceTransformerEmbeddingClient(BaseEmbeddingClient):
    """Local sentence-transformers embedding client (loaded once in __init__)."""

    def __init__(self, config: Dict[str, Any]):
        from sentence_transformers import SentenceTransformer  # type: ignore

        self.model_name = str(config.get("embedding_model", "BAAI/bge-base-en-v1.5"))
        self.batch_size = max(1, int(config.get("embedding_batch_size", 32)))
        self.model = SentenceTransformer(self.model_name)

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        items = list(texts)
        if not items:
            return []
        vectors = self.model.encode(
            items,
            batch_size=self.batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [vec.tolist() for vec in vectors]


class CrossEncoderReranker:
    """Optional local cross-encoder reranker (requires sentence-transformers)."""

    def __init__(self, model_name: str):
        from sentence_transformers import CrossEncoder  # type: ignore

        self.model_name = model_name
        self.model = CrossEncoder(model_name)

    def rerank(self, query: str, hits: Sequence[SearchHit], top_k: int) -> List[SearchHit]:
        if not hits:
            return []
        pairs = [(query, h.chunk.text) for h in hits]
        scores = self.model.predict(pairs)
        reranked: List[SearchHit] = []
        for hit, score in zip(hits, scores):
            reranked.append(
                SearchHit(
                    chunk=hit.chunk,
                    score=float(score),
                    fts_rank=hit.fts_rank,
                    vector_rank=hit.vector_rank,
                    rerank_score=float(score),
                )
            )
        reranked.sort(key=lambda h: h.score, reverse=True)
        return reranked[:top_k]


def create_embedding_client(config: Dict[str, Any]) -> Optional[BaseEmbeddingClient]:
    """Instantiate the configured embedding provider, or return None if disabled."""
    if not config.get("enable_vector_search", True):
        return None
    provider = str(config.get("embedding_provider", "ollama")).strip().lower()
    if provider in ("", "none", "off", "false"):
        return None
    if provider == "ollama":
        return OllamaEmbeddingClient(config)
    if provider == "openai":
        return OpenAIEmbeddingClient(config)
    if provider in ("sentence_transformers", "sentence-transformers", "huggingface", "local"):
        return SentenceTransformerEmbeddingClient(config)
    raise ValueError(f"Unsupported embedding_provider: {provider}")
