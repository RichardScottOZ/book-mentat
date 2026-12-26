"""Tests for EPUB, Markdown/text, Calibre metadata.db, and paper-mentat loaders."""

import json
import sqlite3
import zipfile
from pathlib import Path

from book_mentat.loaders import (
    discover_calibre_entries,
    discover_paper_mentat_entries,
    load_document,
    load_epub,
    load_text,
)


def _create_sample_epub(path: Path, title: str = "Pandora's Legions", author: str = "Christopher Anvil") -> None:
    container_xml = """<?xml version="1.0"?>
    <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
      <rootfiles>
        <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
      </rootfiles>
    </container>"""

    opf_xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <package xmlns="http://www.idpf.org/2007/opf" version="2.0">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
        <dc:title>{title}</dc:title>
        <dc:creator>{author}</dc:creator>
        <dc:date>2002-04-01</dc:date>
        <dc:subject>Science Fiction</dc:subject>
      </metadata>
      <manifest>
        <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
        <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
      </manifest>
      <spine>
        <itemref idref="ch1"/>
        <itemref idref="ch2"/>
      </spine>
    </package>"""

    ch1 = """<html><head><title>Ignored</title><style>body{color:red}</style></head>
    <body><h1>Chapter 1: Interstellar Patrol</h1>
    <p>Vaughan Roberts joined the Interstellar Patrol aboard a starship.</p></body></html>"""

    ch2 = """<html><body><h2>Chapter 2: The Centran Threat</h2>
    <p>The patrol outmaneuvered the Centran fleet with clever tactics.</p></body></html>"""

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", opf_xml)
        zf.writestr("OEBPS/ch1.xhtml", ch1)
        zf.writestr("OEBPS/ch2.xhtml", ch2)


def test_load_epub_extracts_metadata_and_chapters(tmp_path):
    epub_path = tmp_path / "pandora.epub"
    _create_sample_epub(epub_path)

    doc = load_epub(epub_path)
    assert doc.title == "Pandora's Legions"
    assert doc.authors == ["Christopher Anvil"]
    assert doc.year == 2002
    assert doc.tags == ["Science Fiction"]
    assert len(doc.sections) == 2
    assert doc.sections[0].label == "Chapter 1: Interstellar Patrol"
    assert "Interstellar Patrol" in doc.sections[0].text
    assert "color:red" not in doc.sections[0].text
    assert doc.sections[1].label == "Chapter 2: The Centran Threat"


def test_load_markdown_splits_by_headings(tmp_path):
    md = tmp_path / "notes.md"
    md.write_text("# Geology Notes\nIntro text.\n\n## Prospectivity\nRandom forests work well.\n", encoding="utf-8")

    doc = load_text(md)
    assert doc.title == "Geology Notes"
    assert len(doc.sections) == 2
    assert doc.sections[0].label == "Geology Notes"
    assert doc.sections[1].label == "Prospectivity"


def test_discover_calibre_entries_reads_metadata_db_and_prefers_epub(tmp_path):
    lib = tmp_path / "Calibre Library"
    book_dir = lib / "Alastair Reynolds" / "Absolution Gap (42)"
    book_dir.mkdir(parents=True)
    epub_file = book_dir / "Absolution Gap - Alastair Reynolds.epub"
    mobi_file = book_dir / "Absolution Gap - Alastair Reynolds.mobi"
    _create_sample_epub(epub_file, title="Absolution Gap", author="Alastair Reynolds")
    mobi_file.write_bytes(b"fake mobi")

    db = sqlite3.connect(str(lib / "metadata.db"))
    db.executescript(
        """
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT, pubdate TEXT, series_index REAL);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INTEGER, author INTEGER);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (id INTEGER PRIMARY KEY, book INTEGER, series INTEGER);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (id INTEGER PRIMARY KEY, book INTEGER, tag INTEGER);
        CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT);

        INSERT INTO books VALUES (42, 'Absolution Gap', 'Alastair Reynolds/Absolution Gap (42)', '2003-10-01', 3.0);
        INSERT INTO authors VALUES (1, 'Alastair Reynolds');
        INSERT INTO books_authors_link VALUES (1, 42, 1);
        INSERT INTO series VALUES (1, 'Revelation Space');
        INSERT INTO books_series_link VALUES (1, 42, 1);
        INSERT INTO tags VALUES (1, 'Space Opera'), (2, 'Hard Sci-Fi');
        INSERT INTO books_tags_link VALUES (1, 42, 1), (2, 42, 2);
        INSERT INTO data VALUES (1, 42, 'MOBI', 'Absolution Gap - Alastair Reynolds');
        INSERT INTO data VALUES (2, 42, 'EPUB', 'Absolution Gap - Alastair Reynolds');
        """
    )
    db.commit()
    db.close()

    entries = discover_calibre_entries(lib)
    assert len(entries) == 1
    chosen_path, meta = entries[0]
    assert chosen_path == epub_file
    assert meta["title"] == "Absolution Gap"
    assert meta["authors"] == ["Alastair Reynolds"]
    assert meta["series"] == "Revelation Space"
    assert meta["series_index"] == 3.0
    assert meta["tags"] == ["Hard Sci-Fi", "Space Opera"]
    assert meta["year"] == 2003
    assert meta["source_type"] == "calibre"

    doc = load_document(chosen_path, metadata_override=meta)
    assert doc.series == "Revelation Space"
    assert doc.calibre_id == 42


def test_discover_paper_mentat_entries_matches_json_and_collision_hash(tmp_path):
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    results_json = results_dir / "results_20260101_120000.json"
    results_json.write_text(
        json.dumps(
            [
                {
                    "url": "https://doi.org/10.1016/j.oregeorev.2024.1",
                    "state": "completed",
                    "metadata": {
                        "title": "Deep Learning: Mineral Exploration",
                        "authors": ["Ada Lovelace", "Alan Turing"],
                        "doi": "10.1016/j.oregeorev.2024.1",
                        "publication_year": 2024,
                        "journal": "Ore Geology Reviews",
                        "keywords": ["mineral exploration", "GNN"],
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    pdf_file = results_dir / "Deep Learning Mineral Exploration_deadbeef.pdf"
    pdf_file.write_bytes(b"%PDF-1.7\n")

    entries = discover_paper_mentat_entries(results_dir)
    assert len(entries) == 1
    path, meta = entries[0]
    assert path == pdf_file
    assert meta["title"] == "Deep Learning: Mineral Exploration"
    assert meta["doi"] == "10.1016/j.oregeorev.2024.1"
    assert meta["journal"] == "Ore Geology Reviews"
    assert meta["year"] == 2024
    assert meta["source_type"] == "paper"
