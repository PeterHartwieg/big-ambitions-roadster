# Roadster (Big Ambitions mod)

Read `docs/plan.md` for active design decisions and `CHECKS.md` for the in-game checklist.

## Commands
- Offline checks + Unity SDK build: `bash tools/check-all.sh` (runs `python3 -m unittest discover -s tests` including comment-ban and md-ban, plus `tools/build-mod.sh --check`).
- Build mod: `tools/build-mod.sh` (add `--generate` to regenerate vehicle assets).
- Package release: `python3 tools/package-release.py` (`--preview` for preview zip).

## Constraints
- Never commit game DLLs, decompiled game code, Harmony binaries, or save files.
- Each Harmony patch logs one `Active` or `Not active` line at startup.
- Every stunt logs measured telemetry (0-60 time, hop height, touchdown speed) so checks read `Player.log`.
- Mark evidence `checked` only after an in-game run; code reading is not a check.
- Neutral names in shipped files (no YouTube series or personal saves).
- Enforced by `tests/`: no code comments outside directives and `docs/comment-excuses.md` (`tools/comment-ban.py`); no new `.md`/`.mdx` files unless PR is labeled `docs-approved` (`tools/md-ban.py`).
