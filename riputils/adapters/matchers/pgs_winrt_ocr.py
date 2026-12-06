"""PGS subtitle extraction + Windows WinRT OCR content matcher implementing ContentMatcherPort."""
from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from PIL import Image

from riputils.adapters.metadata.tvmaze import TvMazeClient
from riputils.domain.plan import RenameProposal
from riputils.parsers.pgs import PgsFrame, decode_pgs_bytes
from riputils.parsers.plex import format_episode_filename, format_work_base_name
from riputils.parsers.tvmaze import match_text_to_episode
from riputils.ports.protocols import ContentMatcherPort

_WINRT_OCR_POWERSHELL: Final[str] = r"""
param([string]$ImagePath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation``1"
})[0]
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


def extract_intro_pgs_frames(
    transcoder_exe: str,
    mkv_path: Path,
    work_dir: Path,
    *,
    intro_seconds: int = 90,
    max_frames: int = 8,
) -> list[PgsFrame]:
    """Demux the first PGS subtitle stream from `mkv_path` and decode up to `max_frames` bitmaps."""
    sup_path = work_dir / f"{mkv_path.stem}.sup"
    cmd = [
        transcoder_exe,
        "-t",
        str(intro_seconds),
        "-i",
        str(mkv_path),
        "-map",
        "0:s:0",
        "-c:s",
        "copy",
        str(sup_path),
        "-y",
    ]
    subprocess.run(cmd, capture_output=True, check=False)
    if not sup_path.is_file():
        return []
    try:
        raw = sup_path.read_bytes()
        return decode_pgs_bytes(raw, max_frames=max_frames)
    finally:
        sup_path.unlink(missing_ok=True)


def stitch_pgs_frames_to_image(frames: Sequence[PgsFrame], out_path: Path) -> Path:
    """Composite decoded RGBA subtitle frames vertically onto a high-contrast RGB canvas."""
    rendered: list[Image.Image] = []
    for frame in frames:
        im = Image.new("RGBA", (frame.width, frame.height))
        im.putdata(frame.rgba_pixels)
        rendered.append(im)

    max_w = max(im.width for im in rendered)
    total_h = sum(im.height + 12 for im in rendered)
    canvas = Image.new("RGBA", (max_w + 20, total_h + 20), (20, 20, 20, 255))
    y_offset = 10
    for im in rendered:
        canvas.paste(im, (10, y_offset), im)
        y_offset += im.height + 12

    canvas.convert("RGB").save(out_path)
    return out_path


def run_winrt_ocr(image_path: Path) -> str:
    """Invoke Windows built-in WinRT OCR engine on `image_path`."""
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as tf:
        tf.write(_WINRT_OCR_POWERSHELL)
        ps_path = Path(tf.name)
    try:
        res = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps_path),
                "-ImagePath",
                str(image_path),
            ],
            capture_output=True,
            text=True,
            errors="ignore",
            check=False,
        )
        return res.stdout.strip()
    finally:
        ps_path.unlink(missing_ok=True)


class PgsWinRtOcrMatcher(ContentMatcherPort):
    """Matches unindexed `.mkv` TV episodes via PGS intro subtitle extraction + WinRT OCR."""

    def __init__(
        self,
        transcoder_exe: str | None,
        tvmaze_client: TvMazeClient | None = None,
        *,
        intro_seconds: int = 90,
    ) -> None:
        self._transcoder_exe = transcoder_exe
        self._tvmaze = tvmaze_client or TvMazeClient()
        self._intro_seconds = intro_seconds

    @property
    def name(self) -> str:
        return "pgs_winrt_ocr"

    def propose_renames(
        self,
        folder: Path,
        work_query: str,
        *,
        season: int = 1,
    ) -> Sequence[RenameProposal]:
        if not self._transcoder_exe or not os.path.exists(self._transcoder_exe):
            raise FileNotFoundError(
                "Plex Transcoder or ffmpeg not found; cannot extract subtitles for OCR."
            )

        season_info = self._tvmaze.fetch_season(work_query, season)
        base_name = format_work_base_name(season_info.show_name, season_info.year)
        mkv_files = sorted(folder.glob("*.mkv"))
        if not mkv_files:
            return ()

        proposals: list[RenameProposal] = []
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            for mkv_path in mkv_files:
                frames = extract_intro_pgs_frames(
                    self._transcoder_exe,
                    mkv_path,
                    tmp_dir,
                    intro_seconds=self._intro_seconds,
                )
                ocr_text = ""
                if frames:
                    composite = stitch_pgs_frames_to_image(
                        frames, tmp_dir / f"{mkv_path.stem}_comp.png"
                    )
                    ocr_text = run_winrt_ocr(composite)

                matched = match_text_to_episode(ocr_text, season_info.episodes)
                snippet = ocr_text[:140]
                if matched is not None:
                    best_ep, score = matched
                    new_fname = format_episode_filename(
                        base_name=base_name,
                        season=season,
                        episode=best_ep.number,
                        episode_title=best_ep.title,
                        ext=mkv_path.suffix,
                    )
                    proposals.append(
                        RenameProposal(
                            source_path=mkv_path,
                            destination_path=folder / new_fname,
                            confidence=score,
                            evidence_snippet=snippet,
                        )
                    )
                else:
                    proposals.append(
                        RenameProposal(
                            source_path=mkv_path,
                            destination_path=None,
                            confidence=0.0,
                            evidence_snippet=snippet,
                        )
                    )
        return tuple(proposals)
