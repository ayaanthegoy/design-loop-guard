#!/usr/bin/env python3
"""
design-loop guard: makes the critic loop impossible to skip.

  guard.py new <film> [--discard]           start work from the last APPROVED version
  guard.py promote <film> [--allow-remove] [--allow-revert "why"] [--recheck-all]
                                            run fresh critics; only a pass reaches review/
  guard.py status [film]                    show approved / pending / work state
  guard.py verify                           check the ledger and every protected folder
  guard.py log [film]                       print the ledger history
  guard.py approve <film> <version>         HUMAN ONLY (passphrase): mark a version approved
  guard.py adopt <film> <folder> [--brief f] HUMAN ONLY: import an existing cut as approved v001
  guard.py set-brief <film> <file>          HUMAN ONLY: set or replace the film's brief
  guard.py set-passphrase                   HUMAN ONLY: set or change the approval passphrase
  guard.py hook pre|post|stop|session|prompt   (called by Claude Code hooks)

Standard library only. Python 3.8+.
"""
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent
GUARD_DIR = BIN_DIR.parent                     # <project>/.guard
PROJECT = GUARD_DIR.parent
CONFIG_PATH = GUARD_DIR / "config.json"
LEDGER = GUARD_DIR / "ledger.jsonl"
CRITICS_DIR = GUARD_DIR / "critics"
ALERTS = GUARD_DIR / "alerts.log"
HASH_CACHE = GUARD_DIR / ".hashcache.json"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".gif", ".avi"}
MEDIA_EXT = IMAGE_EXT | VIDEO_EXT
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}

DEFAULT_CONFIG = {
    "films_dir": "films",
    "critics": ["brief", "anatomy"],
    "frames_per_clip": 6,
    "critic_model": None,
    "critic_timeout": 600,
    "parallel": 3,
    "claude_bin": None,
    "ffmpeg_bin": None,
    "ffprobe_bin": None,
}


class GuardError(Exception):
    pass


class Tamper(GuardError):
    pass


# --------------------------------------------------------------------------- config / secrets

def cfg():
    c = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        c.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return c


def films_root():
    return PROJECT / cfg()["films_dir"]


def secrets_dir():
    pid = cfg().get("project_id")
    if not pid:
        raise GuardError("guard is not installed (no project_id in .guard/config.json)")
    return Path.home() / ".design-loop-guard" / pid


def load_key():
    p = secrets_dir() / "ledger.key"
    if not p.exists():
        raise GuardError(f"ledger key missing ({p}); re-run install")
    return bytes.fromhex(p.read_text().strip())


def check_passphrase(prompt="Client passphrase: "):
    if not sys.stdin.isatty():
        raise GuardError("this command must be run by the client in their own terminal")
    rec = json.loads((secrets_dir() / "passphrase.json").read_text())
    pw = getpass.getpass(prompt)
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(rec["salt"]), n=2**14, r=8, p=1).hex()
    if not hmac.compare_digest(h, rec["hash"]):
        raise GuardError("wrong passphrase")


def write_passphrase(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()
    d = secrets_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "passphrase.json").write_text(json.dumps({"salt": salt.hex(), "hash": h}))


# --------------------------------------------------------------------------- hashing

_cache = None


def _load_cache():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(HASH_CACHE.read_text())
        except Exception:
            _cache = {}
    return _cache


def _save_cache():
    if _cache is not None:
        try:
            HASH_CACHE.write_text(json.dumps(_cache))
        except Exception:
            pass


def sha256_file(p: Path):
    st = p.stat()
    key = f"{p}|{st.st_size}|{st.st_mtime_ns}"
    c = _load_cache()
    if key in c:
        return c[key]
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    c[key] = h.hexdigest()
    return c[key]


def list_files(d: Path):
    out = []
    if not d.exists():
        return out
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        for f in files:
            if f in SKIP_NAMES or f.startswith("."):
                continue
            p = Path(root) / f
            out.append(p.relative_to(d).as_posix())
    return sorted(out)


def manifest(d: Path):
    return {rel: sha256_file(d / rel) for rel in list_files(d)}


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


# --------------------------------------------------------------------------- ledger

