# kicad-placement-mcp

<!-- mcp-name: io.github.cvaldess/kicad-placement-mcp -->

Agent-assisted component placement for KiCad PCB design.

Ask an AI assistant, such as Claude, to check the placement of your board, or to place the small parts (resistors,
capacitors…) around the ones you placed yourself. The tool measures, proposes and explains every move. Nothing
changes on your board until you say so. Then the parts move on the board open in KiCad, and one Ctrl+Z undoes it all.

You decide where the important parts go: connectors, ICs and anything else you place by hand. The tool calls them
*anchors* and never moves them. You can also write down what the schematic does not say, such as which capacitor
decouples which pin, or which parts must stay together or apart. These are the *rules* of the board. The tool does
the tedious, error-prone part, and gives the same result every time for the same board. It has six actions:

- `measure` checks a placement. For example: overlapping parts, copper too close to the board edge, a decoupling
  capacitor whose own pad blocks the route to its pin, an IC power pin with no capacitor next to it, a pin left
  with no room for its track nor for a via, and your rules.
- `place` places the two-pad parts (resistors, capacitors, inductors, diodes, LEDs, ferrite beads, fuses) around the
  anchors. In *conservative* mode it keeps a placement done by hand and fixes only what is wrong.
- `orient` only rotates them, in 90° steps, so that their pads face the nets they connect to and do not block routes.
  Next to an IC turned 45°, the steps start at 45°, so that the parts line up with its sides.
- `texts` finds another place for the reference texts (*C8*, *R12*) that cannot be read on a board already placed: over
  a pad, over another text, outside the board or under another part. No part moves.
- `add_rules` writes new rules in the file where the board keeps them. It never changes or removes the ones you have.
- `apply` takes a proposal to the board open in KiCad, as one change you can undo.

The assistant uses these actions through MCP (Model Context Protocol), the standard way to give an AI assistant
tools. Claude Code, Claude Desktop and other assistants support it. The same actions also work without an assistant,
from the command line.

The tool reads your `.kicad_pcb` file but never writes it: every change goes through KiCad itself.

