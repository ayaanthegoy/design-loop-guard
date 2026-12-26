---
name: design-loop
description: Build, critique and deliver a film shot. Use for ANY change to a shot or film (new shot, fix, tweak, final fix, re-render).
---

# /design-loop

Every shot goes through this loop. The design-loop guard enforces it with hooks: skipping a
step gets blocked, and anything that slips past is quarantined.

1. **Start from the approved cut.** Run `python3 .guard/bin/guard.py new <film>`.
   `films/<film>/work/` then holds exactly the version the client last approved.
   Never pull shots from `renders/`, old folders or memory.
2. **Read the brief.** `films/<film>/brief.md` is the client's source of truth.
3. **Build the shot** into `films/<film>/work/` (demo generator:
   `python3 tools/make_shot.py --out films/<film>/work/shotNN.mp4 --bg <c> --bricks <n> --brick-color <c> --text "<TEXT>" [--text-color <c>]`).
   Change only what was asked. Leave every other approved shot as it is.
4. **Critique.** Run `python3 .guard/bin/guard.py promote <film>`. Fresh critic agents check every
   changed shot against the brief and for anatomy or artifact errors.
   - FAIL: fix exactly the listed issues in work/ and promote again. Repeat until it passes.
   - PASS: the version is published to `films/<film>/review/vNNN/`.
5. **Report.** Tell the client which version is ready for review and what changed.
   Only the client can approve it.
