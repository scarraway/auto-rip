"""Pure console formatters for RipPlans and post-rip RenameProposals."""
from __future__ import annotations

from collections.abc import Sequence
from typing import assert_never

from riputils.domain.catalog import AlbumWork, MediaWork, MovieWork, SeriesWork
from riputils.domain.plan import (
    RenameProposal,
    RipPlan,
    SelectionPolicy,
    TrackDisposition,
)
from riputils.parsers.common import format_duration, format_size_human


def _describe_work(work: MediaWork) -> str:
    year_str = f" ({work.year})" if work.year else ""
    if isinstance(work, SeriesWork):
        return f"{work.title}{year_str} [Series]"
    if isinstance(work, MovieWork):
        return f"{work.title}{year_str} [Movie]"
    if isinstance(work, AlbumWork):
        return f"{work.artist} - {work.title}{year_str} [Album]"
    assert_never(work)


def format_rip_plan_table(plan: RipPlan, policy: SelectionPolicy) -> str:
    """Render an 88-column summary table of a RipPlan under the given SelectionPolicy."""
    cat = plan.catalog
    lines = [
        "",
        "=" * 88,
        f"Disc Label  : {plan.disc_label}  (Catalog: {cat.disc_name} | {cat.release_title})",
        f"Matched     : {_describe_work(cat.work)}",
        f"Destination : {plan.work_directory}",
        "=" * 88,
        f"{'TID':>3}  {'Source':<12} {'Dur':>7}  {'Size':>8}  {'Langs':<10} {'Action':<11} Target / Reason",
        "-" * 88,
    ]

    rip_count = 0
    skip_count = 0

    for pt in plan.tracks:
        src = pt.source
        langs = ",".join(dict.fromkeys(src.audio_languages)) or "?"
        dur_str = format_duration(src.duration_sec)
        size_str = format_size_human(src.size_bytes)

        if pt.disposition == TrackDisposition.ALT_AUDIO and policy.skip_alt_audio_dupes:
            action_label = "SKIP(LANG)"
            skip_count += 1
        elif pt.disposition == TrackDisposition.SKIP:
            action_label = "SKIP"
            skip_count += 1
        else:
            action_label = pt.disposition.value
            if pt.should_extract(policy):
                rip_count += 1

        if pt.placement is not None:
            target_str = str(pt.placement.relative_path)
            exists_tag = " [EXISTS]" if pt.placement.exists else ""
        else:
            target_str = pt.reason
            exists_tag = ""

        lines.append(
            f"{src.index:>3}  {src.source_name:<12} {dur_str:>7}  {size_str:>8}  "
            f"{langs:<10} {action_label:<11} {target_str}{exists_tag}"
        )

    lines.append("=" * 88)
    lines.append(f"Summary: {rip_count} track(s) to rip, {skip_count} skipped.\n")
    return "\n".join(lines)


def format_rename_proposals(proposals: Sequence[RenameProposal], *, apply: bool) -> str:
    """Format post-rip content matcher proposals for console display."""
    mode = "APPLY" if apply else "DRY RUN"
    lines = [f"--- Content Match Rename [{mode}] ---"]
    for prop in proposals:
        fname = prop.source_path.name
        if prop.destination_path is not None:
            lines.append(
                f"[MATCH {prop.confidence:.2f}] {fname} -> {prop.destination_path.name}"
            )
            if prop.evidence_snippet:
                lines.append(f"   Snippet: {prop.evidence_snippet}")
        else:
            lines.append(f"[UNMATCHED] {fname} | Snippet: {prop.evidence_snippet}")
    return "\n".join(lines)
