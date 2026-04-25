#!/usr/bin/env python3
"""
photo_organizer.py — Organize and deduplicate a photo collection.

Usage:
    python photo_organizer.py SOURCE --dest DEST [options]

Phases:
    1. Organize: copies photos to DEST/YYYY/MM/ using EXIF date (falls back to
       file-modified date). Exact duplicates (same MD5) are skipped and logged.
    2. Deduplicate: scans DEST for near-duplicates via perceptual hash and moves
       the lower-resolution copy to DEST/_duplicates/near/.
"""

import argparse
import hashlib
import logging
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

try:
    import exifread
    import imagehash
    from PIL import Image
except ImportError:
    print(
        "Missing dependencies. Install them with:\n"
        "  pip install Pillow exifread imagehash\n"
    )
    sys.exit(1)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif",
    ".tiff", ".tif", ".bmp", ".webp", ".gif",
    ".raw", ".cr2", ".cr3", ".nef", ".nrw",
    ".arw", ".srf", ".sr2", ".dng", ".orf",
    ".rw2", ".pef", ".srw", ".x3f",
}

EXIF_DATE_TAGS = ["EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"]
EXIF_DATE_FORMAT = "%Y:%m:%d %H:%M:%S"

# pHash distance threshold: 0 = identical bits, ~10 = visually similar,
# ~20+ = clearly different. 8 is a conservative "near-duplicate" cutoff.
DEFAULT_PHASH_THRESHOLD = 8


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging(log_path: Path) -> None:
    fmt = "%(asctime)s  %(levelname)-8s  %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS


def md5(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        while data := f.read(chunk):
            h.update(data)
    return h.hexdigest()


def get_date(path: Path) -> datetime:
    """Return the best available date for a photo file."""
    try:
        with path.open("rb") as f:
            tags = exifread.process_file(f, stop_tag="DateTimeOriginal", details=False)
        for tag in EXIF_DATE_TAGS:
            if tag in tags:
                raw = str(tags[tag])
                try:
                    return datetime.strptime(raw, EXIF_DATE_FORMAT)
                except ValueError:
                    pass
    except Exception:
        pass
    # Fall back to file modification time
    return datetime.fromtimestamp(path.stat().st_mtime)


def unique_dest(dest_dir: Path, filename: str) -> Path:
    """Return a non-colliding path inside dest_dir for filename."""
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate
    stem, suffix = Path(filename).stem, Path(filename).suffix
    counter = 1
    while True:
        candidate = dest_dir / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def copy_file(src: Path, dst: Path, dry_run: bool) -> None:
    if dry_run:
        logging.info("[DRY-RUN] COPY  %s  →  %s", src, dst)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    logging.info("COPY  %s  →  %s", src, dst)


def move_file(src: Path, dst: Path, dry_run: bool) -> None:
    if dry_run:
        logging.info("[DRY-RUN] MOVE  %s  →  %s", src, dst)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), dst)
    logging.info("MOVE  %s  →  %s", src, dst)


# ---------------------------------------------------------------------------
# Phase 1: Organize
# ---------------------------------------------------------------------------

def organize(source: Path, dest: Path, dry_run: bool) -> dict:
    """
    Copy photos from source tree into dest/YYYY/MM/.
    Skips exact duplicates (by MD5) and moves them to dest/_duplicates/exact/.
    Returns stats dict.
    """
    logging.info("=== Phase 1: Organize ===")
    logging.info("Source : %s", source)
    logging.info("Dest   : %s", dest)

    seen_hashes: dict[str, Path] = {}       # hash → first-seen dest path
    exact_dup_dir = dest / "_duplicates" / "exact"

    stats = {"copied": 0, "exact_skipped": 0, "errors": 0}

    photos = sorted(p for p in source.rglob("*") if p.is_file() and is_image(p))
    logging.info("Found %d image files in source", len(photos))

    for src in photos:
        try:
            digest = md5(src)
        except OSError as e:
            logging.warning("Cannot read %s: %s", src, e)
            stats["errors"] += 1
            continue

        if digest in seen_hashes:
            # Exact duplicate — move to review folder instead of copying
            dst = unique_dest(exact_dup_dir, src.name)
            logging.info(
                "EXACT-DUP  %s  (same as %s)", src.name, seen_hashes[digest]
            )
            copy_file(src, dst, dry_run)
            stats["exact_skipped"] += 1
            continue

        date = get_date(src)
        month_dir = dest / f"{date.year:04d}" / f"{date.month:02d}"
        dst = unique_dest(month_dir, src.name)
        seen_hashes[digest] = dst
        copy_file(src, dst, dry_run)
        stats["copied"] += 1

    logging.info(
        "Phase 1 done — copied: %d, exact-duplicates: %d, errors: %d",
        stats["copied"], stats["exact_skipped"], stats["errors"],
    )
    return stats


