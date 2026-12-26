"""Document loaders for EPUB, PDF, text/Markdown, Calibre libraries, and paper-mentat results."""

import hashlib
import html
import json
import logging
import posixpath
import re
import sqlite3
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from xml.etree import ElementTree

from .models import DocumentRecord, DocumentSection

logger = logging.getLogger(__name__)

DEFAULT_EXTENSIONS = (".epub", ".pdf", ".txt", ".md")


class _XHTMLTextExtractor(HTMLParser):
    """Extract readable text and primary heading from EPUB XHTML content."""

    _SKIP_TAGS = {"script", "style", "head", "noscript"}
    _BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "section"}
    _HEADING_TAGS = {"h1", "h2", "h3"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_heading = False
        self._heading_parts: List[str] = []
        self.heading: Optional[str] = None
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t in self._BLOCK_TAGS:
            self._parts.append("\n\n" if t != "br" else "\n")
        if t in self._HEADING_TAGS and self.heading is None:
            self._in_heading = True
            self._heading_parts = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t in self._HEADING_TAGS and self._in_heading:
            self._in_heading = False
            candidate = re.sub(r"\s+", " ", "".join(self._heading_parts)).strip()
            if candidate:
                self.heading = candidate
        if t in self._BLOCK_TAGS:
            self._parts.append("\n\n" if t != "br" else "\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_heading:
            self._heading_parts.append(data)
        self._parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._parts))
        # Normalize horizontal whitespace per line and collapse excessive blank lines
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        joined = "\n".join(lines)
        return re.sub(r"\n{3,}", "\n\n", joined).strip()


def file_fingerprint(path: Path) -> Tuple[str, float, int]:
    """Return (sha256_hex, mtime, size_bytes) for incremental indexing checks."""
    stat = path.stat()
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest(), stat.st_mtime, stat.st_size


def make_doc_id(path: Path) -> str:
    """Create a deterministic document ID from the resolved file path."""
    norm = str(path.resolve()).replace("\\", "/").lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def _extract_year(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    m = re.search(r"\b(1[5-9]\d{2}|20\d{2})\b", str(raw))
    return int(m.group(1)) if m else None


# ── Format Loaders ────────────────────────────────────────────────────


def load_epub(path: Path) -> DocumentRecord:
    """Load an EPUB file using Python's stdlib zipfile + XML/HTML parsers."""
    title = path.stem
    authors: List[str] = []
    tags: List[str] = []
    year: Optional[int] = None
    sections: List[DocumentSection] = []

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())

        # Locate OPF package document
        opf_path: Optional[str] = None
        if "META-INF/container.xml" in names:
            try:
                container = ElementTree.fromstring(zf.read("META-INF/container.xml"))
                for elem in container.iter():
                    if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                        opf_path = elem.attrib["full-path"]
                        break
            except ElementTree.ParseError:
                pass
        if not opf_path:
            opf_candidates = [n for n in sorted(names) if n.lower().endswith(".opf")]
            opf_path = opf_candidates[0] if opf_candidates else None

        spine_files: List[str] = []
        if opf_path and opf_path in names:
            opf_dir = posixpath.dirname(opf_path)
            try:
                opf_root = ElementTree.fromstring(zf.read(opf_path))
                manifest: Dict[str, str] = {}
                for elem in opf_root.iter():
                    local = elem.tag.split("}")[-1].lower()
                    text_val = (elem.text or "").strip()
                    if local == "title" and text_val and title == path.stem:
                        title = text_val
                    elif local == "creator" and text_val:
                        authors.append(text_val)
                    elif local == "subject" and text_val:
                        tags.append(text_val)
                    elif local == "date" and year is None:
                        year = _extract_year(text_val)
                    elif local == "item":
                        item_id = elem.attrib.get("id")
                        href = elem.attrib.get("href")
                        media = (elem.attrib.get("media-type") or "").lower()
                        if item_id and href and ("html" in media or href.lower().endswith((".xhtml", ".html", ".htm"))):
                            full_href = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                            manifest[item_id] = full_href
                for elem in opf_root.iter():
                    if elem.tag.split("}")[-1].lower() == "itemref":
                        idref = elem.attrib.get("idref")
                        if idref and idref in manifest and manifest[idref] in names:
                            spine_files.append(manifest[idref])
            except ElementTree.ParseError:
                logger.warning("Failed to parse OPF metadata in %s", path)

        if not spine_files:
            spine_files = sorted(
                n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")) and not n.startswith("__MACOSX")
            )

        for idx, member in enumerate(spine_files, start=1):
            try:
                raw_html = zf.read(member).decode("utf-8", errors="replace")
            except KeyError:
                continue
            parser = _XHTMLTextExtractor()
            parser.feed(raw_html)
            text = parser.get_text()
            if text:
                label = parser.heading or f"Section {idx}"
                sections.append(DocumentSection(text=text, label=label, index=len(sections)))

    return DocumentRecord(
        doc_id=make_doc_id(path),
        file_path=str(path.resolve()),
        title=title,
        authors=authors,
        tags=tags,
        year=year,
        source_type="book",
        file_format=".epub",
        sections=sections,
    )