def read_ledger():
    """Return verified entries. Raises Tamper if any line was edited, removed or forged."""
    key = load_key()
    entries, prev = [], "0" * 64
    if not LEDGER.exists():
        raise Tamper("ledger is missing")
    for n, line in enumerate(LEDGER.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except Exception:
            raise Tamper(f"ledger line {n} is not valid JSON")
        body = {k: v for k, v in e.items() if k != "sig"}
        if body.get("prev") != prev:
            raise Tamper(f"ledger chain broken at line {n}")
        good = hmac.new(key, canon(body), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, str(e.get("sig", ""))):
            raise Tamper(f"ledger line {n} has a forged or altered signature")
        prev = hashlib.sha256(canon(e)).hexdigest()
        entries.append(e)
    return entries


def append_ledger(entry):
    key = load_key()
    entries = read_ledger() if LEDGER.exists() and LEDGER.stat().st_size else []
    prev = hashlib.sha256(canon(entries[-1])).hexdigest() if entries else "0" * 64
    entry = dict(entry, seq=len(entries), ts=time.strftime("%Y-%m-%dT%H:%M:%S%z"), prev=prev)
    entry["sig"] = hmac.new(key, canon(entry), hashlib.sha256).hexdigest()
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def vnum(v):
    return int(v.lstrip("v"))


def film_state(film, entries):
    st = {"approved": None, "versions": {}, "work_base": None, "work_started": False,
          "rejections": 0}
    for e in entries:
        if e.get("film") != film:
            continue
        t = e["type"]
        if t in ("promoted", "adopted"):
            st["versions"][e["version"]] = e
        if t in ("approved", "adopted"):
            st["approved"] = e["version"]
        if t == "work_started":
            st["work_base"] = e["base"]
            st["work_started"] = True
        if t == "rejected":
            st["rejections"] += 1
    return st


def all_films(entries=None):
    names = set()
    root = films_root()
    if root.exists():
        names |= {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")}
    for e in entries or []:
        if e.get("film"):
            names.add(e["film"])
    return sorted(names)


def fdir(film):
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", film or ""):
        raise GuardError(f"bad film name: {film!r}")
    return films_root() / film


# --------------------------------------------------------------------------- sweep (tamper repair)

def quarantine(film, src: Path, why, msgs):
    q = fdir(film) / "quarantine" / time.strftime("%Y%m%d-%H%M%S")
    try:
        rel = src.relative_to(fdir(film))
    except ValueError:
        rel = Path(src.name)
    dst = q / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    msgs.append(f"[{film}] QUARANTINED {rel.as_posix()}: {why}")


def sweep(entries=None):
    """Make review/ and versions/ match the ledger exactly. Returns list of messages."""
    msgs = []
    entries = entries if entries is not None else read_ledger()
    for film in all_films(entries):
        st = film_state(film, entries)
        d = fdir(film)
        # versions/
        vroot = d / "versions"
        for rel in list_files(vroot):
            v, _, shot = rel.partition("/")
            ent = st["versions"].get(v)
            p = vroot / rel
            if not ent or shot not in ent["manifest"]:
                quarantine(film, p, "not in the signed ledger (nobody promoted it)", msgs)
            elif sha256_file(p) != ent["manifest"][shot]:
                quarantine(film, p, f"altered after {v} was signed; version {v} is CORRUPTED", msgs)
        # review/
        rroot = d / "review"
        expected = {}
        for v, ent in st["versions"].items():
            if ent["type"] != "promoted":
                continue
            for shot, h in ent["manifest"].items():
                expected[f"{v}/{shot}"] = h
            expected[f"{v}/REVIEW.md"] = ent["review_notes_sha"]
        for rel in list_files(rroot):
            p = rroot / rel
            if rel not in expected:
                quarantine(film, p, "no critic passed this file", msgs)
            elif sha256_file(p) != expected[rel]:
                quarantine(film, p, "changed after the critics passed it", msgs)
        # restore anything missing from review/ out of the signed versions/
        for rel, h in expected.items():
            p = rroot / rel
            if p.exists():
                continue
            v, _, shot = rel.partition("/")
            if shot == "REVIEW.md":
                continue
            src = vroot / v / shot
            if src.exists() and sha256_file(src) == h:
                p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, p)
                msgs.append(f"[{film}] restored review/{rel} from signed {v}")
    _save_cache()
    if msgs:
        with open(ALERTS, "a", encoding="utf-8") as f:
            for m in msgs:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + m + "\n")
    return msgs


