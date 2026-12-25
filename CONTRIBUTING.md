# Contributing

Thank you for trying the tool. At this stage the most useful contribution is a **placement failure with its board**:
it is how every criterion in [DESIGN.md](DESIGN.md) came to be.

## Reporting

- **Wrong placement** (a part where you would not put it, a rotation that blocks a route, a capacitor at the wrong pin):
  open an issue with the *Placement failure* form. Say where you would put the part and why; attach the
  `placement/<board>.<action>.json`, the `.png`, your `rules.json` and, if you can, the board files. A private board can
  be replaced by a minimal board that shows the same failure.
- **Bug** (a crash, a wrong measurement, `apply` reporting `ok: false`): the *Bug report* form, with the version, the
  command or tool call, and the traceback.
- Ideas and questions: GitHub Discussions, or an issue if it is concrete.

## Pull requests

1. Open an issue first for anything bigger than a small fix, so we agree on the criterion.
2. Every change of criterion comes with a test that fails before and passes after, preferably on a real board
   (public, in `tests/data/`, with its licence in `tests/data/NOTICE.md`) or on a small synthetic board built in the
   test (see `tests/test_field_failures.py`).
3. Check that the other boards do not change unexpectedly: run `measure`, `place` (normal and `--conservative`) and
   `orient` on the boards in `tests/data/` before and after, and explain any difference.
4. Performance: measure with `cProfile` before optimising, and show that results are identical afterwards.
5. Keep the rules of [CLAUDE.md](CLAUDE.md): no `import pcbnew`, never write a `.kicad_pcb` directly, nothing that
   relaxes a tolerance to make a test pass.
6. If a user can notice the change, add a line to [CHANGELOG.md](CHANGELOG.md), under *Unreleased*.
7. `python -m pytest -q` must pass. Tests that need KiCad run in Docker and are skipped without the image.

Code, comments and commit messages are in English. By contributing you agree that your contribution is licensed under
GPL-3.0-or-later.
