"""
rename_sequential.py - Generalized sequential episode renamer for ordered disc rips.

Replaces single-show hardcoded scripts with a dry-run-by-default CLI tool.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path


def build_sequential_renames(
    directory: Path,
    pattern: str,
    season: int,
    start_episode: int = 1,
    show_prefix: str | None = None,
) -> list[tuple[Path, Path]]:
    regex = re.compile(pattern)
    files = sorted(p for p in directory.iterdir() if p.is_file() and regex.match(p.name))
    operations: list[tuple[Path, Path]] = []
    ep = start_episode
    for src in files:
        ext = src.suffix
        if show_prefix:
            new_name = f"{show_prefix} - s{season:02d}e{ep:02d}{ext}"
        else:
            new_name = f"s{season:02d}e{ep:02d}{ext}"
        operations.append((src, directory / new_name))
        ep += 1
    return operations


def main() -> None:
    parser = argparse.ArgumentParser(description="Sequentially rename ordered TV rip files for Plex.")
    parser.add_argument("directory", type=Path, help="Folder containing sequential episode files.")
    parser.add_argument("--season", "-s", type=int, required=True, help="Season number (e.g. 1).")
    parser.add_argument("--start", type=int, default=1, help="Starting episode number (default: 1).")
    parser.add_argument("--show", help="Optional show prefix, e.g. 'Show Name (2020)'.")
    parser.add_argument("--pattern", default=r".+\.(mkv|mp4|m4v)$", help="Regex matching source filenames.")
    parser.add_argument("--apply", action="store_true", help="Apply renames (default is dry-run).")
    args = parser.parse_args()

    ops = build_sequential_renames(
        args.directory,
        pattern=args.pattern,
        season=args.season,
        start_episode=args.start,
        show_prefix=args.show,
    )
    if not ops:
        print(f"No files matched pattern '{args.pattern}' in {args.directory}")
        return

    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"--- Sequential Rename [{mode}] ---")
    for src, dst in ops:
        print(f"  {src.name} -> {dst.name}")
        if args.apply:
            src.rename(dst)


if __name__ == "__main__":
    main()