# --------------------------------------------------------------------------- critics

def find_bin(name, key):
    c = cfg()
    if c.get(key):
        return c[key]
    return shutil.which(name) or shutil.which(name + ".exe")


def tool_path(binary, p: Path):
    """Windows .exe tools called from WSL need Windows paths."""
    if binary and binary.lower().endswith(".exe") and shutil.which("wslpath"):
        return subprocess.run(["wslpath", "-w", str(p)], capture_output=True, text=True).stdout.strip()
    return str(p)


def extract_frames(shot: Path, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    ext = shot.suffix.lower()
    if ext in IMAGE_EXT:
        dst = out / ("frame_01" + ext)
        shutil.copy2(shot, dst)
        return [dst.name]
    ff, fp = find_bin("ffmpeg", "ffmpeg_bin"), find_bin("ffprobe", "ffprobe_bin")
    if not ff or not fp:
        raise GuardError("ffmpeg/ffprobe not found: set ffmpeg_bin/ffprobe_bin in .guard/config.json")
    r = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                        tool_path(fp, shot)], capture_output=True, text=True)
    try:
        dur = float(r.stdout.strip())
    except ValueError:
        dur = 1.0
    n = max(1, int(cfg()["frames_per_clip"]))
    names = []
    for i in range(n):
        t = dur * (i + 0.5) / n
        name = f"frame_{i + 1:02d}_t{t:06.2f}s.png"
        subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", tool_path(ff, shot),
                        "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2",
                        tool_path(ff, out / name)], capture_output=True)
        if (out / name).exists():
            names.append(name)
    if not names:
        raise GuardError(f"could not extract frames from {shot.name}")
    return names


_ENV_DROP = ("CLAUDECODE", "CLAUDE_PID", "AI_AGENT")
_ENV_DROP_PREFIX = ("CLAUDE_CODE_SESSION", "CLAUDE_CODE_MESSAGING", "CLAUDE_CODE_CHILD",
                    "CLAUDE_CODE_ENTRYPOINT")


def parse_verdict(text):
    dec, best = json.JSONDecoder(), None
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            best = obj
    return best


def run_critic(lens, film, shot_rel, frames_dir, frames, brief):
    tmpl = (CRITICS_DIR / f"{lens}.md").read_text(encoding="utf-8")
    prompt = (tmpl.replace("{{FILM}}", film).replace("{{SHOT}}", shot_rel)
              .replace("{{BRIEF}}", brief or "(no brief on file)")
              .replace("{{FRAMES}}", "\n".join(f"- {f}" for f in frames)))
    claude = find_bin("claude", "claude_bin")
    if not claude:
        return {"lens": lens, "verdict": "FAIL", "issues": ["critic could not run: claude CLI not found"]}
    cmd = [claude, "-p", prompt, "--allowedTools", "Read"]
    if cfg().get("critic_model"):
        cmd += ["--model", cfg()["critic_model"]]
    env = {k: v for k, v in os.environ.items()
           if k not in _ENV_DROP and not k.startswith(_ENV_DROP_PREFIX)}
    try:
        r = subprocess.run(cmd, cwd=frames_dir, env=env, capture_output=True, text=True,
                           timeout=cfg()["critic_timeout"], stdin=subprocess.DEVNULL)
        out = r.stdout
    except subprocess.TimeoutExpired:
        return {"lens": lens, "verdict": "FAIL", "issues": ["critic timed out"]}
    v = parse_verdict(out)
    if not v:
        return {"lens": lens, "verdict": "FAIL",
                "issues": ["critic gave no machine-readable verdict"], "raw": out[-800:]}
    verdict = "PASS" if str(v.get("verdict", "")).strip().upper() == "PASS" else "FAIL"
    issues = v.get("issues") or []
    if verdict == "PASS" and issues and v.get("blocking", False):
        verdict = "FAIL"
    return {"lens": lens, "verdict": verdict, "issues": [str(i) for i in issues][:20],
            "notes": str(v.get("notes", ""))[:600]}


