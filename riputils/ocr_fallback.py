"""Self-contained zero-token subtitle OCR fallback for discs missing from TheDiscDB."""
from __future__ import annotations

import difflib
import glob
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path

import requests
from PIL import Image

from .plex import sanitize_filename


def decode_pgs_subtitles(sup_path: str, out_dir: str, prefix: str, max_images: int = 8) -> list[str]:
    """Decode PGS (.sup) subtitle bitmaps to PNG using Pillow."""
    if not os.path.exists(sup_path):
        return []
    with open(sup_path, "rb") as f:
        data = f.read()

    pos = 0
    palette: dict[int, tuple[int, int, int, int]] = {}
    saved_images: list[str] = []
    img_idx = 0

    while pos < len(data) and img_idx < max_images:
        if data[pos:pos + 2] != b"PG":
            break
        pts = struct.unpack(">I", data[pos + 2:pos + 6])[0]
        seg_type = data[pos + 10]
        seg_len = struct.unpack(">H", data[pos + 11:pos + 13])[0]
        seg_data = data[pos + 13:pos + 13 + seg_len]
        pos += 13 + seg_len

        if seg_type == 0x14:
            p_pos = 2
            while p_pos + 5 <= len(seg_data):
                entry_id = seg_data[p_pos]
                y, cr, cb, a = seg_data[p_pos + 1:p_pos + 5]
                r = max(0, min(255, int(y + 1.402 * (cr - 128))))
                g = max(0, min(255, int(y - 0.344136 * (cb - 128) - 0.714136 * (cr - 128))))
                b = max(0, min(255, int(y + 1.772 * (cb - 128))))
                palette[entry_id] = (r, g, b, a)
                p_pos += 5
        elif seg_type == 0x15 and len(seg_data) >= 11:
            w, h = struct.unpack(">HH", seg_data[7:11])
            rle_data = seg_data[11:]
            pixels: list[int] = []
            r_pos = 0
            while r_pos < len(rle_data):
                b = rle_data[r_pos]
                r_pos += 1
                if b != 0:
                    pixels.append(b)
                else:
                    if r_pos >= len(rle_data):
                        break
                    b2 = rle_data[r_pos]
                    r_pos += 1
                    if b2 == 0:
                        pass
                    elif (b2 & 0xC0) == 0:
                        pixels.extend([0] * b2)
                    elif (b2 & 0xC0) == 0x40:
                        b3 = rle_data[r_pos]; r_pos += 1
                        pixels.extend([0] * (((b2 & 0x3F) << 8) | b3))
                    elif (b2 & 0xC0) == 0x80:
                        b3 = rle_data[r_pos]; r_pos += 1
                        pixels.extend([b3] * (b2 & 0x3F))
                    elif (b2 & 0xC0) == 0xC0:
                        b3 = rle_data[r_pos]; r_pos += 1
                        b4 = rle_data[r_pos]; r_pos += 1
                        pixels.extend([b4] * (((b2 & 0x3F) << 8) | b3))
            if w > 0 and h > 0 and len(pixels) >= w * h:
                img = Image.new("RGBA", (w, h))
                img.putdata([palette.get(p, (0, 0, 0, 0)) for p in pixels[:w * h]])
                out_file = os.path.join(out_dir, f"{prefix}_{img_idx}_{pts // 90000}s.png")
                img.save(out_file)
                saved_images.append(out_file)
                img_idx += 1

    return saved_images


def extract_intro_subtitles(transcoder_exe: str, file_path: str, out_dir: str, seconds: int = 90) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    base_name = os.path.splitext(os.path.basename(file_path))[0]
    sup_path = os.path.join(out_dir, f"{base_name}.sup")
    cmd = [
        transcoder_exe, "-t", str(seconds), "-i", file_path,
        "-map", "0:s:0", "-c:s", "copy", sup_path, "-y",
    ]
    subprocess.run(cmd, capture_output=True)
    images = decode_pgs_subtitles(sup_path, out_dir, base_name)
    if os.path.exists(sup_path):
        os.remove(sup_path)
    return images


def winrt_ocr_image(image_path: str) -> str:
    """Run Windows built-in WinRT OCR on an image without external OCR binaries."""
    ps = r"""
param([string]$ImagePath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation``1" })[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$res = Await ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
Write-Output $res.Text
"""
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as tf:
        tf.write(ps)
        ps_path = tf.name
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path, "-ImagePath", image_path],
            capture_output=True, text=True, errors="ignore",
        )
        return res.stdout.strip()
    finally:
        os.remove(ps_path)


def fetch_tvmaze_episodes(show_name: str, season: int) -> tuple[str, int | None, list[dict]]:
    r = requests.get("https://api.tvmaze.com/singlesearch/shows", params={"q": show_name, "embed": "episodes"}, timeout=15)
    r.raise_for_status()
    data = r.json()
    premiered = (data.get("premiered") or "")[:4]
    year = int(premiered) if premiered.isdigit() else None
    eps = [e for e in data.get("_embedded", {}).get("episodes", []) if e.get("season") == season]
    return data["name"], year, eps


def ocr_rename_folder(folder: Path, show_name: str, season: int, transcoder_exe: str | None, apply: bool) -> None:
    if not transcoder_exe or not os.path.exists(transcoder_exe):
        raise FileNotFoundError("Plex Transcoder or ffmpeg not found; cannot extract subtitles for OCR.")

    canon_name, year, episodes = fetch_tvmaze_episodes(show_name, season)
    base_name = f"{sanitize_filename(canon_name)} ({year})" if year else sanitize_filename(canon_name)
    files = sorted(glob.glob(str(folder / "*.mkv")))
    if not files:
        print(f"No .mkv files found in {folder}")
        return

    with tempfile.TemporaryDirectory() as tmp:
        for fpath in files:
            imgs = extract_intro_subtitles(transcoder_exe, fpath, tmp, seconds=90)
            joined = ""
            if imgs:
                opened = [Image.open(p) for p in imgs]
                w = max(im.width for im in opened)
                h = sum(im.height + 12 for im in opened)
                canvas = Image.new("RGBA", (w + 20, h + 20), (20, 20, 20, 255))
                y = 10
                for im in opened:
                    canvas.paste(im, (10, y), im)
                    y += im.height + 12
                comp = os.path.join(tmp, "comp.png")
                canvas.convert("RGB").save(comp)
                joined = winrt_ocr_image(comp)

            best_ep = None
            best_score = 0.0
            for ep in episodes:
                etitle = ep["name"]
                if etitle.lower() in joined.lower():
                    best_ep = ep
                    best_score = 1.0
                    break
                summary = re.sub(r"<[^>]+>", "", ep.get("summary") or "")
                ratio = difflib.SequenceMatcher(None, joined.lower(), (etitle + " " + summary).lower()).quick_ratio()
                if ratio > best_score:
                    best_score = ratio
                    best_ep = ep

            fname = os.path.basename(fpath)
            if best_ep:
                new_name = f"{base_name} - s{season:02d}e{best_ep['number']:02d} - {sanitize_filename(best_ep['name'])}.mkv"
                print(f"[MATCH {best_score:.2f}] {fname} -> {new_name}")
                print(f"   OCR snippet: {joined[:140]}")
                if apply:
                    os.rename(fpath, folder / new_name)
            else:
                print(f"[UNMATCHED] {fname} | OCR: {joined[:140]}")
