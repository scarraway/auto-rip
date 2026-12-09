# Requirements: Audio CD Ripping with Exact Audio Copy (EAC)

## 1. Objective

Extend `auto-rip` (`riputils`) to support **zero-token automated Audio CD ripping** using **Exact Audio Copy (EAC)** on Windows, following the project's existing **Ports & Adapters** architecture.

When a user inserts an Audio CD and runs `auto_rip.py`, the pipeline should:
1. Detect the optical drive containing an Audio CD (`DiscMediaKind.AUDIO_CD`).
2. Read the CD Table of Contents (TOC) and compute a **MusicBrainz DiscID** fingerprint.
3. Query **MusicBrainz** (zero-auth, cached locally) to resolve `AlbumWork` and `MusicTrackItem` metadata (with `--query` fallback if the DiscID is not in MusicBrainz).
4. Inspect the physical CD tracks and build a `RipPlan` using `PlexLibraryAdapter` (under `music_root`).
5. Extract wanted tracks via **Exact Audio Copy** into `_staging/`, verify/tag outputs, move them into the Plex music library layout, and trigger a Plex music library scan.

---

## 2. Existing Foundations to Reuse

Do **not** duplicate existing domain models, protocols, or library placement logic. Build on:
- **Ports (`riputils/ports/protocols.py`)**: `DriveDetectorPort`, `DiscIdentifierPort`, `MetadataProviderPort`, `DiscRipperPort`, `MediaLibraryPort`.
- **Domain Models**:
  - `riputils/domain/source.py`: `DiscMediaKind.AUDIO_CD`, `TrackNumberKey`, `SourceTrack`, `SourceDisc`, `ExtractedArtifact`.
  - `riputils/domain/catalog.py`: `AlbumWork`, `MusicTrackItem`, `CatalogTrack`, `CatalogDisc`, `ExternalIds`.
  - `riputils/domain/plan.py`: `LibraryPlacement` (note `metadata_tags`), `RipPlan`, `SelectionPolicy`.
- **Drive Detection (`riputils/adapters/drives.py`)**: `WindowsCdromDriveDetector` already probes `.cda` files and sets `DiscMediaKind.AUDIO_CD`.
- **Library Adapter (`riputils/adapters/libraries/plex.py`)**: `PlexLibraryAdapter` already supports `AlbumWork` and `MusicTrackItem` (`{Artist}/{Album (Year)}/{disc_prefix}{track:02d} - {Title}.{ext}`) when `music_root` is configured.
- **Configuration (`riputils/config.py`)**: `music_root`, `music_library_name`, `music_section_id`, and `build_default_registry(cfg)` already exist.

---

## 3. Functional Requirements

### 3.1 Drive Discovery
- **FR-1.1:** Ensure `CompositeDriveDetector` reliably surfaces `OpticalDrive` entries with `media_kind = DiscMediaKind.AUDIO_CD` when an Audio CD is inserted.
- **FR-1.2:** Verify interaction with `MakeMkvDriveDetector`: if MakeMKV reports a drive with an Audio CD as `UNKNOWN` or omits it, `CompositeDriveDetector` must still return the `AUDIO_CD` drive (e.g., merging or falling back to `WindowsCdromDriveDetector` when MakeMKV does not identify the disc as Blu-ray/DVD).

### 3.2 Disc Identification (`DiscIdentifierPort`)
- **FR-2.1:** Implement `MusicBrainzDiscIdIdentifier` (registered as e.g. `"musicbrainz_discid"` in `AdapterRegistry.identifiers`).
- **FR-2.2:** `can_identify(drive)` returns `True` when `drive.media_kind == DiscMediaKind.AUDIO_CD` (or `.cda` files are present on `drive.mount_path`).
- **FR-2.3:** Read the physical CD TOC (first track, last track, lead-out offset, and per-track LBA/frame offsets) via Windows API (`ctypes` `DeviceIoControl` with `IOCTL_CDROM_READ_TOC` / `IOCTL_CDROM_READ_TOC_EX`) and compute the standard **MusicBrainz DiscID** (SHA-1 base64 with URL-safe substitutions `._-`).
- **FR-2.4:** Return `DiscFingerprint(scheme="musicbrainz-discid", value=<discid>, media_kind=DiscMediaKind.AUDIO_CD)`.
- **FR-2.5:** Keep the DiscID calculation and TOC parsing as pure, zero-I/O functions in `riputils/parsers/` so they can be unit-tested with synthetic TOC fixtures.