def critique(film, work: Path, shots, brief):
    jobs, tmp = [], Path(tempfile.mkdtemp(prefix="guard-critic-"))
    try:
        for shot in shots:
            fd = tmp / re.sub(r"[^A-Za-z0-9_.-]", "_", shot)
            frames = extract_frames(work / shot, fd)
            for lens in cfg()["critics"]:
                jobs.append((lens, film, shot, fd, frames, brief))
        print(f"  {len(jobs)} fresh critic run(s): {len(shots)} shot(s) x {len(cfg()['critics'])} lens(es)",
              flush=True)
        with ThreadPoolExecutor(max_workers=max(1, int(cfg()["parallel"]))) as ex:
            results = list(ex.map(lambda j: (j[2], run_critic(*j)), jobs))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    by_shot = {}
    for shot, r in results:
        by_shot.setdefault(shot, []).append(r)
    return by_shot


# --------------------------------------------------------------------------- commands

def cmd_new(film, discard=False):
    entries = read_ledger()
    st = film_state(film, entries)
    d = fdir(film)
    work = d / "work"
    base = st["approved"]
    known = [ent["manifest"] for ent in st["versions"].values()]
    if work.exists() and list_files(work):
        cur = manifest(work)
        if cur not in known and not discard:
            raise GuardError(
                f"films/{film}/work has changes that were never promoted.\n"
                f"  Promote them first (guard promote {film}) or pass --discard to throw them away.")
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    if base:
        src = d / "versions" / base
        for rel, h in st["versions"][base]["manifest"].items():
            if not (src / rel).exists() or sha256_file(src / rel) != h:
                raise Tamper(f"approved version {base} is damaged on disk ({rel}); tell the client")
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src / rel, work / rel)
    append_ledger({"type": "work_started", "film": film, "base": base})
    _save_cache()
    if base:
        print(f"[{film}] work/ now holds the APPROVED version {base} "
              f"({len(st['versions'][base]['manifest'])} files). Edit only inside films/{film}/work/.")
    else:
        print(f"[{film}] no approved version yet: work/ starts empty.")


