"""MakeMKV CLI wrapper: drive detection, info parsing, and ripping."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path


def parse_duration_seconds(dur_str: str) -> int:
    if not dur_str:
        return 0
    parts = [int(x) for x in dur_str.strip().split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0]


def parse_size_mb(size_str: str) -> float:
    if not size_str:
        return 0.0
    m = re.match(r"([\d.]+)\s*(GB|MB|KB|B)", size_str.strip(), re.I)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "GB":
        return val * 1024
    if unit == "MB":
        return val
    if unit == "KB":
        return val / 1024
    return val / (1024 * 1024)


def parse_drive_list(stdout: str) -> list[dict]:
    drives = []
    for line in stdout.splitlines():
        m = re.match(r'^DRV:(\d+),(\d+),(\d+),(\d+),"(.*?)","(.*?)","(.*?)"$', line.strip())
        if not m:
            continue
        disc_id, visible, _, _, drive_name, disc_label, drive_letter = m.groups()
        if int(visible) == 2 and drive_letter:
            drives.append({
                "disc_id": int(disc_id),
                "drive_name": drive_name,
                "label": disc_label,
                "drive": drive_letter.rstrip("\\"),
            })
    return drives


def detect_drives(makemkv_exe: str) -> list[dict]:
    res = subprocess.run([makemkv_exe, "-r", "info", "list"], capture_output=True, text=True, errors="ignore")
    return parse_drive_list(res.stdout)


def parse_disc_info(stdout: str) -> tuple[str, list[dict]]:
    disc_title = ""
    tinfo: dict[int, dict[int, str]] = defaultdict(dict)
    sinfo: dict[tuple, str | bool] = {}

    for line in stdout.splitlines():
        s = line.strip()
        mc = re.match(r'^CINFO:(\d+),\d+,"(.*)"$', s)
        if mc and int(mc.group(1)) in (2, 30, 32) and not disc_title:
            disc_title = mc.group(2)
        mt = re.match(r'^TINFO:(\d+),(\d+),\d+,"(.*)"$', s)
        if mt:
            tinfo[int(mt.group(1))][int(mt.group(2))] = mt.group(3)
        ms = re.match(r'^SINFO:(\d+),(\d+),3,0,"(.*)"$', s)
        if ms:
            sinfo[(int(ms.group(1)), int(ms.group(2)))] = ms.group(3)
        if re.match(r'^SINFO:(\d+),(\d+),1,6202,"Audio"$', s):
            m_aud = re.match(r'^SINFO:(\d+),(\d+),1,6202,"Audio"$', s)
            if m_aud:
                sinfo[(int(m_aud.group(1)), int(m_aud.group(2)), "is_audio")] = True

    parsed = []
    for tid in sorted(tinfo):
        info = tinfo[tid]
        langs = [
            str(v)
            for k, v in sorted(sinfo.items())
            if len(k) == 2 and k[0] == tid and sinfo.get((tid, k[1], "is_audio"))
        ]
        parsed.append({
            "tid": tid,
            "duration_str": info.get(9, "0:00:00"),
            "duration_sec": parse_duration_seconds(info.get(9, "0:00:00")),
            "size_str": info.get(10, ""),
            "size_mb": parse_size_mb(info.get(10, "")),
            "source_file": info.get(16, ""),
            "segment_map": info.get(26, ""),
            "out_name": info.get(27, f"title_t{tid:02d}.mkv"),
            "audio_langs": langs,
        })
    return disc_title, parsed


def inspect_makemkv_disc(makemkv_exe: str, disc_id: int, minlength: int) -> tuple[str, list[dict]]:
    cmd = [makemkv_exe, "-r", f"--minlength={minlength}", "info", f"disc:{disc_id}"]
    res = subprocess.run(cmd, capture_output=True, text=True, errors="ignore")
    return parse_disc_info(res.stdout)


def run_rip(
    makemkv_exe: str,
    disc_id: int,
    minlength: int,
    plan: list[dict],
    staging_dir: Path,
    skip_existing: bool = True,
    skip_alt_audio: bool = True,
    only_wanted: bool = False,
    per_title_skip_threshold_mb: float = 1500.0,
) -> None:
    wanted = []
    for p in plan:
        if p["action"] == "SKIP":
            continue
        if p["action"] == "ALT_AUDIO" and skip_alt_audio:
            continue
        if skip_existing and p["dest"] and p["dest"].exists():
            print(f"[SKIP EXISTING] {p['dest']}")
            continue
        wanted.append(p)

    if not wanted:
        print("Nothing new to rip.")
        return

    staging_dir.mkdir(parents=True, exist_ok=True)
    skipped_mb = sum(p["size_mb"] for p in plan if p not in wanted)
    use_per_title = only_wanted or (skipped_mb > per_title_skip_threshold_mb and len(wanted) < len(plan))

    if use_per_title:
        print(f"Ripping {len(wanted)} selected track(s) individually (skipping {skipped_mb:.0f} MB of unwanted tracks)...")
        for idx, p in enumerate(wanted, 1):
            print(f"\n[{idx}/{len(wanted)}] Ripping T{p['tid']:02d} -> {p['dest'].name} ...")
            cmd = [makemkv_exe, "--progress=-same", f"--minlength={minlength}", "mkv", f"disc:{disc_id}", str(p["tid"]), str(staging_dir)]
            subprocess.run(cmd, check=True)
            src = staging_dir / p["out_name"]
            if src.exists():
                p["dest"].parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(p["dest"]))
                print(f"  -> Moved to {p['dest']}")
    else:
        print(f"Ripping disc in single pass (all tracks >= {minlength}s) into {staging_dir} ...")
        cmd = [makemkv_exe, "--progress=-same", f"--minlength={minlength}", "mkv", f"disc:{disc_id}", "all", str(staging_dir)]
        subprocess.run(cmd, check=True)

        wanted_by_out = {p["out_name"]: p for p in wanted}
        for fname in sorted(os.listdir(staging_dir)):
            fpath = staging_dir / fname
            if not fpath.is_file():
                continue
            if fname in wanted_by_out:
                dest = wanted_by_out[fname]["dest"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(fpath), str(dest))
                print(f"[MOVED] {fname} -> {dest}")
            else:
                fpath.unlink()
                print(f"[CLEANED UNWANTED] {fname}")

    try:
        staging_dir.rmdir()
    except OSError:
        pass
