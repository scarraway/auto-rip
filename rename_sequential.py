"""
rename_sequential.py - Generalized sequential episode renamer for ordered disc rips.

Uses shared Plex episode naming helpers and typed RenameProposal models.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from riputils.domain.plan import RenameProposal
from riputils.parsers.plex import format_episode_filename


def build_sequential_renames(
    directory: Path,
    pattern: str,
    season: int,
    start_episode: int = 1,
    show_prefix: str | None = None,
) -> tuple[RenameProposal, ...]:
    """Build ordered RenameProposals for files in `directory` matching `pattern`."""
    regex = re.compile(pattern)
    files = sorted(p for p in directory.iterdir() if p.is_file() and regex.match(p.name))
    proposals: list[RenameProposal] = []
    for offset, src in enumerate(files):
        ep_num = start_episode + offset
        new_name = format_episode_filename(
            base_name=show_prefix,
            season=season,
            episode=ep_num,
            episode_title=None,
            ext=src.suffix or ".mkv",
        )
        proposals.append(RenameProposal(source_path=src, destination_path=directory / new_name))
    return tuple(proposals)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sequentially rename ordered TV rip files for Plex.")
    parser.add_argument("directory", type=Path, help="Folder containing sequential episode files.")
    parser.add_argument("--season", "-s", type=int, required=True, help="Season number (e.g. 1).")
    parser.add_argument("--start", type=int, default=1, help="Starting episode number (default: 1).")
    parser.add_argument("--show", help="Optional show prefix, e.g. 'Show Name (2020)'.")
    parser.add_argument(
        "--pattern",
        default=r".+\.(mkv|mp4|m4v)$",
        help="Regex matching source filenames.",
    )
    parser.add_argument("--apply", action="store_true", help="Apply renames (default is dry-run).")
    args = parser.parse_args(argv)

    proposals = build_sequential_renames(
        args.directory,
        pattern=args.pattern,
        season=args.season,
        start_episode=args.start,
        show_prefix=args.show,
    )
    if not proposals:
        print(f"No files matched pattern '{args.pattern}' in {args.directory}")
        return 0

    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"--- Sequential Rename [{mode}] ---")
    for prop in proposals:
        if prop.destination_path is None:
            continue
        print(f"  {prop.source_path.name} -> {prop.destination_path.name}")
        if args.apply:
            prop.source_path.rename(prop.destination_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
