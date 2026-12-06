"""Pure binary Presentation Graphic Stream (PGS / `.sup`) packet and RLE bitmap decoder."""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Final

PGS_MAGIC: Final[bytes] = b"PG"
SEG_PALETTE_DEF: Final[int] = 0x14
SEG_OBJECT_DEF: Final[int] = 0x15
PGS_CLOCK_HZ: Final[int] = 90_000

RgbaColor = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class PgsFrame:
    """Decoded RGBA bitmap frame extracted from a PGS `.sup` stream."""

    index: int
    pts_seconds: int
    width: int
    height: int
    rgba_pixels: list[RgbaColor]


def ycrcb_to_rgba(y: int, cr: int, cb: int, alpha: int) -> RgbaColor:
    """Convert ITU-R BT.601 YCrCb + Alpha palette values into clamped 8-bit RGBA."""
    r = max(0, min(255, int(y + 1.402 * (cr - 128))))
    g = max(0, min(255, int(y - 0.344136 * (cb - 128) - 0.714136 * (cr - 128))))
    b = max(0, min(255, int(y + 1.772 * (cb - 128))))
    return (r, g, b, alpha)


def parse_palette_segment(seg_data: bytes | memoryview) -> dict[int, RgbaColor]:
    """Parse a PGS Palette Definition Segment (0x14) into `{entry_id: (R, G, B, A)}`."""
    palette: dict[int, RgbaColor] = {}
    pos = 2  # Skip palette ID and version byte
    while pos + 5 <= len(seg_data):
        entry_id = seg_data[pos]
        y = seg_data[pos + 1]
        cr = seg_data[pos + 2]
        cb = seg_data[pos + 3]
        alpha = seg_data[pos + 4]
        palette[entry_id] = ycrcb_to_rgba(y, cr, cb, alpha)
        pos += 5
    return palette


def decode_rle_indices(rle_data: bytes | memoryview) -> list[int]:
    """Decode PGS Run-Length Encoded (RLE) palette index stream."""
    pixels: list[int] = []
    pos = 0
    length = len(rle_data)

    while pos < length:
        first = rle_data[pos]
        pos += 1
        if first != 0:
            pixels.append(first)
            continue

        if pos >= length:
            break
        flag = rle_data[pos]
        pos += 1
        if flag == 0:
            # End-of-line marker
            continue

        mode = flag & 0xC0
        if mode == 0x00:
            pixels.extend([0] * flag)
        elif mode == 0x40:
            if pos >= length:
                break
            low = rle_data[pos]
            pos += 1
            count = ((flag & 0x3F) << 8) | low
            pixels.extend([0] * count)
        elif mode == 0x80:
            if pos >= length:
                break
            color = rle_data[pos]
            pos += 1
            count = flag & 0x3F
            pixels.extend([color] * count)
        elif mode == 0xC0:
            if pos + 1 >= length:
                break
            low = rle_data[pos]
            color = rle_data[pos + 1]
            pos += 2
            count = ((flag & 0x3F) << 8) | low
            pixels.extend([color] * count)

    return pixels


def decode_pgs_bytes(data: bytes, *, max_frames: int = 8) -> list[PgsFrame]:
    """Decode up to `max_frames` bitmap frames from raw `.sup` bytes."""
    view = memoryview(data)
    pos = 0
    total_len = len(view)
    palette: dict[int, RgbaColor] = {}
    frames: list[PgsFrame] = []

    while pos + 13 <= total_len and len(frames) < max_frames:
        if view[pos : pos + 2].tobytes() != PGS_MAGIC:
            break
        pts = struct.unpack(">I", view[pos + 2 : pos + 6])[0]
        seg_type = view[pos + 10]
        seg_len = struct.unpack(">H", view[pos + 11 : pos + 13])[0]
        seg_end = pos + 13 + seg_len
        if seg_end > total_len:
            break
        seg_data = view[pos + 13 : seg_end]
        pos = seg_end

        if seg_type == SEG_PALETTE_DEF:
            palette.update(parse_palette_segment(seg_data))
        elif seg_type == SEG_OBJECT_DEF and len(seg_data) >= 11:
            width, height = struct.unpack(">HH", seg_data[7:11])
            if width <= 0 or height <= 0:
                continue
            indices = decode_rle_indices(seg_data[11:])
            needed = width * height
            if len(indices) >= needed:
                rgba = [palette.get(idx, (0, 0, 0, 0)) for idx in indices[:needed]]
                frames.append(
                    PgsFrame(
                        index=len(frames),
                        pts_seconds=pts // PGS_CLOCK_HZ,
                        width=width,
                        height=height,
                        rgba_pixels=rgba,
                    )
                )

    return frames