def load_pdf(path: Path) -> DocumentRecord:
    """Load a PDF file using PyMuPDF (fitz) if installed, falling back to pypdf."""
    title = path.stem
    authors: List[str] = []
    sections: List[DocumentSection] = []

    try:
        import fitz  # type: ignore

        with fitz.open(str(path)) as doc:
            meta = doc.metadata or {}
            if meta.get("title"):
                title = str(meta["title"]).strip() or title
            if meta.get("author"):
                authors = [a.strip() for a in re.split(r"[;,]", str(meta["author"])) if a.strip()]
            for page_idx, page in enumerate(doc, start=1):
                text = (page.get_text("text") or "").strip()
                if text:
                    sections.append(DocumentSection(text=text, label=f"Page {page_idx}", index=len(sections)))
    except ImportError:
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError as exc:
            raise ImportError(
                'PDF support requires "pypdf" or "pymupdf". Install with: pip install "book-mentat[pdf]"'
            ) from exc

        reader = PdfReader(str(path))
        meta = reader.metadata or {}
        raw_title = getattr(meta, "title", None) or (meta.get("/Title") if isinstance(meta, dict) else None)
        raw_author = getattr(meta, "author", None) or (meta.get("/Author") if isinstance(meta, dict) else None)
        if raw_title and str(raw_title).strip():
            title = str(raw_title).strip()
        if raw_author and str(raw_author).strip():
            authors = [a.strip() for a in re.split(r"[;,]", str(raw_author)) if a.strip()]
        for page_idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                sections.append(DocumentSection(text=text, label=f"Page {page_idx}", index=len(sections)))

    return DocumentRecord(
        doc_id=make_doc_id(path),
        file_path=str(path.resolve()),
        title=title,
        authors=authors,
        source_type="book",
        file_format=".pdf",
        sections=sections,
    )


def load_text(path: Path) -> DocumentRecord:
    """Load plain text or Markdown files, preserving Markdown heading sections."""
    content = path.read_text(encoding="utf-8", errors="replace")
    ext = path.suffix.lower()
    title = path.stem
    sections: List[DocumentSection] = []

    if ext == ".md":
        current_label: Optional[str] = None
        current_lines: List[str] = []
        for line in content.splitlines():
            heading_match = re.match(r"^(#{1,3})\s+(.+)$", line.strip())
            if heading_match:
                if current_lines:
                    body = "\n".join(current_lines).strip()
                    if body:
                        sections.append(DocumentSection(text=body, label=current_label, index=len(sections)))
                    current_lines = []
                heading_text = heading_match.group(2).strip()
                if heading_match.group(1) == "#" and title == path.stem:
                    title = heading_text
                current_label = heading_text
                current_lines.append(line)
            else:
                current_lines.append(line)
        if current_lines:
            body = "\n".join(current_lines).strip()
            if body:
                sections.append(DocumentSection(text=body, label=current_label, index=len(sections)))
    else:
        stripped = content.strip()
        if stripped:
            sections.append(DocumentSection(text=stripped, label=None, index=0))

    return DocumentRecord(
        doc_id=make_doc_id(path),
        file_path=str(path.resolve()),
        title=title,
        source_type="text",
        file_format=ext,
        sections=sections,
    )


