#!/usr/bin/env python3
"""
Demo stand-in for the studio's AI video generator.
Renders a 3-second 1280x720 shot: background colour, N bricks in a row, a title.

  python3 tools/make_shot.py --out films/lego/work/shot03.mp4 --bg red --bricks 5 \
      --brick-color yellow --text "BUILD IT TOGETHER"
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

COLORS = {"red": "0xD01012", "blue": "0x0055BF", "yellow": "0xF2CD37", "green": "0x237841",
          "white": "0xF4F4F4", "black": "0x111111", "orange": "0xFE8A18", "grey": "0x8A8A8A"}


def ffmpeg():
    if os.environ.get("GUARD_FFMPEG"):
        return os.environ["GUARD_FFMPEG"]
    found = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if found:
        return found
    hits = glob.glob("/mnt/c/Users/*/AppData/Local/Microsoft/WinGet/Packages/*FFmpeg*/*/bin/ffmpeg.exe")
    if hits:
        return hits[0]
    sys.exit("ffmpeg not found (set GUARD_FFMPEG)")


def font():
    for f in ("C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        local = f if not f.startswith("C:") else "/mnt/c" + f[2:]
        if os.path.exists(local) or os.path.exists(f):
            return f
    return None


def winpath(ff, p):
    if ff.lower().endswith(".exe") and shutil.which("wslpath"):
        return subprocess.run(["wslpath", "-w", str(p)], capture_output=True, text=True).stdout.strip()
    return str(p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--bg", default="red")
    ap.add_argument("--bricks", type=int, default=3)
    ap.add_argument("--brick-color", default="yellow")
    ap.add_argument("--text", default="")
    ap.add_argument("--text-color", default="white")
    ap.add_argument("--dur", type=float, default=3.0)
    a = ap.parse_args()

    W, H, bw, bh, gap = 1280, 720, 120, 80, 40
    total = a.bricks * bw + max(0, a.bricks - 1) * gap
    x0, y = (W - total) // 2, 430
    bc = COLORS.get(a.brick_color, a.brick_color)
    filters = []
    for i in range(a.bricks):
        x = x0 + i * (bw + gap)
        filters.append(f"drawbox=x={x}:y={y}:w={bw}:h={bh}:color={bc}:t=fill")
        for s in (20, 70):  # studs
            filters.append(f"drawbox=x={x + s}:y={y - 18}:w=30:h=18:color={bc}:t=fill")
    if a.text:
        f = font()
        fontopt = f"fontfile='{f.replace(':', chr(92) + ':')}':" if f else ""
        txt = a.text.replace("'", "").replace(":", "")
        filters.append(f"drawtext={fontopt}text='{txt}':fontsize=76:"
                       f"fontcolor={COLORS.get(a.text_color, a.text_color)}:x=(w-tw)/2:y=170")
    filters.append("fade=in:0:10")
    out = Path(a.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    ff = ffmpeg()
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi",
                        "-i", f"color=c={COLORS.get(a.bg, a.bg)}:s={W}x{H}:d={a.dur}:r=24",
                        "-vf", ",".join(filters), "-pix_fmt", "yuv420p", winpath(ff, out)],
                       capture_output=True, text=True)
    if r.returncode or not out.exists():
        sys.exit("render failed: " + r.stderr[-500:])
    print(f"rendered {a.out}: {a.bricks} {a.brick_color} brick(s) on {a.bg}, text {a.text!r}")


if __name__ == "__main__":
    main()
