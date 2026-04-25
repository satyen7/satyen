# Photo Organizer

A Python script to organize a large photo collection and identify duplicates.

## What it does

**Phase 1 — Organize**
- Scans a source folder recursively for images
- Reads EXIF `DateTimeOriginal` (falls back to file-modified date)
- Copies photos into `DEST/YYYY/MM/` structure
- Detects exact duplicates (MD5) and copies them to `_duplicates/exact/` instead

**Phase 2 — Near-duplicate detection**
- Computes a perceptual hash (pHash) for every copied photo
- Finds visually similar images (e.g. same shot at different resolution/compression)
- Moves the lower-resolution copy to `_duplicates/near/` with a similarity score in the filename

The **source folder is never modified** — everything is copied to the destination.

## Supported formats

JPG, JPEG, PNG, HEIC, HEIF, TIFF, BMP, WEBP, GIF, RAW, CR2, CR3, NEF, NRW, ARW, DNG, ORF, RW2, PEF, SRW, X3F

## Installation

```bash
pip install -r requirements.txt
```

## Usage

```bash
# Always dry-run first to preview all actions
python photo_organizer.py /path/to/photos --dest /path/to/organized --dry-run

# Run for real
python photo_organizer.py /path/to/photos --dest /path/to/organized

# Run from inside the photo folder
python photo_organizer.py . --dest /path/to/organized
```

## Output structure

```
organized/
  2019/
    06/
      IMG_1234.jpg
  2023/
    11/
      vacation.jpg
  _duplicates/
    exact/                        # identical files (same MD5) — safe to delete
    near/
      IMG_5678_sim94pct.jpg       # 94% visually similar to the kept copy
  photo_organizer_report.txt      # full log of every action taken
```

## Options

| Flag | Default | Description |
|---|---|---|
| `source` | `.` | Root folder to scan |
| `--dest` | *(required)* | Destination for organized photos |
| `--dry-run` | off | Preview actions without copying or moving anything |
| `--threshold N` | `8` | pHash distance for near-duplicates (lower = stricter; `0` = pixel-perfect only) |
| `--skip-organize` | off | Skip Phase 1, run deduplication only |
| `--skip-dedup` | off | Skip Phase 2, organize only |