# ---------------------------------------------------------------------------
# Phase 2: Near-duplicate detection
# ---------------------------------------------------------------------------

def phash_safe(path: Path):
    """Return perceptual hash or None on failure."""
    try:
        with Image.open(path) as img:
            return imagehash.phash(img)
    except Exception as e:
        logging.debug("pHash failed for %s: %s", path, e)
        return None


def organize_photos_in_dest(dest: Path) -> list[Path]:
    """Return all images inside dest, excluding the _duplicates tree."""
    dup_root = dest / "_duplicates"
    return [
        p for p in dest.rglob("*")
        if p.is_file() and is_image(p) and dup_root not in p.parents
    ]


def deduplicate(dest: Path, threshold: int, dry_run: bool) -> dict:
    """
    Scan dest for near-duplicates using pHash.
    Moves the lower-resolution copy to dest/_duplicates/near/.
    """
    logging.info("=== Phase 2: Near-duplicate detection (threshold=%d) ===", threshold)
    near_dup_dir = dest / "_duplicates" / "near"
    stats = {"near_found": 0}

    photos = organize_photos_in_dest(dest)
    logging.info("Scanning %d images for near-duplicates…", len(photos))

    hashes: list[tuple[Path, object]] = []
    for p in photos:
        h = phash_safe(p)
        if h is not None:
            hashes.append((p, h))

    # O(n²) comparison — acceptable for typical home collections (<100k photos).
    # For very large sets a VP-tree or BK-tree would be faster.
    moved: set[Path] = set()
    pairs_found = 0

    for i in range(len(hashes)):
        if hashes[i][0] in moved:
            continue
        for j in range(i + 1, len(hashes)):
            if hashes[j][0] in moved:
                continue
            path_a, hash_a = hashes[i]
            path_b, hash_b = hashes[j]
            distance = hash_a - hash_b
            if distance <= threshold:
                pairs_found += 1
                # Keep the higher-resolution copy in place
                try:
                    size_a = path_a.stat().st_size
                    size_b = path_b.stat().st_size
                except OSError:
                    size_a = size_b = 0
                keeper, duplicate = (path_a, path_b) if size_a >= size_b else (path_b, path_a)
                sim_pct = max(0, 100 - int(distance * 100 / 64))
                dup_name = f"{duplicate.stem}_sim{sim_pct}pct{duplicate.suffix}"
                dst = unique_dest(near_dup_dir, dup_name)
                logging.info(
                    "NEAR-DUP  similarity=%d%%  keep=%s  move=%s",
                    sim_pct, keeper.name, duplicate,
                )
                move_file(duplicate, dst, dry_run)
                moved.add(duplicate)
                stats["near_found"] += 1

    logging.info("Phase 2 done — near-duplicate pairs found: %d", stats["near_found"])
    return stats


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Organize and deduplicate a photo collection.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "source",
        nargs="?",
        default=".",
        help="Root folder to scan (default: current directory)",
    )
    p.add_argument(
        "--dest",
        required=True,
        help="Destination folder for the organized collection",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview all actions without moving or copying anything",
    )
    p.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_PHASH_THRESHOLD,
        help=(
            f"pHash distance threshold for near-duplicates "
            f"(0=identical, default={DEFAULT_PHASH_THRESHOLD}). "
            "Lower = stricter matching."
        ),
    )
    p.add_argument(
        "--skip-organize",
        action="store_true",
        help="Skip Phase 1 (run deduplication only on an already-organized dest)",
    )
    p.add_argument(
        "--skip-dedup",
        action="store_true",
        help="Skip Phase 2 (organize only, no near-duplicate detection)",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    source = Path(args.source).resolve()
    dest = Path(args.dest).resolve()

    if not source.exists():
        print(f"Error: source path does not exist: {source}")
        sys.exit(1)

    if dest == source:
        print("Error: --dest must be different from source.")
        sys.exit(1)

    dest.mkdir(parents=True, exist_ok=True)
    log_path = dest / "photo_organizer_report.txt"
    setup_logging(log_path)

    if args.dry_run:
        logging.info("*** DRY-RUN MODE — no files will be copied or moved ***")

    total_stats: dict[str, int] = {}

    if not args.skip_organize:
        total_stats.update(organize(source, dest, args.dry_run))

    if not args.skip_dedup:
        total_stats.update(deduplicate(dest, args.threshold, args.dry_run))

    logging.info("=== Summary ===")
    for key, val in total_stats.items():
        logging.info("  %-20s %d", key, val)
    logging.info("Report written to: %s", log_path)


if __name__ == "__main__":
    main()
