"""Pure, adapter-agnostic track matching and RipPlan generation."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import assert_never

from riputils.domain.catalog import (
    AlbumWork,
    CatalogDisc,
    CatalogItem,
    CatalogTrack,
    EpisodeItem,
    ExtraItem,
    MovieItem,
    MusicTrackItem,
    UnclassifiedItem,
)
from riputils.domain.plan import (
    PlannedTrack,
    RipPlan,
    SelectionPolicy,
    TrackDisposition,
)
from riputils.domain.source import (
    MatchKey,
    SegmentMapKey,
    SourceDisc,
    SourceFileKey,
    SourceTrack,
    TrackNumberKey,
)
from riputils.ports.protocols import MediaLibraryPort


def compute_min_duration_sec(
    catalog: CatalogDisc,
    *,
    include_extras: bool,
    explicit_override: int | None = None,
) -> int:
    """Calculate the minimum track scan duration from wanted catalog tracks."""
    if explicit_override is not None:
        return explicit_override
    if isinstance(catalog.work, AlbumWork):
        return 0

    wanted_durations = [
        tr.duration_sec
        for tr in catalog.tracks
        if tr.duration_sec is not None
        and tr.duration_sec > 0
        and tr.item is not None
        and (include_extras or not isinstance(tr.item, ExtraItem))
    ]
    if not wanted_durations:
        return 120
    return max(45, min(wanted_durations) - 5)


def pair_source_and_catalog_tracks(
    source_tracks: Sequence[SourceTrack],
    catalog_tracks: Sequence[CatalogTrack],
) -> list[tuple[SourceTrack, CatalogTrack | None]]:
    """Pair physical SourceTracks with CatalogTracks using primary and fallback MatchKeys."""
    by_primary_key: dict[MatchKey, CatalogTrack] = {}
    by_source_file: defaultdict[SourceFileKey, list[CatalogTrack]] = defaultdict(list)

    for ct in catalog_tracks:
        for key in ct.match_keys:
            if isinstance(key, SegmentMapKey | TrackNumberKey):
                by_primary_key[key] = ct
            elif isinstance(key, SourceFileKey):
                by_source_file[key].append(ct)

    paired: list[tuple[SourceTrack, CatalogTrack | None]] = []
    for st in source_tracks:
        matched: CatalogTrack | None = None
        for key in st.match_keys:
            if isinstance(key, SegmentMapKey | TrackNumberKey) and key in by_primary_key:
                matched = by_primary_key[key]
                break
        if matched is None:
            for key in st.match_keys:
                if isinstance(key, SourceFileKey):
                    candidates = by_source_file.get(key, [])
                    if len(candidates) == 1:
                        matched = candidates[0]
                        break
        paired.append((st, matched))
    return paired


def _describe_item(item: CatalogItem, placement_rel_parent: str) -> str:
    if isinstance(item, EpisodeItem):
        return f"s{item.season:02d}e{item.episode:02d} - {item.title}"
    if isinstance(item, MovieItem):
        return f"Main Movie: {item.title}"
    if isinstance(item, ExtraItem):
        sub = placement_rel_parent or "Extra"
        return f"Extra ({sub}): {item.title}"
    if isinstance(item, MusicTrackItem):
        return f"Track {item.track_number:02d} - {item.title}"
    if isinstance(item, UnclassifiedItem):
        return f"{item.raw_type}: {item.title}"
    assert_never(item)


def _item_title(item: CatalogItem) -> str:
    return item.title


def _effective_languages(source: SourceTrack, catalog_track: CatalogTrack) -> tuple[str, ...]:
    return source.audio_languages or catalog_track.audio_languages


def build_rip_plan(
    source_disc: SourceDisc,
    catalog_disc: CatalogDisc,
    library: MediaLibraryPort,
    policy: SelectionPolicy,
) -> RipPlan:
    """Build a complete, immutable RipPlan mapping SourceDisc tracks into LibraryPlacements."""
    work = catalog_disc.work
    work_dir = library.resolve_work_directory(work)
    paired = pair_source_and_catalog_tracks(source_disc.tracks, catalog_disc.tracks)

    pref_lang = policy.preferred_language.lower()
    has_any_preferred = any(
        pref_lang in _effective_languages(st, ct)
        for st, ct in paired
        if ct is not None and ct.item is not None
    )

    planned: list[PlannedTrack] = []
    for st, ct in paired:
        if ct is None:
            planned.append(
                PlannedTrack(
                    source=st,
                    catalog_track=None,
                    disposition=TrackDisposition.SKIP,
                    reason="No matched item (menu/bumper)",
                    placement=None,
                )
            )
            continue

        if ct.unrippable_reason:
            planned.append(
                PlannedTrack(
                    source=st,
                    catalog_track=ct,
                    disposition=TrackDisposition.SKIP,
                    reason=ct.unrippable_reason,
                    placement=None,
                )
            )
            continue

        item = ct.item
        if item is None:
            planned.append(
                PlannedTrack(
                    source=st,
                    catalog_track=ct,
                    disposition=TrackDisposition.SKIP,
                    reason="No matched item (menu/bumper)",
                    placement=None,
                )
            )
            continue

        langs = _effective_languages(st, ct)
        if pref_lang not in langs and langs and has_any_preferred:
            alt_placement = library.plan_alt_audio_placement(
                work_directory=work_dir,
                item_title=_item_title(item),
                languages=langs,
                container_ext=st.container_ext,
            )
            planned.append(
                PlannedTrack(
                    source=st,
                    catalog_track=ct,
                    disposition=TrackDisposition.ALT_AUDIO,
                    reason=f"Non-{pref_lang} track",
                    placement=alt_placement,
                )
            )
            continue

        if isinstance(item, ExtraItem) and not policy.include_extras:
            planned.append(
                PlannedTrack(
                    source=st,
                    catalog_track=ct,
                    disposition=TrackDisposition.SKIP,
                    reason=f"Extra skipped (--no-extras): {item.title}",
                    placement=None,
                )
            )
            continue

        placement = library.plan_placement(work, work_dir, item, st)
        rel_parent = placement.relative_path.parent.name
        planned.append(
            PlannedTrack(
                source=st,
                catalog_track=ct,
                disposition=TrackDisposition.RIP,
                reason=_describe_item(item, rel_parent),
                placement=placement,
            )
        )

    return RipPlan(
        disc_label=source_disc.label or source_disc.drive.disc_label,
        catalog=catalog_disc,
        work_directory=work_dir,
        tracks=tuple(planned),
    )
