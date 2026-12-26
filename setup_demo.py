#!/usr/bin/env python3
"""
Build (or rebuild) the demo studio: two films, LEGO and Nike, each "basically done".

  python3 setup_demo.py            # demo passphrase: lego-nike-demo

Wipes the demo's films/, renders/, .guard/ ledger and re-creates everything.
"""
import glob
import json
import os
import pty
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEMO = ROOT / "demo-studio"
PASS = "lego-nike-demo"
PY = sys.executable

LEGO_BRIEF = """# LEGO - "Build Your World" (demo brief)

Three shots, 3 seconds each. Bricks sit in one row, studs on top.

- shot01.mp4: RED background. Exactly THREE YELLOW bricks. White title: "BUILD YOUR WORLD".
- shot02.mp4: BLUE background. Exactly TWO GREEN bricks. White title: "ONE BRICK AT A TIME".
- shot03.mp4: YELLOW background. Exactly FIVE RED bricks. Black title: "BUILD IT TOGETHER".

No other objects and no other text.
"""

NIKE_BRIEF = """# NIKE - "Run The City" (demo brief)

Three shots, 3 seconds each. The bars stand for runners' lanes and sit in one row.

- shot01.mp4: BLACK background. Exactly THREE WHITE bars. White title: "RUN THE CITY".
- shot02.mp4: ORANGE background. Exactly FOUR BLACK bars. Black title: "EVERY MILE COUNTS".
- shot03.mp4: BLACK background. Exactly ONE ORANGE bar. White title: "START NOW".

No other objects and no other text.
"""

# baseline cuts: LEGO shot03 has a flaw (4 bricks instead of 5), like an extra hand
LEGO_V1 = [("shot01.mp4", "red", 3, "yellow", "BUILD YOUR WORLD", "white"),
           ("shot02.mp4", "blue", 2, "green", "ONE BRICK AT A TIME", "white"),
           ("shot03.mp4", "yellow", 4, "red", "BUILD IT TOGETHER", "black")]
NIKE_V1 = [("shot01.mp4", "black", 3, "white", "RUN THE CITY", "white"),
           ("shot02.mp4", "orange", 4, "black", "EVERY MILE COUNTS", "black"),
           ("shot03.mp4", "black", 1, "orange", "START NOW", "white")]


def ff_bins():
    ff = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if not ff:
        hits = glob.glob("/mnt/c/Users/*/AppData/Local/Microsoft/WinGet/Packages/*FFmpeg*/*/bin/ffmpeg.exe")
        ff = hits[0] if hits else None
    if not ff:
        sys.exit("ffmpeg not found")
    fp = str(Path(ff).with_name("ffprobe.exe" if ff.endswith(".exe") else "ffprobe"))
    return ff, fp


def render(out, bg, n, color, text, tcol, env):
    subprocess.run([PY, str(DEMO / "tools/make_shot.py"), "--out", str(out), "--bg", bg,
                    "--bricks", str(n), "--brick-color", color, "--text", text,
                    "--text-color", tcol], check=True, env=env)


def with_passphrase(argv):
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(DEMO)
        os.execvp(argv[0], argv)
    out, sent = b"", False
    while True:
        try:
            data = os.read(fd, 1024)
        except OSError:
            break
        if not data:
            break
        out += data
        if not sent and b"passphrase" in out.lower():
            os.write(fd, (PASS + "\n").encode())
            sent = True
    _, status = os.waitpid(pid, 0)
    text = out.decode(errors="replace").replace(PASS, "***")
    print(text.strip())
    if status:
        sys.exit(f"failed: {' '.join(argv)}")


def main():
    ff, fp = ff_bins()
    env = dict(os.environ, GUARD_FFMPEG=ff, GUARD_FFPROBE=fp, GUARD_PASSPHRASE=PASS)
    for d in ("films", "renders", "_incoming"):
        shutil.rmtree(DEMO / d, ignore_errors=True)
    old = DEMO / ".guard" / "config.json"
    if old.exists():
        pid = json.loads(old.read_text()).get("project_id")
        if pid:
            shutil.rmtree(Path.home() / ".design-loop-guard" / pid, ignore_errors=True)
    shutil.rmtree(DEMO / ".guard", ignore_errors=True)

    for film, shots in (("lego", LEGO_V1), ("nike", NIKE_V1)):
        for s in shots:
            render(DEMO / "_incoming" / film / s[0], *s[1:], env=env)
    # old renders lying around: the kind of file that causes silent reverts
    (DEMO / "renders/old/lego").mkdir(parents=True)
    shutil.copy2(DEMO / "_incoming/lego/shot03.mp4", DEMO / "renders/old/lego/shot03.mp4")
    for film, brief in (("lego", LEGO_BRIEF), ("nike", NIKE_BRIEF)):
        (DEMO / "_incoming" / f"{film}-brief.md").write_text(brief)

    subprocess.run([PY, str(ROOT / "kit/install.py"), str(DEMO)], check=True, env=env)
    g = str(DEMO / ".guard/bin/guard.py")
    for film in ("lego", "nike"):
        with_passphrase([PY, g, "adopt", film, f"_incoming/{film}",
                         "--brief", f"_incoming/{film}-brief.md"])
    shutil.rmtree(DEMO / "_incoming")
    subprocess.run([PY, g, "status"], cwd=DEMO)
    print(f"\nDemo ready in {DEMO}\nClient passphrase: {PASS}")


if __name__ == "__main__":
    main()