### 3.3 Metadata Provider (`MetadataProviderPort`)
- **FR-3.1:** Implement `MusicBrainzMetadataProvider` (registered as `"musicbrainz"` in `AdapterRegistry.metadata_providers`).
- **FR-3.2:** `supports_fingerprint(fp)` returns `True` for `fp.scheme == "musicbrainz-discid"`.
- **FR-3.3:** `lookup_by_fingerprint(fp, use_cache=True)` queries the MusicBrainz WS/2 API (`/ws/2/discid/{discid}?inc=recordings+artists+release-groups&fmt=json`) using a compliant `User-Agent` header and caches the JSON response in `cache_dir` (e.g., `{discid}.json`).
- **FR-3.4:** `lookup_by_query(query, source_disc)` searches MusicBrainz releases (`/ws/2/release?query=...&fmt=json`) and scores/matches candidates against `source_disc.tracks` (track count and track durations).
- **FR-3.5:** Map the matched release/medium to `CatalogDisc`:
  - `work`: `AlbumWork(title, artist, year, external_ids=ExternalIds.from_mapping({"musicbrainz": release_id, ...}))`
  - `tracks`: `CatalogTrack` with `TrackNumberKey(track_number=pos)`, `duration_sec`, and `MusicTrackItem(disc_number, track_number, title, artist, isrc)`.
  - Handle multi-disc releases by matching the medium corresponding to the physical disc's DiscID (or track count/durations in query mode).
- **FR-3.6:** Pure JSON-to-`CatalogDisc` parsing must live in `riputils/parsers/musicbrainz.py`.

### 3.4 Exact Audio Copy Ripper Adapter (`DiscRipperPort`)
- **FR-4.1:** Implement `EacRipperAdapter` in `riputils/adapters/rippers/eac.py` (registered as `"eac"` in `AdapterRegistry.rippers`).
- **FR-4.2:** `supports_disc(drive, catalog=None)` returns `True` when `drive.media_kind == DiscMediaKind.AUDIO_CD` or `(catalog is not None and isinstance(catalog.work, AlbumWork))`.
- **FR-4.3:** `inspect_disc(drive, *, min_duration_sec=60)` returns a `SourceDisc` with one `SourceTrack` per audio track:
  - `track_id`: zero-padded track number (e.g. `"01"`, `"02"`).
  - `match_keys`: `(TrackNumberKey(track_number=n),)`.
  - `container_ext`: configured audio extension (default `.flac`, or `.wav` / `.mp3`).
  - `duration_sec` and estimated `size_bytes` derived from the CD TOC (do **not** drop short audio tracks like interludes based on video `min_duration_sec` defaults).
- **FR-4.4:** `extract_tracks(...)` executes Exact Audio Copy (`EAC.exe`) to rip `wanted_tracks` into `staging_dir`:
  - **EAC automation strategy:** Document and implement the exact EAC invocation mechanism (EAC CLI arguments / profile selection / temporary output directory configuration or AutoIt/UI-less command-line wrapper if required by the installed EAC version), ensuring `EacRipperAdapter` is deterministic, testable via mocked subprocess/runner hooks, and cleans up temporary profile overrides.
  - **Track selection:** Support ripping only `wanted_tracks` (respecting `SelectionPolicy` / TUI track toggles) rather than forcing all tracks when tracks are excluded or already present in `music_root`.
  - **Staging salvage:** Before invoking EAC, recover already-complete staged files in `staging_dir` and delete truncated/empty remnants (matching `MakeMkvRipperAdapter` behavior).
  - **Structured progress & error reporting:** Emit `LogMessageEvent`, `TrackStatusEvent`, and `RipProgressEvent` to the attached `ProgressObserver` (`set_observer`), and parse EAC's extraction log (`.log`) to detect read/sync errors or AccurateRip mismatches.
