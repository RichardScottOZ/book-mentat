# book-mentat

Hybrid local RAG and full-text search for personal ebook collections (Calibre libraries, EPUBs, PDFs, RPG rulebooks, Markdown/text) and companion `paper-mentat` academic paper folders.

> Looking for the original 2024 experimental scripts, LlamaIndex tests, and AWS Lithops Dockerfiles? They are preserved under [legacy/](legacy/).

## Features

- **Direct library loaders** — no heavy framework boilerplate:
  - **Calibre libraries**: reads `metadata.db` directly to attach `title`, `authors`, `series`, `series_index`, `tags`, and publication year to every chunk.
  - **EPUB**: stdlib-only extraction preserving OPF metadata and chapter headings in spine order.
  - **PDF**: page-by-page extraction via `pymupdf` (`fitz`) or `pypdf`.
  - **Markdown & plain text**: preserves Markdown heading citations.
  - **`paper-mentat` results**: reads `paper-mentat` JSON metadata alongside downloaded open-access PDFs (DOI, authors, journal, year, keywords).
- **Incremental indexing**: SQLite manifest tracks file `mtime`, `size`, and `sha256` so re-running `ingest` skips unchanged books and cleanly replaces modified ones.
- **Hybrid retrieval (BM25 + Vectors + RRF)**:
  - **SQLite FTS5** (built-in, zero extra dependencies) excels at exact proper nouns, spaceship names, spell names, DOIs, and author/series queries.
  - **ChromaDB dense vectors** (optional, via Ollama `nomic-embed-text`, local `sentence-transformers`, or OpenAI-compatible embeddings) captures semantic similarity.
  - Combined with **Reciprocal Rank Fusion (RRF)** and optional local cross-encoder reranking.
  - **Metadata filtering** by `--author`, `--series`, `--tag`, `--title`, `--source-type`, and `--year-min`/`--year-max`.
- **Grounded Q&A with citations**: Ollama (`/api/chat`) or OpenAI-compatible APIs answer with inline `[1]` citations pointing to exact book, chapter, or page—or use `--search-only` for instant retrieval without an LLM.
- **Parallel ebook converter**: `book-mentat convert` wraps Calibre's `ebook-convert` in parallel while preserving full filenames and folder structure.

## Install

```bash
# Minimal (EPUB, Markdown/text, Calibre metadata.db, SQLite FTS5, Ollama/OpenAI APIs)
pip install -e .

# With PDF + ChromaDB vector search
pip install -e ".[pdf,vector]"

# Everything (PDF + ChromaDB + local sentence-transformers/reranker + pytest)
pip install -e ".[all,dev]"
```

## Quick Start

```bash
# 1. Ingest a Calibre library (auto-detects metadata.db)
book-mentat ingest "/path/to/Calibre Library"

# 2. Ingest a paper-mentat results folder into the same or separate collection
book-mentat --collection papers ingest "../paper-mentat/results"

# 3. Search instantly without an LLM (BM25 + vectors if enabled)
book-mentat query "lighthugger ships" --author "Alastair Reynolds" --search-only

# 4. Ask a grounded question via Ollama (defaults to llama3.2)
book-mentat query "List the lighthuggers mentioned in Absolution Gap" --series "Revelation Space"

# 5. Inspect index status and list indexed books
book-mentat status
book-mentat list --author "Chandler"

# 6. Convert legacy MOBI/AZW3/PRC ebooks to EPUB in parallel
book-mentat convert "/path/to/Calibre Library" "/path/to/converted_epubs" --workers 4
```

Or run directly as a module:

```bash
python -m book_mentat.cli status
```

## Configuration

Copy or edit [config.yaml](config.yaml):

```yaml
data_dir: "data"
collection: "library"

# Retrieval
enable_vector_search: true
top_k: 6

# Embeddings: "ollama", "sentence_transformers", "openai", or "none"
embedding_provider: "ollama"
embedding_model: "nomic-embed-text"

# Optional cross-encoder reranker (requires sentence-transformers)
reranker_model: ""

# LLM for Q&A: "ollama" or "openai"
llm_provider: "ollama"
ollama_base_url: "http://localhost:11434"
ollama_model: "llama3.2"
```

### Environment Variables

- `BOOK_MENTAT_DATA_DIR` — default index directory
- `OLLAMA_BASE_URL` — Ollama server URL
- `OPENAI_API_KEY` — API key for OpenAI-compatible embeddings/LLM

If `chromadb` is not installed or Ollama is offline during indexing/search, `book-mentat` degrades gracefully to SQLite FTS5 full-text search so your library remains searchable.

## Python API

```python
from book_mentat import BookMentat, SearchFilter

with BookMentat("config.yaml") as mentat:
    stats = mentat.ingest("/path/to/Calibre Library")
    res = mentat.query(
        "What battles did Druss the Legend fight in?",
        filters=SearchFilter(author="Gemmell"),
        search_only=False,
    )
    print(res.answer)
    for hit in res.hits:
        print(hit.chunk.citation(), hit.score)
```

## Testing

```bash
pytest
```
