"""LLM clients (Ollama and OpenAI-compatible) for grounded RAG Q&A with citations."""

import logging
import os
from typing import Any, Dict, List, Sequence

import requests

from .models import SearchHit

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are book-mentat, a precise research and library assistant. "
    "Answer the user's question using ONLY the numbered source excerpts provided below. "
    "Cite supporting sources inline with bracketed numbers like [1], [2]. "
    "If the excerpts do not contain enough information to answer, clearly state what is missing "
    "rather than guessing or inventing facts."
)


def build_rag_messages(
    query: str,
    hits: Sequence[SearchHit],
    max_context_chars: int = 12000,
) -> List[Dict[str, str]]:
    """Build system + user messages with numbered source excerpts bounded by max_context_chars."""
    blocks: List[str] = []
    used_chars = 0
    for idx, hit in enumerate(hits, start=1):
        header = f"[{idx}] {hit.chunk.citation()}"
        body = hit.chunk.text.strip()
        block = f"{header}\n{body}"
        if used_chars + len(block) > max_context_chars and blocks:
            break
        blocks.append(block)
        used_chars += len(block) + 2

    context = "\n\n---\n\n".join(blocks)
    user_content = f"Sources:\n\n{context}\n\nQuestion: {query}"
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


class BaseLLMClient:
    model: str = ""

    def answer(
        self,
        query: str,
        hits: Sequence[SearchHit],
        max_context_chars: int = 12000,
    ) -> str:
        raise NotImplementedError


class OllamaLLMClient(BaseLLMClient):
    """Calls Ollama's /api/chat endpoint."""

    def __init__(self, config: Dict[str, Any]):
        self.base_url = str(config.get("ollama_base_url", "http://localhost:11434")).rstrip("/")
        self.model = str(config.get("ollama_model", "llama3.2"))
        self.timeout = int(config.get("ollama_timeout", 120))
        self.ssl_verify = config.get("ssl_verify", True)

    def answer(
        self,
        query: str,
        hits: Sequence[SearchHit],
        max_context_chars: int = 12000,
    ) -> str:
        messages = build_rag_messages(query, hits, max_context_chars=max_context_chars)
        resp = requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {"temperature": 0.1},
            },
            timeout=self.timeout,
            verify=self.ssl_verify,
        )
        resp.raise_for_status()
        data = resp.json()
        return (data.get("message") or {}).get("content", "").strip()


class OpenAILLMClient(BaseLLMClient):
    """Calls OpenAI-compatible /v1/chat/completions endpoint."""

    def __init__(self, config: Dict[str, Any]):
        self.api_key = config.get("openai_api_key") or os.environ.get("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError("openai_api_key is required for OpenAI LLM (or set OPENAI_API_KEY)")
        self.base_url = str(config.get("openai_base_url", "https://api.openai.com/v1")).rstrip("/")
        self.model = str(config.get("openai_model", "gpt-4o-mini"))
        self.timeout = int(config.get("openai_timeout", 60))
        self.ssl_verify = config.get("ssl_verify", True)

    def answer(
        self,
        query: str,
        hits: Sequence[SearchHit],
        max_context_chars: int = 12000,
    ) -> str:
        messages = build_rag_messages(query, hits, max_context_chars=max_context_chars)
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "messages": messages,
                "temperature": 0.1,
            },
            timeout=self.timeout,
            verify=self.ssl_verify,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()


def create_llm_client(config: Dict[str, Any]) -> BaseLLMClient:
    provider = str(config.get("llm_provider", "ollama")).strip().lower()
    if provider == "ollama":
        return OllamaLLMClient(config)
    if provider == "openai":
        return OpenAILLMClient(config)
    raise ValueError(f"Unsupported llm_provider: {provider}")
