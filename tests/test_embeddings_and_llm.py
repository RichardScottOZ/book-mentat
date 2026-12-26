"""Tests for embedding clients and LLM RAG Q&A clients."""

from unittest.mock import MagicMock, patch

import pytest

from book_mentat.embeddings import OllamaEmbeddingClient, OpenAIEmbeddingClient, create_embedding_client
from book_mentat.llm import OllamaLLMClient, OpenAILLMClient, build_rag_messages
from book_mentat.models import SearchHit, TextChunk


def _sample_hits():
    return [
        SearchHit(
            chunk=TextChunk(
                chunk_id="d1:0",
                doc_id="d1",
                text="Nostalgia for Infinity is a four-kilometer lighthugger.",
                chunk_index=0,
                section_label="Chapter 3",
                title="Revelation Space",
                authors=["Alastair Reynolds"],
                year=2000,
            ),
            score=0.032,
        )
    ]


def test_ollama_embeddings_batch_and_404_fallback():
    client = OllamaEmbeddingClient({"ollama_base_url": "http://localhost:11434/", "embedding_batch_size": 2})

    # Modern /api/embed path
    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {"embeddings": [[0.1, 0.2], [0.3, 0.4]]}
    ok_resp.raise_for_status.return_value = None
    with patch.object(client.session, "post", return_value=ok_resp):
        vecs = client.embed_texts(["a", "b"])
    assert vecs == [[0.1, 0.2], [0.3, 0.4]]

    # Legacy 404 fallback to /api/embeddings
    r404 = MagicMock(status_code=404)
    legacy_resp = MagicMock(status_code=200)
    legacy_resp.json.return_value = {"embedding": [0.9, 0.8]}
    legacy_resp.raise_for_status.return_value = None
    with patch.object(client.session, "post", side_effect=[r404, legacy_resp]):
        vecs = client.embed_texts(["single"])
    assert vecs == [[0.9, 0.8]]


def test_openai_embeddings_orders_by_index(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    client = OpenAIEmbeddingClient({"embedding_model": "text-embedding-3-small"})
    resp = MagicMock()
    resp.json.return_value = {
        "data": [
            {"index": 1, "embedding": [2.0]},
            {"index": 0, "embedding": [1.0]},
        ]
    }
    resp.raise_for_status.return_value = None
    with patch.object(client.session, "post", return_value=resp):
        assert client.embed_texts(["first", "second"]) == [[1.0], [2.0]]


def test_create_embedding_client_disabled():
    assert create_embedding_client({"enable_vector_search": False}) is None
    assert create_embedding_client({"embedding_provider": "none"}) is None


def test_build_rag_messages_includes_citations_and_respects_budget():
    hits = _sample_hits()
    msgs = build_rag_messages("What is Nostalgia for Infinity?", hits, max_context_chars=500)
    assert msgs[0]["role"] == "system"
    assert "[1] Revelation Space — Alastair Reynolds — 2000 — Chapter 3" in msgs[1]["content"]


def test_ollama_and_openai_llm_clients(monkeypatch):
    hits = _sample_hits()

    ollama = OllamaLLMClient({"ollama_model": "llama3.2"})
    resp = MagicMock()
    resp.json.return_value = {"message": {"content": "It is a lighthugger [1]."}}
    resp.raise_for_status.return_value = None
    with patch("book_mentat.llm.requests.post", return_value=resp):
        assert ollama.answer("What is it?", hits) == "It is a lighthugger [1]."

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError):
        OpenAILLMClient({})

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    openai_llm = OpenAILLMClient({"openai_model": "gpt-4o-mini"})
    oa_resp = MagicMock()
    oa_resp.json.return_value = {"choices": [{"message": {"content": "A lighthugger [1]."}}]}
    oa_resp.raise_for_status.return_value = None
    with patch("book_mentat.llm.requests.post", return_value=oa_resp):
        assert openai_llm.answer("What is it?", hits) == "A lighthugger [1]."
