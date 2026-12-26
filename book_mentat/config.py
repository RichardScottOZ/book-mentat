"""Configuration loading and environment variable fallbacks."""

import os
from typing import Any, Dict, Optional

import yaml

DEFAULT_CONFIG: Dict[str, Any] = {
    "data_dir": "data",
    "collection": "library",
    "chunk_size": 1000,
    "chunk_overlap": 150,
    "supported_extensions": [".epub", ".pdf", ".txt", ".md"],
    "enable_vector_search": True,
    "top_k": 6,
    "rrf_k": 60,
    "max_context_chars": 12000,
    "embedding_provider": "ollama",
    "embedding_model": "nomic-embed-text",
    "embedding_batch_size": 32,
    "reranker_model": "",
    "llm_provider": "ollama",
    "ollama_base_url": "http://localhost:11434",
    "ollama_model": "llama3.2",
    "ollama_timeout": 120,
    "openai_api_key": "",
    "openai_base_url": "https://api.openai.com/v1",
    "openai_model": "gpt-4o-mini",
    "openai_timeout": 60,
    "ssl_verify": True,
}


def load_config(
    config_path: Optional[str] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Load configuration from defaults, optional YAML file, env vars, and overrides."""
    config = dict(DEFAULT_CONFIG)
    if config_path and os.path.exists(config_path):
        with open(config_path, encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
            if isinstance(loaded, dict):
                config.update(loaded)

    # Env var fallbacks
    if os.environ.get("BOOK_MENTAT_DATA_DIR") and (
        not config_path or config.get("data_dir") == DEFAULT_CONFIG["data_dir"]
    ):
        config["data_dir"] = os.environ["BOOK_MENTAT_DATA_DIR"].strip()
    if os.environ.get("OLLAMA_BASE_URL") and config.get("ollama_base_url") == DEFAULT_CONFIG["ollama_base_url"]:
        config["ollama_base_url"] = os.environ["OLLAMA_BASE_URL"].strip()
    if not config.get("openai_api_key"):
        env_key = os.environ.get("OPENAI_API_KEY")
        if env_key:
            config["openai_api_key"] = env_key.strip()

    if overrides:
        for k, v in overrides.items():
            if v is not None:
                config[k] = v

    return config
