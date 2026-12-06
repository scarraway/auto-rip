"""
auto_rip.py - Zero-token automated MakeMKV disc ripper and Plex media organizer.

Workflow:
  1. Detect optical drive & compute TheDiscDB ContentHash (Blu-ray / DVD).
  2. Query TheDiscDB GraphQL API (zero tokens) for exact track -> episode/movie metadata.
  3. Inspect MakeMKV titles, map each track to Plex naming standards, and preview the plan.
  4. Rip with MakeMKV, move/rename directly into Plex folders, and trigger Plex scan.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from riputils.config import load_config
from riputils.discdb import compute_thediscdb_hash, query_discdb_by_hash, query_discdb_by_title
from riputils.makemkv import detect_drives, inspect_makemkv_disc, parse_duration_seconds, run_rip
from riputils.ocr_fallback import ocr_rename_folder
from riputils.plex import match_tracks, resolve_library_target, scan_plex


def print_plan(
    plan: list[dict],
    disc_label: str,
    media: dict,
    rel: dict,
    db_disc: dict,
    target_dir: Path,
    skip_alt_audio: bool = True,
) -> None:
    print("\n" + "=" * 88)
    print(f"Disc Label  : {disc_label}  (TheDiscDB: {db_disc.get('name')} | {rel.get('title')})")
    print(f"Matched     : {media.get('title')} ({media.get('year')}) [{media.get('type')}]")
    print(f"Destination : {target_dir}")
    print("=" * 88)
    print(f"{'TID':>3}  {'Source':<12} {'Dur':>7}  {'Size':>8}  {'Langs':<10} {'Action':<11} Target / Reason")
    print("-" * 88)
    rip_count = 0
    skip_count = 0
    for p in plan:
        langs = ",".join(dict.fromkeys(p["audio_langs"])) or "?"
        action = p["action"]
        if action == "ALT_AUDIO" and skip_alt_audio:
            action_label = "SKIP(LANG)"
            skip_count += 1
        elif action == "SKIP":
            action_label = "SKIP"
            skip_count += 1
        else:
            action_label = action
            if not (p["dest"] and p["dest"].exists()):
                rip_count += 1
        target_str = str(p["dest"].relative_to(target_dir)) if p["dest"] else p["reason"]
        exists_tag = " [EXISTS]" if (p["dest"] and p["dest"].exists()) else ""
        print(f"{p['tid']:>3}  {p['source_file']:<12} {p['duration_str']:>7}  {p['size_str']:>8}  {langs:<10} {action_label:<11} {target_str}{exists_tag}")
    print("=" * 88)
    print(f"Summary: {rip_count} track(s) to rip, {skip_count} skipped.\n")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Zero-token automated MakeMKV disc ripper for Plex.")
    parser.add_argument("--config", type=Path, help="Path to config.toml (default: ./config.toml).")
    parser.add_argument("--tv-root", type=Path, help="Override Plex TV Shows root directory.")
    parser.add_argument("--movie-root", type=Path, help="Override Plex Movies root directory.")
    parser.add_argument("--staging-dir", type=Path, help="Override temporary staging directory.")
    parser.add_argument("--cache-dir", type=Path, help="Override TheDiscDB cache directory.")
    parser.add_argument("--makemkv", help="Override path to makemkvcon64 / makemkvcon.")
    parser.add_argument("--plex-scanner", help="Override path to Plex Media Scanner.")
    parser.add_argument("--plex-transcoder", help="Override path to Plex Transcoder or ffmpeg.")
    parser.add_argument("--drive", help="Optical drive letter or mount path (e.g. D:). Auto-detects if omitted.")
    parser.add_argument("--query", help="Optional title override to search TheDiscDB if hash is unmatched.")
    parser.add_argument("--minlength", type=int, help="Override MakeMKV minimum title length in seconds.")
    parser.add_argument("--lang", help="Preferred audio language code (default from config: eng).")
    parser.add_argument("--no-extras", action="store_true", help="Skip short Extras/Shorts tracks.")
    parser.add_argument("--include-alt-audio", action="store_true", help="Keep non-preferred-language duplicates in Other/.")
    parser.add_argument("--only-wanted", action="store_true", help="Rip wanted tracks individually instead of single-pass 'all'.")
    parser.add_argument("--no-cache", action="store_true", help="Bypass local TheDiscDB response cache.")
    parser.add_argument("--plan", action="store_true", help="Dry-run: inspect disc, fetch metadata, print plan, and exit.")
    parser.add_argument("--yes", "-y", action="store_true", help="Rip immediately without confirmation prompt.")
    parser.add_argument("--no-scan", action="store_true", help="Do not trigger Plex Media Scanner after ripping.")
    parser.add_argument("--ocr-rename", type=Path, help="Offline zero-token OCR rename mode for an existing folder.")
    parser.add_argument("--show", help="Show name for --ocr-rename mode.")
    parser.add_argument("--season", type=int, default=1, help="Season number for --ocr-rename mode.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent
    overrides = {
        "tv_root": str(args.tv_root) if args.tv_root else None,
        "movie_root": str(args.movie_root) if args.movie_root else None,
        "staging_dir": str(args.staging_dir) if args.staging_dir else None,
        "cache_dir": str(args.cache_dir) if args.cache_dir else None,
        "makemkv": args.makemkv,
        "plex_scanner": args.plex_scanner,
        "plex_transcoder": args.plex_transcoder,
        "preferred_language": args.lang,
        "include_extras": False if args.no_extras else None,
        "skip_alt_audio_dupes": False if args.include_alt_audio else None,
    }
    cfg = load_config(repo_root, config_path=args.config, overrides=overrides)

    if args.ocr_rename:
        if not args.show:
            parser.error("--ocr-rename requires --show")
        ocr_rename_folder(args.ocr_rename, args.show, args.season, cfg.plex_transcoder_exe, apply=args.yes)
        return

    if not cfg.makemkv_exe:
        print("MakeMKV CLI (makemkvcon64 / makemkvcon) not found. Set it in config.toml or --makemkv.")
        sys.exit(1)

    drives = detect_drives(cfg.makemkv_exe)
    if not drives:
        print("No optical drive with loaded media detected.")
        sys.exit(1)

    drive_info = drives[0]
    if args.drive:
        want = args.drive.rstrip("\\").upper()
        matches = [d for d in drives if d["drive"].upper() == want]
        if not matches:
            print(f"Drive {args.drive} not found among loaded drives: {drives}")
            sys.exit(1)
        drive_info = matches[0]

    print(f"Detected disc in {drive_info['drive']} (disc:{drive_info['disc_id']}): '{drive_info['label']}'")
    content_hash, fmt = compute_thediscdb_hash(drive_info["drive"])
    print(f"Disc format: {fmt} | ContentHash: {content_hash}")

    lookup = query_discdb_by_hash(content_hash, cache_dir=cfg.cache_dir, use_cache=not args.no_cache)
    if not lookup and args.query:
        _, temp_titles = inspect_makemkv_disc(cfg.makemkv_exe, drive_info["disc_id"], args.minlength or 60)
        lookup = query_discdb_by_title(args.query, temp_titles)

    if not lookup:
        print(f"\nNo exact match found on TheDiscDB for ContentHash {content_hash}.")
        print("Tip: Try passing `--query \"Show or Movie Name\"`, or rip to a folder and run `--ocr-rename`.")
        sys.exit(2)

    media, rel, db_disc = lookup
    if args.minlength is not None:
        minlength = args.minlength
    else:
        wanted_durs = [
            parse_duration_seconds(t.get("duration"))
            for t in db_disc.get("titles", [])
            if t.get("item") and (cfg.include_extras or t["item"].get("type") != "Extra")
        ]
        minlength = max(45, min(wanted_durs) - 5) if wanted_durs else 120

    print(f"Scanning disc tracks with MakeMKV (--minlength={minlength}s)...")
    disc_label, mak_titles = inspect_makemkv_disc(cfg.makemkv_exe, drive_info["disc_id"], minlength)

    target_dir, base_name, is_series = resolve_library_target(media, cfg)
    plan = match_tracks(
        mak_titles,
        db_disc,
        target_dir,
        base_name,
        is_series,
        preferred_lang=cfg.preferred_language,
        include_extras=cfg.include_extras,
    )

    print_plan(
        plan,
        disc_label or drive_info["label"],
        media,
        rel,
        db_disc,
        target_dir,
        skip_alt_audio=cfg.skip_alt_audio_dupes,
    )

    if args.plan:
        return

    if not args.yes:
        ans = input("Start ripping and organizing into Plex? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("Aborted.")
            return

    run_rip(
        cfg.makemkv_exe,
        drive_info["disc_id"],
        minlength,
        plan,
        cfg.staging_dir / content_hash,
        skip_alt_audio=cfg.skip_alt_audio_dupes,
        only_wanted=args.only_wanted,
        per_title_skip_threshold_mb=cfg.per_title_skip_threshold_mb,
    )

    if not args.no_scan:
        scan_plex(cfg, target_dir, is_series)

    print("\nAll done!")


if __name__ == "__main__":
    main()