def load_document(
    path: Path,
    metadata_override: Optional[Dict[str, Any]] = None,
) -> DocumentRecord:
    """Dispatch to the appropriate format loader and merge optional external metadata."""
    ext = path.suffix.lower()
    if ext == ".epub":
        doc = load_epub(path)
    elif ext == ".pdf":
        doc = load_pdf(path)
    elif ext in (".txt", ".md"):
        doc = load_text(path)
    else:
        raise ValueError(f"Unsupported file extension: {ext} ({path})")

    sha256, mtime, size = file_fingerprint(path)
    doc.sha256 = sha256
    doc.mtime = mtime
    doc.size = size

    if metadata_override:
        if metadata_override.get("title"):
            doc.title = str(metadata_override["title"]).strip()
        if metadata_override.get("authors"):
            doc.authors = list(metadata_override["authors"])
        if metadata_override.get("series"):
            doc.series = str(metadata_override["series"]).strip()
        if metadata_override.get("series_index") is not None:
            doc.series_index = float(metadata_override["series_index"])
        if metadata_override.get("tags"):
            existing = {t.lower() for t in doc.tags}
            for tag in metadata_override["tags"]:
                if tag and tag.lower() not in existing:
                    doc.tags.append(tag)
                    existing.add(tag.lower())
        if metadata_override.get("source_type"):
            doc.source_type = str(metadata_override["source_type"])
        if metadata_override.get("year") is not None:
            doc.year = int(metadata_override["year"])
        if metadata_override.get("doi"):
            doc.doi = str(metadata_override["doi"]).strip()
        if metadata_override.get("journal"):
            doc.journal = str(metadata_override["journal"]).strip()
        if metadata_override.get("calibre_id") is not None:
            doc.calibre_id = int(metadata_override["calibre_id"])
        if metadata_override.get("extra"):
            doc.extra.update(metadata_override["extra"])

    return doc


# ── Collection / Library Discovery ────────────────────────────────────


def discover_calibre_entries(
    library_dir: Path,
    preferred_formats: Sequence[str] = DEFAULT_EXTENSIONS,
) -> List[Tuple[Path, Dict[str, Any]]]:
    """Read a Calibre library's metadata.db and return (file_path, metadata) entries."""
    db_path = library_dir / "metadata.db"
    if not db_path.exists():
        raise FileNotFoundError(f"Calibre metadata.db not found in {library_dir}")

    pref_order = [ext.lstrip(".").lower() for ext in preferred_formats]
    entries: List[Tuple[Path, Dict[str, Any]]] = []

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        authors_by_book: Dict[int, List[str]] = {}
        for row in conn.execute(
            "SELECT bal.book, a.name FROM books_authors_link bal "
            "JOIN authors a ON a.id = bal.author ORDER BY bal.id"
        ):
            authors_by_book.setdefault(row["book"], []).append(row["name"])

        series_by_book: Dict[int, str] = {}
        for row in conn.execute(
            "SELECT bsl.book, s.name FROM books_series_link bsl "
            "JOIN series s ON s.id = bsl.series"
        ):
            series_by_book[row["book"]] = row["name"]

        tags_by_book: Dict[int, List[str]] = {}
        for row in conn.execute(
            "SELECT btl.book, t.name FROM books_tags_link btl "
            "JOIN tags t ON t.id = btl.tag ORDER BY t.name"
        ):
            tags_by_book.setdefault(row["book"], []).append(row["name"])

        formats_by_book: Dict[int, List[Tuple[str, str]]] = {}
        for row in conn.execute("SELECT book, format, name FROM data"):
            formats_by_book.setdefault(row["book"], []).append(
                ((row["format"] or "").lower(), row["name"] or "")
            )

        for book in conn.execute("SELECT id, title, path, pubdate, series_index FROM books ORDER BY id"):
            book_id = book["id"]
            rel_path = book["path"] or ""
            avail = formats_by_book.get(book_id, [])
            if not avail:
                continue

            # Select best available format by preference order
            chosen_path: Optional[Path] = None
            for fmt in pref_order:
                for avail_fmt, fname in avail:
                    if avail_fmt == fmt:
                        candidate = library_dir / rel_path / f"{fname}.{avail_fmt}"
                        if candidate.exists():
                            chosen_path = candidate
                            break
                if chosen_path:
                    break

            if not chosen_path:
                continue

            meta: Dict[str, Any] = {
                "title": book["title"],
                "authors": authors_by_book.get(book_id, []),
                "series": series_by_book.get(book_id),
                "series_index": book["series_index"] if book_id in series_by_book else None,
                "tags": tags_by_book.get(book_id, []),
                "year": _extract_year(book["pubdate"]),
                "calibre_id": book_id,
                "source_type": "calibre",
            }
            entries.append((chosen_path, meta))
    finally:
        conn.close()

    return entries


