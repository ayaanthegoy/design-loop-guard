#!/usr/bin/env python3
"""
Install the design-loop guard into a Claude Code project.

  python3 install.py /path/to/project

Run it in YOUR OWN terminal: it asks for the client approval passphrase.
(For scripted setups the passphrase can come from the GUARD_PASSPHRASE env var.)
Re-running it upgrades guard.py and the hooks and keeps the ledger, key and passphrase.
"""
import json
import os
import secrets
import shutil
import sys
import uuid
from pathlib import Path

KIT = Path(__file__).resolve().parent
MARK_A = "<!-- design-loop-guard:start -->"
MARK_B = "<!-- design-loop-guard:end -->"
CLAUDE_MD = f"""{MARK_A}
## Design loop (enforced by hooks: you cannot bypass this)
- Every change to a film starts with `python3 .guard/bin/guard.py new <film>`. It puts the
  client's APPROVED version in `films/<film>/work/`. Never rebuild from older renders, old
  folders or memory.
- Build and fix shots only in `films/<film>/work/`.
- A shot is done only when `python3 .guard/bin/guard.py promote <film>` passes. It sends every
  changed shot to fresh critics and publishes passing versions to `films/<film>/review/vNNN/`.
  If it fails, fix the listed issues in work/ and promote again.
- You cannot approve. The client approves in their own terminal. Never tell the client a
  shot is finished unless promote passed.
- `review/`, `versions/`, `brief.md`, `.guard/` and `.claude/` are protected. The hooks block
  writes there and quarantine anything that gets in another way.
{MARK_B}
"""


def find(name):
    return shutil.which(name) or shutil.which(name + ".exe")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    proj = Path(sys.argv[1]).expanduser().resolve()
    if not proj.is_dir():
        print(f"not a folder: {proj}")
        return 1
    gdir = proj / ".guard"
    (gdir / "bin").mkdir(parents=True, exist_ok=True)
    (gdir / "critics").mkdir(exist_ok=True)
    shutil.copy2(KIT / "guard.py", gdir / "bin" / "guard.py")
    for c in (KIT / "critics").glob("*.md"):
        dst = gdir / "critics" / c.name
        if not dst.exists() or "--force" in sys.argv:
            shutil.copy2(c, dst)

    cfgp = gdir / "config.json"
    cfg = json.loads(cfgp.read_text()) if cfgp.exists() else {}
    cfg.setdefault("project_id", uuid.uuid4().hex)
    cfg.setdefault("films_dir", "films")
    cfg.setdefault("critics", ["brief", "anatomy"])
    for key, name in (("claude_bin", "claude"), ("ffmpeg_bin", "ffmpeg"), ("ffprobe_bin", "ffprobe")):
        if not cfg.get(key) and find(name):
            cfg[key] = find(name)
    for key, env in (("ffmpeg_bin", "GUARD_FFMPEG"), ("ffprobe_bin", "GUARD_FFPROBE")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    cfgp.write_text(json.dumps(cfg, indent=2))
    (proj / cfg["films_dir"]).mkdir(exist_ok=True)

    sys.path.insert(0, str(gdir / "bin"))
    import guard  # noqa: E402  (the freshly installed copy)

    sdir = guard.secrets_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(sdir, 0o700)
    except OSError:
        pass
    if not (sdir / "ledger.key").exists():
        (sdir / "ledger.key").write_text(secrets.token_hex(32))
    if not (sdir / "passphrase.json").exists():
        pw = os.environ.get("GUARD_PASSPHRASE")
        if not pw:
            import getpass
            pw = getpass.getpass("Choose the CLIENT approval passphrase (only the client should know it): ")
            if pw != getpass.getpass("Repeat: "):
                print("passphrases differ")
                return 1
        if len(pw) < 6:
            print("passphrase must be at least 6 characters")
            return 1
        guard.write_passphrase(pw)
    if not guard.LEDGER.exists() or not guard.LEDGER.stat().st_size:
        guard.LEDGER.write_text("")
        guard.append_ledger({"type": "init", "project": proj.name})

    # hooks
    sp = proj / ".claude" / "settings.json"
    sp.parent.mkdir(exist_ok=True)
    settings = json.loads(sp.read_text()) if sp.exists() and sp.read_text().strip() else {}
    hooks = settings.setdefault("hooks", {})
    py = sys.executable or "python3"
    base = f'"{py}" "$CLAUDE_PROJECT_DIR/.guard/bin/guard.py" hook'
    plan = {
        "PreToolUse": ("*", "pre", 60),
        "PostToolUse": ("*", "post", 120),
        "Stop": (None, "stop", 120),
        "SessionStart": (None, "session", 60),
        "UserPromptSubmit": (None, "prompt", 30),
    }
    for event, (matcher, kind, timeout) in plan.items():
        lst = [g for g in hooks.get(event, [])
               if not any(".guard/bin/guard.py" in h.get("command", "") for h in g.get("hooks", []))]
        group = {"hooks": [{"type": "command", "command": f"{base} {kind}", "timeout": timeout}]}
        if matcher:
            group["matcher"] = matcher
        lst.append(group)
        hooks[event] = lst
    settings.pop("disableAllHooks", None)
    sp.write_text(json.dumps(settings, indent=2))

    # CLAUDE.md
    cm = proj / "CLAUDE.md"
    text = cm.read_text(encoding="utf-8") if cm.exists() else ""
    if MARK_A in text:
        a, b = text.index(MARK_A), text.index(MARK_B) + len(MARK_B)
        text = text[:a] + CLAUDE_MD.strip() + text[b:]
    else:
        text = (text.rstrip() + "\n\n" if text.strip() else "") + CLAUDE_MD
    cm.write_text(text, encoding="utf-8")

    print(f"design-loop guard installed in {proj}")
    print(f"  ffmpeg:  {cfg.get('ffmpeg_bin') or 'NOT FOUND: set ffmpeg_bin in .guard/config.json'}")
    print(f"  claude:  {cfg.get('claude_bin') or 'NOT FOUND: set claude_bin in .guard/config.json'}")
    print("Next: import each finished film as its approved baseline, in your own terminal:")
    print("  python3 .guard/bin/guard.py adopt <film> <folder-with-the-approved-cut> --brief <brief.md>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
