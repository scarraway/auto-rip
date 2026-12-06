# auto-rip

Zero-token automated optical disc ripping and pluggable media library organization toolkit.

Put a Blu-ray or DVD in your drive, run one command, and `auto-rip` fingerprints the disc, pulls exact playlist/stream-to-episode metadata from [TheDiscDB](https://thediscdb.com), resolves the appropriate ripper and library adapters, extracts only wanted tracks, moves them into library-standard folders, and triggers a library scan.

---

## Architecture (Ports & Adapters)

`riputils` separates **Source/Input types**, **Canonical Media Domain types** (`SeriesWork`, `MovieWork`, `AlbumWork`, `EpisodeItem`, `MovieItem`, `ExtraItem`, `MusicTrackItem`), and **Library Output types** (`LibraryPlacement`, `RipPlan`) behind `typing.Protocol` interfaces:

- **Drive Discovery (`DriveDetectorPort`)**: MakeMKV robot drive list + OS optical drive fallback.
- **Disc Identification (`DiscIdentifierPort`)**: `TheDiscDbHashIdentifier` (MD5 of `BDMV/STREAM/*.m2ts` or `VIDEO_TS/*.VOB|.IFO|.BUP` sizes; extensible to CD TOC / MusicBrainz DiscIDs).
- **Metadata Providers (`MetadataProviderPort`)**: `TheDiscDbMetadataProvider` (GraphQL + local `_cache/` JSON persistence + `--query` fallback; extensible to MusicBrainz / Discogs).
- **Disc Rippers (`DiscRipperPort`)**: Resolved **after** disc metadata is loaded—`MakeMkvRipperAdapter` today (adaptive single-pass `all` vs per-title ripping), ready for Exact Audio Copy / audio rippers.
- **Media Libraries (`MediaLibraryPort`)**: `PlexLibraryAdapter` (TV, Movie, Extras, and Music conventions + `Plex Media Scanner --scan`), extensible to Jellyfin / Kodi / Navidrome.
- **Post-Rip Content Matchers (`ContentMatcherPort`)**: `PgsWinRtOcrMatcher` (offline PGS `.sup` RLE decoder + Windows WinRT OCR + TVMaze fuzzy matching).

---

## Requirements

- **Python 3.11+** (uses standard-library `tomllib`, `dataclasses`, `StrEnum`, and `typing.Protocol`)
- **MakeMKV** (`makemkvcon64.exe` / `makemkvcon`)
- **Plex Media Server** (optional, for automatic `--scan` and PGS subtitle extraction; `ffmpeg` also works for OCR extraction)
- Python packages:
  ```powershell
  pip install -r requirements.txt
  ```

---

## Configuration

Settings resolve in this order: **CLI flags (`ConfigOverrides`) → `RIPUTILS_*` environment variables → `config.toml` → defaults**.

1. Copy the example config:
   ```powershell
   Copy-Item config.example.toml config.toml
   ```
2. Edit `config.toml` (gitignored) with your local paths:
   ```toml
   [paths]
   tv_root = "E:\\Media\\TV Shows"
   movie_root = "E:\\Media\\Movies"

   [adapters]
   identifier = "auto"
   metadata = "auto"
   ripper = "makemkv"
   library = "plex"
   matcher = "pgs_winrt_ocr"

   [plex]
   tv_library_name = "TV Shows"
   movie_library_name = "Movies"

   [ripping]
   preferred_language = "eng"
   include_extras = true
   skip_alt_audio_dupes = true
   per_title_skip_threshold_mb = 1500
   ```

---

## Usage

### 1. Automated Disc Ripping (`auto_rip.py` / `rip.ps1`)

```powershell
# Preview the full track plan without ripping (dry run)
python auto_rip.py --plan
.\rip.ps1 -Plan

# Preview and prompt to start ripping + organizing + library scan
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

### 2. Offline Subtitle OCR Renaming (Fallback)

```powershell
# Preview matches
python auto_rip.py --ocr-rename "path\to\Season 03" --show "Show Name" --season 3

# Apply renames
python auto_rip.py --ocr-rename "path\to\Season 03" --show "Show Name" --season 3 --yes
```

### 3. Sequential Renaming (`rename_sequential.py`)

```powershell
# Dry run (default)
python rename_sequential.py "path\to\Season 04" --season 4 --show "Show Name (2012)"

# Apply renames
python rename_sequential.py "path\to\Season 04" --season 4 --show "Show Name (2012)" --apply
```

---

## Project Layout

```text
Ripping Utils/
├── auto_rip.py                     # Main CLI entrypoint
├── rename_sequential.py            # Ordered batch episode renamer
├── rip.ps1                         # PowerShell convenience wrapper
├── config.example.toml             # Sample configuration template
├── pyproject.toml                  # Strict mypy, ruff, and pytest settings
├── riputils/
│   ├── config.py                   # Typed ConfigOverrides, RipConfig & registry builder
│   ├── domain/                     # Immutable Source, Catalog, and Plan models
│   ├── ports/                      # Pluggable adapter Protocol interfaces
│   ├── parsers/                    # Pure zero-I/O parsers (common, makemkv, discdb, plex, pgs, tvmaze)
│   ├── pipeline/                   # Core track planner, table formatter, and RipPipeline runner
│   └── adapters/                   # Concrete adapters (identifiers, metadata, rippers, libraries, matchers)
└── tests/                          # Unit & integration test suites
```

---

## Verification & Quality Checks

```powershell
pytest -v
mypy
ruff check .
```
