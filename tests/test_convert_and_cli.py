"""Tests for parallel ebook conversion and CLI commands."""

import json
import subprocess
from unittest.mock import patch

import pytest

from book_mentat.cli import main
from book_mentat.convert import convert_library


def test_convert_library_preserves_dots_and_structure(tmp_path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    sub = in_dir / "A. Bertram Chandler"
    sub.mkdir(parents=True)

    # Filename with multiple dots (used to break legacy cut -d. -f1)
    mobi = sub / "A. Bertram Chandler - Rim Gods.mobi"
    mobi.write_bytes(b"mobi-data")
    epub = sub / "A. Bertram Chandler - Star Courier.epub"
    epub.write_bytes(b"epub-data")
    cover = sub / "cover.jpg"
    cover.write_bytes(b"jpg-data")

    dry = convert_library(in_dir, out_dir, dry_run=True)
    assert dry["would_convert"] == 1
    assert dry["would_copy"] == 1
    assert dry["skipped"] == 1

    def _fake_run(cmd, **kwargs):
        # Write converted output file
        out_path = cmd[2]
        with open(out_path, "wb") as f:
            f.write(b"converted-epub")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("book_mentat.convert.shutil.which", return_value="/usr/bin/ebook-convert"), patch(
        "book_mentat.convert.subprocess.run", side_effect=_fake_run
    ):
        summary = convert_library(in_dir, out_dir, workers=2)

    assert summary["converted"] == 1
    assert summary["copied"] == 1
    assert summary["failed"] == 0
    assert (out_dir / "A. Bertram Chandler" / "A. Bertram Chandler - Rim Gods.epub").exists()
    assert (out_dir / "A. Bertram Chandler" / "A. Bertram Chandler - Star Courier.epub").exists()
    assert not (out_dir / "A. Bertram Chandler" / "cover.epub").exists()


def test_cli_ingest_query_list_status_and_convert(tmp_path, capsys):
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    (lib_dir / "dune.md").write_text(
        "# Dune Notes\nMentats are human computers trained in logic on Arrakis.\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "data"

    # Ingest (FTS5 only)
    main(["--data-dir", str(data_dir), "ingest", str(lib_dir), "--no-vectors", "--json"])
    ingest_out = json.loads(capsys.readouterr().out)
    assert ingest_out["indexed"] == 1

    # Status
    main(["--data-dir", str(data_dir), "status", "--json"])
    status_out = json.loads(capsys.readouterr().out)
    assert status_out["documents"] == 1
    assert status_out["chunks"] >= 1

    # List
    main(["--data-dir", str(data_dir), "list", "--json"])
    list_out = json.loads(capsys.readouterr().out)
    assert list_out[0]["title"] == "Dune Notes"

    # Query --search-only
    main(["--data-dir", str(data_dir), "query", "human computers Arrakis", "--mode", "fts", "--search-only", "--json"])
    query_out = json.loads(capsys.readouterr().out)
    assert len(query_out["hits"]) == 1
    assert "Mentats" in query_out["hits"][0]["chunk"]["text"]

    # Convert --dry-run
    main(["convert", str(lib_dir), str(tmp_path / "conv"), "--dry-run", "--json"])
    conv_out = json.loads(capsys.readouterr().out)
    assert conv_out["dry_run"] is True


def test_cli_missing_config_exits_nonzero():
    with pytest.raises(SystemExit) as exc:
        main(["--config", "missing_config_999.yaml", "status"])
    assert exc.value.code == 1
