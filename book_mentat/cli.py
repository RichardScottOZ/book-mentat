"""Command-line interface for book-mentat."""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from book_mentat.convert import convert_library
from book_mentat.engine import BookMentat
from book_mentat.models import SearchFilter


def _configure_console_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass


def _add_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--author", help="Filter by author (case-insensitive substring)")
    parser.add_argument("--series", help="Filter by series (case-insensitive substring)")
    parser.add_argument("--tag", help="Filter by tag/keyword (case-insensitive substring)")
    parser.add_argument("--title", help="Filter by title (case-insensitive substring)")
    parser.add_argument("--source-type", help="Filter by source type (e.g. calibre, book, paper, game)")
    parser.add_argument("--year-min", type=int, help="Minimum publication year")
    parser.add_argument("--year-max", type=int, help="Maximum publication year")


def _filter_from_args(args: argparse.Namespace) -> SearchFilter:
    return SearchFilter(
        author=getattr(args, "author", None),
        series=getattr(args, "series", None),
        tag=getattr(args, "tag", None),
        title=getattr(args, "title", None),
        source_type=getattr(args, "source_type", None),
        year_min=getattr(args, "year_min", None),
        year_max=getattr(args, "year_max", None),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="book-mentat",
        description="Hybrid local RAG and full-text search for ebooks, Calibre libraries, PDFs, and paper-mentat collections",
    )
    parser.add_argument("--config", help="Path to YAML config file")
    parser.add_argument("--data-dir", help="Directory for index.db and ChromaDB storage")
    parser.add_argument("--collection", help="Collection name (default: library)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")

    sub = parser.add_subparsers(dest="command", required=True)

    # ingest
    p_ingest = sub.add_parser("ingest", help="Incrementally ingest books, Calibre libraries, or paper-mentat results")
    p_ingest.add_argument("path", help="File, folder, Calibre library dir, or paper-mentat results dir")
    p_ingest.add_argument(
        "--mode",
        choices=["auto", "calibre", "paper_mentat", "directory"],
        default="auto",
        help="Ingestion mode (default: auto-detect)",
    )
    p_ingest.add_argument(
        "--source-type",
        default="book",
        help="Source label for directory mode (default: book)",
    )
    p_ingest.add_argument("--force", action="store_true", help="Re-index unchanged files")
    p_ingest.add_argument("--no-vectors", action="store_true", help="Skip embeddings/ChromaDB (FTS5 only)")
    p_ingest.add_argument("--json", action="store_true", dest="as_json", help="Output summary as JSON")

    # query
    p_query = sub.add_parser("query", help="Search the library and optionally generate a cited LLM answer")
    p_query.add_argument("question", help="Natural-language question or keywords")
    p_query.add_argument("--top-k", type=int, help="Number of passages to retrieve")
    p_query.add_argument(
        "--mode",
        choices=["hybrid", "fts", "vector"],
        default="hybrid",
        help="Retrieval mode (default: hybrid)",
    )
    p_query.add_argument("--search-only", action="store_true", help="Return matching passages without calling an LLM")
    p_query.add_argument("--llm-provider", choices=["ollama", "openai"], help="Override LLM provider")
    p_query.add_argument("--model", help="Override LLM model name")
    p_query.add_argument("--json", action="store_true", dest="as_json", help="Output result as JSON")
    _add_filter_args(p_query)

    # status
    p_status = sub.add_parser("status", help="Show index statistics")
    p_status.add_argument("--json", action="store_true", dest="as_json", help="Output stats as JSON")

    # list
    p_list = sub.add_parser("list", help="List indexed documents")
    p_list.add_argument("--limit", type=int, default=50, help="Max documents to show (default: 50)")
    p_list.add_argument("--json", action="store_true", dest="as_json", help="Output documents as JSON")
    _add_filter_args(p_list)

    # convert
    p_conv = sub.add_parser("convert", help="Convert legacy ebooks (mobi/azw3/prc/etc.) via Calibre's ebook-convert")
    p_conv.add_argument("input_dir", help="Source ebook directory")
    p_conv.add_argument("output_dir", help="Destination directory for converted ebooks")
    p_conv.add_argument("--format", default="epub", dest="target_format", help="Target format (default: epub)")
    p_conv.add_argument("--workers", type=int, default=4, help="Parallel worker threads (default: 4)")
    p_conv.add_argument("--dry-run", action="store_true", help="Preview files to copy/convert without writing")
    p_conv.add_argument("--json", action="store_true", dest="as_json", help="Output summary as JSON")

    return parser


