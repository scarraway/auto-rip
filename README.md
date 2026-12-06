# auto-rip

Zero-token automated MakeMKV disc ripping and Plex Media Server organization toolkit.

Put a Blu-ray or DVD in your drive, run one command, and `auto-rip` hashes the disc, pulls exact playlist/stream-to-episode metadata from [TheDiscDB](https://thediscdb.com), rips only the wanted tracks with MakeMKV, moves them into Plex-standard folders, and triggers a Plex library scan.

---

## How It Works

1. **Drive Detection & Disc Hashing:** Detects the loaded optical drive via `makemkvcon64` / `makemkvcon` and computes the exact `thediscdb-content-hash` (MD5 of little-endian file sizes for `BDMV/STREAM/*.m2ts` on Blu-ray or `VIDEO_TS/*.VOB|.IFO|.BUP` on DVD).
2. **Zero-Token Metadata Lookup:** Queries TheDiscDB's GraphQL API (`https://thediscdb.com/graphql`) by `ContentHash` (with local JSON caching in `_cache/` and a `--query "<Title>"` fallback).
3. **Smart Track Filtering & Plex Mapping:**
   - Matches MakeMKV titles to TheDiscDB entries by `(sourceFile, segmentMap)`.
   - Skips unmapped menu loops, bumpers, and multi-episode "Play All" range tracks (e.g., `27-38`).
   - Detects non-preferred-language duplicate tracks (e.g., French-only duplicate episodes) and skips them by default (or routes them to `Other/` with `--include-alt-audio`).
   - Routes episodes (`Season XX/Show (Year) - sXXeYY - Title.mkv`), movies (`Movie (Year)/Movie (Year).mkv`), and extras (`Shorts/`, `Featurettes/`, `Deleted Scenes/`, `Behind The Scenes/`, `Trailers/`, `Interviews/`).
   - Automatically reuses existing `{tvdb-...}` / `{tmdb-...}` folders in your library.
4. **Adaptive Ripping & Plex Scan:**
   - Automatically chooses between a single-pass `all` rip and per-title ripping when large unwanted tracks (such as 20+ GB Play All playlists) exceed `per_title_skip_threshold_mb`.
   - Moves finished `.mkv` files directly into your Plex library and runs `Plex Media Scanner --scan` using section IDs resolved dynamically via `Plex Media Scanner --list`.
5. **Offline OCR Fallback (`--ocr-rename`):** For shuffled TV discs not yet indexed on TheDiscDB, extracts introductory PGS subtitle bitmaps using `Plex Transcoder` / `ffmpeg`, runs Windows WinRT OCR, and matches against TVMaze episode metadata locally.

---

## Requirements

- **Python 3.11+** (uses standard-library `tomllib`)
- **MakeMKV** (`makemkvcon64.exe` / `makemkvcon`)
- **Plex Media Server** (optional, for automatic `--scan` and PGS subtitle extraction; `ffmpeg` also works for OCR extraction)
- Python packages:
  ```powershell
  pip install -r requirements.txt
  ```

---

## Configuration

Settings resolve in this order: **CLI flags → `RIPUTILS_*` environment variables → `config.toml` → defaults**.

1. Copy the example config:
   ```powershell
   Copy-Item config.example.toml config.toml
   ```
2. Edit `config.toml` (gitignored) with your local paths:
   ```toml
   [paths]
   tv_root = "E:\\Media\\TV Shows"
   movie_root = "E:\\Media\\Movies"

   [plex]
   tv_library_name = "TV Shows"
   movie_library_name = "Movies"
   # Optional explicit section IDs if you don't want auto-detection via --list:
   # tv_section_id = 4
   # movie_section_id = 5

   [ripping]
   preferred_language = "eng"
   include_extras = true
   skip_alt_audio_dupes = true
   per_title_skip_threshold_mb = 1500
   ```

Available environment variables: `RIPUTILS_CONFIG`, `RIPUTILS_TV_ROOT`, `RIPUTILS_MOVIE_ROOT`, `RIPUTILS_STAGING_DIR`, `RIPUTILS_CACHE_DIR`, `RIPUTILS_MAKEMKV`, `RIPUTILS_PLEX_SCANNER`, `RIPUTILS_PLEX_TRANSCODER`.

---

## Usage

### 1. Automated Disc Ripping (`auto_rip.py` / `rip.ps1`)

```powershell
# Preview the full track plan without ripping (dry run)
python auto_rip.py --plan
.\rip.ps1 -Plan

# Preview and prompt to start ripping + organizing + Plex scan
python auto_rip.py

# Unattended rip (skip confirmation prompt)
python auto_rip.py --yes
.\rip.ps1 -Yes

# Skip short bonus extras / shorts
python auto_rip.py --yes --no-extras
.\rip.ps1 -Yes -NoExtras

# Specify a drive or fallback title search if ContentHash isn't matched
python auto_rip.py --drive D: --query "Show Name" --plan
```

#### Common Flags
| Flag | Description |
| :--- | :--- |
| `--plan` | Inspect disc, fetch metadata, print track plan, and exit |
| `--yes`, `-y` | Start ripping without confirmation prompt |
| `--drive` | Optical drive letter or path (auto-detected if omitted) |
| `--query` | Search TheDiscDB by title if `ContentHash` has no exact match |
| `--minlength` | Override minimum MakeMKV title length in seconds |
| `--lang` | Preferred audio language code (default: `eng`) |
| `--no-extras` | Skip `Extra` / `Shorts` tracks |
| `--include-alt-audio` | Keep non-preferred-language tracks in `Other/` instead of skipping |
| `--only-wanted` | Force per-title ripping instead of single-pass `all` |
| `--no-cache` | Bypass local `_cache/` lookup |
| `--no-scan` | Skip `Plex Media Scanner` after ripping |
| `--config` | Path to an alternate `config.toml` |

### 2. Offline Subtitle OCR Renaming (Fallback)

For shuffled TV discs not in TheDiscDB, rip raw tracks to a folder and run:

```powershell
# Preview matches
python auto_rip.py --ocr-rename "path\to\Season 03" --show "Show Name" --season 3

# Apply renames
python auto_rip.py --ocr-rename "path\to\Season 03" --show "Show Name" --season 3 --yes
```

*(Uses Windows built-in WinRT OCR via PowerShell + TVMaze API.)*

### 3. Sequential Renaming (`rename_sequential.py`)

For already-ordered disc rips where track order matches episode order:

```powershell
# Dry run (default)
python rename_sequential.py "path\to\Season 04" --season 4 --show "Show Name (2012)"

# Apply renames
python rename_sequential.py "path\to\Season 04" --season 4 --show "Show Name (2012)" --apply
```

---

## Project Layout

```text
auto-rip/
├── auto_rip.py             # Main CLI entrypoint
├── rip.ps1                 # PowerShell convenience wrapper
├── rename_sequential.py    # Ordered batch episode renamer
├── config.example.toml     # Sample configuration template
├── requirements.txt
├── riputils/
│   ├── config.py           # Layered config & tool discovery
│   ├── discdb.py           # ContentHash + TheDiscDB GraphQL client + caching
│   ├── makemkv.py          # MakeMKV drive detection, parsing, and ripper
│   ├── plex.py             # Plex naming, range/duplicate filtering, scanner
│   └── ocr_fallback.py     # PGS extraction, WinRT OCR, TVMaze matching
└── tests/
    └── test_riputils.py
```

---

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
