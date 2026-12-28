# kicad-placement-mcp — instructions for Claude

[DESIGN.md](DESIGN.md) holds the decisions, what real boards taught the tool, and the field failures F1–F102. Before
touching code, read the part about it, not the whole file (some 40,000 tokens):

- Its topics: `grep -nE '^#|^ *([0-9]+\.|-)? *\*\*' DESIGN.md`. One failure: `grep -n 'F50\b' DESIGN.md`.
- Before changing a criterion, read its whole topic and every failure it cites.
- `place.py`, `verify.py`, `together.py` and `tests/test_field_failures.py` are about as large: find the function with
  `grep -n`, then read it and its callers.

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
- Before optimising, measure with `cProfile`, or by sampling the stack (cProfile inflates small functions called many
  times). Afterwards, check that positions, rotations and metrics come out identical; each shortcut is checked against
  the whole computation in `tests/test_shortcuts.py`.
- A wrong placement reported by a user is a failure to reproduce with a test, not something to fix by hand on their
  board.
- Every change that a user can notice adds its entry to [CHANGELOG.md](CHANGELOG.md), under *Unreleased*, in the same
  commit. A board that is not public is "a private board".

## Writing documentation

Applies to the README, DESIGN, CONTRIBUTING, CHANGELOG, `docs/`, issue forms, release notes and the package descriptions
(`pyproject.toml`, `server.json`, the GitHub "About").

- Say what it is and what it does for the reader before how it works. The one-line summary is "Agent-assisted
  component placement for KiCad PCB design": no acronyms, no implementation.
- Progressive disclosure: describe a thing in plain words first, then give its special name. Never use a term or an
  acronym without explaining it right there (MCP, CLI, IPC API, HPWL, pcbnew, CI, uvx, and the tool's own words:
  anchor, movable, conservative, barrier…). If the reader does not need the term, leave it out.
- Words every KiCad user knows (footprint, net, DRC, ratsnest, courtyard, netlist, keepout, decoupling) need no
  explanation.
- When editing a document, reread all of it with these rules, not only the new paragraph: earlier text drifts back.
- Short sentences, few parentheses and semicolons. Two examples instead of the full list.

## Releasing

- In `CHANGELOG.md`, turn *Unreleased* into the new version with its date, open an empty *Unreleased* above it, and update
  the links at the end. That section is the text of the GitHub release.
- Bump the version in `pyproject.toml` **and** in `server.json` (its `version` and both package versions), then create
  a GitHub release `vX.Y.Z` (alphas and betas as pre-releases).
- If the tag does not match those versions, `publish.yml` stops before publishing anything.
- The PyPI step always waits for the maintainer's approval (environment `pypi`: required reviewer, only `v*` tags).
  After it, the image goes to ghcr.io and the entry to the MCP Registry.
- Once the new version is on PyPI, bring the Claude plugin to it: `version` in
  `claude-plugin/.claude-plugin/plugin.json` and `claude-plugin/pyproject.toml`, and the `kicad-placement-mcp==`
  pin in the latter. Then `uv lock` inside `claude-plugin/`, and `claude plugin validate ./claude-plugin` from the
  repo root. Pushing to `master` sends it to the Claude directory for review.

## Environment

- Python ≥ 3.12; `pip install -e ".[test]"`.
- On Windows, run scripts with `python -I -X utf8` (the console is cp1252).
- KiCad 11, two ways. The nightly in Docker (`docker/kicad-nightly.Dockerfile`, `docker/test.Dockerfile`) is the one
  `tests/test_apply.py` uses. An installed 11 can also try `apply` without a window, but does not replace those tests:
  `kicad-cli api-server --socket <file> <copy>.kicad_pcb`, then `apply` with `--socket ipc://<file>`.
- With KiCad 11, open **copies** only: KiCad 10 cannot open a board that 11 has saved.