| BY1515_NUCLEO as it was routed (`measure`) | The same board after `place` |
|---|---|
| [![BY1515_NUCLEO as routed, drawn by measure](https://raw.githubusercontent.com/cvaldess/kicad-placement-mcp/master/docs/images/by1515-as-routed.png)](https://raw.githubusercontent.com/cvaldess/kicad-placement-mcp/master/docs/images/by1515-as-routed.png) | [![BY1515_NUCLEO after place](https://raw.githubusercontent.com/cvaldess/kicad-placement-mcp/master/docs/images/by1515-place.png)](https://raw.githubusercontent.com/cvaldess/kicad-placement-mcp/master/docs/images/by1515-place.png) |

BY1515_NUCLEO is one of the two public test boards in [tests/data](https://github.com/cvaldess/kicad-placement-mcp/tree/master/tests/data). Left: the board as it was routed.
Right: what `place` proposes when its 47 two-pad parts are placed again around the same anchors, with the board's
[rules file](https://github.com/cvaldess/kicad-placement-mcp/blob/master/tests/data/BY1515_NUCLEO/placement/BY1515_NUCLEO.rules.json). Both images are the pictures the tool writes,
unedited. Red pads are power, grey ground, yellow signal. Thin lines are the signal ratsnest. The magenta ring marks
C8, whose own pad blocks the route to the pin it decouples (U3:16).

What changes, from the tool's summary:

- decoupling capacitors that block their own route: 1 → 0 (C8);
- parts that a rule wants next to another part, and are not: 2 → 0 (C19 next to D3, R11 next to Q4);
- length of the signal ratsnest: 476 → 489 mm (3 % longer).

The board is already routed, so `place` warns that its proposal would leave tracks unconnected, and `apply` would
refuse it. Here it only compares two placements. Made with 0.1.0a1:

```
cd tests/data/BY1515_NUCLEO
kicad-placement measure BY1515_NUCLEO.kicad_pcb --rules placement/BY1515_NUCLEO.rules.json --png by1515-as-routed.png
kicad-placement place   BY1515_NUCLEO.kicad_pcb --rules placement/BY1515_NUCLEO.rules.json --png by1515-place.png
```

> Status: alpha (0.1.0a31). It has been used on about ten real boards, two of them public (in
> [tests/data](https://github.com/cvaldess/kicad-placement-mcp/tree/master/tests/data)). Expect wrong placements: please [report them](#reporting-a-failure). Read the
> [limitations](#limitations) before trusting a proposal, and always review the result and run DRC before routing.

## Video tutorials

A tutorial series on using the server, in English and Spanish, on
[YouTube](https://www.youtube.com/channel/UCoF7OY37a56M_nb7LaVT3qw). Start with the first one:

| English | Español |
|---|---|
| [![Install kicad-placement-mcp and connect it to KiCad and Claude Code](https://raw.githubusercontent.com/cvaldess/kicad-placement-mcp/master/docs/images/tutorial-01-install-en.jpg)](https://www.youtube.com/watch?v=UEVTmh68GQU) | [![Instalar kicad-placement-mcp y conectarlo a KiCad y Claude Code](https://raw.githubusercontent.com/cvaldess/kicad-placement-mcp/master/docs/images/tutorial-01-install-es.jpg)](https://www.youtube.com/watch?v=vhNcWyjkYH0) |

The series so far:

1. Install kicad-placement-mcp and connect it to KiCad and Claude Code
   ([English](https://www.youtube.com/watch?v=UEVTmh68GQU), [español](https://www.youtube.com/watch?v=vhNcWyjkYH0))
2. Is your KiCad board placed right? Measure it with kicad-placement-mcp
   ([English](https://www.youtube.com/watch?v=qic1AQWBcTQ), [español](https://www.youtube.com/watch?v=g5AWH46PYdk))
3. Fix only what's wrong on your KiCad board with kicad-placement-mcp
   ([English](https://www.youtube.com/watch?v=FQSdZquiC7E), [español](https://www.youtube.com/watch?v=DzknqEzMIGE))
4. What your KiCad schematic doesn't say: kicad-placement-mcp rules
   ([English](https://www.youtube.com/watch?v=ekAAtTtCilQ), [español](https://www.youtube.com/watch?v=U8nx27GWUvc))
5. Before it touches your board: how kicad-placement-mcp applies changes in KiCad
   ([English](https://www.youtube.com/watch?v=fwfsrsnu1D4), [español](https://www.youtube.com/watch?v=kBnTsWkq714))
6. 61 passives in place: one board from start to finish with kicad-placement-mcp
   ([English](https://www.youtube.com/watch?v=dQaELU71nwk), [español](https://www.youtube.com/watch?v=MvGirSYd_mI))
7. From failure to test: how kicad-placement-mcp is built with Claude Code
   ([English](https://www.youtube.com/watch?v=mL9maBKbhQI), [español](https://www.youtube.com/watch?v=KSkoy9eypLY))
8. kicad-placement-mcp in two lines: installing it as a Claude Code plugin
   ([English](https://www.youtube.com/watch?v=pp5P6VrhBLM), [español](https://www.youtube.com/watch?v=UrhOoqdPk88))

All the videos, with their thumbnails:
[docs/TUTORIALS.md](https://github.com/cvaldess/kicad-placement-mcp/blob/master/docs/TUTORIALS.md).

## Install

You need:

- Python 3.12 or newer.
- An AI assistant that supports MCP, such as Claude Code or Claude Desktop. Without one, use the command line.
- KiCad 9 or newer, only to move the parts on your board (`apply`). Checking and proposing only read the file.

```
pip install --pre kicad-placement-mcp
```

`--pre` is needed while the tool is an alpha. This installs two commands: `kicad-placement-mcp`, which the assistant
starts, and `kicad-placement`, for the command line. If you use [uv](https://docs.astral.sh/uv/), a Python package
manager, you can skip the install and give the assistant `uvx kicad-placement-mcp` instead: uv downloads it the
first time.

### Connect it to the assistant

Claude Code (`-s user` makes it available in all your projects):

```
claude mcp add -s user kicad-placement -- kicad-placement-mcp
```

Claude Desktop or other assistants (`claude_desktop_config.json` or its equivalent):

```json
{
  "mcpServers": {
    "kicad-placement": { "command": "kicad-placement-mcp" }
  }
}
```

If the assistant cannot find `kicad-placement-mcp`, give the full path of the command, or start the module with the
Python where you installed it: `"command": "C:\\path\\to\\.venv\\Scripts\\python.exe", "args": ["-m",
"kicad_placement.mcp_server"]`.

`apply` tells the assistant that it changes your board, so assistants ask you before running it. In Claude Code you
can make sure with `"permissions": {"ask": ["mcp__kicad-placement__apply"]}` in `~/.claude/settings.json`.

### Or install it as a Claude Code plugin

Claude Code can also install the tool as a plugin: a package that adds it in one step, with no `pip install` and no
`claude mcp add`. The plugin needs [uv](https://docs.astral.sh/uv/), a Python package manager, and Python 3.12 or
newer. Type these two lines in Claude Code:

```
/plugin marketplace add cvaldess/kicad-placement-mcp
/plugin install kicad-placement@kicad-placement
```

The first line adds this repository to the places Claude Code installs plugins from (its *marketplaces*). The second
installs the plugin. It also works in Cowork when it runs on your computer. The plugin's
[README](https://github.com/cvaldess/kicad-placement-mcp/blob/master/claude-plugin/README.md) says what it runs,
reads, writes and sends.

### Let it talk to KiCad (only for `apply`)

`apply` works through KiCad's API (its IPC API), the official way for other programs to change the board open in
KiCad 9 or newer. To turn it on: **Preferences → Plugins → Enable KiCad API**. Then open the board in the **PCB
editor**: the project window alone is not enough. `apply` finds KiCad by itself; if your KiCad listens somewhere other
than the default (its *socket*), pass `--socket` on the command line.

### Docker (optional)

The tool is also published as a Docker image, for those who run their assistant's tools in containers. Mount the
folder with your boards; the tool sees it as `/boards`:

```
docker run -i --rm -v /path/to/boards:/boards ghcr.io/cvaldess/kicad-placement-mcp:latest
```

Docker Desktop's MCP Toolkit, its manager of MCP tools, can add it to a catalog of your own:
`docker mcp catalog create <your-catalog> --server docker://ghcr.io/cvaldess/kicad-placement-mcp:latest`. It is also
listed in the [MCP Registry](https://registry.modelcontextprotocol.io/), the public list of MCP tools, as
`io.github.cvaldess/kicad-placement-mcp`.

From a container, `apply` cannot reach KiCad on Windows or macOS. Use the container to check and propose, and a local
install (above) to apply.

## How to use it

Ask the assistant in plain words, for example *"measure my board"*, *"place the passives around U3 and U5"*, *"fix
what is wrong in my placement without moving the rest"* (conservative mode), *"apply it"*. The actions:

| Action | What it does | Touches the board? |
|---|---|---|
| `measure` | metrics and problems of the current placement, and questions about what the board does not tell | no |
| `place` | proposes positions for the two-pad parts that are not anchors, or only for those you list (`movable`). `conservative` keeps the ones that already comply (one may move up to 0.3 mm if a pad next to it cannot be routed) | no |
| `orient` | proposes rotations only | no |
| `texts` | proposes another place for the reference texts that clash, are outside the board or are covered by another part. No part moves | no |
| `add_rules` | adds rules to the board's [rules file](#rules), each with its reason | no |
| `apply` | takes the last proposal to the board open in KiCad, as one change (one Ctrl+Z), and moves the reference texts that would clash. It does not save | yes |

`measure`, `place` and `orient` write their result next to the board, in a `placement/` folder: `<board>.measure.json`,
`<board>.place.json`, `<board>.orient.json` and a `.png` picture of each, overwritten each time. `texts` writes only
`<board>.texts.json`. The JSON of `place` says, for each part, where it was, where it goes, how far it moves and
why (*"decoupling of U3:16"*, *"next to the control pin Q2:1"*, *"stays: already complies where it is"*…), plus a
before/after summary.

Some things cannot be read from the board, such as which of two ICs a capacitor belongs to when it is drawn as near one
as the other, or by which of two connectors a surge comes in. `measure`, `place` and `orient` ask them as `questions`.
Each one comes with the possible answers, how far the part is from each, and the [rule](#rules) to add for it. The
assistant looks for the answer in the schematic and the datasheets, and asks you the rest. Then it adds the rule with
`add_rules`, and the question is not asked again. Until there is an answer, the tool goes on with its own choice, and
says which. It does not ask when the part is already next to one of the candidates and far from the others, except in
`place` from scratch, which does not look at where the parts were.

It also asks which side of an isolation clearance to keep apart from the rest, if the board has one that your rules do
not cover. In this case `place` does not go on without an answer ([why](#rules)).

If the board uses a sheet more than once (a channel drawn once and repeated), `place` gives every copy the placement
of the first one, moved like its connectors and ICs, wherever it fits (*"as C40, its twin in the first copy of the
sheet"*).

Before applying, `apply` checks two things, and applies nothing if one of them fails:

- The board open in KiCad matches the file that was measured, part by part. `--force-mismatched` applies anyway. Then a
  part you moved by hand, and that the proposal leaves or only rotates, goes back to where the file has it; `apply`
  lists those parts.
- No part to be moved has tracks connected, because the routing would be left behind. `--force-routed` applies anyway.
  Then delete the tracks left behind before routing again: there may be pads on them.

Accepting one does not accept the other. Afterwards `apply` reads the pads back and checks that every footprint is
unchanged except for its position and its reference text. If anything differs, it says so and reports `ok: false`. Parts
locked in KiCad are not touched: `apply` lists them and still reports `ok`, because locking them was your decision.

A reference text (*C8*, *R12*) travels with its part, and may end over the pads or the silkscreen of its new neighbours.
`apply` moves the ones that clash to another place next to their part, in the same change. It leaves alone the hidden and
the locked ones, and the clashes there were between parts that have not moved. `texts_moved` lists the ones moved.
`texts_no_room` lists the ones that have no place: they are left clashing, neither hidden nor made smaller, for you to
decide. `--keep-texts` moves none. `measure` counts the clashes (`silk_clashes`), and `place` says how many `apply` will
leave.

For a board that is already placed there is `texts` (*"tidy up the reference texts of my board"*). It looks at all of
them, also at those outside the board and those that another part covers once it is soldered, which the DRC does not tell.
It says what is wrong with each one and where it would go, always next to its part, and the ones with nothing wrong stay.
Then `apply` moves them if you ask for it. The reference of a part locked in KiCad moves too, unless the text itself is
locked: locking a part does not lock its text. Here the texts of the open board have to match the file too, so save the
board before `texts`.

`measure` also tells two things of the silkscreen that are easy to miss on the screen. `silk_off_board` counts the
references that are outside the board, where nobody prints them. `no_pin1_mark` counts the parts that could be soldered
the wrong way round, as nothing printed tells where pin 1 is, or its mark is too small to be seen. `texts` brings the
references back next to their part. The mark you have to draw yourself, in the footprint.

### Command line

The same actions without an assistant, in a terminal:

```
kicad-placement measure board.kicad_pcb --png view.png --json measure.json [--rules rules.json]
kicad-placement place   board.kicad_pcb --json place.json [--movable C1,C2,R5] [--conservative] [--rules rules.json]
kicad-placement orient  board.kicad_pcb --json orient.json [--only C8,C10]
kicad-placement texts   board.kicad_pcb --json texts.json
kicad-placement add-rules board.kicad_pcb new.json [--rules rules.json]   # to placement/board.rules.json by default
kicad-placement apply   board.kicad_pcb place.json [--json apply.json] [--keep-texts]   # to the board open in KiCad
```

`new.json` is a list of rules, each with its reason:
`[{"rule": {"decoupling": {"C8": "U3:16"}}, "why": "U3 datasheet, section 8"}]`.

On Windows, if the console shows mangled characters, run Python with `-X utf8`.

## Rules

What the board needs and the schematic does not say goes in a rules file, `placement/<board>.rules.json`, next to the
board (or anywhere else, with `--rules`). Everything in it is optional. Distances are in mm, edge to edge, counting the
courtyard and the pads. In constraints and exemptions, references accept `*` and `?` wildcards. `"U2:31"` means pad 31
of U2. If a `near`, `separate`, `outside`, `edge` or `side` names a part or a pad that is not on the board, the tool
warns, skips it and applies the others.

```json
{
  "anchors": ["C1", "R5"],
  "movable": ["TP3"],
  "decoupling": {"C8": "U3:16"},
  "decoupling_exempt": ["U10:5"],
  "overlap_exempt": ["J7", "J2–J3"],
  "edge_exempt": ["J1"],
  "edge_mm": 0.5,
  "settled": {"R27": "a gate resistor for the two transistors, halfway on purpose"},
  "constraints": [
    {"type": "near", "a": "C19", "b": "D3", "max": 1.5, "source": "input protection next to the connector"},
    {"type": "separate", "a": ["J7:1", "J7:2"], "b": ["*"], "min": 2.0},
    {"type": "outside", "footprint": "J7", "margin": 0.5, "except": ["J1"]},
    {"type": "outside", "rect": [10, 20, 40, 35], "refs": ["C*", "R*"]},
    {"type": "zone", "refs": ["R1?"], "rect": [50, 10, 70, 30]},
    {"type": "edge", "ref": "J1", "edge": "left", "max": 1.0},
    {"type": "side", "ref": "U4", "side": "F"},
    {"type": "barrier", "dru": "barrera_tc", "min": 3.6, "nets": ["/GND_TC", "/+3V3_TC"], "footprints": ["U2"]}
  ]
}
```

| Key | Meaning |
|---|---|
| `anchors` | two-pad parts that must not move (exact references). Parts locked in KiCad, and everything that is not a two-pad part, are anchors already |
| `movable` | other parts that may move (exact references): test points, net ties… |
| `decoupling` | which pin a capacitor decouples, when the automatic choice is wrong. It also works on signal nets, for RC filters |
| `decoupling_exempt` | power pins that need no capacitor next to them, because the datasheet says so (for example, an eFuse output) |
| `overlap_exempt` | parts, or pairs `"A–B"` / `["A", "B"]`, that are meant to overlap |
| `edge_exempt`, `edge_mm` | parts allowed closer to the board edge, and the clearance for the rest (0.5 mm) |
| `settled` | parts whose question is closed because what the tool does with them is right, each with the reason. It is not asked again |
| `constraints` | a list of rules, each with a `type` (below) |

| Constraint `type` | Meaning |
|---|---|
| `near` | `a` at most `max` from `b` |
| `separate` | copper of `a` at least `min` from copper of `b`; `place` counts it like a `near` |
| `outside` | nothing (or only `refs`, minus `except`) inside a rectangle `[x0, y0, x1, y1]` or a footprint's courtyard, plus `margin` |
| `zone` | `refs` inside the rectangle |
| `edge` | `ref` at most `max` from the board edge `top`/`bottom`/`left`/`right` |
| `side` | `ref` on the front (`F`) or the back (`B`) |
| `barrier` | isolation between two parts of the circuit, such as two grounds: the `nets`, `footprints` and net `classes` of one side keep at least `min` from everything else. `dru` names the custom rule in KiCad's `.kicad_dru` file that it comes from |

`source`, and any key that starts with `_` such as `_note`, are free text for your own notes. Any other key the tool
does not know is an error that names it, so a misspelt rule is never ignored in silence.

If the board's custom rules (its `.kicad_dru` file) ask for an isolation clearance, 1 mm or more, that no `barrier`
covers, `place` refuses unless forced, because its proposal would ignore that clearance. `measure` gives the `barrier`
to add, written from the condition of the custom rule, and says where the two differ. For example, a `barrier` cannot
make an exception for one net. If the condition does not tell the two sides, you fill them in. Clearances that do not
depend on where the parts are, such as the one from a net to a copper zone, need no `barrier`.

You can write the file yourself, or have the assistant add to it with `add_rules`. It adds `decoupling`, `settled` and
`constraints`. Anchors and exemptions stay in your hands, because they silence what the tool checks. For each call:

- Either all the rules are added or none is. The rest of the file stays as you wrote it, with its layout.
- A rule is refused if it names a part, a pad or a net that is not on the board, or if the capacitor is not on the net of
  its pin.
- It is also refused if it contradicts one you have. For example, the capacitor already goes with another pin, or a part
  that must stay near another also has to be farther from it. You decide which of the two stays.
- The reason is kept in a `_why` key: in the constraint itself or, for a `decoupling`, in a list by capacitor.

Keepout areas drawn in KiCad, vias, tracks and copper zones are read from the board. They need no rules. On a routed
board, `place` from scratch only keeps clear of the tracks and vias that will still join something with the parts in
their new places, and of the loose vias. `warnings` says how many are left without use, and of which nets. In
conservative mode, it keeps clear of all of them.

## Limitations

- One side only: parts stay on the side they are on, and nothing is flipped.
- Anchors are not placed: connectors, ICs, crystals and anything that is not a two-pad part stay where you put them.
  While one is still outside the board, the parts that go only with it stay where they are. `place` lists them in
  `waiting`, with the anchor each one waits for. Place it and run `place` again.
- Test points move only if a rule says so.
- Parts that share a reference (`REF**`, the copies of a panel) stay where they are, as they cannot be told apart. If they
  should move, annotate the schematic and update the board.
- A resistor in series with a line (up to 120 Ω) goes to the pin that drives it only if the schematic says which one
  does: a pin of type output or tri-state, or the only bidirectional one of a line to a connector or to inputs. Between
  two bidirectional pins, tie it with a `near` to the pin (`U1:53`, not `U1`).
- An ESD or TVS diode goes to its connector only if its value, its footprint, its part number (a field such as `MPN`) or
  its description says what it is (`ESD5Z6.0T1G`, `D_TVS`, `SMBJ18CA`…), and its line reaches a single connector, or a
  single one for a cable (USB, HDMI, a jack…). If not, tie it with a `near`.
- A footprint without a courtyard gets an outline assumed from its pads, so an overlap with it may not be real, or one
  may be missed. `measure` says how many there are. To be sure, draw the courtyard in the footprint.
- On the silkscreen, only the reference texts and the mark of pin 1 are looked at, and `place` does not leave parts
  further apart to make room for the texts. The DRC may still flag a drawing of a footprint over the pad of another
  part, or a reference over a line of its own footprint.
- Whether the mark of pin 1 ends up under the body of the part, or next to the wrong pad, is not seen. Connectors,
  switches, jumpers and passives are not looked at.
- **KiCad 11.0.0-rc1 turns the reference texts**: those of the parts that go through its API are saved at the angle of
  their part, whatever `apply` sends, and may clash again. It is a fault of that version, already mended for the final
  11.0.0. `apply` warns and lists them. KiCad 10 is not affected.
- Parts turned to or from 45° (next to an IC turned 45°) may come out 1 nm off their library footprint when applied
  through KiCad's API, and the DRC may then say they differ from the library. `apply` lists them; if the DRC flags
  them, run Update Footprints from Library on them, without ticking any "Reset". KiCad 10.0.10 and the final
  KiCad 11 should no longer flag them (fixed in KiCad:
  [#26312](https://gitlab.com/kicad/code/kicad/-/work_items/26312) and
  [#26313](https://gitlab.com/kicad/code/kicad/-/work_items/26313)). The same may happen to a footprint with joined pads
  (a net tie, a bridged jumper), at any angle, if its library writes them `"1,2"`: KiCad writes `"1, 2"`.
- Notes that depend on routing (keep away from a trace, Kelvin connections) are not modelled.
- Of a differential pair, it only knows the parts in series: the two resistors (or capacitors) go side by side. It finds
  the pair by the names of its nets (`USB_P` and `USB_N`, `D+` and `D-`). It does not check lengths or impedance.
- Decoupling capacitors are matched to their pins by position and pin type, and bulk capacitors also by the
  schematic. When a pin of another IC is about as near (less than 1 mm farther), `measure` gives both pins, and you
  need a `decoupling` rule to say which one is right.
- Of RF layout it knows four things, taken from one public RF board and from the reference layouts of Semtech and
  Nordic: the capacitors of an amplifier fed through a choke go at the choke, the choke leaves the line as a T with
  its supply end away from it, series parts lie along their line (at 45° when the line is diagonal), and a matching
  network goes out of the chip as a line, in the schematic's order, with its shunts as T's. Antenna keepouts are not
  drawn: say them with a `zone` or `outside` rule, or a keepout area in KiCad.
- Repeated channels come out alike only if they are copies of one sheet and their connectors and ICs are placed
  alike; a channel copied by hand in the schematic, or flipped to the other side, is placed part by part.
- A full placement of a 150-part board takes a few minutes.

See [DESIGN.md](https://github.com/cvaldess/kicad-placement-mcp/blob/master/DESIGN.md) for how it works and why.

## How it's built

I develop this tool with Claude Code, Anthropic's AI coding assistant. That is why the repository has a
[CLAUDE.md](https://github.com/cvaldess/kicad-placement-mcp/blob/master/CLAUDE.md): it is the file Claude Code reads at the start of every session, with the project rules.
For example: do not use KiCad's old Python module (`pcbnew`), which KiCad 11 removes; never write a `.kicad_pcb`;
never relax a tolerance to make a test pass. I review every change before it goes in.

The placement criteria come from using the tool on my own boards. Each time it got something wrong (a part where I
would not put it, a check that missed a problem, an `apply` that lost the 3D models), the case became a numbered field
failure, F1 to F107 in [DESIGN.md](https://github.com/cvaldess/kicad-placement-mcp/blob/master/DESIGN.md#field-failures), and the fix came with a test: on one of the public boards,
on the private board where it appeared, or on a small board built inside the test that reproduces it.

- 1029 tests in [tests/](https://github.com/cvaldess/kicad-placement-mcp/tree/master/tests). GitHub runs them on every change, on Linux and Windows, with Python 3.12,
  3.13 and 3.14.
- 68 more on private boards, which I run on my machine and cannot publish.
- `apply` is tested against a real KiCad. [tests/test_apply.py](https://github.com/cvaldess/kicad-placement-mcp/blob/master/tests/test_apply.py) starts KiCad 10.99 (the KiCad 11
  nightly) without a window, inside Docker. It moves and rotates parts through KiCad's API, saves the board and reads
  it back pad by pad. GitHub runs them apart, every Monday and on demand, with that week's nightly (the image takes
  minutes to build:
  [its workflow](https://github.com/cvaldess/kicad-placement-mcp/blob/master/.github/workflows/kicad-nightly.yml)).

English is not my first language. The tool and its documentation were first written in Spanish; the English version
was written with Claude and reviewed by me. If a sentence is unclear, please say so in an issue.

## Reporting a failure

Any placement you consider wrong is a failure of the tool or of the rules, and the most useful contribution you can
make. Please open an [issue](https://github.com/cvaldess/kicad-placement-mcp/issues/new/choose) with the
**Placement failure** form and include:

- what you asked (the action and its options, or what the assistant called) and the version
  (`pip show kicad-placement-mcp`);
- the part(s) and what is wrong, and where you would put them and why (a datasheet note, a layout rule of thumb);
- the `placement/<board>.<action>.json` and `.png`, and your `rules.json`;
- the board files if you can share them (`.kicad_pcb`, `.kicad_pro`, `.kicad_dru`, `.kicad_sch`). A failure that comes
  with its board becomes a regression test. If the board is private, a minimal board that shows the same failure
  works just as well.

Crashes and wrong measurements go in a **Bug report**. If you use the assistant, ask it to draft the issue: it has the
JSON at hand.

You can write the issue in English or in Spanish.

## Development

```
git clone https://github.com/cvaldess/kicad-placement-mcp
cd kicad-placement-mcp
python -m venv .venv
.venv/bin/pip install -e ".[test]"       # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest -q
```

The tests do not need KiCad, except `tests/test_apply.py`, which runs the KiCad 11 nightly in Docker and is skipped if
the image is missing:

```
docker build --no-cache -t kicad-placement-kicad:nightly-YYYYMMDD -f docker/kicad-nightly.Dockerfile docker
docker build --build-arg BASE=kicad-placement-kicad:nightly-YYYYMMDD -t kicad-placement-test:nightly-YYYYMMDD \
  -f docker/test.Dockerfile docker
```

(Give your tag in the `KICAD_PLACEMENT_TEST_IMAGE` environment variable.) Read [CONTRIBUTING.md](https://github.com/cvaldess/kicad-placement-mcp/blob/master/CONTRIBUTING.md) before a pull request:
every change of criterion comes with a test on a real board.

## License

GPL-3.0-or-later, like KiCad. The test boards in [tests/data](https://github.com/cvaldess/kicad-placement-mcp/tree/master/tests/data) are CERN-OHL-S-2.0
([NOTICE](https://github.com/cvaldess/kicad-placement-mcp/blob/master/tests/data/NOTICE.md)).

This project is not affiliated with or endorsed by the KiCad project.
