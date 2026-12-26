"""book-mentat: Hybrid local RAG and full-text search for ebook, PDF, and paper libraries."""

from book_mentat.config import DEFAULT_CONFIG, load_config
from book_mentat.engine import BookMentat
from book_mentat.models import (
    DocumentRecord,
    DocumentSection,
    QueryResult,
    SearchFilter,
    SearchHit,
    TextChunk,
)

__all__ = [
    "BookMentat",
    "DEFAULT_CONFIG",
    "DocumentRecord",
    "DocumentSection",
    "QueryResult",
    "SearchFilter",
    "SearchHit",
    "TextChunk",
    "load_config",
]