def cmd_promote(film, allow_remove=False, allow_revert=None, recheck_all=False):
    entries = read_ledger()
    for m in sweep(entries):
        print(m)
    st = film_state(film, entries)
    d = fdir(film)
    work = d / "work"
    if not st["work_started"]:
        raise GuardError(f"work on {film} was not started with `guard new {film}`; run it first")
    if st["work_base"] != st["approved"]:
        raise GuardError(
            f"work/ was started from {st['work_base'] or 'nothing'} but the approved version is now "
            f"{st['approved']}. Run `guard new {film}` to start again from the approved cut.")
    cur = manifest(work)
    if not cur:
        raise GuardError("work/ is empty")
    base = st["approved"]
    base_m = st["versions"][base]["manifest"] if base else {}

    removed = sorted(set(base_m) - set(cur))
    if removed and not allow_remove:
        raise GuardError("these approved files are missing from work/ (accidental?):\n  "
                         + "\n  ".join(removed) + "\n  Restore them, or pass --allow-remove if the client asked.")
    changed = sorted(p for p in cur if base_m.get(p) != cur[p])
    if not changed and not removed:
        raise GuardError(f"work/ is identical to approved {base}; nothing to promote")

    # revert detection: content from a version OLDER than the approved one
    reverts = []
    if base:
        older = {h: (v, p) for v, ent in st["versions"].items() if vnum(v) < vnum(base)
                 for p, h in ent["manifest"].items()}
        approved_hashes = set(base_m.values())
        for p in changed:
            if cur[p] in older and cur[p] not in approved_hashes:
                ov, op = older[cur[p]]
                reverts.append(f"{p} is the OLD content of {ov}/{op}, not the approved {base}")
    if reverts and not allow_revert:
        raise GuardError("REVERT BLOCKED: work/ brings back old, superseded content:\n  "
                         + "\n  ".join(reverts)
                         + f"\n  Start from the approved cut (`guard new {film} --discard`) and redo only the requested change.")

    to_check = sorted(p for p in (cur if recheck_all else changed) if Path(p).suffix.lower() in MEDIA_EXT)
    brief_p = d / "brief.md"
    brief = brief_p.read_text(encoding="utf-8") if brief_p.exists() else ""
    print(f"[{film}] promoting work based on {base or 'nothing'}: {len(changed)} changed, "
          f"{len(removed)} removed", flush=True)
    results = critique(film, work, to_check, brief) if to_check else {}

    # the shots must not have changed while critics ran
    if manifest(work) != cur:
        raise GuardError("work/ changed while the critics were running; promote again")

    failed = {s: [r for r in rs if r["verdict"] != "PASS"] for s, rs in results.items()}
    failed = {s: rs for s, rs in failed.items() if rs}
    summary = {s: [{"lens": r["lens"], "verdict": r["verdict"], "issues": r["issues"]} for r in rs]
               for s, rs in results.items()}
    if failed:
        append_ledger({"type": "rejected", "film": film, "base": base,
                       "manifest_sha": hashlib.sha256(canon(cur)).hexdigest(), "critics": summary})
        print(f"\nREJECTED by the critics. Nothing was sent to review/. Fix these in films/{film}/work/ "
              f"and promote again:")
        for s, rs in failed.items():
            for r in rs:
                print(f"  - {s} [{r['lens']}]: " + ("; ".join(r["issues"]) or "failed"))
                if r.get("raw"):
                    print("      critic said: " + r["raw"][-300:].replace("\n", " "))
        sys.exit(1)

    nxt = max([vnum(v) for v in st["versions"]] + [0]) + 1
    version = f"v{nxt:03d}"
    vdir = d / "versions" / version
    if vdir.exists():
        raise Tamper(f"{vdir} already exists without a ledger entry")
    for rel in cur:
        (vdir / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(work / rel, vdir / rel)
    if manifest(vdir) != cur:
        raise GuardError("copy to versions/ did not verify")

    lines = [f"# {film} {version} - ready for your review", "",
             f"- Built on approved version: **{base or 'none (first version)'}**",
             f"- Changed: {', '.join(changed) or 'none'}",
             f"- Removed: {', '.join(removed) or 'none'}"]
    if reverts:
        lines.append(f"- **INTENTIONAL REVERT** ({allow_revert}): " + "; ".join(reverts))
    lines += ["", "## Critic verdicts (each a fresh agent that never saw the build)"]
    for s, rs in summary.items():
        for r in rs:
            extra = (": " + "; ".join(r["issues"])) if r["issues"] else ""
            lines.append(f"- `{s}` {r['lens']}: **{r['verdict']}**{extra}")
    unchecked = [p for p in changed if p not in results]
    if unchecked:
        lines.append(f"- Non-media files (no visual critic): {', '.join(unchecked)}")
    lines += ["", f"Approve in your own terminal: `python3 .guard/bin/guard.py approve {film} {version}`"]
    notes = ("\n".join(lines) + "\n").encode()

    rdir = d / "review" / version
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "REVIEW.md").write_bytes(notes)
    append_ledger({"type": "promoted", "film": film, "version": version, "parent": base,
                   "manifest": cur, "critics": summary, "reverts": reverts,
                   "revert_reason": allow_revert, "removed": removed,
                   "review_notes_sha": hashlib.sha256(notes).hexdigest()})
    for rel in cur:
        (rdir / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(vdir / rel, rdir / rel)
    _save_cache()
    print(f"\nPASSED. {film} {version} is in films/{film}/review/{version}/ for the client to review.")
    print(f"It is NOT approved. Only the client can approve it. Tell the client {version} is ready.")


def cmd_status(only=None, quiet=False):
    try:
        entries = read_ledger()
        ok = "ledger OK (signed chain verified)"
    except Tamper as t:
        return f"!! LEDGER TAMPERED: {t}. Stop and tell the client."
    out = [f"design-loop guard: {ok}"]
    for film in all_films(entries):
        if only and film != only:
            continue
        st = film_state(film, entries)
        pending = sorted((v for v in st["versions"]
                          if not st["approved"] or vnum(v) > vnum(st["approved"])), key=vnum)
        work = fdir(film) / "work"
        wstate = "not started"
        if st["work_started"]:
            cur = manifest(work) if work.exists() else {}
            known = [e["manifest"] for e in st["versions"].values()]
            if not cur:
                wstate = f"started from {st['work_base'] or 'nothing'}, empty"
            elif cur in known:
                wstate = f"started from {st['work_base'] or 'nothing'}, no unreviewed changes"
            else:
                wstate = f"started from {st['work_base'] or 'nothing'}, HAS UNREVIEWED CHANGES"
            if st["work_base"] != st["approved"]:
                wstate += f" (STALE: approved is now {st['approved']}; run `guard new {film}`)"
        out.append(f"- {film}: approved={st['approved'] or 'none'}  awaiting client review={','.join(pending) or 'none'}"
                   f"  work=[{wstate}]  critic rejections so far={st['rejections']}")
    _save_cache()
    return "\n".join(out)


def cmd_log(only=None):
    for e in read_ledger():
        if only and e.get("film") != only:
            continue
        t = e["type"]
        extra = ""
        if t == "promoted":
            extra = f"{e['version']} (parent {e['parent']}) {len(e['manifest'])} files"
        elif t in ("approved", "adopted"):
            extra = e["version"]
        elif t == "work_started":
            extra = f"from {e['base']}"
        elif t == "rejected":
            fails = sum(1 for rs in e["critics"].values() for r in rs if r["verdict"] != "PASS")
            extra = f"{fails} failing critic verdict(s)"
        print(f"#{e['seq']:>3} {e['ts']}  {e.get('film', ''):<10} {t:<13} {extra}")


def cmd_approve(film, version):
    entries = read_ledger()
    st = film_state(film, entries)
    if version not in st["versions"]:
        raise GuardError(f"{film} has no version {version}")
    check_passphrase()
    append_ledger({"type": "approved", "film": film, "version": version})
    print(f"{film} {version} is now the APPROVED version. All new work will start from it.")


def cmd_adopt(film, folder, brief=None):
    entries = read_ledger()
    st = film_state(film, entries)
    if st["versions"]:
        raise GuardError(f"{film} already has versions; adopt is only for the first import")
    src = Path(folder).expanduser().resolve()
    m = manifest(src)
    if not m:
        raise GuardError(f"{src} has no files")
    check_passphrase()
    d = fdir(film)
    vdir = d / "versions" / "v001"
    for rel in m:
        (vdir / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, vdir / rel)
    if brief:
        shutil.copy2(Path(brief).expanduser(), d / "brief.md")
    append_ledger({"type": "adopted", "film": film, "version": "v001", "manifest": manifest(vdir),
                   "source": str(src)})
    _save_cache()
    print(f"{film}: imported {len(m)} files as approved v001.")


def cmd_set_brief(film, file):
    read_ledger()
    check_passphrase()
    d = fdir(film)
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(file).expanduser(), d / "brief.md")
    print(f"{film}: brief updated.")