- **FR-4.5:** Update `RipPipeline.prepare()` / `compute_min_duration_sec()` if needed so Audio CD inspection does not apply video-centric `--minlength` filtering to short audio tracks.

### 3.5 Audio Tagging & Library Ingestion
- **FR-5.1:** Ensure ripped audio files have embedded metadata tags (`TITLE`, `ARTIST`, `ALBUM`, `ALBUMARTIST`, `TRACKNUMBER`, `DISCNUMBER`, `DATE`, `ISRC`, `MUSICBRAINZ_ALBUMID`) before or during `PlexLibraryAdapter.ingest()`.
  - Either pass tag metadata via `LibraryPlacement.metadata_tags` and apply in `ingest()` (e.g., via `mutagen` or `metaflac`/`ffmpeg`), or configure EAC's external compressor command-line arguments and verify tags are present.
- **FR-5.2:** Optionally copy/preserve EAC's `.log` (and `.cue` if generated) alongside the album in `work_directory` when configured.

### 3.6 Configuration, CLI & TUI
- **FR-6.1:** Add EAC & audio config options in `riputils/config.py` and `config.example.toml`:
  - `[tools] eac` (auto-detect standard Windows paths like `C:\Program Files (x86)\Exact Audio Copy\EAC.exe`, `RIPUTILS_EAC`, and `--eac` CLI flag).
  - `[audio]` (or `[ripping]`): `audio_format = "flac"` (e.g. `flac`, `wav`, `mp3`), optional `eac_profile`, `keep_eac_log = true`.
  - Update `config.example.toml` `[adapters] ripper = "auto"` so MakeMKV and EAC resolve automatically based on the inserted disc.
- **FR-6.2:** Ensure `AutoRipApp` TUI (`riputils/tui/app.py`) works seamlessly for `AlbumWork` / `MusicTrackItem` (review table rendering, track toggling, progress updates, and "Eject & Wait for Next Disc" for multi-CD albums).

---

## 4. Technical & Quality Constraints

- **Python & Tooling:** Python 3.12+ (`pyproject.toml`). All code must pass:
  - `mypy` (strict mode, `warn_unreachable = true`, `disallow_untyped_defs = true`)
  - `ruff check .`
  - `pytest -v`
- **No I/O in Parsers:** All TOC parsing, DiscID math, MusicBrainz JSON parsing, and EAC log parsing must be pure functions in `riputils/parsers/`.
- **Mocked Test Coverage:** Add unit and integration tests in `tests/` covering:
  - CD TOC parsing & MusicBrainz DiscID computation against known test vectors.
  - `MusicBrainzMetadataProvider` (mocked HTTP, cache hit/miss, multi-disc matching, query fallback).
  - `EacRipperAdapter` (mocked subprocess/EAC execution, staging salvage, log error parsing, `supports_disc`).
  - End-to-end `RipPipeline.prepare()` + `execute()` for an `AUDIO_CD` into `PlexLibraryAdapter` (`music_root`).

---

## 5. Acceptance Criteria

1. Running `python auto_rip.py --plan` with an Audio CD inserted (or mocked in tests) prints a `RipPlan` mapping CD tracks to `{music_root}/{Artist}/{Album (Year)}/{NN} - {Track Title}.flac`.
2. Running `python auto_rip.py --yes` (or via TUI) extracts only wanted tracks via EAC, embeds metadata tags, moves files into `music_root`, and triggers a Plex music library scan.
3. Inserting a Blu-ray/DVD continues to resolve `TheDiscDbHashIdentifier` + `MakeMkvRipperAdapter` without manual `--ripper` flags when `ripper = "auto"`.
4. `pytest -v`, `mypy`, and `ruff check .` all pass with zero errors.
