# kicad-placement-mcp — instructions for Claude

Read [DESIGN.md](DESIGN.md) first: decisions, what real boards taught the tool, and the field failures F1–F27.

## Project rules

- **No `import pcbnew`**: KiCad 11 removes the SWIG bindings. Read with `kicad_placement.kicad_pcb` (own parser,
  read-only); write only through the IPC API (`kipy`), in one commit. **Never edit a `.kicad_pcb` by hand.**
- **Never touch a user's real board**: work on copies, or on the board open in KiCad when the user asks to apply.
- Every change of criterion is checked on real boards and pinned by a test (`tests/test_field_failures.py`,
  `tests/test_orient_cases.py`, `tests/test_constraints.py`, `tests/test_place.py`).
- Before changing a rule because it contradicts a placement done by hand, check whether the rule sees what the designer
  would see (routes, what is in the way, the rail). A finished board is a reference for structure, not for detail: it
  may carry review mistakes.
- Tolerances that come from the designer's notes or a datasheet are not relaxed: improve the tool until it meets them.
- Ground vias are not a placement matter: the ground pour collects the ground pads and stitching vias go at the end.
- Before optimising, measure with `cProfile`. Afterwards, check that metrics and rotations come out identical.
- A wrong placement reported by a user is a failure to reproduce with a test, not something to fix by hand on their
  board.

## Releasing

- Bump the version in `pyproject.toml` **and** in `server.json` (its `version` and both package versions), then create
  a GitHub release `vX.Y.Z` (alphas and betas as pre-releases).
- If the tag does not match those versions, `publish.yml` stops before publishing anything.
- The PyPI step always waits for the maintainer's approval (environment `pypi`: required reviewer, only `v*` tags).
  After it, the image goes to ghcr.io and the entry to the MCP Registry.

## Environment

- Python ≥ 3.12; `pip install -e ".[test]"`.
- On Windows, run scripts with `python -I -X utf8` (the console is cp1252).
- KiCad 11 nightly only in Docker (`docker/kicad-nightly.Dockerfile`, `docker/test.Dockerfile`), used by
  `tests/test_apply.py`.
