# Ripping Utils

Zero-token automated MakeMKV disc ripping and Plex media organization tools.

## Features
- **Automatic disc identification (0 AI tokens):** Computes the `thediscdb-content-hash` from Blu-ray (`BDMV/STREAM`) or DVD (`VIDEO_TS`) media and queries [TheDiscDB](https://thediscdb.com) GraphQL API for exact playlist/stream-to-episode mappings.
- **Plex-compliant naming & folder reuse:** Routes TV episodes (`Season XX/Show (Year) - sXXeYY - Title.mkv`), movies (`Movie (Year)/Movie (Year).mkv`), and extras (`Shorts/`, `Featurettes/`, `Deleted Scenes/`, etc.), reusing existing `{tvdb-...}` / `{tmdb-...}` folders in your library.
- **Smart duplicate & menu handling:** Skips unmapped menu loops/bumpers and avoids duplicating non-English-only tracks over English tracks.
- **Automatic Plex scan:** Resolves library section IDs via `Plex Media Scanner --list` and scans the updated show/movie folder.
- **Offline OCR fallback (`--ocr-rename`):** For shuffled TV discs not yet indexed in TheDiscDB, extracts opening PGS subtitles via `Plex Transcoder` / `ffmpeg`, runs Windows WinRT OCR, and matches against TVMaze episode metadata locally.

## Setup

1. Install Python dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
2. Copy `config.example.toml` to `config.toml` and set your local Plex library paths:
   ```toml
   [paths]
   tv_root = "E:\\Media\\TV Shows"
   movie_root = "E:\\Media\\Movies"
   ```
   *(All settings can also be overridden with `RIPUTILS_*` environment variables or CLI flags.)*

## Usage

### Automated Disc Ripping
```powershell
# Preview track mapping plan without ripping
python auto_rip.py --plan
# or with PowerShell wrapper:
.\rip.ps1 -Plan

# Interactive rip + rename + Plex scan
python auto_rip.py

# Unattended rip, skipping short bonus extras
.\rip.ps1 -Yes -NoExtras
```

### Offline Subtitle OCR Renaming (Fallback)
```powershell
python auto_rip.py --ocr-rename "path\to\Season 03" --show "Bluey" --season 3
python auto_rip.py --ocr-rename "path\to\Season 03" --show "Bluey" --season 3 --yes
```

### Sequential Renaming (Ordered Rips)
```powershell
python rename_sequential.py "path\to\Season 04" --season 4 --show "Show Name (2012)"
python rename_sequential.py "path\to\Season 04" --season 4 --show "Show Name (2012)" --apply
```

## Tests
```powershell
python -m unittest discover -s tests
```