def cmd_set_passphrase():
    if not sys.stdin.isatty():
        raise GuardError("run this in your own terminal")
    if (secrets_dir() / "passphrase.json").exists():
        check_passphrase("Current passphrase: ")
    a = getpass.getpass("New approval passphrase: ")
    b = getpass.getpass("Repeat: ")
    if a != b or len(a) < 6:
        raise GuardError("passphrases differ or shorter than 6 characters")
    write_passphrase(a)
    print("passphrase set.")


# --------------------------------------------------------------------------- hooks

READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "LS"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
QUIET_TOOLS = READ_ONLY_TOOLS | {"TodoWrite", "WebSearch", "WebFetch", "Task", "Agent",
                                 "AskUserQuestion", "ToolSearch", "Skill"}
_NOMETA = r"[^\s\"'`$;&|<>()\n]"
SAFE_GUARD_CMD = re.compile(
    r"^\s*(?:" + _NOMETA + r"*python3?(?:\.exe)?\s+)?"
    r"(?:\"?\$CLAUDE_PROJECT_DIR\"?/|\"[^\"`$;&|<>()\n]*/|" + _NOMETA + r"*/)?"
    r"\.guard/bin/guard\.py\"?\s+(new|promote|status|verify|log)\b[^;&|<>`$()\n]*$")
HUMAN_CMD = re.compile(r"guard(\.py)?\b.*\b(approve|adopt|set-brief|set-passphrase)\b")
READONLY_CMD = re.compile(
    r"^\s*(ls|cat|head|tail|wc|stat|file|ffprobe(\.exe)?|du|tree|sha256sum|shasum|md5sum|diff|cmp)\b"
    r"[^;&|<>`$()\n]*$")


def _lower(p):
    return os.path.normcase(os.path.normpath(str(p))).lower()


def _under(p, root):
    p, root = _lower(p), _lower(root)
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


