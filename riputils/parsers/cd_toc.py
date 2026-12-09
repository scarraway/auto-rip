"""Pure Red Book Audio CD TOC parsing and MusicBrainz DiscID computation."""
from __future__ import annotations

import base64
import hashlib
import struct
from dataclasses import dataclass
from typing import Final

CD_FRAMES_PER_SECOND: Final[int] = 75
_CD_EXTRA_LEADOUT_ADJUST_FRAMES: Final[int] = 11400  # 152 seconds (2:02)
_LEADOUT_TRACK_NUMBER: Final[int] = 0xAA


@dataclass(frozen=True, slots=True)
class CdTrackToc:
    """A single track entry from a physical Audio CD Table of Contents."""

    track_number: int
    offset_frames: int
    duration_sec: int
    is_data: bool = False


@dataclass(frozen=True, slots=True)
class CdToc:
    """Normalized Audio CD Table of Contents for DiscID calculation and track inspection."""

    first_track: int
    last_track: int
    leadout_offset: int
    tracks: tuple[CdTrackToc, ...]


def msf_to_frames(minutes: int, seconds: int, frames: int) -> int:
    """Convert Red Book MSF (Minutes:Seconds:Frames) to absolute frame offset."""
    return (minutes * 60 + seconds) * CD_FRAMES_PER_SECOND + frames


def parse_windows_cdrom_toc(raw_bytes: bytes) -> CdToc:
    """Parse a raw Windows `CDROM_TOC` buffer returned by `IOCTL_CDROM_READ_TOC`."""
    if len(raw_bytes) < 4:
        raise ValueError(f"CDROM_TOC buffer too short ({len(raw_bytes)} bytes).")

    toc_len, first_track, last_track = struct.unpack_from(">HBB", raw_bytes, 0)
    if first_track < 1 or last_track < first_track or last_track > 99:
        raise ValueError(f"Invalid CDROM_TOC track range: {first_track}..{last_track}.")

    # Windows CDROM_TOC.Length excludes the 2-byte Length field itself.
    max_bytes = min(len(raw_bytes), toc_len + 2)
    entry_count = (max_bytes - 4) // 8
    raw_entries: list[tuple[int, int, bool]] = []
    leadout_offset: int | None = None

    for idx in range(entry_count):
        offset = 4 + idx * 8
        _res0, adr_control, track_num, _res1, _addr0, m, s, f = struct.unpack_from(
            "BBBBBBBB", raw_bytes, offset
        )
        frame_offset = msf_to_frames(m, s, f)
        control = adr_control & 0x0F
        is_data = (control & 0x04) != 0
        if track_num == _LEADOUT_TRACK_NUMBER:
            leadout_offset = frame_offset
            break
        if first_track <= track_num <= last_track:
            raw_entries.append((track_num, frame_offset, is_data))

    if leadout_offset is None:
        raise ValueError("CDROM_TOC buffer is missing the 0xAA lead-out entry.")
    if not raw_entries:
        raise ValueError("CDROM_TOC buffer contains no track entries.")

    # Per MusicBrainz DiscID spec, Enhanced CDs (CD-Extra) have a trailing data track
    # that must be excluded with a 11400-frame (2:02) lead-out adjustment.
    if len(raw_entries) > 1 and raw_entries[-1][2]:
        data_track_num, data_offset, _ = raw_entries.pop()
        if data_track_num == last_track:
            last_track -= 1
            leadout_offset = max(0, data_offset - _CD_EXTRA_LEADOUT_ADJUST_FRAMES)

    audio_entries = [(num, off, is_data) for num, off, is_data in raw_entries if not is_data]
    if not audio_entries:
        raise ValueError("CDROM_TOC contains no audio tracks.")

    tracks: list[CdTrackToc] = []
    for i, (track_num, start_frame, is_data) in enumerate(audio_entries):
        end_frame = audio_entries[i + 1][1] if i + 1 < len(audio_entries) else leadout_offset
        frame_len = max(0, end_frame - start_frame)
        dur_sec = max(1, round(frame_len / CD_FRAMES_PER_SECOND))
        tracks.append(
            CdTrackToc(
                track_number=track_num,
                offset_frames=start_frame,
                duration_sec=dur_sec,
                is_data=is_data,
            )
        )

    return CdToc(
        first_track=first_track,
        last_track=last_track,
        leadout_offset=leadout_offset,
        tracks=tuple(tracks),
    )


def compute_musicbrainz_discid(toc: CdToc) -> str:
    """Compute the standard MusicBrainz DiscID string from a parsed CdToc."""
    if toc.first_track < 1 or toc.last_track < toc.first_track or toc.last_track > 99:
        raise ValueError(f"Invalid CD TOC track range: {toc.first_track}..{toc.last_track}.")

    offsets_by_track = {tr.track_number: tr.offset_frames for tr in toc.tracks}
    parts = [f"{toc.first_track:02X}", f"{toc.last_track:02X}", f"{toc.leadout_offset:08X}"]
    for track_num in range(1, 100):
        offset = offsets_by_track.get(track_num, 0) if toc.first_track <= track_num <= toc.last_track else 0
        parts.append(f"{offset:08X}")

    payload = "".join(parts).encode("ascii")
    digest = hashlib.sha1(payload).digest()
    encoded = base64.b64encode(digest).decode("ascii")
    return encoded.replace("+", ".").replace("/", "_").replace("=", "-")
