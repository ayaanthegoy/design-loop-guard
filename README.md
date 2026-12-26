# design-loop guard

Makes a design critic loop impossible to skip in a Claude Code project. Work starts from the last approved version,
fresh critics must pass before anything reaches review, and a ledger records every step.

| Path | What it is |
|---|---|
| `kit/guard.py` | The guard: `new`, `promote`, `status`, `verify`, `log`. |
| `kit/install.py` | Installs the guard into a project (`python3 install.py /path/to/project`); asks for a client approval passphrase. |
| `kit/critics/` | The critic briefs. |
| `setup_demo.py`, `demo-studio/` | Sets up a demo studio to try it (the demo passphrase is in `setup_demo.py`). |

---
MIT licence (see `LICENSE`); bundled third-party libraries keep their own licences.