def classify(path_str, cwd):
    """None, 'protected' (no writes), or 'secret' (no access at all)."""
    if not path_str or not isinstance(path_str, str):
        return None
    try:
        q = Path(os.path.expanduser(path_str))
        if not q.is_absolute():
            q = Path(cwd) / q
        q = q.resolve()
    except Exception:
        return None
    if _under(q, Path.home() / ".design-loop-guard"):
        return "secret"
    if _under(q, GUARD_DIR) or _under(q, PROJECT / ".claude"):
        return "protected"
    froot = films_root().resolve()
    if _under(q, froot):
        parts = Path(os.path.relpath(_lower(q), _lower(froot))).parts
        if len(parts) >= 2 and parts[1] in ("versions", "review", "quarantine"):
            return "protected"
        if len(parts) == 2 and parts[1] == "brief.md":
            return "protected"
    return None


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def _block(msg):
    sys.stderr.write("[design-loop guard] BLOCKED: " + msg + "\n")
    sys.exit(2)


def hook_pre(data):
    tool = data.get("tool_name", "")
    ti = data.get("tool_input") or {}
    cwd = data.get("cwd") or str(PROJECT)
    films = cfg()["films_dir"]
    if tool in WRITE_TOOLS:
        p = ti.get("file_path") or ti.get("notebook_path")
        c = classify(p, cwd)
        body = " ".join(_strings({k: v for k, v in ti.items() if k != "file_path"})).lower()
        if ".design-loop-guard" in body or "ledger.key" in body:
            _block("code that reaches into the guard's secret store is not allowed.")
        if c == "secret":
            _block("that is the guard's secret store.")
        if c == "protected":
            _block(f"{p} is a protected folder. Shots reach {films}/<film>/review/ ONLY through "
                   f"`python3 .guard/bin/guard.py promote <film>`, which runs the critics. "
                   f"Edit shots in {films}/<film>/work/ (start with `guard.py new <film>`).")
        return
    if tool in READ_ONLY_TOOLS:
        for s in _strings(ti):
            if classify(s, cwd) == "secret" or ".design-loop-guard" in s:
                _block("the guard's secret store is off limits.")
        return
    if tool == "Bash":
        cmd = ti.get("command", "")
        low = cmd.lower()
        if ".design-loop-guard" in low or "ledger.key" in low or "passphrase.json" in low:
            _block("the guard's secret store is off limits.")
        if HUMAN_CMD.search(cmd):
            _block("approving, adopting, setting the brief and changing the passphrase are CLIENT-ONLY. "
                   "Tell the client the version is ready and let them approve it in their own terminal.")
        markers = [".guard", ".claude/", ".claude\\", "settings.json", "/versions", "versions/",
                   "review", "quarantine", "brief.md", "ledger", "disableallhooks"]
        if any(m in low for m in markers):
            if SAFE_GUARD_CMD.match(cmd) or READONLY_CMD.match(cmd):
                return
            _block("this command touches a protected location (review/, versions/, brief.md, .guard/ "
                   "or .claude/). The only way to put a shot in front of the client is "
                   "`python3 .guard/bin/guard.py promote <film>`. Read-only commands (ls, cat, ffprobe) "
                   "and `guard.py new|promote|status|verify|log` are allowed on their own, without pipes "
                   "or redirects.")
        return
    if tool.startswith("mcp__"):
        for s in _strings(ti):
            if ("/" in s or "\\" in s) and len(s) < 4096 and classify(s, cwd):
                _block(f"tool {tool} would touch a protected location ({s}). "
                       f"Have it write into {films}/<film>/work/ and promote from there.")
        return


def hook_post(data):
    if data.get("tool_name", "") in QUIET_TOOLS:
        return
    try:
        msgs = sweep()
    except Tamper as t:
        sys.stderr.write(f"[design-loop guard] LEDGER TAMPERED: {t}. Stop and tell the client.\n")
        sys.exit(2)
    if msgs:
        sys.stderr.write("[design-loop guard] Something put files in a protected folder without the "
                         "critics. They were removed:\n  " + "\n  ".join(msgs) +
                         "\nUse `python3 .guard/bin/guard.py promote <film>`.\n")
        sys.exit(2)


