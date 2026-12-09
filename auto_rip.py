"""
auto_rip.py - Extensible automated disc ripper and media library organizer.

Workflow:
  1. Detect optical drive & compute disc fingerprint (e.g. TheDiscDB ContentHash).
  2. Query metadata provider (zero tokens) for canonical work & track metadata.
  3. Resolve ripper + target library adapters, inspect physical tracks, and preview RipPlan.
  4. Extract wanted tracks, ingest into target media library, and trigger library scan.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from riputils.config import ConfigOverrides, build_default_registry, load_config
from riputils.pipeline import RipPipeline, UnmatchedDiscError, format_rip_plan_table
from riputils.tui import AutoRipApp, TuiRunOptions


@dataclass(frozen=True, slots=True)
class CliArgs:
    """Typed command-line arguments parsed from sys.argv."""

    config: Path | None
    tv_root: Path | None
    movie_root: Path | None
    music_root: Path | None
    staging_dir: Path | None
    cache_dir: Path | None
    makemkv: str | None
    eac: str | None
    plex_scanner: str | None
    plex_transcoder: str | None
    ripper: str | None
    library: str | None
    drive: str | None
    query: str | None
    minlength: int | None
    lang: str | None
    no_extras: bool
    include_alt_audio: bool
    only_wanted: bool
    no_cache: bool
    plan: bool
    yes: bool
    no_scan: bool
    no_tui: bool
    exclude_tracks: tuple[str, ...]
    ocr_rename: Path | None
    show: str | None
    season: int

    def to_config_overrides(self) -> ConfigOverrides:
        return ConfigOverrides(
            tv_root=self.tv_root,
            movie_root=self.movie_root,
            music_root=self.music_root,
            staging_dir=self.staging_dir,
            cache_dir=self.cache_dir,
            makemkv=self.makemkv,
            eac=self.eac,
            plex_scanner=self.plex_scanner,
            plex_transcoder=self.plex_transcoder,
            preferred_language=self.lang,
            include_extras=False if self.no_extras else None,
            skip_alt_audio_dupes=False if self.include_alt_audio else None,
            ripper_adapter=self.ripper,
            library_adapter=self.library,
        )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Automated disc ripper and pluggable media library organizer."
    )
    parser.add_argument("--config", type=Path, help="Path to config.toml (default: ./config.toml).")
    parser.add_argument("--tv-root", type=Path, help="Override TV Shows library root directory.")
    parser.add_argument("--movie-root", type=Path, help="Override Movies library root directory.")
    parser.add_argument("--music-root", type=Path, help="Override Music library root directory.")
    parser.add_argument("--staging-dir", type=Path, help="Override temporary staging directory.")
    parser.add_argument("--cache-dir", type=Path, help="Override metadata cache directory.")
    parser.add_argument("--makemkv", help="Override path to makemkvcon64 / makemkvcon.")
    parser.add_argument("--eac", help="Override path to Exact Audio Copy (EAC.exe).")
    parser.add_argument("--plex-scanner", help="Override path to Plex Media Scanner.")
    parser.add_argument("--plex-transcoder", help="Override path to Plex Transcoder or ffmpeg.")
    parser.add_argument("--ripper", help="Override ripper adapter name (e.g. 'makemkv', 'auto').")
    parser.add_argument("--library", help="Override library adapter name (e.g. 'plex', 'auto').")
    parser.add_argument("--drive", help="Optical drive letter or mount path (e.g. D:).")
    parser.add_argument("--query", help="Fallback title query if disc fingerprint is unmatched.")
    parser.add_argument("--minlength", type=int, help="Override minimum track length in seconds.")
    parser.add_argument("--lang", help="Preferred audio language code (default: eng).")
    parser.add_argument("--no-extras", action="store_true", help="Skip bonus Extra/Shorts tracks.")
    parser.add_argument(
        "--include-alt-audio",
        action="store_true",
        help="Keep non-preferred-language duplicate tracks in Other/.",
    )
    parser.add_argument(
        "--only-wanted",
        action="store_true",
        help="Force per-track extraction instead of single-pass full-disc extraction.",
    )
    parser.add_argument("--no-cache", action="store_true", help="Bypass local metadata cache.")
    parser.add_argument("--plan", action="store_true", help="Dry-run: print track plan and exit.")
    parser.add_argument("--yes", "-y", action="store_true", help="Start ripping without prompt.")
    parser.add_argument("--no-scan", action="store_true", help="Skip library scan after ingesting.")
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="Run in classic CLI mode instead of launching the interactive TUI.",
    )
    parser.add_argument(
        "--exclude-track",
        action="append",
        default=[],
        dest="exclude_tracks",
        help="Exclude a source track ID (e.g. 02 or 2) from ripping. Repeatable.",
    )
    parser.add_argument("--ocr-rename", type=Path, help="Offline subtitle OCR rename mode on a folder.")
    parser.add_argument("--show", help="Show name for --ocr-rename mode.")
    parser.add_argument("--season", type=int, default=1, help="Season number for --ocr-rename mode.")
    return parser


def _normalize_excluded_tracks(raw_ids: list[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw in raw_ids:
        for part in raw.split(","):
            token = part.strip()
            if not token:
                continue
            normalized.append(f"{int(token):02d}" if token.isdigit() else token)
    return tuple(dict.fromkeys(normalized))


def parse_cli_args(argv: list[str] | None = None) -> tuple[argparse.ArgumentParser, CliArgs]:
    parser = build_arg_parser()
    ns = parser.parse_args(argv)
    cli = CliArgs(
        config=ns.config,
        tv_root=ns.tv_root,
        movie_root=ns.movie_root,
        music_root=ns.music_root,
        staging_dir=ns.staging_dir,
        cache_dir=ns.cache_dir,
        makemkv=ns.makemkv,
        eac=ns.eac,
        plex_scanner=ns.plex_scanner,
        plex_transcoder=ns.plex_transcoder,
        ripper=ns.ripper,
        library=ns.library,
        drive=ns.drive,
        query=ns.query,
        minlength=ns.minlength,
        lang=ns.lang,
        no_extras=bool(ns.no_extras),
        include_alt_audio=bool(ns.include_alt_audio),
        only_wanted=bool(ns.only_wanted),
        no_cache=bool(ns.no_cache),
        plan=bool(ns.plan),
        yes=bool(ns.yes),
        no_scan=bool(ns.no_scan),
        no_tui=bool(ns.no_tui),
        exclude_tracks=_normalize_excluded_tracks(list(ns.exclude_tracks)),
        ocr_rename=ns.ocr_rename,
        show=ns.show,
        season=int(ns.season),
    )
    return parser, cli


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    parser, args = parse_cli_args(argv)
    repo_root = Path(__file__).resolve().parent
    cfg = load_config(repo_root, config_path=args.config, overrides=args.to_config_overrides())
    pipeline = RipPipeline(build_default_registry(cfg))

    if args.ocr_rename is not None:
        if not args.show:
            parser.error("--ocr-rename requires --show")
        pipeline.run_content_matcher(
            args.ocr_rename,
            args.show,
            season=args.season,
            apply=args.yes,
        )
        return 0

    policy = cfg.selection_policy.with_excluded_tracks(args.exclude_tracks)

    if not args.no_tui and not args.plan and not args.yes:
        app = AutoRipApp(
            pipeline,
            TuiRunOptions(
                policy=policy,
                staging_dir=cfg.staging_dir,
                requested_drive=args.drive,
                fallback_query=args.query,
                min_duration_override=args.minlength,
                use_cache=not args.no_cache,
                force_per_track=args.only_wanted,
                trigger_library_scan=not args.no_scan,
                keep_eac_log=cfg.keep_eac_log,
                per_title_skip_threshold_mb=cfg.per_title_skip_threshold_mb,
            ),
        )
        return app.run() or 0

    try:
        session = pipeline.prepare(
            policy=policy,
            requested_drive=args.drive,
            fallback_query=args.query,
            min_duration_override=args.minlength,
            use_cache=not args.no_cache,
        )
    except UnmatchedDiscError as exc:
        print(f"\n{exc}")
        print(
            'Tip: Try passing `--query "Show or Movie Name"`, '
            "or rip to a folder and run `--ocr-rename`."
        )
        return 2
    except (RuntimeError, LookupError, ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}")
        return 1

    print(format_rip_plan_table(session.plan, policy))

    if args.plan:
        return 0

    if not args.yes:
        ans = input("Start ripping and organizing into library? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("Aborted.")
            return 0

    pipeline.execute(
        session,
        policy=policy,
        staging_root=cfg.staging_dir,
        force_per_track=args.only_wanted,
        trigger_library_scan=not args.no_scan,
        keep_eac_log=cfg.keep_eac_log,
    )
    print("\nAll done!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
