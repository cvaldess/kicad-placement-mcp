# KiCad placement: Claude plugin

Agent-assisted component placement for KiCad PCB design. Alpha.

Ask Claude to check the placement of your board, or to place the small parts (resistors, capacitors…) around the ones
you placed yourself. The tool measures, proposes and explains every move. Nothing changes on your board until you say
so. Then the parts move on the board open in KiCad, and one Ctrl+Z undoes it all.

This folder is a Claude plugin: one package that adds the tool to Claude Code, and to Cowork when it runs on your
computer. It does not work in the Claude chat on the web, desktop or mobile, because the tool has to run on the
computer where your boards and KiCad are. The tool itself, its documentation and its source are in the
[main repository](https://github.com/cvaldess/kicad-placement-mcp).

## What it adds

Six actions that Claude can use:

- `measure` checks a placement: overlapping parts, copper too close to the board edge, decoupling capacitors far from
  their pin or blocking its route, and the rules you wrote for the board.
- `place` places the two-pad parts around the parts you placed by hand, which it never moves.
- `orient` only rotates the two-pad parts, so that their pads face the nets they connect to.
- `texts` finds another place for the reference texts (*C8*, *R12*) that cannot be read on a board already placed. No part
  moves.
- `add_rules` adds rules to the file where the board keeps them, such as which pin a capacitor decouples. It never
  changes or removes the ones you have.
- `apply` takes a proposal to the board open in KiCad, as one change you can undo. It does not save the board.

`apply` is the only one that changes your board, and it tells Claude so: Claude asks you before running it. The others
only read it.

## What you need

- [uv](https://docs.astral.sh/uv/), a Python package manager. The plugin starts the tool with it.
- Python 3.12 or newer, installed where uv can find it. The plugin does not let uv download Python by itself.
- KiCad 9 or newer, only for `apply`, with its API turned on: **Preferences → Plugins → Enable KiCad API**, and the
  board open in the **PCB editor**.

## Install

Type these two lines in Claude Code:

```
/plugin marketplace add cvaldess/kicad-placement-mcp
/plugin install kicad-placement@kicad-placement
```

The first line adds the main repository to the places Claude Code installs plugins from (its *marketplaces*). The
second installs the plugin.

## What the plugin runs, reads, writes and sends

- **Runs**: `uv run` on [server.py](server.py), a three-line file that starts the tool. The tool is the
  [kicad-placement-mcp](https://pypi.org/project/kicad-placement-mcp/) package, at the exact version pinned in
  [uv.lock](uv.lock). It talks to Claude through MCP (Model Context Protocol), the standard way to give an AI assistant
  tools, over its standard input and output.
- **Fetches**: the first time it starts, uv downloads from PyPI, the Python package index, the packages listed in
  uv.lock, and checks each one against the fingerprint (its hash) written there. They are the tool and what it uses,
  such as numpy, shapely, pillow, the MCP library and KiCad's own Python library. After that it starts from uv's
  cache.
- **Reads**: the board you name (`.kicad_pcb`) and the files KiCad keeps next to it: the project (`.kicad_pro`), the
  design rules (`.kicad_dru`) and the schematic (`.kicad_sch`). Also the board's rules file, if there is one
  (`placement/<board>.rules.json`). It never writes the `.kicad_pcb`.
- **Writes**: its reports, proposals and pictures, in a `placement` folder next to the board
  (`placement/<board>.<action>.json` and `.png`). `add_rules` also adds to the board's rules file, or makes it if there is
  none.
- **Talks to KiCad**: only `apply`, and only to the KiCad running on the same computer, through KiCad's API: the
  official way for other programs to change the board open in KiCad. It changes the board in one step and does not
  save it.
- **Sends**: nothing. Apart from uv's download from PyPI, the tool makes no network connections and has no telemetry.

## Privacy

The plugin does not collect, store or send any personal data. Your boards, rules and the tool's reports stay on your
computer, in the files listed above, and are kept until you delete them. The plugin shares nothing with the author or
with any other service.

What each action returns (a summary, the problems found, the paths of its files) goes to Claude as part of your
conversation, like any other tool result. Anthropic's privacy policy covers that conversation. The only outside
service the plugin uses is PyPI, through uv, to download the packages in uv.lock; PyPI's own privacy policy covers
those downloads.

The full privacy policy, in English and Spanish, is at
[www.cvaldess.com/kicad-placement/privacy](https://www.cvaldess.com/kicad-placement/privacy). Questions or
problems: [open an issue](https://github.com/cvaldess/kicad-placement-mcp/issues).

## License

GPL-3.0-or-later, like KiCad ([LICENSE](LICENSE)). This project is not affiliated with or endorsed by the KiCad
project.
