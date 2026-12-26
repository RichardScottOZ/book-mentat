"""Data models for book-mentat documents, chunks, filters, and query results."""

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class DocumentSection:
    """A logical section of a document (e.g., an EPUB chapter or PDF page)."""

    text: str
    label: Optional[str] = None
    index: int = 0


@dataclass
class DocumentRecord:
    """A normalized document extracted from EPUB, PDF, Calibre, text, or paper-mentat."""

    doc_id: str
    file_path: str
    title: str
    authors: List[str] = field(default_factory=list)
    series: Optional[str] = None
    series_index: Optional[float] = None
    tags: List[str] = field(default_factory=list)
    source_type: str = "book"
    file_format: str = ""
    sha256: str = ""
    mtime: float = 0.0
    size: int = 0
    year: Optional[int] = None
    doi: Optional[str] = None
    journal: Optional[str] = None
    calibre_id: Optional[int] = None
    extra: Dict[str, Any] = field(default_factory=dict)
    sections: List[DocumentSection] = field(default_factory=list)

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "file_path": self.file_path,
            "title": self.title,
            "authors": self.authors,
            "series": self.series,
            "series_index": self.series_index,
            "tags": self.tags,
            "source_type": self.source_type,
            "file_format": self.file_format,
            "year": self.year,
            "doi": self.doi,
            "journal": self.journal,
            "calibre_id": self.calibre_id,
        }


@dataclass
class TextChunk:
    """An indexed chunk of text carrying bibliographic metadata."""

    chunk_id: str
    doc_id: str
    text: str
    chunk_index: int
    section_label: Optional[str] = None
    title: str = ""
    authors: List[str] = field(default_factory=list)
    series: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    source_type: str = "book"
    file_path: str = ""
    year: Optional[int] = None
    doi: Optional[str] = None
    journal: Optional[str] = None

    def citation(self) -> str:
        """Format a human-readable citation string."""
        parts = [self.title or self.file_path]
        if self.authors:
            author_str = ", ".join(self.authors[:3])
            if len(self.authors) > 3:
                author_str += " et al."
            parts.append(author_str)
        if self.series:
            parts.append(f"Series: {self.series}")
        if self.year:
            parts.append(str(self.year))
        if self.section_label:
            parts.append(self.section_label)
        return " — ".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SearchFilter:
    """Metadata filters applied during retrieval."""

    author: Optional[str] = None
    series: Optional[str] = None
    tag: Optional[str] = None
    title: Optional[str] = None
    source_type: Optional[str] = None
    year_min: Optional[int] = None
    year_max: Optional[int] = None

    def is_empty(self) -> bool:
        return not any(
            v is not None and v != ""
            for v in (
                self.author,
                self.series,
                self.tag,
                self.title,
                self.source_type,
                self.year_min,
                self.year_max,
            )
        )


@dataclass
class SearchHit:
    """A single retrieved chunk with fused ranking details."""

    chunk: TextChunk
    score: float
    fts_rank: Optional[int] = None
    vector_rank: Optional[int] = None
    rerank_score: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "score": self.score,
            "fts_rank": self.fts_rank,
            "vector_rank": self.vector_rank,
            "rerank_score": self.rerank_score,
            "citation": self.chunk.citation(),
            "chunk": self.chunk.to_dict(),
        }


@dataclass
class QueryResult:
    """Complete response from a retrieval or RAG query."""

    query: str
    answer: Optional[str]
    hits: List[SearchHit]
    model: Optional[str] = None
    mode: str = "hybrid"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "answer": self.answer,
            "model": self.model,
            "mode": self.mode,
            "hits": [h.to_dict() for h in self.hits],
        }
