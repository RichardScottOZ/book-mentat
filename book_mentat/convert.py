"""Cross-platform parallel ebook converter wrapping Calibre's ebook-convert."""

import logging
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Set

logger = logging.getLogger(__name__)

CONVERTIBLE_EBOOK_EXTS: Set[str] = {
    ".mobi",
    ".azw",
    ".azw3",
    ".azw4",
    ".prc",
    ".lit",
    ".lrf",
    ".pdb",
    ".rtf",
    ".fb2",
    ".htmlz",
    ".doc",
    ".docx",
}

SKIP_EXTS: Set[str] = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".opf",
    ".db",
    ".json",
    ".rar",
    ".zip",
    ".log",
    ".original_epub",
    ".original_mobi",
}


def convert_library(
    input_dir: Path,
    output_dir: Path,
    target_format: str = "epub",
    workers: int = 4,
    dry_run: bool = False,
    copy_existing: bool = True,
    timeout: int = 300,
) -> Dict[str, Any]:
    """Convert legacy ebook formats (mobi/azw3/prc/etc.) to target_format in parallel.

    Preserves relative directory structure and full filename stems (including dots) to
    prevent collisions and truncation.
    """
    target_ext = f".{target_format.lstrip('.').lower()}"
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)

    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")

    to_copy: List[tuple[Path, Path]] = []
    to_convert: List[tuple[Path, Path]] = []
    skipped = 0

    for src in sorted(input_dir.rglob("*")):
        if not src.is_file():
            continue
        ext = src.suffix.lower()
        if ext in SKIP_EXTS:
            skipped += 1
            continue

        rel_parent = src.relative_to(input_dir).parent
        dest = output_dir / rel_parent / f"{src.stem}{target_ext}"

        if dest.exists() and dest.stat().st_size > 0:
            skipped += 1
            continue

        if ext == target_ext and copy_existing:
            to_copy.append((src, dest))
        elif ext in CONVERTIBLE_EBOOK_EXTS:
            to_convert.append((src, dest))
        else:
            skipped += 1

    converter_bin = shutil.which("ebook-convert")
    if to_convert and not dry_run and not converter_bin:
        raise FileNotFoundError(
            "Calibre's 'ebook-convert' binary was not found on PATH. Install Calibre to convert ebooks."
        )

    copied = 0
    converted = 0
    errors: List[str] = []

    if dry_run:
        return {
            "dry_run": True,
            "would_copy": len(to_copy),
            "would_convert": len(to_convert),
            "skipped": skipped,
            "errors": [],
        }

    for src, dest in to_copy:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            copied += 1
        except OSError as e:
            errors.append(f"Copy failed for {src}: {e}")

    def _run_convert(src: Path, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        cmd = [converter_bin, str(src), str(dest)]  # type: ignore[list-item]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode != 0:
            if dest.exists():
                try:
                    dest.unlink()
                except OSError:
                    pass
            raise RuntimeError(proc.stderr.strip() or f"ebook-convert exited with code {proc.returncode}")

    if to_convert:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(_run_convert, src, dest): src for src, dest in to_convert}
            for fut in as_completed(futures):
                src = futures[fut]
                try:
                    fut.result()
                    converted += 1
                except Exception as e:
                    logger.warning("Conversion failed for %s: %s", src, e)
                    errors.append(f"{src}: {e}")

    return {
        "dry_run": False,
        "copied": copied,
        "converted": converted,
        "skipped": skipped,
        "failed": len(errors),
        "errors": errors,
    }