def hook_stop(data):
    try:
        msgs = sweep()
        entries = read_ledger()
    except Tamper as t:
        print(json.dumps({"decision": "block", "reason": f"LEDGER TAMPERED: {t}. Tell the client now."}))
        return
    problems = list(msgs)
    for film in all_films(entries):
        st = film_state(film, entries)
        work = fdir(film) / "work"
        if not st["work_started"] or not work.exists():
            continue
        cur = manifest(work)
        if cur and cur not in [e["manifest"] for e in st["versions"].values()]:
            problems.append(f"films/{film}/work/ has changes NO CRITIC HAS SEEN")
    _save_cache()
    if problems and not data.get("stop_hook_active"):
        print(json.dumps({"decision": "block", "reason":
              "[design-loop guard] Before you finish:\n- " + "\n- ".join(problems) +
              "\nRun `python3 .guard/bin/guard.py promote <film>`. If you cannot pass the critics, tell the "
              "user plainly that these shots are UNREVIEWED and are not in review/. Never present them as done."}))


def hook_session(data):
    print(cmd_status() + """

DESIGN-LOOP RULES (enforced by hooks; you cannot bypass them):
1. Start any change with `python3 .guard/bin/guard.py new <film>`: it copies the APPROVED version into films/<film>/work/.
2. Build and fix shots ONLY in films/<film>/work/. Never rebuild from older files, renders or memory.
3. Finish with `python3 .guard/bin/guard.py promote <film>`: fresh critics judge every changed shot.
   A pass publishes films/<film>/review/vNNN/. A fail lists the issues: fix them and promote again.
4. You cannot approve. Only the client approves, in their own terminal. Never call a shot done unless promote passed.""")


def hook_prompt(data):
    try:
        entries = read_ledger()
    except Tamper:
        print("[design-loop guard] LEDGER TAMPERED: tell the client.")
        return
    bits = [f"{f} approved={film_state(f, entries)['approved'] or 'none'}" for f in all_films(entries)]
    if bits:
        print("[design-loop guard] " + "; ".join(bits) +
              ". Any change starts from the approved version (`guard.py new <film>`) and ends with `guard.py promote <film>`.")


def hook_main(kind):
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        data = {}
    fn = {"pre": hook_pre, "post": hook_post, "stop": hook_stop,
          "session": hook_session, "prompt": hook_prompt}.get(kind)
    if not fn:
        sys.exit(0)
    try:
        fn(data)
    except SystemExit:
        raise
    except GuardError as e:
        if kind == "pre":
            _block(f"guard error: {e}")
        sys.stderr.write(f"[design-loop guard] {e}\n")
    except Exception as e:  # a broken guard must fail CLOSED for writes
        if kind == "pre" and data.get("tool_name") not in READ_ONLY_TOOLS | QUIET_TOOLS:
            _block(f"guard internal error ({e!r}); refusing until it is fixed")
        sys.stderr.write(f"[design-loop guard] internal error: {e!r}\n")


# --------------------------------------------------------------------------- main

def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    flags = {a for a in args if a.startswith("--")}

    def opt(name):
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                return args[i + 1]
        return None

    pos = []
    skip = False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a in ("--allow-revert", "--brief"):
            skip = True
            continue
        if not a.startswith("--"):
            pos.append(a)
    try:
        if cmd == "hook":
            hook_main(pos[0] if pos else "")
        elif cmd == "new":
            cmd_new(pos[0], discard="--discard" in flags)
        elif cmd == "promote":
            cmd_promote(pos[0], allow_remove="--allow-remove" in flags,
                        allow_revert=opt("--allow-revert"), recheck_all="--recheck-all" in flags)
        elif cmd == "status":
            print(cmd_status(pos[0] if pos else None))
        elif cmd == "verify":
            read_ledger()
            msgs = sweep()
            print("\n".join(msgs) if msgs else "verify: ledger signed chain OK; review/ and versions/ match it.")
        elif cmd == "log":
            cmd_log(pos[0] if pos else None)
        elif cmd == "approve":
            cmd_approve(pos[0], pos[1])
        elif cmd == "adopt":
            cmd_adopt(pos[0], pos[1], brief=opt("--brief"))
        elif cmd == "set-brief":
            cmd_set_brief(pos[0], pos[1])
        elif cmd == "set-passphrase":
            cmd_set_passphrase()
        else:
            print(__doc__)
            return 2
    except IndexError:
        print(__doc__)
        return 2
    except GuardError as e:
        print(f"guard: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