def _build_overrides(args: argparse.Namespace) -> Dict[str, Any]:
    overrides: Dict[str, Any] = {}
    if args.data_dir:
        overrides["data_dir"] = args.data_dir
    if args.collection:
        overrides["collection"] = args.collection
    if getattr(args, "no_vectors", False):
        overrides["enable_vector_search"] = False
    if getattr(args, "llm_provider", None):
        overrides["llm_provider"] = args.llm_provider
    if getattr(args, "model", None):
        provider = getattr(args, "llm_provider", None)
        if provider == "openai":
            overrides["openai_model"] = args.model
        else:
            overrides["ollama_model"] = args.model
            overrides["openai_model"] = args.model
    return overrides


def main(argv: Optional[List[str]] = None) -> None:
    _configure_console_output()
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.config and not Path(args.config).exists():
        print(f"Error: Config file not found: {args.config}", file=sys.stderr)
        sys.exit(1)

    if args.command == "convert":
        try:
            summary = convert_library(
                input_dir=Path(args.input_dir),
                output_dir=Path(args.output_dir),
                target_format=args.target_format,
                workers=args.workers,
                dry_run=args.dry_run,
            )
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        if args.as_json:
            print(json.dumps(summary, indent=2))
        elif summary.get("dry_run"):
            print(
                f"Dry run: would convert {summary['would_convert']}, "
                f"copy {summary['would_copy']}, skip {summary['skipped']}"
            )
        else:
            print(
                f"Converted: {summary['converted']} | Copied: {summary['copied']} | "
                f"Skipped: {summary['skipped']} | Failed: {summary['failed']}"
            )
        return

    overrides = _build_overrides(args)
    with BookMentat(config_path=args.config, config_overrides=overrides) as mentat:
        if args.command == "ingest":
            try:
                summary = mentat.ingest(
                    path=args.path,
                    mode=args.mode,
                    force=args.force,
                    source_type=args.source_type,
                )
            except Exception as e:
                print(f"Error: {e}", file=sys.stderr)
                sys.exit(1)
            if args.as_json:
                print(json.dumps(summary, indent=2))
            else:
                print(
                    f"Ingest ({summary['mode']}): indexed {summary['indexed']}/{summary['discovered']} "
                    f"(skipped {summary['skipped']}, failed {summary['failed']}), "
                    f"chunks added: {summary['chunks_added']}, vector chunks: {summary['vector_indexed']}"
                )
                for err in summary["errors"][:5]:
                    print(f"  Error: {err}", file=sys.stderr)

        elif args.command == "query":
            filters = _filter_from_args(args)
            try:
                result = mentat.query(
                    query=args.question,
                    top_k=args.top_k,
                    filters=filters,
                    mode=args.mode,
                    search_only=args.search_only,
                )
            except Exception as e:
                print(f"Error: {e}", file=sys.stderr)
                sys.exit(1)

            if args.as_json:
                print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
                return

            if not result.hits:
                print("No matching passages found.")
                return

            if result.answer:
                print(f"Answer ({result.model or 'llm'} | {result.mode} search):\n")
                print(result.answer)
                print("\nSources:")
            else:
                print(f"Top {len(result.hits)} matches ({result.mode} search):\n")

            for idx, hit in enumerate(result.hits, start=1):
                snippet = " ".join(hit.chunk.text.split())
                if len(snippet) > 260:
                    snippet = snippet[:257] + "..."
                print(f"  [{idx}] {hit.chunk.citation()} (score: {hit.score:.4f})")
                if args.search_only:
                    print(f"      {snippet}\n")

        elif args.command == "status":
            info = mentat.status()
            if args.as_json:
                print(json.dumps(info, indent=2))
            else:
                print(f"Collection:    {info['collection']}")
                print(f"Documents:     {info['documents']}")
                print(f"Chunks (FTS5): {info['chunks']}")
                print(f"Vector store:  {'enabled' if info['vector_enabled'] else 'disabled'} ({info['vector_chunks']} chunks)")
                if info["by_source"]:
                    print("By source:     " + ", ".join(f"{k}={v}" for k, v in sorted(info["by_source"].items())))
                if info["by_format"]:
                    print("By format:     " + ", ".join(f"{k}={v}" for k, v in sorted(info["by_format"].items())))
                print(f"Database:      {info['db_path']}")

        elif args.command == "list":
            filters = _filter_from_args(args)
            docs = mentat.list_documents(filters=filters, limit=args.limit)
            if args.as_json:
                print(json.dumps(docs, indent=2, ensure_ascii=False))
            elif not docs:
                print("No indexed documents match.")
            else:
                for d in docs:
                    authors = ", ".join(d["authors"]) if d["authors"] else "Unknown"
                    series = f" [{d['series']}]" if d["series"] else ""
                    year = f" ({d['year']})" if d["year"] else ""
                    print(f"- {d['title']}{series}{year} — {authors} [{d['source_type']}, {d['chunk_count']} chunks]")


if __name__ == "__main__":
    main()