def _paper_mentat_stem(title: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title or "")
    cleaned = re.sub(r"[^\w\s-]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" .-")[:80].strip(" .-").lower()


def discover_paper_mentat_entries(results_dir: Path) -> List[Tuple[Path, Dict[str, Any]]]:
    """Match paper-mentat JSON result metadata with downloaded PDFs in results_dir."""
    meta_by_stem: Dict[str, Dict[str, Any]] = {}
    for json_file in sorted(results_dir.glob("*.json")):
        if json_file.name.startswith("."):
            continue
        try:
            payload = json.loads(json_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(payload, list):
            continue
        for item in payload:
            if not isinstance(item, dict):
                continue
            m = item.get("metadata")
            if not isinstance(m, dict) or not m.get("title"):
                continue
            stem = _paper_mentat_stem(m["title"])
            if not stem:
                continue
            meta_by_stem[stem] = {
                "title": m.get("title"),
                "authors": m.get("authors") or [],
                "doi": m.get("doi"),
                "year": m.get("publication_year"),
                "journal": m.get("journal"),
                "tags": m.get("keywords") or [],
                "source_type": "paper",
                "extra": {
                    "oa_status": m.get("oa_status"),
                    "oa_url": m.get("oa_url"),
                    "arxiv_id": m.get("arxiv_id"),
                    "abstract": m.get("abstract"),
                },
            }

    entries: List[Tuple[Path, Dict[str, Any]]] = []
    for pdf_path in sorted(results_dir.rglob("*.pdf")):
        stem_norm = _paper_mentat_stem(pdf_path.stem)
        # Match exact stem or stem with 8-char collision hash suffix (_deadbeef)
        meta = meta_by_stem.get(stem_norm)
        if not meta:
            without_hash = re.sub(r"_[0-9a-f]{8}$", "", stem_norm)
            meta = meta_by_stem.get(without_hash)
        if meta:
            entries.append((pdf_path, dict(meta)))
        else:
            entries.append((pdf_path, {"source_type": "paper"}))
    return entries


def discover_directory_entries(
    root_dir: Path,
    extensions: Iterable[str] = DEFAULT_EXTENSIONS,
    source_type: str = "book",
) -> List[Tuple[Path, Dict[str, Any]]]:
    """Recursively discover supported files under root_dir."""
    allowed = {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in extensions}
    if root_dir.is_file():
        return [(root_dir, {"source_type": source_type})] if root_dir.suffix.lower() in allowed else []
    entries: List[Tuple[Path, Dict[str, Any]]] = []
    for path in sorted(root_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in allowed:
            entries.append((path, {"source_type": source_type}))
    return entries
