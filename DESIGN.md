# Design of kicad-placement-mcp

How the tool works, why it works that way, and what real boards taught it. Field failures are numbered F1–F111 (and
improvements M1–M9) in the order they were found; each one is pinned by a test in
[tests/test_field_failures.py](tests/test_field_failures.py) (M5–M7 and M9 in [tests/test_rf.py](tests/test_rf.py), M8
in [tests/test_sheets.py](tests/test_sheets.py), F81 in [tests/test_shortcuts.py](tests/test_shortcuts.py), F94 in
[tests/test_dru.py](tests/test_dru.py)) or in private tests on the boards where it appeared.
Board names below are the two public boards in [tests/data](tests/data) (BY1515_NUCLEO and PRUEBA_INA); the other
cases come from private boards and are described without them, except F37–F40 and M5–M8, found placing the
passives of [4ch-RF-FE](https://github.com/JohnnyGOX17/4ch-RF-FE), a public RF board (MIT) not included here. F41,
F42 and M9 come from a private board with bare RF chips, checked against the public reference layouts of their
makers (Semtech's LR2012 evaluation module, Nordic's nRF54LM20 reference).

## Goal

An assistant (Claude) places the components of a KiCad board well. The assistant, with the user's approval, decides the
structure: zones, anchors, constraints. The tool measures, checks, places and orients deterministically.

## Why this split

- An earlier board was placed by a net-driven algorithm from scratch: almost every part had to be moved by hand.
- BY1515 was done differently: first the zones (a sketch the user approved), then the anchors by hand, aligned with the
  connector, and an algorithm only for the passives around them. It came out almost right: 10 parts touched up.

So **the tool does not place anchors**. It automates what was done for BY1515 with one-off scripts and fixes what
usually goes wrong: the orientation of the passives and the decoupling.

| Who | What |
|---|---|
| Assistant + user | zones, anchors, constraints (rules) |
| Tool | read, verify and measure, place passives, orient, preview, apply |
| User | reviews the placement before routing |

## Technology

- **Python ≥ 3.12.** The core (model and algorithms) does not depend on KiCad and is tested with synthetic boards and
  real board files.
- **No `import pcbnew`.** KiCad 11 (expected around February 2027) removes the SWIG bindings.
- **Reading**: its own parser of `.kicad_pcb` (and `.kicad_pro`, `.kicad_dru`, `.kicad_sch`), read-only, ignoring what
  it does not know. Checked against the IPC API (positions, angles, sides, pads with nets, courtyards) on real boards,
  front and back.
- **Writing**: only through the IPC API (`kicad-python` / `kipy`), in one commit (one Ctrl+Z in KiCad). **The
  `.kicad_pcb` is never edited by hand**: pad and text angles are absolute, and KiCad 11 adds a per-footprint scale
  (`(transform (translate x y) (rotate a) (scale sx sy))` instead of `(at x y a)`; the parser reads it and refuses a
  scale ≠ 1).
- **Preview**: its own PNG render from the model (courtyards, ratsnest, problems marked).
- **KiCad 11 tests**: a Docker image with the nightly from the official PPA ([docker/](docker/)). The PPA keeps only the
  latest build, so the built image is the pinned version. GitHub builds it again each week and runs
  `tests/test_apply.py` on it, on Mondays and by hand (`.github/workflows/kicad-nightly.yml`; the image of the week
  stays in the cache, and the job summary names the nightly). KiCad 10 cannot open a board saved by 10.99; `kicad-cli
  pcb downgrade` converts it. On the build of 2026-10-27 with kicad-python's main branch (0.10.0.dev0, its next
  release), every `apply` test passes: its setter keeps the 3D models and rounds as KiCad does, so the two patches of
  `apply` (F17, F27) are not needed with it and do no harm (the F27 tests skip themselves). They pass too on the build
  of 2026-12-17 (202612170639+57cae348e7) with kicad-python 0.9.3. Docker reuses the layer of an earlier build with the
  same Dockerfile: `--no-cache` to get the latest nightly (the image of 2026-12-17 built without it still had the one of
  2026-10-27).

### IPC API, what was learned

- `kipy` 0.9.2 and 0.9.3 (built against 10.0.x) work with 10.99 without `check_version()`. Reading 210 footprints
  takes 0.2 s.
- Move and rotate: `begin_commit` → `fp.position` / `fp.orientation` → `update_items` → `push_commit`.
- The IPC server needs the **PCB editor** open; with only the project manager there is no `GetOpenDocuments`.
- `kicad-cli api-server --socket` wants a path (`/tmp/api.sock`); the client, `ipc:///tmp/api.sock`.
- Rotations that are not a multiple of 90° (a part next to an IC turned 45°): kipy turns footprint rectangles
  (courtyard, Fab) into polygons of the same shape, as KiCad does. kipy 0.9.2 sent them empty, and KiCad **lost them
  when saving**; 0.9.3 sends them whole, so the package requires it. On 10.99, all 177 footprints of the two public
  boards turned 45°, 45° and back, 45° then 90°, and 30° and back keep their graphics and 3D models in the saved
  board. An empty polygon read back counts as a lost graphic (`failures`, `ok: false`): with 0.9.2, `apply` said ok.
- **The library check after a turn that is not a multiple of 90°.** The API takes the footprint's points in board
  coordinates, already turned and rounded to the nm. At 45°, about 1 point in 6 has no point in board coordinates that
  turns back exactly to where it was in the footprint: it keeps 1 nm off. KiCad's library check (`FootprintNeedsUpdate`)
  allows 10 nm per point, but (up to 10.0.9, and still in KiCad 11) first sorts the graphics by their exact coordinates
  to pair them, so 1 nm can pair a line with the wrong one (F27 was that). Measured with the DRC on those 177
  footprints: KiCad 10.0.8 and 10.0.9 find none different at 45°, some (diodes, SOT-23, connectors) once turned back to
  a multiple of 90°, and nearly all after 30° and back. KiCad 10's own editor does the same: a SOT-23 turned 45° and
  back in Footprint Properties (10.0.9) is saved with exactly the coordinates `apply` gives, and the DRC flags the one
  at 180° and not the one at −90°, both with the same points; an R_0603 turned 30° and back keeps its courtyard as a
  polygon 1 nm off square, no longer a rectangle. KiCad 11 (10.99) keeps a footprint's graphics in its own coordinates,
  so its editor turns them exactly; through the API it flags diodes, SOT-23, connectors and ICs at 45°, not chip
  resistors and capacitors. Sending only the new angle does not help: 10.99 leaves the pads where they were. `apply`
  lists the parts turned to or from such an angle (`library_mismatch_risk`, `ok` unaffected); if the DRC flags them,
  Update Footprints from Library, without ticking any "Reset", puts the library back exactly. Reported to KiCad on
  2026-12-17: the check reacting to 1 nm ([#26312](https://gitlab.com/kicad/code/kicad/-/work_items/26312)) and the
  API's rounding ([#26313](https://gitlab.com/kicad/code/kicad/-/work_items/26313)). #26312 was fixed on 2026-12-19, on
  the 10.0 branch only, for 10.0.10
  ([3f27b39a](https://gitlab.com/kicad/code/kicad/-/commit/3f27b39a08961cb49d74d65c195e673248f00318)): the check pairs
  each graphic with the first library graphic within the tolerance, takes a segment's ends in either order, and turns a
  4-point polygon within the tolerance of a rectangle back into one. The same change went into master, for KiCad 11, on
  2026-12-23 ([e376f8b7](https://gitlab.com/kicad/code/kicad/-/commit/e376f8b710975bc38b946c093177049774da47d2)), which
  closed #26313; API clients will also be able to send a footprint's items in its own coordinates. Pending: repeat the
  test on the 177 footprints with 10.0.10 and with a KiCad 11 that has the change and, if it comes out clean, stop
  listing `library_mismatch_risk` from those versions on.
- **F17**: kipy's `orientation` setter (0.9.2 and 0.9.3) rebuilds the footprint items without the 3D models, even when
  the angle does not change. Fixed in kipy's main branch, not in the 0.9.3 release. `apply` only sets the rotation
  when it changes, puts the models back if they are missing, and counts them afterwards (`lost_models`, `ok: false`).
- **F27**: the same setter rotates each point in floating point and truncates (`int(y·sin + x·cos)`, with cos 90° =
  6e-17): some points end 1 nm short, and KiCad's DRC reports `lib_footprint_mismatch`. While kipy rotates, `apply`
  makes multiples of 90° exact with integers, as KiCad does, and compares every footprint's graphics and pads, seen
  from the footprint, before and after (`changed_footprints`, `ok: false`). At other angles KiCad rounds each point
  to the nearest nm (KiROUND) and kipy 0.9.3 truncates: BY1515's 0603 parts turned 45° and back ended 1 or 2 nm off at
  every point. `apply` rounds as KiCad does (kipy's main branch too); turned and turned back, only 1 nm on the
  silkscreen of the C_0603 is left, from rounding twice. The nm comparison is made only at multiples of 90°.
- **F90**: a footprint converted from another program may close a polygon twice, with its first point again at the end.
  KiCad 10.0.9 drops that point when `apply` updates the footprint, and KiCad 11 when it opens the board. The shape is
  the same, so repeated points no longer count in the comparison. The library still has the point and the DRC may tell
  the two apart, so the part is listed in `library_mismatch_risk`. Tried through the API only with KiCad 11, where
  nothing is left to drop; what 10.0.9 does is pinned by a test that imitates it.
- **F99**: a footprint whose pads are joined on purpose (a net tie, a bridged jumper) has them in `net_tie_pad_groups`.
  The API sends the group as a list of pads, and KiCad writes it back as `"1, 2"`, whatever the library had, in every
  footprint that comes through the API, moved or not. The same pads are joined, but the DRC compares the text. Tried on
  2026-12-28 with a bridged jumper that KiCad's library writes `"1,2"`: 10.0.9 and 11.0.0-rc1 both find `"1, 2"`
  different from it, and nothing else differs after `apply`. The part is listed in `library_mismatch_risk`, only if its
  group is written another way in the file: of the 39 footprints with groups in KiCad 10's libraries, 7 are.
- **F97, the angle of the texts in KiCad 11.0.0-rc1.** Every text of a footprint that comes through the API is saved at the
  angle of its part, although KiCad says, when asked, that it is as it was sent. `PCB_TEXT::Deserialize` sets the angle
  on the board and leaves at 0 the one relative to the footprint, which is new in 11 and the one that is saved. It also
  happens to a footprint sent as it was, so every version of `apply` has it, and nothing sent through the API gets round
  it. Mended in KiCad on 2026-12-15
  ([b29b6329](https://gitlab.com/kicad/code/kicad/-/commit/b29b6329)): with the nightly of 12-17 what is saved is what was
  sent. With that version, `apply` warns and names the references that will be turned a quarter (at 180° they read the
  same). KiCad 10 does not have that angle.

## Model

- **Board**: outline (Edge.Cuts, endpoints closer than 0.01 mm joined as KiCad does), footprints, nets, net classes
  (with their clearances from the `.kicad_pro`), copper zones, keepout areas, vias and tracks.
- **Footprint**: reference, value, library footprint, position, angle, side, courtyard, pads, sheet (from the
  schematic), path (sheet instances and symbol: the same symbol on every copy of a repeated sheet), locked.
- **Pad**: number, net, pin function and type, absolute position, shape (rect, roundrect, oval, chamfered; trapezoid and
  custom as their box), layers.
- **Silkscreen** (F97, `silk.py`), in the footprint's own coordinates: the reference if it can be seen, the other texts, the
  drawings, the openings of the solder mask (the pads with their margin) and the body, from the Fab layer. The board has
  its own texts and drawings too.
- **Drawings with no area, or that cross themselves** (F108), as KiCad prints them: a rectangle of no width is a line, a
  circle of radius 0 is a dot, and a line of width 0 has 0.1 mm. What is filled, with no area and a line of width 0, is
  not printed. Without a fill, an outline is read as a line and not as a ring, as shapely cannot mend a ring that crosses
  itself. A courtyard with no area is as if it were not drawn (F89), and one that crosses itself has the area of its parts.

## Metrics (`measure`)

- Overlaps of courtyard ∪ pads. A through-hole part on the other side takes only its pads (like KiCad's DRC, which
  compares courtyards side by side: F2). Pads of the same net of two parts touching is not an overlap (F11), and KiCad's
  DRC says nothing either when one is on top of the other. That does count (F110): the two parts cannot both be
  soldered. `place` leaves parts that touch where they are, but does not choose such a site (`_clashes_with`, `was`).
- A part without a courtyard (F89, `model.assumed_courtyard`) gets an outline from its pads: their box, turned with the
  part, and a margin. Around a chip it is 0.1 mm, because reference layouts put chips 0.2 to 0.3 mm from each other.
  Around the rest it is 0.25, as in KiCad's footprints. A part with pads on its four sides (a QFP, a QFN) loses the
  corners of the box, where it has nothing. One with fewer does not: that would leave out two corners of the body of a
  SOT-23. It is still a guess, so `measure` says how many parts have no courtyard, marks the overlaps that depend on one
  (`assumed`) and lists them after the others. For a new site, `place` leaves around a chip what KiCad's footprints do:
  0.15 mm up to a 0402, 0.25 above.
- Net ties (F76): KiCad's have no courtyard and nothing is soldered on them, so they are measured by their copper
  (`verify.tie_shapes`). One may lie under a part, or touch a pad of its own nets; on a pad of another net, or with
  another net tie across it, it joins two nets and is an overlap. A pad half on a via of its net is no problem either,
  as there is no solder to lose. For `place`, it takes the 0.25 mm around it of any part without a courtyard, unless a
  "near" between pads needs it closer. A net tie drawn with a courtyard is a part like any other.
- Copper closer than 0.5 mm to the edge; passives with their courtyard inside the board (F9). Connectors overhang on
  purpose (`edge_exempt`). Each problem gives the distance to the edge in mm, or the area outside the board in mm².
- Parts not placed yet (F32): after updating the PCB from the schematic, KiCad leaves the new parts outside the board.
  The two-pad parts lying entirely outside get their own warning and one problem line, so the other problems still
  fit in the list. The "doubtful outline" warning is left for anchors outside, or parts only partly outside.
  The switch node and the loops of a converter are not measured while its IC is outside (F95): on a private board the
  longest switch node after `place`, 43 mm, was of one of those, and hid the others. `verify.off_board` says what is
  not placed yet.
- Pads on vias or tracks of other nets, at the net-class clearance (F3, F25). A part's own routing does not count:
  what leaves its pads along tracks of its net up to the first branch or another part's pad, with the vias on the way.
  Nor does, for any part, the routing that a proposal leaves without use (F104, see "The tracks left behind").
- Parts in keepout areas drawn in KiCad (F18): `footprints` forbids the courtyard on its side, `pads` the copper.
- Decoupling: each capacitor's pin, the local route from the pin to the capacitor, whether the capacitor's own pad
  blocks it, and the other candidate if its pin is in doubt (F91). IC power pins without a capacitor within 6 mm.
- Constraints and by how much they are missed; isolation barriers.
- Reference texts over pads, over other silkscreen or cut by the edge of the board (F97, `silk_clashes`; not in the
  score). They are told as KiCad's DRC does: of its 114 pairs on the two boards placed from scratch, 111 are found, and 7
  more that miss the text by less than 0.12 mm. A text is measured by the ink of its characters, as a box. The box KiCad
  gives leaves 0.3 mm above and below that are not there, and with it two chips 0.8 mm apart have no room for a text that
  fits. The parts not placed yet (F32) do not count. In `place` and `orient`, the summary gives them as `apply` will leave
  them. Between two of these texts the gap has to be the silkscreen clearance of the board, as with the rest; until F109
  each of the two asked for it, and together they asked for twice as much.
- References outside the board, or in a hole of it (F106, `silk.outside`, `silk_off_board`; not in the score): the whole
  box of the text is off it, and the part is not. They are not printed, and KiCad's DRC tells only those near the edge.
- Parts with no mark of pin 1 (F106, `pin1.unmarked`, `no_pin1_mark`; not in the score). Only those that also fit on
  their pads turned 90, 180 or 270°: nine in ten of the pads fall on another one. The mark is what of the printed
  drawing is no longer there when it is turned with the part, whatever its shape: a dot, a triangle, a corner left open,
  a longer line. So no list of shapes is needed, and none of the IC footprints of KiCad's library (`Package_*`) is told
  by mistake.
  - It has to measure 0.23 mm. A dot of 0.25 can be told apart and one of 0.2 cannot, by the designer's judgement, and a
    circle read as straight pieces measures a little less than it is. Pieces closer than that count as one.
  - What the solder mask leaves open and the lines thinner than 0.1 mm are not printed, so they do not count.
  - The number or the name of a pad written next to it is a mark too, and so is a first pad of another shape in a
    through-hole part. So is what is drawn on the board itself, if the whole of it is within 1 mm of the pads.
  - Connectors, switches, jumpers, filters, resistor arrays and passives are left out, as they go in one way or either
    will do.
  - On 64 boards, with 7649 parts, 10 references are outside and 40 parts have no mark. Measuring takes 2% longer.
- The silkscreen has one line of each kind in the list of problems, and the limit of 40 never cuts them (F106). They go
  last, and on a board half done, the one that needs them the most, they were the ones left out.
- Tracks that cross as they leave an IC (F44, `fanout_crossings`; not in the score). A track goes from a pin to each
  part of at most 4 pads on its net within 6 mm (not to the capacitor another pin owns). The side of a pin is where
  the long axis of its pad points; a square pad (the corner pins of a QFN are custom pads, read as their square
  anchor) is on the side whose outermost pads it is at. Two tracks of pins up to 90° apart round the IC (so round a
  corner too) cross when, if one of them goes on past its part (a rail to its source, an RF line through its series
  inductor), their targets round the IC are not in the order of their pins; when both end at their parts, when
  their straight stretches cross. A target beyond another one is reached going round it, and the local routing already
  measures that detour. An approximation: no obstacles, one layer. On the designer's finished boards it finds 0 to 22
  per board, out of 8 to 170 short tracks: tracks that go round a part, or through a via. A ferrite of a supply filter
  of the IC between two pins of it, on nets of its own (only the IC and two-pad parts on them: from the output of its
  DC/DC to the input it filters, often on the other side of the IC, F50), has one track that goes round the IC
  wherever the ferrite is: the longer one leaves by a via, a supply on an inner layer, and crosses nothing, near or
  far. Counted within 6 mm and not beyond, on a private board the placer moved two such ferrites just out of it;
  counted round the IC on one layer, past every part of the pins between, it was 10 of the radio's 15 crossings, and
  the placer moved a decoupling capacitor from 0.95 to 2.2 mm of its pin to dodge it. Now the radio keeps only the 5
  that its reference layout has too. Not from a rail with other ICs on it: from a microcontroller's VDD pins to the
  ferrite of its VDDA, the rail reaches it anywhere. Pull-ups, LEDs and inductors between two pins are not ferrites.
- Tracks that do not fit in the pass they go through (F59, `passes`; `tight_passes` counts them, not in the score). The
  local routing measures each track alone, and two that need the same gap both had a route. The way of each track
  leaving an IC (those of F44) is found on the local routing's grid, with everything in place. Between two pads with
  several nets going through and nothing else in between, as many tracks fit as 0.15 mm ones with 0.15 mm on each side
  do; the others have to go another way, and those that lose least are the ones told, each with its detour with that
  pass closed (none: there is no other way). A detour under 0.5 mm is not told. On the designer's finished boards it
  finds none on seven, and one on each of the other two; on one of these, the routed board does take one of the two
  tracks to an inner layer.
- The short tracks that do not all fit on F.Cu (F62, `left_out`; `tracks_left_out` counts them, not in the score): those
  that need a via or another layer once the others are there. The short tracks are those up to 6 mm between pads: of
  each signal (its shortest tree), of the nets with one IC on them, from each decoupling capacitor to its pin, and those
  a `near` joins. `joint.py` lays them together on a grid of 0.025 mm, with the clearance of each net's class and a
  track of 0.15 mm (or the board's, if it is narrower, or the narrowest the board allows, if it is wider): the shortest
  first; one that finds no way, or only one over 3 mm longer than it would have alone, lifts one that is in it, or all
  of them, up to twice. Each is told with the way it would have alone (none, if not even so) and the tracks laid there.
  It is not a router for the board, but what it lays keeps the rules: the 1139 short tracks that run whole on F.Cu in
  eight boards already routed are all laid, but for two that go round by 8 and 9 mm on the board too.
- The pads that are shut in (F65, in `left_out`; `pads_shut_in` counts them, not in the score). A short track that does
  not fit on F.Cu needs a via at each end, and a via needs room too. A pad with room for neither cannot be routed with
  the parts where they are. For each track left out, `joint.py` looks for a place for the via of each end: up to 3 mm
  of track from the pad, clear of the pads on both sides of the board, of the keepouts for vias and of the tracks laid.
  Those may go another way to make room, but none is left out for it. The via is one of 0.45 mm, the smallest that any
  fab makes at no extra cost, or the size in the board's setup if that is smaller. Through-hole pads need none. On 28
  boards already routed it finds no pad shut in. On copies of a private board with parts moved at random it found 79,
  and trying every place for the via, one by one, found room for only two of them.
- The other pads that are shut in (F68, `shut_in`; `pads_shut_in` counts them too). The check above starts from the
  short tracks. A pin whose net goes across the board has none, and nobody looked at it: on a private board with its
  placement finished, the track of a crystal went past the next pin and left it no way out. Now, with the short tracks
  laid, each pad that has to go farther needs one of three things: a place for a via, up to 3 mm of track away; a track
  that gets 2.5 mm from it on the front; or another pad of its net that has one of the two. The short tracks may move
  aside for it. Not told: the ground, left to the pour; pads that their own part shuts in, such as the inner balls of a
  fine BGA; and parts still in a pile or off the board. On the same 28 routed boards it tells none. On copies of a
  private board with parts moved at random it told 21, and trying every place for the via found room for one of them.
  It takes one more second on a board of 200 parts.
- The series parts of a differential pair that are not side by side (F64, `pairs`; `pairs_apart` counts them, not in
  the score): a resistor, a capacitor or a ferrite on each line, of the same value, footprint and side. The pairs are
  known by the names of their nets, as in KiCad (`_P` and `_N`, `+` and `-`), and by DP with DM. The nets on the other
  side of the two parts have to be a pair too, or go on to the same part. Side by side is parallel, the same way round,
  level to 0.1 mm and with at most 1.5 mm between courtyards. In KiCad's demo boards there are 71 such pairs, and all of
  them are side by side. So are the 11 that their designers placed on BY1515, on 4ch-RF-FE and on four private boards.
  They are all level to 0.02 mm, with up to 1.1 mm between courtyards.
- The switch node of each converter (F47, `switch`; `switch_node_mm` is the largest, not in the score): the gap
  between the copper of the switch pin and the pad of its inductor. A switch node joins an IC pin (not `power_in`, not
  a connector) with a power inductor (0.2 µH or more, or a value that does not parse unless it is at a radio's pin: F96;
  and not an RF choke), and has no
  capacitor to ground: the output side has its capacitors, and an LC filter on a supply has them on both sides. The
  pin may be `power_out` in the symbol (DX_OUT of a GNSS chip, DCC of a radio SoC): those nets were taken for
  supplies. On the designer's finished boards the switch pad is 0.7 to 4 mm from its pin.
- The loops of each converter (F49, `loops`; `loop_mm` is the largest input one, not in the score): the gap from the
  ground pad of its input capacitor, and of its output one (the nearest to the input pin and to the inductor's output),
  to the IC's ground pad nearest its switch pin (PVSS, PGND). The input loop carries the switched current; the
  datasheets put that capacitor's ground right at the converter's ground pad. Two converters on one input pin get one
  capacitor each.
- The protections against discharges and surges (F79, `protections`; `protections_far` counts those told, not in the
  score): the gap from each one to where its line comes in, a connector, a button or the fuse behind the connector. One
  farther than 10 mm is told. One with several lines (USBLC6, RClamp…) counts by the farthest of them, as each is
  protected on its own; its supply pin, only if no other line comes in (F98). `after` is the IC or transistor on the line
  that is nearer than the protection, by more than 1 mm, to where the line comes in: the discharge meets it first. It is
  told if the protection is not already told as far (`protections_after`).
- HPWL by net class (signal, power), and a weighted score.

## Orientation (`orient`)

What first looked right ("power pad as close as possible, in a straight line, to the pin") chose for C8 of BY1515 a
rotation that blocked the +3V3_TC rail with its own ground pad. The user saw it at a glance; the rule did not.

- **What counts is the local route, not the straight-line distance**: a short wavefront route (numpy, 0.05 mm grid,
  ~25 ms per rotation) from the pin to the capacitor's power pad and from there to the next pad of the rail, and
  whether the part itself blocks the way.
- **On a routed board, the tracks have the last word** (F70): if the pads are already joined by a track no more than
  0.2 mm longer than the straight line, the part does not block that way. Where the track goes round the part's other
  pad, it does: that is what the warning is for (C8 of BY1515: 3.3 mm of track for 2.5). On the author's routed boards
  the tracks that go round are at least 0.35 mm longer; the one that goes straight, 0.02. A track counts only while
  both pads are where they were when the board was read: the tracks of a part that moves are laid again.
- **Whether a part is in its own way depends on the board's rules** (F71). The straight way has to pass the part's other
  pad with the clearance of their net classes and half of the track. Before, it was always 0.2 mm of each, which is
  KiCad's default. On the supply of a decoupling capacitor the track is as wide as its class says; anything else, such as
  a feedback resistor, gets by with the width of the Default class: with the 0.4 mm of its supply's class, one ended up
  2.6 mm from its pin instead of 0.7. Checked against 1510 short tracks laid straight on 17 routed boards: 9 of them were
  told as blocked, and now 3 are. On two more boards, a capacitor whose supply track goes round, 0.7 and 1.4 mm longer, is
  now seen. Where there is no way on the front, or the target is over 8 mm away, nothing is blocked: parts not placed yet,
  beside the board, were.
- **The capacitor goes on the path of the supply** (rail → capacitor pad → pin tip): the deviation from that line is
  measured too.
- **The ground pad does not look for a via or a ground pin**: the ground pour collects it and stitching vias are added
  at the end, where the pour does not reach. It only has to not block other nets and let the pour reach it. Except
  that of a converter's capacitor (F49): it closes the converter's loop, so it pulls to the converter's ground pad
  (weight 1.5 for the input capacitor, like its pin; 2 for the output one, placed after its inductor: with 1, the
  nPM1300's ended 3.4 mm from PVSS1), and its own pad in the way costs, without counting as blocked.
- **Rail** (F12): with a zone of its net, none (it comes through the plane). Otherwise the source (power output,
  regulator, a connector that is not a test point, a capacitor of a regulator pin) or the chain with another capacitor
  of the same pin. A module or a microcontroller with a regulator inside does not feed the net it takes its own power
  from (F70). The capacitors of its other pins still pull, since without a plane the track goes from one to the next, but
  a capacitor is not blocked on its way to them. Never pull-ups, dividers, series resistors, diodes, test points or another
  IC's pins (F7).
- Fine pitch (F7): the local route inflates each pad at most half the gap to its neighbour on the same footprint (at
  least 0.15 mm).
- Feedback pins (F8: FB/VFB/ADJ/SENSE, or a net named *FB*), reset pins (F22: NRST, RESET, RST, MCLR, CHIP_PU, on the
  IC that receives it) and transistor control pins (F24: G/GATE/B/BASE, for a resistor to ground, supply or source)
  are targets with extra weight, like a decoupling pin. So is a converter's switch pin, for the switch pad of its
  inductor (F47), the pin a supply ferrite filters, for its pad on that side (F51), and the pin that each part of F75
  belongs at (see Placement).
- Vision (the assistant looking at the render) is only a second opinion for doubtful cases: it missed C8 too.
- **The rotations follow the part served** (`orient.rotations`). An RF chip is sometimes turned 45° so that its RF pin
  faces the antenna, and its capacitors then go along its sides, at 45° too. Each passive tries the four quarter turns
  of the part it serves: the IC of its decoupling pin; otherwise the part of its FB or control pin, or the parts on its
  signal nets; only with power and ground nets, the parts on those. A power net reaches every IC: next to a signal
  net it does not count, or a pull-up next to an upright microcontroller would get diagonal rotations because the RF
  chip is on +3V3 too. `orient` also tries the quarter turns of the part's own rotation. On a board where every part
  is at 0, 90, 180 or 270°, these are the usual four rotations, and nothing changes: the 9 comparison boards come out
  identical, in the same time.
- **RF series parts lie along their line** (M6, `orient.along`). A capacitor below 1 nF or an inductor below 1 µH,
  with neither pad on a supply or ground, that joins one pin on each side is part of an RF line. Shunts to ground or
  to a supply, such as a bias-tee choke, do not count. It only tries the two rotations along the line between those
  pins: on the axis if the line is within 20° of it, otherwise on the diagonal. If it does not fit, it tries the
  usual ones. `orient` lays it on its line even when that gains no route length. On 4ch-RF-FE the designer laid 56 of
  the 64 series capacitors on the line rounded to 45°. The other 8, on lines at 112°, are at 135° like their mirror
  pair at 67°. The 20° threshold explains all 64 (the lines at 16° stay on the axis), but it is fitted to that one
  designer. The tool now gives all 64 the designer's rotation, and `orient` proposes no change to them.
- Measured by turning whole boards 45° and placing all their passives again, which should come out as well as upright.
  PRUEBA_INA upright scores 42.3. Turned, it scored 628.4 with only the 90° steps (2 parts without a site, mean
  decoupling route 0.94 → 2.39 mm, signal length +53 %), and now 43.6 (route 0.96 mm, signal +3 %). BY1515: 59.1
  upright, 60.9 turned. Placing takes about 1.4 times longer on a board turned entirely, outline included (from
  scratch, BY1515: 22 → 30 s; PRUEBA_INA: 32 → 45 s); a board with one turned chip pays only around it.

## Placement (`place`)

Places the 2-pad passives (R, C, L, D, LED, F, FB…) around the fixed anchors.

**Anchors not placed yet** (F95, [waiting.py](src/kicad_placement/waiting.py)). One that lies entirely outside the board
is left out of the placement, as if it did not exist. A part goes on the board only if something on it needs it. The rest
wait where they are, inside or outside, and the report says for what ("U6 is not placed yet").
- What a part goes to is what the placer would bind it to: a `decoupling` rule, the pin of a switch node, a feedback
  node or a gate, or the pins it may decouple. If nothing binds it, its neighbours count: those on its signal nets, and
  on the net with the fewest parts. With one of them on the board, or a `near` rule to something on it, it enters.
- The small capacitors of a supply are all alike. Those already on the board take its pins first. One still outside
  enters only for a pin that is left; if there is none, it is for the IC to come.
- A connector outside does not hold a part that also goes with others on the board.
- It is not done if more than three quarters of the anchors are outside: then the outline may not be the board's (F5).
  The passives do not count for that, as all of them are outside after the first update from the schematic.
- `conservative` does not need it: what is outside looks for a site only next to where it is, and stays.

1. **Order**: the chokes of RF stages first (M5); then the input capacitor of each converter (and, if its inductor
   joins two switch pins, the capacitors of the outputs next to them: F52), then the inductors of their switch nodes
   (F47), then their output capacitors (F49; against the IC's output pin if the inductor goes back to it: F55); then
   parts tied to an anchor by a rule, strictest tolerance first (each
   leaving room for the capacitors it would take a site from: F53); then decoupling,
   smallest value first; then the rest, each time the one with most connections to what is already placed. A
   capacitor that a `decoupling` rule ties to a pin of a part placed in the same run (the output of a filter resistor
   or an inductor) waits for that part. If the part finds no site, the capacitor has none either, and says why (F35).
   **Switch node** (F47): the switch pad of a converter's inductor pulls to its pin like a feedback resistor (weight
   3). Placed among the other parts, after the decoupling, the inductor of a GNSS chip's DC/DC on a private board found
   the front of its pin taken by the capacitors of the next pins: its switch pad went 3.9 mm away, and 1.2 mm with a
   `near` of 1 mm. Going first, a buck's inductor took the room of its input capacitors instead, which went 8 and
   14 mm away: the input capacitor closes the hot loop, so it is bound to the converter's input pin and goes before
   the inductor. The input is the `power_in` pin of the IC nearest the switch pin, off the inductor's nets (VIN of a
   buck, PVDD of a PMIC, VDD of a SoC's DC/DC, VBAT of a radio): so it is on all 13 converters of the six boards
   with one. One capacitor per input pin without one, bulk if there is one (it supplies the switching current), from the
   converter's sheet first, the smallest. The input is often a rail with many more capacitors: with all of them first,
   on a private board the parts tied by a rule to the pins of the microcontroller on it lost their sites (2 more
   `near` broken), and the 100 nF of the input net may be another pin's (a GNSS chip's VCC). While it is placed, the
   capacitor leaves free the site the inductor would take at its switch pin, if it still fits within its radius so;
   if not, the capacitor wins. On a private board it took that site by a fraction of a mm, and the switch pad went
   7 mm from its pin (4.5 before F47); now 3.95 mm, as the designer did. The placer works with
   what is already placed, where the output capacitors may be missing and the output would look like a second switch
   node (it reaches the enable pin of an LDO): which pads are on one is decided on the whole board first
   (`verify.mark_switch`).
   **Converter loops** (F49). The nPM1300 has two bucks on one input pin (PVDD), each with its ground pad (PVSS1 next
   to SW1, PVSS2 next to SW2). Its reference layout gives each buck its own input capacitor, in a column against pins
   2–6 with its ground at its own PVSS, the inductors outside (SW tracks of ~2.5–3 mm, under the capacitors), and the
   output capacitor at its inductor, its ground towards the same PVSS. With one input capacitor per pin, the second
   buck's loop closed through the plane, and the design notes needed seven rules to get the rest. Now each converter
   knows its ground pad (the IC's ground pin nearest its switch pin, on the rim: the exposed pad under a QFN is reached
   through vias, and with it as the target a GNSS chip's input capacitor pushed the next pin's 1 mm further; without a
   ground pin on the rim, no loop) and takes one input capacitor, bound to that pad (the one a `near` ties to it, if
   any; then the one the schematic draws at the converter); a capacitor that does not move serves the converter whose
   ground pad it has nearest. Its ground pad pulls to that pad (see Orientation), it may sit over the exits of its IC's
   pins, like the output capacitor (the datasheet puts the loops first, and those pins leave by a via: with the exits
   of the switch pins, 9 mm of cost kept it from the column; with those of two GPIOs below PVSS2, the second one stayed
   behind the first, its ground 2.25 mm from PVSS2 instead of 0.75, and the exit of VOUT2's sense pin left the output
   one of buck 1 1.55 mm from its inductor, the notes asking ≤ 2 and ≤ 1), and it takes the inductor's site when it
   gains more than 1 mm of cost so (F47's reservation, a fraction of a mm on a private board, still holds). The output
   capacitor (bulk, on the inductor's output, and one the placer would send to that pad anyway, the one the schematic
   draws there first: the smallest bulk on a buck's output was a microcontroller's) goes right after its inductor, at
   its output pad; last, the room was taken and its ground ended 4.5 mm from PVSS1. If it does not fit there, it waits
   for its reserve site behind the rest: first, it took an input capacitor's. Of the seven converters on the comparison
   boards, six closed their input loop from 2.5–4 mm to 0.55–2.9 mm (the designers', where measured: 0.94 to 4.7 mm)
   and the seventh stays at 3.2 mm; one buck's switch node went from 2.1 to 4 mm, its input capacitor having taken the
   inductor's site (its loop, 3.25 → 1.07 mm); two output capacitors went from 2.7 mm of their converter's ground to
   0.6–0.8 mm. Four boards stay identical; no score gets worse by more than 1 point.
   **The output of a converter** (F86). Which net is one is told by the inductor, not by names: it is the net on the
   pad away from the switch node, as marked on the whole board (`mark_switch`). Before, a net counted as a supply by
   its name or by a power pin on it. Two bucks of a private board have outputs called U3_VOUT and U4_VOUT, on to the
   rail through a 0 Ω: their 22 µF were placed last, as plain parts, their ground 7.8 and 13.2 mm from the
   converter's. Now 4.1 and 3.7 (the designer: 6.2 and 9.5), and the score is the same. Only bulk capacitors: a 100 nF
   there has no pin to serve. The other way round, a switch node may look like a supply, because the symbol draws SW as
   `power_out` or the net is called 5V_SW. Then the converter was not seen, and its bulk capacitors went to the load.
   On nine such converters of finished boards, eight have them about 1 mm from the inductor. Two exceptions. If the
   converter's own IC has a supply pin on the output, the load is inside and the capacitors go at that pin (F55): on a
   small board with a microcontroller of that kind, the inductor's side left six more parts without room. And a ferrite
   bead with L as its reference (a BLM21…) is no converter's inductor.
   **Single-inductor converters** (F52). The SIMO converter of a LoRa radio (LR20xx) has its inductor from LXA to LXB,
   two switch pins, with its outputs VDCC and VPAX next to them. Its notes ask for the loop LXA → GND_DCC → VBAT as
   small as possible, the inductor at least 1.5 mm from the chip and LXA/LXB on an inner layer; the reference layout
   puts the output capacitors against the pins and the inductor 4 mm out. Placed before them (F47), the inductor took
   the front of VPAX on a private board, and its 1 µF went 2.9 mm away. Such an inductor goes outside its converter's
   capacitors: the input capacitor does not leave it its site (with that reservation the outputs took the site
   instead, and the input loop went from 0.5 to 1.7 mm), and each `power_out` pin within 1.5 mm of a switch pin
   (OUTPUT_REACH; not a tap, F49) gets one capacitor before the inductor: the one bound to it, or else one that would
   go to it, small before bulk, from the converter's sheet first. On the private board the 1 µF went to 1.65 mm of
   its pin (the designer: 1.95), the input loop stays at 0.6 mm (theirs: 1.75), and the inductor ends 1.7–1.9 mm from
   its pins.
   **Room for a capacitor** (F53). A part tied by a rule to another one goes before the decoupling. On the same board
   the NTC "glued to the crystal" (a `near` of 1 mm) took the only gap in front of VPAX2, and its 2.2 µF went 2.7 mm
   away; the designer put the NTC on the other side of the crystal and the capacitor at 1.75 mm. Now such a part (not
   a decoupling capacitor) first finds where each pending capacitor bound to a single pin within 6 mm of what the rule
   names would go. If its own best site takes one of those sites, it looks for another, and keeps the first where it
   still meets its rule (if it met it before) and from where its track does not take the site from the capacitor
   either (up to 4 tries; with the NTC's track across the front of the pin, the capacitor went elsewhere anyway). If
   none, it stays where it was. Not for the capacitors of an IC its own rule names: tied to that IC, it has as much
   right to its side (on another board, four pull resistors tied to a microcontroller's pins went off them, with 12
   more crossings, and the capacitors they left room for went farther anyway, taken by the ones placed before them).
   On the private board the 2.2 µF goes to 1.75 mm and the NTC above the crystal, 0.8 mm from it.
   **A SoC's DC/DC** (F55). The DC/DC of a radio SoC (nRF54L) goes from DCC through its inductor back to DECD, an
   output pin of its own; the ground pin is VSS, next to DECD, on the far side of DCC. Nordic's reference has the input
   capacitor against VDD, the inductor 1.29 mm from DCC, and the output capacitor against DECD and VSS with the
   inductor right behind it. With its ground bound to the converter's ground pad (F49), VSS, the input capacitor lay
   across the front of DCC and the inductor went 1.75 mm from it; bound to the inductor's pad, the output capacitor
   went 2.1 mm from DECD. For an inductor that goes from a switch pin back to a `power_out` pin of its IC (not a tap),
   the input capacitor now keeps F47's reservation but has no ground loop, and the output capacitor is bound to that
   pin, its ground pad to the converter's. With the outputs first, as F52, the inductor went 1.76 mm away and another
   capacitor of the SoC lost its site. On a private board the inductor goes 0.68 mm from DCC and the output capacitor
   0.66 mm from DECD and 0.84 mm from VSS.
   **The small capacitor of a converter's input** (F72). An input pin often has a bulk capacitor and a 100 nF. The bulk
   one goes first (F47), so it can take the site at the pin and leave the 100 nF behind it. On finished boards it is the
   other way round: the small one is nearer at 10 of 11 converter input pins, and at 53 of 76 supply pins with two
   values (some are versions of the same board). When the bulk one ends up nearer, the two are placed again: up to 16
   sites of the small one, each with the best site left for the bulk one, and the cheapest pair that blocks neither. The
   bulk one closes the converter's loop, so it has to stay right behind, at most 1.25 mm farther from the pin, and the
   pair may not cost more than what was there. The first version had neither limit: on one private board the bulk
   capacitor of a buck went from 0.9 to 3.9 mm from its pin, and on another the ground of the input loop from 0.55 to
   1.02 mm. With a "near" rule on either of the two, nothing is done: the rule already says how near. On two private
   boards the 100 nF went from 1.9 to 0.9 mm (a radio SoC's DC/DC) and from 2.2 to 0.8 mm (a buck).
   In a SoC's DC/DC this step takes both to the pin alone, without the pull of the converter's ground pad (F55). Taking
   that pull away everywhere made the rest of the search find worse places on the same board, so the other steps keep it.
   **Parts that belong at a pin** (F75, `verify.mark_homes`). For track length, any point of a line costs the same, so
   a part between two others went anywhere along it. Placed again from scratch, on a private board the 33 Ω in series
   with four clocks went 6, 11, 15 and 59 mm from the pins that drive them (the designer: 1.4 to 3.4), and on another
   the capacitor that filters an ADC input 24 mm from its pin (1.0). Comparing the tool with the designers part by
   part, in most kinds of part it was as near the IC as they were, or nearer. These were the exceptions, and now their
   pad pulls to its pin like a feedback resistor's (weight 3):
   - a resistor of up to 120 Ω in series with a line, at the only pin that drives it, by the types of the pins (output
     or tri-state on one side, none on the other). It ends the line at its source; a 0 Ω one is the place left for it
     (F80: at first, only from 10 Ω up). Between two bidirectional pins there is no telling which end drives, and it is
     placed as before. A bidirectional pin and a connector: F83, below;
   - a resistor in series with the gate or base of a transistor, at that pin (F24 is the one from the gate to ground);
   - a capacitor between two pins of one IC, at both: the bootstrap one of a buck, the filter of a differential input;
   - a capacitor to ground on the net of a single IC pin that reads it or hangs from it: the RC filter of an ADC input,
     a soft-start or a reference pin. Not if the net also has a connector, a transistor, a crystal, an inductor (but
     the one that filters the supply of that pin: F96) or a capacitor in series, as it may be theirs.

   Which part goes at which pin is decided once, on the whole board. The rules rule: with a `near` to something else, or
   a `decoupling` rule, the part is placed as before; and with one that puts it at a pin already (F80, below). A
   differential pair (F64) goes, as one part, where its two resistors would. On the 9 comparison boards no rule is
   broken nor any capacitor blocked that was not before, and no score changes by more than 1 %. The four resistors go
   1.7 to 2.8 mm from their pins, the ADC's capacitor 0.9, and the 100 nF across the thermocouple inputs of BY1515 go
   from 4.9 to 0.7 (the designer: 0.7). The price is on one buck: its bootstrap capacitor went from 5.1 to 2.7 mm, and
   four more pairs of its tracks cross, three of which cross in the designer's placement too. With half that weight for
   the capacitors it stayed at 5.1 mm, and a filter capacitor went from 1 to 9 mm.

   **Weak nodes** (F77, `verify._reader`). A net held only by resistors of 1 kΩ or more, with one IC pin that reads it:
   the divider of an ADC input, the pull-down and the series resistor of a boot pin, the inverting input of an op amp.
   Noise gets into it easily, so it has to be short, and the long track goes on the other side of the resistors, that
   is a supply or driven by something. By track length both sides cost the same, and on a private board the two
   resistors of a boot pin went 32 and 34 mm from it, at the connector (the designer: 1.2 and 2.3). Now each of them
   pulls to the pin that reads the node, with the same weight as the parts above. It needs two such resistors or more
   and a single reading pin, not an output. Capacitors to ground, diodes and test points on the net do not count. With
   anything else on it (a connector, a transistor, a switch, a smaller resistor, a capacitor in series) it is placed as
   before. A regulator's feedback pin already had its criterion (F8).

   That is 50 resistors on 6 of the 9 comparison boards. The track of the node goes from 32.9 to 6.8 mm on one boot pin,
   from 22.1 to 9.5 and from 33.5 to 4.3 on two others, and from 20.8 to 8.8 on the input that detects the USB supply.
   Of the 18 nodes on five of those boards, 13 are shorter, one is the same and four are longer, by 0.1 to 3.2 mm:
   where several nodes go to neighbouring pins, there is not room for all of them next to the IC.
   On the sixth board, the most crowded one, its seven nodes go from 59.6 to 47.4 mm in all. Two resistors that a rule
   puts at 2.0 mm at most from their pins ended at 2.24 and 2.88 because of it, until F78. In `conservative` that board
   stays as it was.
   **Protections at the connector** (F79, `verify._entry`). An ESD or TVS diode works only if it is the first thing the
   line finds when it comes in to the board. By track length any point of the line costs the same, and nothing looked at
   it: on a private board, without the five rules that tied them, the diodes of two USB connectors went 54 to 76 mm from
   them, and one of an SMA input, without a rule, 50 mm (the designer: 0.9 to 3.7). `measure` said nothing either. Now
   the pad of the line pulls to the nearest pad of its connector, with the weight of F75.
   - Only the name tells such a diode from a clamp or a freewheeling one, that go elsewhere: ESD, TVS, SMBJ, SMAJ, P6KE,
     RClamp, USBLC… in the value, in the name of the footprint or in the field with the part number (F98, below).
   - Behind a fuse, a ferrite or a resistor below 1 Ω that is fitted, it goes at that part: they let a discharge through
     as it comes. With a button on the line, at the button: that is what someone touches.
   - With several connectors on the line, it goes at the one that takes a cable from outside, by the name of its
     footprint (USB, HDMI, RJ45, SMA, a jack, a terminal block…), if there is only one (F98). If not, there is no telling
     which one it protects, and it is placed as before. The same for one in a matching network (M9), that is placed with
     it. The rules rule, as in F75.

   Of 64 boards looked at (private ones and KiCad's demos), 19 have such a part on a line with a single entry. On 12 of
   them all are within 5 mm of it: on one demo board, 14 of 16 at 0.4 mm. Those farther than 10 mm are nearly all on
   boards that were never finished, or at a connector between two boards.

   Without its rules, the seven diodes of that board end 0.3 to 3.5 mm from their connectors, and the surge one of
   another, 0.5 mm instead of 6.7. Everything else `measure` counts stays the same on both, and the boards without such
   parts do not change. `conservative` moves two parts, both closer: one from 8.5 to 4.4 mm of its fuse, turned to face
   it, and another from 2.3 to 0.6.
   **Which parts are protections** (F98, `verify._PROTECTION`). The list of F79 had 61 % of the 34,079 parts that JLCPCB
   sells as TVS or ESD protections (77 % by the units in stock), and 233 of the 351 in KiCad's symbol libraries. It also
   took 755 other parts for one: RS-232 drivers whose reel ends in "ESD+T", Zeners called SMBJ5xxx. With the families of
   the catalogues it has 86 % (95 %) and 300, and 242 others, most of them Zeners, filters and surge arresters.
   - What is left out is of small makers, or its name could be any other part's. KiCad's 51 are mostly transient
     blocking units (TBU), PolyZen and overvoltage switches, that go in series with the line.
   - A value may say only what the diode stands ("5V"). The part number is read then, from the field that has it (MPN,
     Manufacturer Part Number…; not a shop's code), and the description of the symbol, but only a diode's: the ones of
     many ICs boast of their own protection.
   - Guessing it from the connections alone (a diode from a line of a connector to ground) was left out: with these
     names, no protection of the 64 boards needs it, and the clamps, and the reverse diodes at the inputs of one
     board, would be taken for one.

   On the 64 boards, the 188 it knew are all still there, with six more: the three of an HDMI connector, two that said
   only "5V" and one of a small maker.
   **Which parts are connectors** (F100, `verify.is_connector`). There were two answers: by the reference (J, CN) for the
   whole tool, and by the reference (USB, CON and P too) or the library for the protections. So a power jack called DC1
   had its TVS neither measured nor taken to it, and a USB1 was an IC for the rest, with its supply pins to decouple and
   its tracks to fan out. Now there is one, that also reads the name of the footprint, those of KiCad's libraries and of
   EasyEDA: it has 7,880 of the 8,016 footprints of KiCad's connector libraries, and one of the other 7,458 (a test
   socket).
   - R, C, L, D and Q are never one by name, nor U by its library: in a project called "usb-connector-board" all of its
     parts would be.
   - `USB` alone does not count: a USBLC6 is a protection.

   Six of the 64 boards change. On two, nine pins of a USB1 and a USB701 are no longer told as without a capacitor; on
   three, the crossings at an FPC and at a card socket do not count, as they did not at any J; and on a demo board the
   TVS of DC1 is measured, 9.6 mm from it. Placed again, it ends at 5.2 (8.2 before, from scratch), and the five
   capacitors that went to the supply of a socket called IO1 no longer do: the designer has them more than 32 mm away.
   On the demo with USB701, the second output capacitor of its power switch goes from 4.7 to 1.1 mm of the pin, where the
   designer has it; but from scratch its input one, 0.6 mm from its pin before, is left without room there and goes to
   6.6.
   **The resistor that sets a pin** (F80, `verify._setter`). A current limit, a bias current or a frequency is set by one
   resistor from a pin to ground, and the datasheets ask for it at the pin. Its ground pad finds ground anywhere, so it
   went where there was room: 10 mm from the pin on a private board (the designer: 2.5). Alone on the net of a single IC
   pin, with or without a capacitor to ground, it now goes at that pin like the parts of F75. Of 36 such resistors on 13
   boards, told by the name of the pin (ILIM, ISET, IREF, RT…), 35 are within 3 mm.
   - Not a pull-up, that does the same anywhere. With them in too, on one of the six boards tried the input loop of a
     converter went from 2.9 to 4.6 mm, and on another one more track was left out.
   - Not one without a value: a thermistor goes where it measures.

   With it came two corrections to F75:
   - A series resistor below 10 Ω was left out, as if it were a jumper. On the boards looked at they are at the pin that
     drives the line too: 10 of 11 of 0 Ω within 5 mm, and 130 of 130 of 4.7 Ω, all on one board, within 3. On a private
     board, the two of 0 Ω on the receive lines of an Ethernet PHY go from 17.5 and 11.6 mm to 5.2 and 2.5 (the designer:
     2.8 and 4.7).
   - Values with the name of a library were misread: "R0402_10K_1%" as 0.04 Ω and "R_10k_0402" as nothing. It happened to
     1,088 resistors on four of KiCad's demos. On one of them all 591 passed for filters of a supply (F56), and none of
     the 135 in series with their driver was seen.

   A `near` of 2 mm or less to a pin, by its number, leaves the part at it already, and then nothing else pulls. With the
   pull on top of the rule, a 0 Ω in a crowded row took the room of its neighbours, and a capacitor five pins away was
   left without a route again (F61).
   **The resistor of an RC filter** (F82, `verify._filter_of`). F75 puts the capacitor of a filter at the pin that reads
   it, but its resistor was still placed by track length, anywhere along the line. On a private board, the resistors of
   three of the four filters of an ADC went 5, 19 and 20 mm from their capacitors (the designer: 1.9, 1.1 and 4.9). On
   PRUEBA_INA, one of its three went 14 mm away (1.6). The two work as one part, so now the resistor's pad pulls to its
   capacitor, with the weight of F75. It counts for a resistor of 10 Ω or more that is the only one on a net with a
   capacitor to ground. On its other side it may have a line, or a supply (the delay of a reset pin).
   - Not if a pin drives or feeds that net, nor with an inductor, a transistor, a crystal, a fuse or a capacitor in
     series on it, as the capacitor may be theirs.
   - Not from ground. The 1 MΩ of a connector's shield is in parallel with its capacitor, and can be anywhere. With such
     resistors in too, on the largest board a capacitor that a rule puts within 2 mm of a supply pin of the Ethernet
     chip ended at 7.7 instead of 2.8.
   - Not an LED's. On a supply that is not known as one, it would go to one of the supply's capacitors.

   In 56 such filters on 17 boards, the median distance from the resistor to the capacitor is 1.1 mm, and 42 are within
   3 mm.
   - When it is the turn of the resistor, its capacitor is placed first, and then the resistor. If the resistor waited
     for the turn of the capacitor, a supply pin of a crowded microcontroller was left without its capacitor.
   - The four resistors of that ADC now go 0.7 to 3.4 mm from their capacitors, and those of PRUEBA_INA 0.6 to 0.8. The
     scores of these two boards change by less than 1 %. The price is on PRUEBA_INA: its tracks are 10 mm longer in
     all. The other seven boards do not change.
   - In `conservative` the gain has to come from the track of the net, as for a weak node (F77). On the same nine boards
     it moves nothing new, and leaves one resistor where the designer had it, that moved before.

   Placed from scratch, six of the nine comparison boards come out identical, and two change little: that resistor goes
   from 10.0 to 0.7 mm, and the signal tracks of the other board are 0.2 % longer. The most crowded one gains: 7 tracks
   left out instead of 10, 1 narrow pass instead of 2, and 2 more crossings. In `conservative` only one resistor
   changes, on two boards that share it: its rule asks for 1 mm, it stays at 1.5 as before, and it is turned.
   **The only pin that can drive a line** (F83, `verify._only_driver`). The lines of a microcontroller are bidirectional
   in its symbol, so F75 left out most of the resistors in series between a processor and a connector. On a private
   board seven of them had a `near` each, written by hand. Placed from scratch without those rules, two went 59 mm from
   their pins, and none of the seven complied. Now a resistor of up to 120 Ω goes to the pin if that pin is the only
   bidirectional one on its side and nothing else can drive the line: at the other end there is a connector, or only
   inputs. A 0 Ω one, only with a connector: between two chips it is a link, and designers put it at either end.
   - Not if another pin of a chip on the line is an output or does not say what it is, nor with a transistor or a
     button.
   - It goes before F82: a series resistor may have a small capacitor of the line at its far end.
   - If the resistor has any `near`, the rule rules. The parts with a `near` go before the decoupling. When this pulled
     them to their pins as well, they took the room of the capacitors of the supply pins next to them.

   On 68 boards there are 95 such resistors, on 8 of them: 65 are within 5 mm of the pin and 84 within 10. More than
   half are on one board, vme-wren, and all 50 are within 9.
   - On that private board the seven now comply without their rules (score 1858 → 641; with them, 640 → 641).
   - On a denser one with the same circuit, three without a rule went from 21.5, 18.0 and 5.8 mm to 5.6, 5.3 and 1.4.
     The seven rules are still needed there: without them the score improves (1286 → 855), but none complies, by 0.2 to
     3.7 mm.
   - The price is on a backplane whose designer has four of them by the connectors, 19 to 125 mm from the chip. They now
     go 2 to 6 mm from it (7 to 11 before), and one more short track is left without room.
   - The other six comparison boards do not change.

   **A branch off a line** (F87, `verify._branch`). A strap pin is often a fast line too: the 1 kΩ of a BOOT button
   hangs from a data line of the Ethernet PHY, or from the chip select of a flash memory. By track length the resistor
   can be anywhere between the button and the line. On a private board it went to the button, and left a stub of 49 mm
   on a 50 MHz line (the designer: 4.9). What comes after the resistor may be long, what comes before may not. So a
   resistor that takes a branch off a line between ICs, to where there is none (a button, an LED, a transistor, a
   header, a termination), goes at the IC that receives the line, with the weight of F75.
   - If one output drives the line, that is the farthest IC from it. If none does, the one with an input, or else the
     smallest: a memory and not its processor. Between two alike there is no telling, and it is placed as before.
   - Not on a slow line, with an open output or a capacitor on it: there the stub does not matter.
   - Not in series with a connector (F75, F83), nor one that measures a current (less than 1 Ω).
   - In `conservative` it moves only if the line gets shorter by it: halfway along the line it leaves no stub either.

   Of 68 boards, 7 have such a resistor, 9 in all: the designers put six of them within 5 mm of that pin. The two
   farthest are on old demos of KiCad, on lines that are not fast. Two were the terminations of a DDR4 clock, taken
   before for series resistors of its driver, 28 mm away. On the two comparison boards that have one, it goes from 49 to
   2.5 mm. The other seven do not change, nor does any in `conservative`.

   **The resistor that feeds a Zener** (F103, `verify._zener_of`, `verify._series_of`). A Zener and its resistor work as
   one part, a shunt regulator or the clamp of a line, but nothing said so: each went to the nearest point of its own
   nets. On a private board the clamp hangs from two nets that cross the whole board: its resistor and the diode in
   series with it went over 80 mm from the Zener, between centres (the designer: 7 and 11). Now the resistor's pad pulls
   to the Zener, and what is alone in series with it, a diode or another passive, to the resistor, both with the weight
   of F75. It counts for a resistor of 10 Ω or more that is the only one feeding the only Zener of that net.
   - Not if something else feeds that net: an output, a connector, an inductor, a fuse, or a transistor by other than
     its gate or base. Resistors to ground on it do not matter.
   - A Zener is known by its name, as the protections are (F98): in the value, the footprint, the part number or the
     description, with a pad to ground. The list has 94 % of the 16,190 that JLCPCB sells. An LED with one inside is not
     one, nor is a protection, that goes where its line comes in (F79).
   - The order is the Zener, the resistor, and then what is in series with it. While that part waits, the net between
     the two has nothing placed on it, and that end of the resistor pulled nowhere: beside the Zener, but on the wrong
     side of it, and the diode after it ended 11 mm from the designer's place. Now the resistor looks through the part
     that waits, to the net behind it, as if it were a wire (`place._through`). Only where it pulls changes: the pad
     keeps its own net. With the net behind on the pad itself, on another private board the resistor went 0.04 mm from
     a via of the supply, as if it could touch it.
   - The part in series needs its own pull. Anywhere between the resistor and the supply it takes about as much track:
     on that other board the diode stayed 11 mm from the resistor (cost 8.7, and 9.2 beside the resistor).
   - If the resistor has a `near` to something else, the rule rules, and it does not look through.

   Of 64 boards, three have such a resistor: their designers put it 0.6, 1.6 and 3.1 mm from its Zener, pad to pad, and
   the diode in series, on the two that have one, 1.0 and 2.6 mm from the resistor. On the first private board, the
   resistor and the diode now go 4 and 8 mm from the Zener, between centres, and 2.7 and 2.8 mm from where the designer
   has them, turned the same way. On the other, the diode goes 0.75 mm from its resistor.

   **A capacitor named by a rule does not go last** (F83). A capacitor without a site within 5 mm of its pin waited, to
   be placed as a reserve (F20) after every resistor. On that dense board, the only capacitor of a supply pin had a site
   left at 5.6 mm, by chance. When a resistor went to its own pin it took that site, the capacitor went to 6.9 mm, and
   beyond 6 it no longer counts as the decoupling of the pin. Now, if a rule says its pin and it is the first one of
   that pin, it takes its reserve site in its turn, if that is within 6 mm. Doing it for every capacitor, rule or not,
   gave one more pin its capacitor on a private board, but took another one from 0.7 to 6.9 mm from its pin and a
   feedback resistor of a converter more than 5 mm from its own. In `conservative` nothing changes.
2. **Which pin each capacitor decouples** (F13): maximum matching pin ↔ capacitor (augmenting paths, closest first) plus
   swaps that shorten; the rest to their nearest pin. Power pins are `power_in`/`power_out` of ICs (not connectors) and
   all pins of a source (a regulator, or a converter without pin types that touches two power nets). A resistor
   network (RN, or an R_Array/R_Pack footprint) is not an IC, even with 8 pads (F39). An enable pin
   (EN, ON, SHDN, CE…) tied to the supply is not one, unless the schematic types it as power: it takes no capacitor
   (F33). Large capacitors (≥ 1 µF) prefer regulators and converters. A buck converter is recognised by a pin to an
   inductor whose other pad is a supply; the inductor's output pad is a target for bulk capacitors (F19), whatever the
   name of the net or the type of the switch pin, and a pin of the converter that only senses it is not (F86). The rules
   can fix any assignment, and a `near` from a capacitor to an IC (a pin of it, or the IC) names its pin: the one of
   its net on that IC nearest to what the rule names (F48; before, the pins were shared out as if the rule did not
   exist, and a capacitor tied by its ground pad to PVSS1 was given another pin 4 mm away). A converter IC's
   `power_out` pin on the output of its own inductor that goes on to other ICs senses it (VOUT1 of the nPM1300: a
   tap): it is not a decoupling pin, its place is the inductor's output pad, and on that output the IC's other pins
   are loads, not sources (F49). If the output feeds only that IC (the DC/DC of a radio SoC into its DECD), the load
   is inside and the pin keeps its capacitor. A `decoupling` rule tying a capacitor to a tap gets a warning. While
   placing, each capacitor goes to a pin without one of its kind (bulk or small), and a
   bulk one with a doubtful owner leaves the pins another capacitor is bound to, by a rule or by its owner (F33).
   Once the sources of its rail are taken, it goes to one of the two ICs in doubt, not to any load of the rail (F104).
   A capacitor that does not move already counts as the decoupling of its pin (F37). Among the pins left, a pin on
   the capacitor's own side comes first: on the other side it could sit right under the pin, and the via it needs is
   not counted (F38).
   **RF chokes** (M5): an inductor below 1 µH from a supply to the pin of one IC is the choke of an RF stage (a
   bias-tee), not a buck's: a buck's inductor is µH, its output goes back to its IC (VOS or FB), and a bootstrap
   capacitor joins its switch node to the IC. The choke goes next to the pin it feeds, and the rail does not pull it
   (its regulator may be 50 mm away). Its supply pad is a target, like a consumer's pin. Once every consumer has its
   small capacitor, the next small ones go on the ladder of the least loaded choke rather than to the regulator. The
   smallest bulk capacitors of the rail, one per choke, go to the chokes if the rail has one for each choke and each
   source. On 4ch-RF-FE this gives what its designer did: 68 pF, 1.2 nF and 1 µF 1.4–2.5 mm from the cold end of each
   43 nH choke (theirs: 1.7–3.2 mm), and the three 10 µF at the regulator. Before, the ladders went 41–58 mm away to
   the regulator, the only IC pin on the rail, and the amplifier was taken for a buck.
   **Supply ferrites** (F51): a ferrite (FB…, an impedance at a frequency as its value, 600R@100MHz, or BLM…) one of
   whose sides holds only power pins of one IC and their capacitors filters that IC's supply. That pad pulls to the pin
   and its capacitors with a capacitor's weight, and the rail does not pull, as for a choke. Before, both pads pulled to
   their nets equally, and any point between the capacitors and the rail's source cost the same: on a private board a
   radio's ferrite went 16 mm from its pin. With a feedback resistor's weight (3) another one took the front of the next
   pin from its 1 nF: the capacitors keep the front of the pin, and the ferrite goes behind them (0.8–1.35 mm from one).
   So does a resistor of a supply filter (F56): R…, above 0 Ω (a jumper filters nothing) and up to 100 Ω. On a private
   board the 2.2 Ω before the VBUS pin of a radio SoC, and its 4.7 µF, stayed 34 mm away, by the PMIC at the other end
   of the line; now the resistor goes 0.48 mm from that capacitor, at the pin. On PRUEBA_INA the 10 Ω of an op-amp's 10
   V filter goes 1.6 mm from its pin (the designer: 3.4; 6 before), and on another private board the one of a TCXO next
   to its supply pin; no other resistor of the 9 comparison boards counts as one.
   **The choke leaves its line as a T** (M7). Its line runs from the pin it feeds, past the series parts on it, to the
   first part that is not one (`verify.rf_line`). The choke's axis is at 45° or more from that line, with the RF pad
   towards the line and the cold pad, and its ladder, away from it: the cold pad must be farther from the line than
   the RF pad by sin 45° × the pitch. With the cold pad towards the line, the RF current runs past the supply side of
   the choke. If no site fits, the choke is placed as before. `orient` turns a choke into the T even when that gains
   nothing, and never turns one out of it. On 4ch-RF-FE the designer's 8 chokes are at 65° from the line, the cold
   pad 1.6 mm farther from it than the RF pad. Before, the tool laid 5 of them along the line (10–23°), four with the
   cold pad nearer the line than the RF pad. Now all 8 are at 68–89°, the RF pad 0.3–1.4 mm from the line (theirs
   1.1–1.5) and the cold pad 2.0–3.0 mm (theirs 2.7–3.1).
   A choke may also be fed from a supply pin of the very IC it feeds (the LR2012's PA regulator, VR_PA, feeds its RF
   output through 12 nH): below 100 nH it is a choke, while a buck's inductor, which also goes back to its own IC, is
   0.2 µH or more. Its regulator output is then one more stop on the ladder, after the choke: the smallest capacitor
   goes to the choke's cold end and the next one to the pin (Semtech: 47 pF and 1 nF). Before, both went to the choke
   and the pin had none (M9). That pin is a supply whatever its symbol calls it (F96, `verify._mark_rf_supplies`): a
   "power_out" in the LR2012's, a plain "output" in that of the LR2021, of the same family. It is known by its net:
   only pins of that IC, capacitors to ground, one of them of 1 nF or more, and inductors below 100 nH to other pins of
   the IC that are no supply.
   **Which inductors are RF ones** (F96): those with a value below 1 µH, read also from the part numbers of the series
   that only exist for RF (LQP03HQ2N4B02D is 2.4 nH: Murata LQP, LQW and LQG, TDK MLG, MLK and MHQ, Sunlord SDCL and SDWL,
   Taiyo Yuden HK and HKQ, Coilcraft 0402HP and the like). In any other, the N may be the ±30 % tolerance: SWPA5040S4R7NT
   is 4.7 µH. If the value does not say, an inductor at a radio's pin by its name (RFI, RFO, RFIN, ANT…, `is_rf_pin`) is
   one too, and no converter's.
   **Which of them are chokes, and which filter a supply pin** (F96), is decided on the whole board
   (`verify.mark_switch`), as the placer works with partial ones. A capacitor from the line to ground says that an
   inductor is no choke, and while it was not placed the inductor was one: a private board's amplifier has 6.8 nH from
   +5V to VCC2, with 1 pF to ground there, and the 68 pF of its supply pin went to that inductor, 5.4 mm from the pin. An
   inductor below 1 µH from a supply to the pin of one IC, with nothing but capacitors to ground on that net, is the
   filter of that pin: it is placed as a supply ferrite (F51, below), and its capacitors at the pin (F75), also when the
   symbol says that the pin is "passive". On that board, from scratch, the 3.3 nH and the 1.5 nF of VCC1 go 0.18 and
   0.66 mm from where the designer has them; without this, 5.3 and 6.3.
   **The feed of an active antenna** (F96, `verify._antenna_bias`) is a choke too: the inductor below 1 µH from a supply to
   the line of an antenna connector, though there is no IC on that line, past the capacitor that blocks the DC. The
   supply may come through a resistor of up to 100 Ω or a ferrite (VCC_RF of a GNSS module, 33 Ω, 47 nH and the U.FL), and
   the capacitors to ground on the net between the two are the inductor's. These inductors used to go to their place for
   the wrong reason, taken for a converter's or the connector for an IC. Known for what they are, and without this rule,
   from scratch the inductor ended 5.8 mm from where the designer has it on two boards, and on a private one its 100 nF
   ended 11.4 mm away, at the pin of the GNSS chip that supplies it; with it, 1.0 and 1.1 mm.
   Not if the line has 1 nF or more to ground: it is then a supply that leaves by the connector.
   **Matching networks** (M9, `verify.rf_chains`, `place._lay_chains`): from each IC pin that leads into a series RF
   part (a capacitor below 1 nF, an inductor below 1 µH, or a 0 Ω resistor, the series place of a π left to tune), the
   network is walked node by node while there is one way on (parts in parallel count as one), up to the first pin
   that is not a passive (a connector, an antenna, another IC). Each node keeps its shunts: passives to ground (an ESD
   diode and DNP ones too) and the RF choke. Only two series groups or more, with a capacitor or an inductor among
   them: a single series part is M6's, with its shunts (the bias-tee of M5 and M7, a USB line's 0 Ω with its ESD
   diode, a crystal's 0 Ω with its load capacitor), and 0 Ω links alone are not a network. A node with a capacitor of
   1 nF or more to ground is a supply, not one of the line, and ends it (F96: the bias of an active antenna). Between two
   ICs, the network is the one's it starts with an inductor from, as the other end has the capacitor that blocks the DC;
   if that does not tell, the one's with more pins. Before the greedy pass, with the IC and the end fixed, the network is
   laid as its line, as
   the makers' reference layouts do: the series parts one after another, straight out of the pin along the IC's axes,
   in the schematic's order, each one 0.25 mm or more past the last, with the room of any new site between them (F89,
   F110); parts in parallel alongside; each shunt with its
   hot pad at its node, leaving the line as a T, alternating sides. When the end is no longer ahead the line turns
   towards it, and when the way is blocked it turns along the other axis. The first part steps up to 0.6 mm to a side
   before that (F96: a radio's pins are 0.5 mm apart, and two inductors do not fit side by side straight out of two of
   them). A part that a rule places elsewhere (a
   `zone`: the series inductor of a chip antenna, which its datasheet puts in the antenna's clearance), and what comes
   after it, is laid from the far end backwards, its shunts at the far end's nodes; an `outside` only forbids a place
   and does not count (F46). What has no room is left to the greedy pass, and laid parts are not moved again by the
   improvement. On the private board, 28 parts of three
   networks (the LR2012's transmit and receive lines to a U.FL, the nRF54LM20's to a chip antenna, a GNSS patch's
   π to its LNA) are laid as lines; from each chip, the first parts are 0.03–0.8 mm from where the makers put them
   (the ends differ: the connector and the antenna are elsewhere). Before, each part went on its own and the networks
   came out scattered around the antenna. 4ch-RF-FE has no network (one series part per line) and comes out the same.
   On another private board, with an LR2021 (F96), the first inductors of its four lines are 0.08–0.87 mm from where the
   designer has them.
   A capacitor that a `near` ties to something that is not an IC (another capacitor, a diode, a resistor, a
   connector) is not decoupling: the `near` rules, unless a `decoupling` rule ties it to a pin (F34).
3. **Owner from the schematic** (F19, bulk capacitors only): the part of its sheet, with a pin on the net, drawn nearest
   to it (IC, connector, buzzer or output inductor). If the second is almost as close (< 1.5×), it is not decided and
   it is asked (*Questions*, below), with the pin the placer chose and, when it is neither candidate, why (F28). Small
   capacitors ignore the schematic: they are usually drawn in blocks far from their IC.
   **A transistor is not the owner if there is an IC** (F84, `verify._supplies_an_ic`). A supply often comes in through
   a transistor (reverse polarity, a load switch), and the capacitor of the IC behind is drawn between the two. The
   transistor only passes the current on. So neither it nor a resistor network owns a capacitor when an IC of its sheet
   has a supply pin on the net. Without pin types, any pin of a U or an IC counts; an input that only senses the net
   does not. With no such IC, the transistor keeps it, as before: the capacitor after a load switch that feeds a card
   socket.
   - On a private board, the 10 µF of the two inputs of a power multiplexer go from 13.0 and 4.0 mm to 0.4 and 0.5 mm of
     its pins (the designer: 0.6 and 0.6), and no pin is left without a capacitor (one before).
   - The price is on the same board. The capacitors take the room beside the IC, and the resistors of its dividers go
     farther: two of them from 1.4 and 2.3 mm to 6.1 and 6.8. One more short track is left without room.
   - Of the 2152 capacitors of 68 boards, 11 change their pin. For 8 of them the designer has the capacitor nearer the
     new one.
4. **Where each part goes**: a fast numpy filter (fine grid near, coarse far, × the 4 rotations of the part it serves)
   drops what overlaps, leaves the board, steps on foreign copper or a keepout, or breaks a `zone`/`outside`/`barrier`.
   Stepping on another pin's exit (1 mm in front of its tip; not that of a pin without a net, which has no track: F101)
   and missing a `near` are penalised (100 per mm: rules beat lengths). The best 10 are measured with the local route.
   If the one chosen still misses a `near`, the sites round it within 0.25 mm, on a grid of 0.025 mm and with its
   rotation, where it meets one more are tried, the closest first, and the first valid one is taken if it costs no more
   (F54): the candidates are on a grid of 0.25 mm and, next to what a `near` names, of 0.1 mm, and on a private board a
   capacitor was left 2.19 mm from its pin (its rule: 2.1) with a valid site 0.1 mm away that kept it (now 2.098 mm).
   Only to meet one: shaving hundredths off a `near` it could not meet moved four parts 0.03–0.09 mm on two private
   boards, and took one into the tolerance of a barrier's strip.
   A `separate` counts the same (F57), for the parts on either side of it: 100 per mm it falls short, against what is
   already placed, and it is looked for off the grid too. Before, only `measure` read it, and the placer met one by
   chance: on a private board a 10 nF went 0.75 mm from a radio SoC's crystal (its rule: at least 0.8; now 0.87).
   The overlap test compares boxes, but the box of a part turned 45° is twice its area, and its empty corners are just
   where the capacitors of its sides go: where either part is turned off the 90° steps, the pairs whose boxes touch are
   measured with the real shapes. The same upright, where either body does not fill its box: a round test point, a
   stepped courtyard (SOT-23, MSOP, QFN, CP_Elec), the pads of a header on the other side. About a third of the bodies
   on the boards it is tested with are like that. A concave body is cut in convex pieces (its constrained Delaunay
   triangles, merged while they stay convex: 4 or 5 for a SOT-23): its convex hull covers its notches, and designers put
   parts there (a capacitor in the step of an MSOP-8, 0.34 mm deep; resistors in that of an RJ45). Of the parts that fit
   in 48 boards of the author, the boxes threw 107 out of where they had been put; the hulls, 47; the pieces, 25; and 18
   with a margin on the boxes: overlapping by less than 1e-4 mm is touching, as with the separating axes (courtyards
   that just touch, side by side, overlapped by 1e-14 mm in floating point at some coordinates); and 6 when a
   through-hole part is measured, as in the exact check, by its body on its own side and only by its pads on the other
   (it was measured by its whole body on both: connectors and displays over parts on the back). The 6 left are contacts
   that only the exact check forgives, where the part is now (pads of the same net, 0.0009 mm²). Against the edge, a
   barrier or a keepout area, a part turned off the 90° steps is measured with its box along its own axes, and against
   an `outside` zone with its convex hull: with its box, it lost the site between an IC turned 45° and a diagonal just
   beyond it (an antenna keepout, a chamfer). A `zone` is a rectangle, where the box is exact at any angle. A tie in
   cost goes to the candidate generated first (a stable sort, on the cost rounded to 1e-9), so the result is the same
   on every machine: before 0.1.0a7, ties fell in an order that depended on the CPU, as numpy sorts with AVX-512 where
   there is one, and the same run scored 41.0, 41.5 or 41.8. Nor does the result depend on where, or with what
   rotation, the parts lay before placing (F36). A part's pose is computed from its local coordinates rounded to 1 nm,
   KiCad's unit, so it depends only on where it goes. The local routes use a global grid, whose cells do not move with
   the extent of the board.
5. **Improvement**: each part is lifted and placed again with all the others in place (fixes chains the greedy pass
   leaves wrong). Then an orientation pass, and blocked decoupling is measured again and re-placed (F21). Two
   capacitors of the same pin, one blocking the other with no other site, are placed again the other way round (F33).
   Last, the capacitors still blocked, and those placed within 3 mm of a blocked fixed capacitor on its net, try their
   other quarter turns where they are; a turn stays if it fits and fewer capacitors within 6 mm are blocked (F43).
   Re-placing one blocked capacitor can block the next one, and a fixed capacitor (an anchor) is blocked by where its
   rail, a placed one, sits: only that one can free it.
   **Order of the tracks leaving an IC** (F44): every cost the placer weighs a site with (the quick one, the
   finalists', a part where it is) adds 3 mm per crossing (`fanout_crossings`), like a foreign pin exit stepped on: a
   detour or two vias. After F43, a part placed in this run whose track still crosses another one is placed again
   together with the other one, if it moved in this run too, and with each of those of the pins within 30° of its own,
   both in either order; the pair stays the way it costs least, if that is less than now and no capacitor within 6 mm
   ends up blocked. Nor does the pair stay if it leaves a capacitor more than 2 mm farther from its pin for a part that
   is not one (F84): on a private board, a capacitor at 0.4 mm from its pin gave its site to a resistor and ended at
   4.1 mm. One part at a time cannot reorder two: each one's site is taken by the other. On a private board,
   the input capacitor of pin 21 of a QFN stayed on its right, its rail going on to its source, with the inductor and
   the capacitors of pins 22-24 below it; and the capacitor of pin 5 went behind the TCXO, across its track, because
   the sites below crossed the tracks of pins 6 and 7. In `conservative`, a part that complies where it is does not
   move for crossings alone (the designer's finished boards keep 0 to 22): its gain is counted without them.
   The orientation pass does not take a rotation that makes a `near` of the part worse (F45): with a pad in the rule,
   it turned the capacitor's pad away from the inductor pad it had been placed at. Nor one that brings a pad closer to
   what a `separate` keeps it from, when it falls short of its minimum (F57).
   **Parts whose rules compete** (F58, `together.py`): where the `near` rules of several parts name neighbouring pins,
   one part at a time is not enough, nor two. On a private board, four capacitors and the inductor of a radio SoC, tied
   at 1 to 1.8 mm to five pins 0.4 mm apart, ended up with two rules broken by 0.15 and 0.27 mm, and one of the
   capacitors with no route to its pin. So, for each part that still breaks a `near` or a `separate`, its group (up to 5
   parts placed in this run: itself, those tied to it, and those whose rules name a pad within 2 mm of the one of the
   broken rule) is lifted, with the parts without rules that lie among them or up to 1 mm from one of them (a ferrite
   against the inductor closed its best site), and searched at once: the 600 cheapest sites of each on a grid of 0.1 mm,
   by the placer's own filter and quick cost; the cost of each pair of sites of two of them (overlap, the rules between
   them, tracks that cross or run into the other's pads); and a beam search, bounded by the cheapest compatible site of
   each part still to come, in two orders: tightest first, and that of the pins (with the outer ones of a row first, the
   ways that left no room for the inner ones filled the beam). Of the ways found, 16 that are not nearly the same are
   measured like any other (`_score`, blocked decoupling), with the parts beside them whose tracks go to the next pins;
   the best 8 are searched again on a grid of 0.025 mm, and the best 3 finished with the loose parts. It stays the one
   with fewest tracks blocked on their way to the pin they decouple or switch (no route, or 1.5 mm longer than straight)
   or, for the parts beside them, to anywhere (a way that met every rule left a 32 kHz crystal with no route to its
   pin), then with fewest rules broken, then the cheapest; and only if it costs less than before and is no worse in
   either. On that board, the five parts meet all their rules, all have a route, and the group costs 47 instead of 114.
   The sizes are fixed, not a time limit: the result is the same on every machine.
   **Tracks that share a pass** (F59, `passes.py`): on the same board, a way that met every rule left 0.65 mm between
   the ground pad of the DC/DC's output capacitor and the next pin, and the switch node, the output and the supply of
   three pins had to go through it; one track fits. The placer gave it the same cost as another way with the pass free,
   and the designer had to see it. Now each way the group search measures costs also the detour of the tracks that do
   not fit (10 mm if they have no other way), and the one with fewest blocked tracks counts those too. The quick costs
   of the beam search do not see passes, so measuring was not enough: of the 16 ways it found, 13 had a pass too narrow
   and the other three blocked a track. So, when the best way found has one, the search is made again (up to 3 times)
   with a `separate` between the two pads that make it, wide enough for all the tracks, and all the ways found are
   compared (there, 8 of the 14 new ones had neither); that rule is only for the search. And a pass too narrow is a
   reason to search on its own, with no rule broken: the group is the parts whose pads make it, those its tracks go to,
   and those of the pins next to them. A way found so is taken only if the tracks that do not fit and those that cross
   are together no more than before, since both need another layer: without that, on another private board it had traded
   a detour of 1.15 mm for 6 crossings. On 825 random boards (an IC with 4 to 6 pins on a side, 1 to 3 capacitors to
   place and fixed parts around), 38 ended up with such a pass and 24 of them now do not. In 12 of the other 14, fixed
   pads make it, or opening it would block a capacitor or leave a track without a route; in two, the best way found
   still has it. None of the 38 has a capacitor blocked or tracks that cross, before or after.
   **A `near` met from behind another part** (F61): a `near` is measured straight, so on another sheet of that board a
   decoupling capacitor met its rule 2 mm from the pin with an inductor and a capacitor in between: 6 mm of track, or
   none on F.Cu. Six series resistors took the front of the pins, no rule was broken, and nothing looked at it again.
   Now a part whose `near` joins two pads of one net (not ground) and whose track has no route, or one 1.5 mm longer than
   straight, forms a group as well, after the broken rules have been seen to, so no track is made shorter at the expense
   of a rule. The quick cost of a site counts that detour (a map of the distances from the pin, past what stays). Three
   things kept the search from the right way there. Seven parts competed, not five: if the first group does not mend it,
   another of up to 8 follows, with those that compete with any of its parts, twice the beam and twice the finalists. The
   capacitor behind the others was cheap for its neighbours, so all the finalists had it there: when the best way found
   still leaves a part of the group going round, the search is made again without the sites it does so from. And the way
   that freed it cost a little more than before: for these groups, freeing a track is reason enough. The capacitor went
   from no route to 1.65 mm, with every rule met and no more crossings. On 168 random boards (an IC with 3 to 7 pins on a
   side, a series resistor on each but the last, a capacitor on that one, and one or two fixed parts), the tracks that go
   round went from 96 to 29 and those that cross from 19 to 6; none ended up with more tracks going round, nor more
   rules broken. The nine boards used to check each change came out identical, part by part, but none of them has a
   `near` between two pads of one net: what checks this one is the private board and the random ones.
   **Tracks that each have a way, but not all of them** (F62, `joint.py`): on that same sheet, F61 took a way of
   placing the seven parts where every track but one had a route of its own; laid together, three did not fit. A pass
   between two pads (F59) is only the simplest case of it. Now each way the group search measures costs also the short
   tracks around it that do not fit with the others (like a crossing, 3 each). And, last of all, each track left out
   is a reason to search on its own: the group is the parts at its ends, at those of the tracks laid where it would go
   and of the pins next to them, up to 6, without rules or with them. There the tracks are laid at every step of the
   beam search, not only at its end: that is what makes it slow, and why its beam is short (40) and at most 12 groups
   are tried. A way found so must leave out fewer tracks than before, on top of what every group must meet (no more
   tracks blocked, no more rules broken, a lower cost) and of what F59 asks (left out, crossed and in too narrow a
   pass, no more in all). A converter's inductor, the capacitors of its loops and the RF chokes do not move for this:
   the first version took an input capacitor from 0.6 to 1.7 mm of the converter's ground, and its inductor right next
   to a radio that asks for 1.5 mm, for a track between two capacitors of a supply that can take a via. On 210 random
   boards (an IC with 4 to 6 pins on a side, half of them or so signals that go to a connector past a series resistor,
   and a capacitor on each of the others), the tracks left out went from 75, on 58 boards, to 28, on 23; none has more
   of them than before, nor more rules broken, and two have one and two crossings more. It takes 11 s per board
   instead of 6. Of the nine boards used to check each change, two had no track left out and the other seven have
   fewer now (7 to 4 on one, where the overlaps went from 5 to 3 too). The board it was found on gets no better: of
   474 ways of placing those parts tried apart, all the tracks fit in 31, and the search does not come upon them; one
   that does was chosen by hand.
   **Pins with no way out** (F65): a track left out can take a via, but only if the via fits. On a private board, with
   its placement already finished, the supply pin of a radio had its inductor's track on one side and a capacitor on the
   other. Its own track did not fit, and there was no room for a via: that pin could not be routed. Moving the capacitor
   0.05 mm was enough. Now the last search, the one for the tracks left out, starts with the pads shut in, and counts
   each as five tracks more. The rules still come first: a way that meets one may shut a pin in, and this search, that
   breaks none, frees it afterwards. It starts with the least change: one or two of the parts next to the pin, moved
   aside by 0.05 to 0.3 mm. If that is not enough, the whole group is placed again, and then each of its parts alone.
   While the parts go in one by one, the pins of those still to come must also keep a way out. Without that, the last
   part found its pin shut in by the others.
   The parts of a converter stay for a track that can take a via. This one cannot, so as a last resort they move too,
   but neither the switch node nor a loop may grow by more than 0.25 mm. Without that limit it freed more pins, and it
   took an input capacitor from 0.55 to 1.96 mm of the converter's ground: two tests of earlier failures caught it.
   On 60 random boards (a chip with a converter, its inductor and three capacitors on neighbouring pins 0.4 or 0.5 mm
   apart), the pads shut in went from 58, on 41 boards, to 17, on 16. The tracks left out went from 61 to 35. No board
   has more of either, nor more rules broken, but five have one or two crossings more, and two have a pass too narrow
   (F59). It takes 19 s per board instead of 6. Of the nine boards used to check each change, eight came out identical,
   part by part. On the other one, the most crowded, the three pads that were shut in now have a way out. Only two parts
   moved for it, no rule was broken and one capacitor is no longer blocked, but one more pass is too narrow.
   **A little aside, for the other tracks too** (F66): sometimes a track fits if one part moves 0.05 mm. The group search
   does not see it: its sites are on a grid, and of those that are nearly the same it keeps one. So when it frees
   nothing, the small shifts of F65 are tried, now also for a track that can take a via. A converter's parts do not move
   for those. On 160 random boards like those of F62, the tracks left out went from 18 to 12: on six boards, one or two
   parts moved 0.05 to 0.2 mm; the rest came out identical. On 60 like those of F65 nothing changed: there, the tracks
   left out are those of the converter. Of the nine boards used to check each change, six came out identical, part by
   part. The other three have fewer tracks left out (7 to 6, 4 to 3 and 18 to 16), with one, two and four parts moved, by
   0.2 mm at most, and no more rules broken, crossings nor narrow passes.
   **Rules that do not all fit** (F67): the group search looked for each part only where it meets its tightest rule. When
   the rules of a group cannot all be met at once, it found nothing and left the group as it was, further from its rules
   than it had to be. On a private board, two capacitors tied to neighbouring pins were left so: none of the 24,024 pairs
   of sites met both rules. Now, after all the other searches, a group for which nothing was found gets a second one,
   where each part may go up to 1 mm further than its rule allows, or stay where it is. No rule is relaxed: the ones not
   met are still told, and there can be no more of them than before, nor by more.
   Another reason to give up was a part with no site at all, not even its own, as happens on a board with tracks. Now
   that part stays where it is and the rest of the group goes on without it.
   On 160 random boards with rules hard to meet together (an IC with 4 to 6 pins on a side, 0.4 or 0.5 mm apart, most of
   the parts tied to them at 0.3 to 1 mm, and up to two fixed parts beside them), the rules broken went from 265 to 246,
   and what they are missed by, all together, from 81 to 67 mm. No board got worse in either. Eight have one more track
   left out and five have one or two fewer (24 to 26 in all), and two have one more crossing: the rules come first. It
   takes about 17 % longer. On 180 other random boards, like those of F62 and F65, nothing changed.
   Of the nine boards used to check each change, seven came out identical, part by part. On the other two, 9 and 7 parts
   moved, and their rules are missed by less: 5.95 mm instead of 7.14 in all, and 10.9 instead of 11.25. The first one has
   also one track left out and one crossing fewer. Neither has more rules broken, crossings nor tracks left out.
   **A rule is worth a detour** (F78): the group search took no way that left one more track going round something, not
   even to meet a rule. On a private board, two of six resistors in a row stayed at 2.24 and 2.88 mm from their pins,
   with a rule of 2.0 at most. Now the search for a broken rule may leave one more detour for each rule it mends. That
   one has to be a detour: not a track without a route, nor a capacitor blocked.
   That was not enough on that board. Between the pins of the resistors there is a supply pin, and its two capacitors,
   without rules, were placed after them, with no way left to reach it. So, if no way served, the search is made again
   with more of what is around: the capacitors of the pins between those that the rules name join the group, and the
   parts without rules up to twice as far are lifted too. It took both: with either of them alone, the search found
   no way. The two resistors now meet their rules, and the board has 8 rules broken instead of 10. It has also one
   crossing fewer, one more track left out and one more pass too narrow. KiCad 11's DRC finds nothing new between its
   parts. The other eight boards came out identical, part by part, and so did the ten in `conservative`.
   On 160 random boards like those of F67, with 3 to 6 loose parts as well, the rules broken went from 301 to 272, and
   what they are missed by, all together, from 114 to 95 mm. Twenty boards have fewer rules broken; one has two and had
   none. The crossings went from 50 to 43. The tracks left out (98 to 97) and the capacitors blocked (17 to 18) hardly
   change. On 60 harder ones, with capacitors without rules on the pins between, the rules broken went from 107 to 96
   with the first change, and to 92 with both. It takes about 20 % longer on the first ones and up to half as much again
   on the others, since the second search is made only where a rule stays broken.
   **Nearer to the rules, though no track is freed** (F88): with the resistor of F87 beside the PHY, two capacitors that
   a rule ties to a supply pin ended up farther from it. The resistor had taken the place of another one among those
   lifted in the search for a broken rule, and the one that stayed was in their way. The search for a track left out
   (F62) comes later and lifts other parts. It found how to put the two back, for less cost and with nothing worse, and
   threw it away because that track was left out all the same. Now the last of those searches, if it frees no track,
   keeps a way that leaves the parts nearer to the rules they break. And nothing looked again at a part that broke a
   rule once the others were settled. Now, at the end, each of them is looked at again on its own, and moves if that
   leaves no more tracks out.
   - Both only to meet one rule more, or to come 0.1 mm nearer in all. A few hundredths off a rule that cannot be met
     moved parts for nothing on 76 of 240 random boards like those of F67. In a test it took one into the tolerance of
     an isolation barrier (3.996 mm with a reserve of 4), as in F54.
   - In all, and measured once the searches end: one part that turned to be 0.02 mm nearer left room for the next, which
     went from 1.06 to 0.38 mm of its pin. Asking each part for 0.1 mm lost more than half of the gain.
   - A step that leaves room to free a track is worth it too. On a second private board, asking for 0.1 mm there and then
     lost the track that the next search freed, and the rules ended up missed by 12.27 mm instead of 11.42 (11.56 before
     F87).

   On that board the rules are missed by 5.80 mm in all, instead of 6.79 (5.95 before F87), and the decoupling
   capacitors are 1.79 mm from their pins on average, instead of 1.88. On the random boards, what the rules are missed
   by, all together, went from 116.1 to 113.6 mm: 15 boards end nearer to their rules, and none has more rules broken,
   crossings or tracks left out.
   **Dividers read by pins next to each other** (F85): a pin that reads a divider wants its two resistors close (F77).
   Where several pins in a row read one each, those resistors compete for the same few millimetres, and the group
   search did not see it, since no rule names them. On a private board, a power multiplexer reads four dividers with
   four pins 0.5 mm apart. The first resistor stood across the front of three of those pins, and the last ones ended up
   5 to 7 mm away. Now, when a resistor like these ends up more than 3 mm from its pin, it is placed again at once with
   those of the pins beside it, up to eight. Each one is looked for around its pin, or where it was. The four nodes
   went from 36 to 20 mm of track in all (33 in the designer's placement).
   Only the resistors move. With the parts around them lifted too, on another board, a capacitor went from 1.2 to 2.5
   mm from its pin to make room for one. And they have to come nearer by 0.5 mm in all, with no more tracks that cross
   or do not fit. That leaves some as they were: on a third board, the way found brought six resistors 10 mm nearer,
   with three more crossings. It takes up to 30 s more on a board with such a group. Six of 68 boards have one.
   **The other pins with no way out** (F69): F65 frees the pins shut in at the end of a short track. The ones whose net goes
   across the board (F68) were only told, and the designer had to move the part by hand. Now the placer frees those too, in
   the same way: first one or two of the parts next to the pin, a little aside; then the group again; then each of its
   parts alone. It does so at the end, when nothing else is left to free. If the pin stays shut in even without those
   parts, it does not search.
   In `conservative` the parts that comply stay, so nothing could free a pin on a finished board. Now one of them may move
   aside too, by up to 0.3 mm, but only for a pin with no way out (of F65 or of F68). On the private board of F68, the
   crystal moves 0.10 mm and nothing else changes: with 0.05 mm the via did not fit.
   A move that lets a track through may shut in one of these pins. It is allowed, because that pin is often freed next. If
   it is not, the parts go back to the best of the placements they went through.
   On 120 random boards (an IC with 6 to 9 pins on a side, 0.4 or 0.5 mm apart, some with a capacitor, a resistor or a
   crystal and the others with a net that goes across the board), the pads shut in went from 33, on 29 boards, to 2. On
   most of the boards that changed, one or two parts moved. No more rules are broken, but two boards have one more
   track left out, that can take a via, and two others one more crossing. It takes 25 s per board instead of 10; the
   slowest one, 6 minutes. On 57 copies of the private board with parts moved at random, in `conservative`, they went
   from 58 to none, nearly always with one part moved 0.05 or 0.1 mm. The nine boards used to check each change, that had
   none, came out identical, in both modes.
   **Differential pairs** (F64, `pairs.py`): the two series parts of a pair (see Metrics) are placed as one rigid part of
   four pads, and taken apart at the end. They go in parallel, the same way round, courtyard against courtyard (rounded
   up to 0.1 mm), and each site is tried with the P line on one side and on the other: the crossings leaving the IC (F44)
   choose. Every step moves the two at once without knowing it, so no later one takes them apart. A rule on one of the
   two still holds for that one: a `near` keeps its own pad, and the zone of one is the zone of both. If one of them is
   an anchor, the other goes beside it. If the pair finds no site, or breaks a rule that its parts meet one at a time,
   the run is made again with those parts apart. Not a pair: a part from one line to the other, a termination, one that
   could go with two, and what another criterion places (a feedback or gate resistor, an RF line). Placed one at a time,
   the two resistors of a USB pair ended up 51 mm apart on a private board, one near the chip and the other at the
   connector: for track length, any point of the line is the same. Another two were 5.9 mm apart, with another pair
   between them. On OpenAir Max, a KiCad demo, the 22 Ω resistors of the USB went 2.3 mm apart and not level (3.3
   without the tracks); now they are under 0.6 mm from where the designer has them. On 99 random boards (an IC, one to
   three pairs from it to connectors, and other parts), 49 of the 175 pairs were more than 2.2 mm apart, up to 5.9; now
   none is over 1.6 mm. The short tracks left out (F62) went from 79 to 72, though eight boards have more of them, and
   one has a pass too narrow (F59). Of the nine boards used to check each change, the four without pairs came out
   identical, part by part. On the most crowded of the others, the pair took the room of its neighbours: one more `near`
   met and three crossings fewer, but three more tracks left out and one capacitor blocked by its own pad, whose track
   did not fit before either.
6. **Reserve** (F20): a decoupling capacitor with no room within 5 mm of its pin goes as close as possible (up to 16 mm),
   and says so. If that is more than 6 mm from the pin, it no longer decouples it: the capacitor first tries to share a
   pin of its kind that already has one, at a site where it is not blocked (F33). `no_room` always says why.

   **Making room** (F74). Parts are placed in order of what they need to be near, not of size, so a large one may find
   its room taken. It then lifts parts that are not larger, which are placed again after it. Several ways are tried:
   lifting only the loosest parts, any but those of a converter's loops, or any at all; leaving it where it was; and
   taking it back there with those that took its place, and those that took theirs, up to 12. The one that costs less
   is kept, counting what it costs the parts lifted. One that ends up much worse off may look for room in turn, twice
   at most. What still has no site stays where it was, if that is on the board, and the others go round it. All this is
   kept only if it leaves fewer parts on top of others or, if none was, fewer without a site. Not in `conservative`,
   where each part keeps its own site for itself. On 144 random boards, small and crowded, ten had a part without a
   site and 23 overlaps; now one has a part without a site, and none has overlaps. On six private boards without their
   tracks, every part already found a site: nothing changes there.

   **A second turn** (F104). With tracks all around, the only sites at a pin may be the ones the parts of the finished
   board had. A part that goes first takes half of two of them, for little or nothing, and those that fitted there end
   up far away: on a private board, a 1 nF capacitor sent two of 1 µF 17 and 19 mm from their pins. Once all are placed,
   those that ended up more than 6 mm from their pin, and would have a site at it but for parts that are not larger, go
   first. The ones in their way are placed again after them. Several ways are tried: each of those left out before the
   others, or all of them on the sites they had. The one that leaves fewest parts far from their pin is kept, and among
   those, the one that costs least; if none is better, nothing changes. Nor is one kept that leaves more pins without a
   capacitor, or more capacitors far from theirs: on another private board, a resistor took the site of the only 10 µF of
   a supply pin. It takes both, as each alone misses some of 440 small random cases, and with both none gets worse. There
   may still be one left out: on the first board it is a 100 nF capacitor, the second of its pin. Only from scratch, and
   on a board with tracks or vias.

   **The parts of a converter, together** (F105). The bootstrap capacitor and the feedback go last, after the inductor
   and the capacitors, which by then have taken the room at their pins. On a private board they ended up 6 to 15 mm from
   them. Placing them first is no better: then an input capacitor is the one that goes away. Which part can give way
   depends on the board, so it is searched (`retake`). Once the improvement has settled, each converter with a part more
   than 6 mm from its pin, decoupling aside, is taken on its own, with its parts and all those within 6 mm of it. The one
   that loses the most against being alone takes the site it would have, and those on it are placed again after it. That
   stays if the cost of all of them together goes down, and so on until no part can improve it, or up to 60 times. It is
   done twice: from what there was, and from the opposite order, with those that went last first. The better of the two is
   kept, unless it leaves more parts far from their pin, a pin without its capacitor, more capacitors far from theirs or
   with the way to it blocked, or the input capacitor away. Nor is it kept if the switch node and the input loop of a
   converter, added up, grow by more than 0.25 mm: on a public board, they went from 4 to 5.9 for next to nothing. Added
   up, because on the private one the loop grows by 0.4 and the node shrinks by 0.5. Then the improvement runs once more.
   Only from scratch.
   Not everything fits at the pins: on that board, out of 2,073 random arrangements, none had two feedback resistors within
   5 mm and the two input capacitors within 1.6 mm at the same time, and the second capacitor of the output goes from 2 to
   9 mm. On 720 small random converters, 11 have fewer parts far from their pin, one has one more, and 703 do not change.

   **Two in series, together** (F111). A part counts the way from each of its pads to the nearest one of that net. For
   two in series, the nearest one is the other, which may be far from the rest. None of them sees it, and none gains by
   moving alone: on a private board, a resistor in series and another to ground stayed 4 and 5.8 mm from the two ends
   they join, with their site free. Once the improvement has settled, and before the converters, each pair of parts that
   are placed by their cost, where one is the nearest the other has to go to on a signal net, is lifted and placed
   again, one after the other, in the two orders (`in_pairs`). The first one, without the other, does see how far the
   ends are. So where they were is measured in the same way (`one_by_one`), and they move if they gain as much as any
   part has to. The improvement that comes after would undo some of it, for the same reason: from then on, a part does
   not move if its pair, measured like that, loses (`undoes`). Only from scratch. A part that goes at a pin, as a
   divider at the one that reads it, is not held by its neighbour and makes no pair; nor do two on a net whose
   capacitors go at a pin: lifted with the inductor of its converter and placed before it, an output capacitor had no
   pin to go to, and went to the other side of the converter. The resistor of an RC goes at its capacitor (F82), and it
   does not see it while it is lifted: when it is the first one, its cost with the capacitor in place counts too, if it
   is more. Without this, the two came out cheaper 12 mm apart; and with the capacitor always first, another RC stayed
   10 mm away.
   On 30 small random boards with chains of one to three parts in series and others to ground, the nets in series are
   shorter on 17, 12 of them by more than 1 mm, and longer on two, by 0.25 mm at most. On 120 with only one in series and
   one to ground, 99 do not change. Three get 1.6 to 2.2 mm longer, as they no longer cross other tracks or step on the
   exit of a pin. Lifting whole chains gives little more than pairs: on 29 of the 30 boards, 1.9 mm at best. Nor does doing
   it twice: some 3 mm in all, for 20 % more time. On BY1515_NUCLEO, R5 and LED1, which F104 had left at the other end of
   the +5V of R5, 41 and 36 mm away, go back to the net that drives the LED, and in PRUEBA_INA R34 ends up 2.3 mm from
   where the designer has it (11.9 before). It costs the search of the pairs and, if any moves, two more passes of
   the improvement: 16.5 to 30 s on BY1515_NUCLEO.

   **The tracks left behind** (F104, `copper.Routing`). On a routed board, the vias and tracks of other nets are in the
   way (F25). Around a converter, though, nearly all of them join parts that are being placed again: once these move,
   that copper joins nothing, and whoever routes the board deletes it. Until then it took the best sites. From scratch, a
   track or a via now counts only while it is on a way between two ends that are where they were. An end is a pad, a zone
   that a via enters or, so as not to judge a routing half done, a track that ended nowhere and a via with tracks on one
   layer only. The copper of each net is a graph, cut where something touches a track, and what is on some way between
   two ends are its biconnected blocks. Loose vias always count: they survive a new routing. With every part in its
   place nothing is left behind, on any of the 62 routed boards tried.
   What counts is looked at again as parts are placed: one without a site that stays where it was has its routing back.
   At the end, a part on copper that counts again is placed once more. The pads may end up on tracks without use, so
   `warnings` says how many there are and of which nets, to delete them before routing again. `measure` and `orient`
   count the same copper as `place`. In `conservative` it all counts, as there the routing is worth keeping.
   On 33 routed boards placed from scratch, the capacitors more than 6 mm from every pin they could serve go from 46
   to 24, and from 11 to 1 on the board that showed it. The score is better on 20 boards, worse on 6 and the same on 7.
   The one clear loss is a crowded board with 41 overlaps, which gets one more. No placed part is on copper that counts.
   In `conservative`, the 21 boards tried come out identical, part by part. It costs time, as there are more sites to
   try and more groups to lay together: five of the boards took 738 s in all, and now 1,484.
7. **Repeated sheets** (M8): a sheet used several times (a channel) gives its parts the same symbol under each sheet
   instance, in the footprints' paths. The first copy is the one with the lowest reference. Another copy counts as a
   copy if its fixed parts (at least two) sit where the first copy's do, all moved alike: one translation and one
   turn, centre and every pad within 0.02 mm, on the same side. At the end, each part placed in this run takes the
   placement of its twin in the first copy, moved the same way. A copy that does not fit (an overlap, foreign copper,
   the edge, a rule) leaves its part where it was placed on its own; if that site no longer fits beside the copies,
   that whole copy of the sheet stays as it was. A capacitor's pin becomes its twin's; parts with rules, and
   capacitors whose pin is outside the sheet, are not copied. In KiCad 5, which saves no sheetname, the sheet that
   F19 uses to keep a capacitor on its own sheet comes from the path too. On 4ch-RF-FE (four channels, 116 of its 117
   passives on them), placed one by one, 18 of the 54 RF parts came out alike in the four channels; the 100 nF ones
   of channel 0 went to ICs of the others, so even channel 0 could not be copied. Now all 87 twins are copies, with a
   better score (504.0, against 504.2), and channel 0 is what it was.

On BY1515 (all 47 passives removed and placed again; version 0.1.0a1, the same run as the image in the README):

| | as routed | tool |
|---|---|---|
| Blocked decoupling | 1 | 0 |
| Missed `near` rules | 2 | 0 |
| Mean route pin → capacitor | 1.89 mm | 1.26 mm |
| Signal tree length | 476 mm | 489 mm (+3 %) |
| Power HPWL | 240 mm | 233 mm (−3 %) |

Design intent that the nets do not show is said with rules: D3 and C19 next to J7 (input protection), R11 next to Q4
(gate resistor). With `near`, all three comply.

### Conservative mode (M1)

For placements done by hand: it starts from the current one.

- What complies where it is stays (fits, edge, zone, outside, barrier, foreign copper, decoupling not blocked). What
  does not is placed again.
- In the improvement, what complied only moves if it gains more than `threshold` (3 mm of cost) plus 0.5 per mm it moves
  away, and never more than 5 mm unless a rule demands it (F10; without it a diode went 59 mm away "because it gains").
- What only misses a `near` is reviewed one by one, measuring again, least-tied first (F4). If there is no better site,
  it stays.
- What complies may still move aside, by up to 0.3 mm, if a pad next to it has no way out (F69).
- The sites of parts not yet placed are reserved, so nothing ends on top of a part that "stays" (F15). `place` warns if
  the proposal creates overlaps that were not there.
- A pad on foreign copper first tries the smallest nudge (0.05 mm grid up to 0.5 mm, same rotation); a short circuit
  never stays (F26).
- A feedback-pin resistor that complied does not move away from its pin (F8).
- A part that belongs at a pin (F75, F77) has to gain three times as much to move, as the cost counts that pin three
  times. Without that, four capacitors 2.3 mm from their pins moved to 0.6 on a finished board. For a resistor of a weak
  node (F77), of an RC filter (F82) or of a branch (F87) that gain has to come from the track of the node, all of it:
  each one pulls to the pin on its own, but the track goes from one to the next. On a private board one of two side by
  side moved 4.6 mm nearer the pin, and the node was as long as before.
- A part does not move to a site where it breaks more "near" and "separate" rules than where it was (F76), however much
  nearer it gets to one it cannot meet.
- The two series parts of a differential pair that are side by side (F64) stay so: they move together or not at all.
  Those that are not are told by `measure`, and are no reason to move them: on a routed board, two filter resistors
  1 mm off level were not worth it.

On BY1515, conservative mode changes 3 parts out of 47 (constraints missed 2 → 0, blocked decoupling 1 → 0).

## Questions

What the tool cannot tell from the board, as a list with the rule to write for each answer (F92,
[questions.py](src/kicad_placement/questions.py)). They were sentences in the warnings, some only in `place`, and the
protections' were nowhere. The assistant had to work out the rule from the sentence.

- **What is asked**: which part a capacitor goes with, if a pin of another IC is as near as its own (F91) or, for a bulk
  one, if its owner in the schematic is in doubt (F19); which pin the capacitor of a reset shared by two ICs goes to
  (F22); which gate a resistor goes next to, if its net reaches several (F24); and which connector the line of a
  protection comes in by, if it goes to several and none, or more than one, takes a cable (F79, F98). A protection whose
  line reaches no connector is not asked about: there is no answer to offer. Neither is a converter and its inductor, as
  both answers are the same pad (F86).
- **Each answer has its rule**, a `decoupling` or a `near` of 5 mm: designers put a gate's resistor 2 to 5 mm from it. It
  also has the distance on the board that was read and the one in the schematic. Those are hints: for 100 nF the
  schematic is not to be trusted, as they are drawn in blocks. The pin the tool took is always one of the answers.
- **One question for the capacitors of a net with the same candidates**, though each may have its own answer. The one
  whose candidates are farthest apart goes first, because its answer moves a part the most. The answer of an MCP tool
  has the first ten, and the JSON has them all.
- **Not asked if the board already answers**: the part is within 6 mm of one candidate and the next one is more than
  twice as far. Whoever placed it there knew. `place` from scratch does ask, as it does not look at where the parts were.
- **`settled`** in the rules closes a question when what the tool does is right and there is no rule to write, with the
  reason. The pin of that capacitor is not counted as ambiguous either.
- **They change no placement**: the tool goes on with its choice, as before. On 65 boards without their rules, `measure`
  asks 77 questions and `place` from scratch would ask 131. Every answer, written as a rule, closes its question and is a rule
  that can be applied.

An isolation clearance of the `.kicad_dru` without its `barrier` is a question too, the first one, and `place` refuses until
it is answered (F94, [below](#from-the-kicad_dru-to-the-barrier)).

### Adding the rule of an answer

`add_rules` (F93, [add_rules.py](src/kicad_placement/add_rules.py)) writes in the rules file the rules of the answers, each
with its reason, which is required. The assistant used to edit the file by hand.

- **All or none.** The file is replaced in one step, and only if it reads back as the old rules plus the new ones.
- **What the board does not have is refused**: a part, a pad, a net, a pattern that matches nothing, a capacitor that is
  not on the net of its pin. When a file is read, those rules are only left out with a warning (F73), because the part may
  come later. When one is written, it is a mistake.
- **What is there is never changed.** A contradiction is refused, and the person decides: another pin for the same
  capacitor; a `decoupling` to one IC and a `near` to the supply pin of another; a rule for a part in `settled`, or the
  other way round; the same `near`, `separate`, `edge` or `side` with another value; a `near` and a `separate` that cannot
  be met at once. The last one counts how far the outline of each part is from its copper, as a `near` measures from one
  and a `separate` from the other.
- **What is not a contradiction**: a capacitor with its ground near one IC and its supply at another part, or a part near
  two others. On 15 rules files of real boards, each of their 840 rules was taken out and added again. Only one was refused, in
  two old versions of a file, and the designer had already corrected it: an output capacitor tied to the pin that senses
  the output, not to the inductor (F49).
- **The text is not written again.** The new rules are put in it with the layout of the ones around them: files have one
  key per line, one rule per line or everything in one line.
- **Reasons** go in the `_why` of the constraint. A `decoupling` only holds the pin, so its reason goes in a `_why` of the
  file, by capacitor. Older versions read these files too, as a key that starts with `_` was always a note.
- **Anchors and exemptions are not added**: they silence what the tool checks.

## Isolation barriers

After applying a placement on BY1515, the user saw R14, C4, C3 and R13 on the isolation strip. That strip is not drawn:
it is the `barrera_tc` rule of the `.kicad_dru` (3.6 mm between the thermocouple side and the rest), which the placer
did not know.

- Constraint `barrier`: `{"type": "barrier", "dru": "barrera_tc", "min": 3.6, "nets": […], "footprints": […],
  "classes": […]}`. The tool proposes it from the condition of the `.kicad_dru` (F94, below).
- The domain's region is the outline of its copper zones. Pads of a domain part go inside it; pads of a foreign part at
  ≥ `min` from it; copper at ≥ `min` from the other domain's pads. Measured with pads, not courtyards. Bridges (parts
  with pads on both sides: isolators, isolated converters) do not count.
- With both planes drawn and a moat between them (F23): a foreign part next to the barrier has each pad centre inside
  its plane; a domain part has its centres inside its plane and its pads at ≥ `min` from the foreign one. Without any
  zone (a board placed from scratch), new sites keep `min + margin` (1 mm by default) from the other side's copper.
- `place` refuses unless forced (M2) if the `.kicad_dru` has a clearance ≥ 1 mm that no `barrier` covers. `measure` asks for
  the `barrier`, or warns if the condition does not tell it. The message gives the constraint to add, with `min` already
  filled in (F29).

### From the `.kicad_dru` to the barrier

Only the name and the distance of each clearance used to be read, and the assistant translated the condition. Now it is read
too (F94, [dru.py](src/kicad_placement/dru.py)). What it does not understand counts as "it could be", so with a doubt `place`
goes on refusing.

- **Read as KiCad 10 does**, tried with its DRC on copies of a public board. It is not always what it looks like. A and B are
  interchangeable, so there is no need to write the condition both ways. `||` goes before `&&`. `==` takes wildcards and
  ignores case, while `memberOfFootprint` and `hasNetclass` take wildcards but not another case. A net with a net class is in
  `Default` as well. On 60 random conditions, the pairs of pads that the tool finds are those of the DRC.
- **What does not depend on where the parts are needs no barrier**: one of the two items has to be a zone, whose fill keeps
  away on its own, or both have to be pads of the same part.
- **The sides come from what the condition says that an item is**: its nets, classes and footprints. What it says that an item
  is not is the other side, or an exception. Each side is made into a barrier and checked with the pads of the board, by
  pairs: it has to keep apart all that the condition does.
- **All the sides that do are answers**, first the one that asks the least in excess, and its `note` says of whom. A barrier
  cannot make exceptions: `B.NetClass != 'HV_LOW'` lets that class come nearer, and the barrier does not. If no side is
  enough, the best one is offered, and the note says what is missing: the nets of a side apart from each other.
- **In an `||` about the same item, all its parts go in the side**, even one that changes nothing today. After a change in a net
  class the barrier would fall short, and nothing would say so.
- **Measured** on 65 boards without their rules: 12 clearances on 8 of them. Four need no barrier, and the other eight are seven
  questions, as two of them are the same one with A and B swapped. The sides are those written by hand on BY1515 and on a
  private board. All the answers can be added, close their question, and let `place` run.
- **Not looked at**: a later rule of the `.kicad_dru` that takes precedence over an earlier one, and whether a rule is only
  about tracks. In both cases it asks for a barrier that may not be needed.

## Apply

`apply` takes the JSON of `place` (`placed`), `orient` (`rotations`) or `texts` (`texts`, see below) to the open board, in
one commit, without saving:

1. **Before**: the open board must match the measured file footprint by footprint (1 µm, 0.01°); otherwise nothing is
   applied. Parts that get a new position do not count (a proposal can be applied on top of another); parts only
   rotated do, and so do parts the proposal leaves where they are (F31: conservative mode lists them too, and a part
   moved by hand in KiCad went back to its place in the file without a word). `force_mismatched` applies anyway; the
   parts moved by hand that go back are then listed (`moved_back`).
2. Locked parts, repeated or missing references: not touched, reported (`locked_refs`, `not_found`, `duplicated`; `place`
   and `orient` leave the repeated ones where they are, F107);
   locking a part is the user's decision, so it does not make `ok` false.
3. Parts with connected tracks: refused (`routed`), unless `force_routed`. The two are accepted separately (F63): on a
   routed board this one is always needed, and it must not hide that the board has changed.
4. **Reference texts** (F97, `silk.relocate`), in the same commit, unless `keep_texts`. Another place is looked for when
   the text of a part that has moved clashes, and when a part that has moved is now under the text of one that stays. A
   text covered by the body of a neighbour counts as well: the DRC does not see it, but nobody can read it on the
   assembled board.
   - The place is up to 2 mm from the part, level or upright: the nearest one, and not nearer to another part than to its
     own if it can be helped. The texts with fewest places choose first, and one left without any may move one or two
     others aside.
   - A text may take the place of another that is to leave. If that one then has to stay, the first looks again, and with no
     other place it stays too (F109: it was left over the other, and nobody said so).
   - The texts are taken as KiCad has them now, not as in the file. The hidden, the locked and those of locked parts are
     not touched, nor are the clashes there were between parts that stay.
   - With no place, it stays where it goes with its part and is listed (`texts_no_room`). Hiding it or making it smaller is
     the user's decision.
5. **After**: the pads of the moved parts are read back and compared with the model (1 µm), and so are the texts; each
   footprint keeps its graphics, pads and 3D models (F17, F27).

Tested in Docker against KiCad 10.99 headless (`tests/test_apply.py`: 0°, 90°, 270°, rotation only, a part on the back
side; 45° on a chip capacitor, a SOT-23, a part with an arc and circles and a connector on the back side with 38
through-hole pads, every graphic within 1 nm of where it was in the footprint; deviation 1 nm; the saved file read back
matches pad by pad; applying an `orient` proposal twice is refused, because the rotated part no longer matches the file;
a `place` proposal applied twice changes nothing the second time; every reference text is saved where it was sent) and in
the KiCad 10 GUI (the 47-part placement of BY1515 in one commit, undone by one Ctrl+Z).

### The reference texts on their own (`texts`, F109)

The step 4 leaves alone the clashes between parts that stay, as they are the user's. `texts` (`silk.tidy`) is for them: on
a board already placed, it looks for another place for the references that clash, are outside the board (F106) or are
covered by the body of another part. It is a separate action, and not an option of `place` or `apply`, so that nobody gets
texts moved without having asked for it, and the user sees them before.

- The search is that of step 4, with every part where it is. The texts with nothing wrong stay, unless one has to move aside
  to make room. Doing it again on the result moves nothing.
- **The reference of a locked part moves**, by the designer's decision: locking the part is not locking its text. If the text
  itself is locked, it stays. KiCad takes that change through the API, and the part stays locked where it was, also in the
  saved file (checked on 11.0.0-rc1).
- Not touched, and told in `not_touched` with the reason: the locked texts, those of the parts that share a reference (F107)
  and those of the parts all outside the board, which are not placed yet.
- `covered` counts the references under the body of another part. `measure` does not tell them, as the DRC does not.
- **Applying it**: the places were looked for on the file, so the open board has to match it in the texts that stay too, not
  only in the parts. With `force_mismatched` it goes on, and the text of a part moved since then is not touched, nor one that
  is now hidden. No part is in `applied`: the texts are in `texts_moved`. With `keep_texts` it is an error, as nothing would
  be left to do.
- On 64 boards it moves 311 texts: the clashes go from 450 to 17, the references outside the board from 10 to 0 and the
  covered ones from 84 to 7. Twelve have no place. It takes 0.1 to 5 s, and about 30 on two boards of over 1000 parts.
- Ten of them were applied through the API (11.0.0-rc1, no window, on copies), saved and read back: each text is where it
  was sent, no part moved, and applying it again changes nothing. What KiCad's DRC still tells is of the texts that version
  turns (see "IPC API, what was learned"), of those with no place and of one over the drawing of its own part.

## MCP server

- Official `mcp` SDK 2.x (`MCPServer`, stdio). Tools `measure`, `orient`, `place`, `texts` (they propose), `add_rules` (it
  only adds to the rules file) and `apply` (marked destructive). The first four return a summary, one line per problem
  (always naming the parts: F1), warnings and paths, and the first three also questions and an image, which is not returned,
  only its path.
- Outputs next to the board, in `placement/<board>.<action>.{json,png}`; rules in `placement/<board>.rules.json`.
- The server's instructions carry the rules format ([rules.py](src/kicad_placement/rules.py), `FORMAT`): an assistant
  that only has the MCP server has no README (F29).
- The rules file is checked when read: an unknown key or constraint type, a missing key or a value of the wrong kind is
  an error that names it and shows the expected form. Before F29, unknown keys were ignored without a word.
- A constraint that names a part or a pad that is not on the board is not an error: `verify.applicable` leaves it out,
  with a warning that says which one and what is missing, and the rest are applied (F73). A `separate` goes on with the
  names that are there. An `edge` on a board with no outline is left out too. A `barrier` never is: it is about safety.
  A pattern that matches nothing gets no warning.
- Expected errors (file, format, rules, KiCad not connected or without the PCB editor) become `ToolError` so their
  message reaches the assistant (the SDK hides any other exception's message).
- Claude Code does not time out MCP tools for ~27 h by default, so a placement of a few minutes fits.
- The CLI and the server share [actions.py](src/kicad_placement/actions.py).

## Performance

Measured with cProfile before each change, and results checked identical afterwards. For F81, by looking at the stack
a hundred times a second instead: cProfile charges small functions called millions of times far more than they take.

- Geometry cache: each pad's polygon and each footprint's box are computed once (moving a part creates new objects, so
  the cache never goes stale).
- `Raster`: the copper of the whole side (inflated by clearance + half a track, round corners like the DRC) painted
  once on a label grid (free, net N, several nets). Lifting or placing a part repaints only its area; each routing
  window is a slice of it.
- Wavefront limited to its box; the candidates of the fast filter are on a global grid, with integer keys.
- The wavefront's cells are the bits of one integer, and a step is a few shifts and an "or" of the whole window (F62): 5
  times faster than with numpy arrays; in 1500 random windows it only differs where the other one gave up too soon
  (F62). With the exits of each part kept from one site to the next, and the keepouts looked at only where their boxes
  touch, a full placement takes about a quarter less where F62 has little to do, and up to a third more where it does.
- Which side of an isolation barrier a net is on is looked up in its patterns once (F66), not for every pad of the board
  at every site: that was a third of the time of the small shifts on a private board with a barrier (82 to 53 s).
- Parts turned off the 90° steps, and bodies that do not fill their box: the pairs whose boxes touch are measured with
  separating axes in numpy (two convex shapes do not overlap if their projections on the normal of some side do not),
  all at once. First along the normals of the part being placed (a capacitor has two, and they leave almost only the
  pairs that do clash); then, as sure without more, the pairs whose inner circles overlap; the rest along the normals of
  the obstacle. A site is out at its first clash. Each part keeps its convex pieces; those of an obstacle in a few (up
  to 8: a concave body cut) are all tried, all obstacles at once, and the pads of a header on the other side are looked
  for by their left sides instead of trying all 38. With shapely, pair by pair, BY1515 turned 45° took 199 s to place,
  168 of them there; obstacle by obstacle, 35 s; now 30 (22 upright). Upright, first the boxes of the bodies that fill
  them, and the shapes only at the sites that are left: 1–5% more time (BY1515: 13.2 → 13.9 s, PRUEBA_INA: 21.6 → 22.8),
  and 0–2.5% more cutting the concave bodies. Splitting the matrix of sites × obstacles into those two groups by copying
  its columns cost 15% instead. Checked against the separating axes pair by pair and against shapely in
  `tests/test_place.py`.
- Foreign copper: a tree of enlarged boxes (one query per part), then a bounded distance in numpy between each pad's box
  and its "cross" (the box without corners), with vias and straight tracks as segments; shapely only between the two
  bounds and for arcs. A pad turned off the 90° steps is measured in its own axes: along the board's, its box was twice
  its size and it had no cross, and on PRUEBA_INA turned 45° shapely measured 1.1 million pairs instead of 74,000.
- What does not change the result is not computed (F81):
  - Sites: the quick filter was run in full on every site where a part might go (thousands, for each part and turn), and
    only the cheapest few dozen were used. Now the fast checks and the quick cost come first (`_first_filter`), and the
    slow ones (bodies that do not fill their box, barriers, keepouts, foreign copper, tracks crossed) are made on the
    cheapest 1024, then on 4 times as many, until there are enough (`_cheapest`). What is left to add to a cost is never
    negative, so a site is taken only when no other can come out cheaper: the order is the same, ties too. First of all
    go out the sites where the part is not even in the box of the board (on a large one, three of every four).
  - Boxes against the outline and the keepouts: with the shape cut in squares (`Tiles`), a few sums tell that most boxes
    are wholly inside or outside; shapely measures the rest.
  - Wavefront: every 12 steps it drops the rows it cannot reach by then, and those from where it cannot get to the end
    with the steps left; `path`, the columns too.
  - Kept from one time to the next: in each part, the cells its copper takes, its pads on each side of a barrier and
    those a rule names (moving a part creates new objects); for a board, the cells inside its outline; for the tracks
    laid together, the walls round each one, and what their boxes say is far apart is not measured.

  Placed from scratch, seven boards take 27 to 50% less time, and in `conservative` five of them 42 to 74% less; the
  largest (279 parts), 28 and 26%: there, most of what is left is the group search itself. Measuring and turning, 15% less
  on 64 boards. Positions, rotations, reports and metrics come out identical, bit by bit, on those nine boards, on the 64
  and on 40 made at random. Each shortcut is checked against the whole computation in `tests/test_shortcuts.py`.

BY1515: full placement ~30 s, orientation ~7 s. A board with 145 passives: ~3 min for a full placement. (0.1.0a1, CLI
times including reading the board.)

## Known limitations

- The decoupling "rail" is calibrated on few cases; the weight of the "on the path" term on one (C8).
- Test points move only by rule; they need their own criterion (pairs, "pad on the track").
- Rules that depend on a track ("next to the RMII track") and routing notes are not modelled.
- With a thermistor (TH1) in a divider, its resistor is placed by track length (F77). Which pin drives a line is known
  only by the types of the pins: without them (a KiCad 5 board), or between two bidirectional pins, a series resistor is
  placed as before. To a connector, or to inputs only, one bidirectional pin is enough (F83).
- A `near` that names only the IC ("R56 within 1 mm of U1") leaves the resistor beside it, not at its pin: two are 9 and
  11 mm from theirs on a private board. Name the pin (`U1:53`), or drop the rule and see where F83 puts it.
- A transistor is known by its reference (Q): one called T or TR, or two in a package called U, may still keep the
  capacitor of an IC (F84).
- The dividers read by neighbouring pins are placed at once only if that adds no crossing (F85). If not, some of their
  resistors stay 5 to 9 mm from their pins, as on two private boards.
- The resistor of an RC filter (F82) is known by being the only one on the net of its capacitor. With two there, or with
  a second capacitor in series, they are placed by track length.
- A branch (F87) is measured to the pin of the IC, not to the nearest point of the line: with room only a few mm from
  the pin, it may not be the shortest stub. A pull-up at one end of a line is not moved: the line is laid up to there
  anyway.
- The resistor that sets a pin (F80) is known by being alone on it: one in series with a capacitor, or two in series or
  in parallel, are placed by track length.
- A protection (F79) is known by its name, its part number or its description only: one of a maker that is not in the
  list, with nothing else that says it (F98), is placed by track length, and a Zener used as one too (the resistor that
  feeds it goes to it, F103). That an IC comes before it is judged by the gap to where the line comes in, not by the
  track. A connector between two boards counts as any other, although no one touches it.
- A connector (F100) is known by its reference (J, CN, USB, CON, P), its library or the name of its footprint: one called
  X1 whose footprint has only the maker's part number is taken for an IC.
- The copper that joins the pads of a net tie is taken as the shape around them; one drawn wider than its pads is not
  read.
- One side; anchors are not placed; flipping through IPC is untested.
- On the silkscreen (F97), a reference over the drawings of its own footprint is not told, though the DRC does. It travels
  with the part, so no placement makes it or mends it, and measured as a box some would be told that do not touch. A text
  in a font other than KiCad's is measured as if it were in that one, and pictures are not seen. `place` does not count
  the room a text needs: what has no place is listed. `texts` is the same: it does not look at a reference that only clashes
  with its own part.
- The mark of pin 1 (F106) is not looked for under the body of the part, which would hide it once soldered, nor is it
  checked that it is next to pad 1 and not to another corner. A dot of 0.25 mm next to a line that the turned drawing
  also has measures less than it is, and may be told as too small. A reference that is hidden or on a layer that is not
  printed is not told: it is taken as meant.
- The switch node (F47) is measured by its gap only, and a converter's loops (F49) by the gap from each capacitor's
  ground pad to the converter's ground pad: no loop area, one layer, and the ground through the pour.
- The output of a converter (F86) is known by its inductor only when the converter has a ground pin on its rim (F49).
  With its ground only on the pad below, a net without a supply's name is not seen as one. `measure` and `orient` still
  take the bulk capacitors of such a net for plain parts: `orient`, run after `place`, may turn one.
- A ferrite bead with L as its reference is known by six series of part numbers (BLM, MPZ, MMZ, FBMH/FBMJ, CBW, 742792)
  or by an impedance at a frequency as its value.
- An RF inductor whose value is a part number of a series not in the list (F96) is known only at a radio's pin with a
  name that says so. Farther along the line it is a plain part, and the network ends there.
- A single series part of an RF line (M6) is looked for along the line, rounded to 45°, at any distance, and only then in
  the other angles. Where the diagonal does not fit nearby, it makes the line longer: on two boards, the 47 pF between a
  GNSS module and its U.FL goes to the other side of the connector (6.2 mm of line instead of 4.7).
- The order of the tracks leaving an IC (F44) is judged by angles round it and straight stretches, without obstacles
  and on one layer; the pairs placed again together are those of a crossing, not a whole side. The longer track of a
  supply ferrite between two pins of one IC (F50) is taken to leave by a via, without counting the via or its length
  on the inner layer.
- A part tied by a rule leaves room (F53) only for capacitors already bound to a single pin near what the rule
  names, and judges their site with what is placed so far: a capacitor placed before them may still take it. The
  improvement pass may move the part back next to the capacitor, but not onto its site.
- A `near` missed by the site chosen is looked for again (F54) only within 0.25 mm of it and with the same rotation.
- A SoC's DC/DC (F55) is known by an inductor back to a `power_out` pin of its IC: a symbol that draws that pin as
  `power_in` or passive makes it a plain buck. A supply-filter resistor (F56) is known by its value and its nets, not
  by the schematic's intent: a 47 Ω in series with one IC's analog supply counts, one of 120 Ω does not.
- The parts searched at once (F58, F59) are up to 5, or 8 if that is not enough (F61), and only where a rule stays
  broken, a pass is too narrow or a track goes round; a beam search may miss a way that exists. It takes 10 to 35 s per
  group, and up to 80 s for a wide one; one of F62, 4 to 60 s, and up to as much again if it frees nothing (F66).
- A broken rule may cost one detour more, however long (F78): the tool does not know which of the two matters more.
- When the rules of a group do not all fit (F67), the parts are looked for only up to 1 mm further than each rule allows.
  Which one gives way depends on how many are left broken and on the cost, not on how much each matters to the circuit:
  the tool does not know that.
- The way of a single track (a capacitor's, or that of a `near`, F61) is looked for only on F.Cu, 0.2 mm wide with 0.2 mm
  of clearance, whatever the net class: where the board allows less, one that fits may be told as having no route. It is
  rare. Of 2074 short tracks that run whole on F.Cu on 17 routed boards, 2 were given no route and 28 a longer one; with
  each board's own clearance, 1 and 26.
- The tracks laid together (F62) are the short ones, up to 6 mm: a long one that goes through the same place is not seen.
  Straight and 45° stretches on F.Cu only, without vias; the ground is left to the pour. In 3 of 31 ways of placing a
  crowded group that a slower router laid whole, it left one out. The parts at the ends of such a track may be all fixed,
  or their rules may leave them no other place: then the track stays told, and it is for the designer to choose which one
  takes the via.
- The placer frees most of the pads shut in (F65, F69), not all of them, even where there is a way. `measure` looks at
  each pad whose net goes farther (F68) on its own, so two that need the same place for their vias are not seen.
- Differential pairs (F64) are known by the names of their nets only: two lines called A and B are not seen. It places
  their series parts, two by two. It does not match lengths, nor keep the pair's gap or impedance, and other parts on
  the lines (terminations, or ESD diodes other than at the connector, F79) are placed as before.
- A pass (F59) is measured between two pads, for tracks of 0.15 mm with 0.15 mm on each side, whatever the net class: a
  wide supply needs more. Only the tracks from an IC to a part at most 6 mm away count, each along its shortest way; two
  that share a pass in different places are not added up, and the ways through a via are not looked for.
- RF, after M5–M9: M6 sees a line only when the parts at both ends are placed, and M7 only when both ends of the
  choke's line stay where they are. A matching network (M9) is laid only when its IC and its end are fixed, along
  the IC's axes (no diagonal lines), and turning at most where the end or a blocked way asks for it; the line is
  not a 50 Ω track, and the ground vias of its shunts are left to the copper pour.
- Repeated sheets (M8): the first copy is placed without knowing it will be copied, and it is the one with the
  lowest reference, not the best one. A copy flipped to the other side, or whose fixed parts were not placed alike,
  is placed part by part. Channels drawn without a repeated sheet (copied by hand in the schematic) are not seen.

## Out of scope (for now)

Placing anchors (annealing, several candidates with their score); double-sided placement; RF beyond M5–M9:
antenna keepouts drawn by the tool, ground via fences, track widths and impedances.

## Field failures

| | What failed | What changed |
|---|---|---|
| F1 | problems without part names | every problem names its parts (`actions.who`) |
| F2 | a THT part on the other side counted as an overlap | the other side takes only its pads, like the DRC |
| F3 | pads on vias | vias and tracks are read; pads keep the clearance |
| F4 | conservative moved both parts of a missed `near` | reviewed one by one, least-tied first |
| F5 | outline not closed by tiny gaps | endpoints < 0.01 mm joined; "doubtful outline" warning |
| F6 | roundrect and oval pads measured as boxes | real pad shapes |
| F7 | fine pitch: pads merged in the local route; a capacitor as another's rail | inflation capped by the gap; own-pin rule |
| F8 | feedback resistors placed far from FB | FB pin as a weighted target; never moved away from it |
| F9 | edge rule differed between measure and place | copper ≥ 0.5 mm and passive courtyard inside, in both |
| F10 | conservative sent parts far "because it gains" | 5 mm radius unless a rule demands it |
| F11 | touching pads of the same net as overlap | not an overlap |
| F12 | pull-ups and dividers taken as the rail | rail = source, plane or same-pin chain |
| F13 | capacitors assigned to the wrong IC; ICs without decoupling unseen | maximum matching; "IC without decoupling" |
| F14 | cost shown differed from the placer's | same function and assignment |
| F15 | a part placed on the site of one that later stayed | sites of pending parts reserved |
| F16 | measure after placing used another assignment | the placer's assignment |
| F17 | apply lost 3D models (kipy) | rotation only when it changes; models checked |
| F18 | keepout areas ignored | read and enforced everywhere |
| F19 | bulk capacitors of a buck converter sent to another IC | buck detection, sheet and schematic owner |
| F20 | decoupling without room left off the board | reserve, as close as possible |
| F21 | a later capacitor blocked an earlier one | blocked decoupling re-placed at the end |
| F22 | the reset capacitor placed next to the driver | reset pin of the receiving IC as target |
| F23 | parts in the moat between isolation planes | plane-aware barrier; margin without zones |
| F24 | gate pull-down far from the gate | control pin as target |
| F25 | pads placed on tracks of other nets | tracks at the class clearance; own routing excluded |
| F26 | conservative: a short lost its site or stayed | minimal nudge first; a short never stays |
| F27 | applied rotations differed from the library by 1 nm (kipy) | exact 90° rotations, KiCad's rounding at other angles; footprint shape checked |
| F28 | the doubtful-owner warning did not say where the capacitor went | chosen pin and why in the warning (since F92, in the question) |
| F29 | with only the MCP server, an assistant could not write a barrier: no format in sight, wrong keys ignored | format in the server's instructions; rules checked when read; the refusal gives the exact constraint |
| F30 | a part placed by a `near` only said "pads towards their net" | the reason gives each `near`, measured where the part ended up |
| F31 | `apply` put back, without a word, a part moved by hand that the conservative proposal leaves | parts left where they are are checked against KiCad too |
| F32 | right after updating the PCB from the schematic, `measure` blamed the outline, its 61 edge lines hid the ICs without decoupling, and it gave an area in mm | "not placed yet" warning and one problem line for them; the area outside in mm² |
| F33 | an enable pin tied to the supply taken for a pin to decouple: a regulator's input got no capacitor | enable pins are not targets; served by kind; pins bound to another capacitor left to it; share a pin rather than go far; two capacitors of one pin placed the other way round |
| F34 | a capacitor with a `near` to another passive also taken for the decoupling of the nearest pin: it searched only within 5 mm of that pin and broke the `near` | a `near` to something that is not an IC makes it not decoupling, unless a `decoupling` rule says otherwise |
| F35 | a capacitor tied by a `decoupling` rule to a resistor's pin was placed before the resistor, without its pin: it broke the `near` of another capacitor to that pin, and the rule of the large one went unused without a word | a capacitor tied to a pin of a part placed in the same run waits for that part |
| F36 | the proposal depended on how the parts lay before placing: from the same pile at 0° or with the rotations of the finished board, 21 parts of PRUEBA_INA ended up a few millimetres apart, with the same score | a pose depends only on where it goes; the route grid is global |
| F37 | with only some parts movable, a capacitor left where it was did not count as the decoupling of its pin: a capacitor of one channel went to a pin of another channel, 120 mm away, which already had its own | what does not move decouples its pin before anything is placed |
| F38 | with ICs on both sides, each capacitor went to the IC on the other side, where it could sit right under the pin | a pin on the capacitor's own side first |
| F39 | without pin types (a KiCad 5 board), the pull-ups of a resistor network counted as IC pins and took capacitors from the ICs | a resistor network is not an IC |
| F40 | with its output going to a file on Windows, the CLI wrote in cp1252, which has no Δ or →, and stopped at the first line | the CLI writes UTF-8 |
| F41 | KiCad's 0201 footprints (and many QFNs) carry their paste apertures as pads of their own, with no number and no copper: a 0201 capacitor had 4 pads and was not a passive, so it was never placed | a pad with no copper layer is not a pad (a hole is) |
| F42 | values with the multiplier letter as the decimal point (IEC 60062): "4n3" was no inductance and "1p5" was 1 pF | 4n3 = 4.3 nH, 2u2 = 2.2 µH, 1p5 = 1.5 pF |
| F43 | a capacitor re-placed because it was blocked blocked the next one, which also blocked an anchor capacitor; a quarter turn in place freed both | after re-placing, blocked capacitors and the placed rails of blocked fixed ones try their quarter turns in place |
| F44 | the capacitors and the inductor of a QFN's DC/DC went in an order that crossed their tracks (the input one, whose rail goes on, on the right; the others below); another capacitor went behind the TCXO, across its track; nothing measured it | `measure` counts the tracks that cross leaving an IC; the placer pays 3 mm per crossing and places crossed pairs again together |
| F45 | the orientation at the end turned a capacitor's pad away from the inductor pad a `near` tied it to | `orient` does not take a rotation that makes a `near` of the part worse |
| F46 | an `outside` for C*, L*, R* (a path kept free next to a chip) made every part of the RF networks a ruled one: they were laid from their antennas backwards, 4 to 6.5 mm from the reference layouts | only a `near` or a `zone` lays a network from its far end |
| F47 | the inductor of a GNSS chip's DC/DC (its switch pin `power_out` in the symbol) was placed like any part, after the capacitors of the next pins: its switch pad 3.9 mm from the pin, 1.2 mm with a `near` of 1 mm | `measure` reports each switch node; its pad pulls to its pin, and the inductor is placed after the converter's input capacitor and before the rest |
| F48 | a capacitor tied by a `near` from its ground pad to PVSS1 of a PMIC was given another pin of its net 4 mm away (the pins were shared out as if the rule did not exist) and broke the rule; another capacitor took the pin by PVSS1 | a `near` from a decoupling capacitor to an IC names its pin: the one of its net on that IC nearest to what the rule names |
| F49 | the two bucks of a PMIC share their input pin: one input capacitor for both, its ground 3 mm from either PVSS; the output capacitors went to the IC's VOUT pins, which only sense the output (one, tied by a rule, 7 mm from its inductor); the design notes needed seven rules | one input capacitor per converter, its ground pad pulling to the converter's ground pad; the output one after its inductor, at its output pad; both may cover the exits of their IC's pins; a `power_out` pin on its own inductor's output that goes on to other ICs senses it (no capacitor; a rule tying one gets a warning); `measure` reports the loops |
| F50 | the placer moved two ferrites of a radio's supply filters (from its DC/DC output to inputs on the other side of the IC) just beyond 6 mm of their pin, where their tracks stopped counting; counted round the IC, they moved a decoupling capacitor from 0.95 to 2.2 mm of its pin | of the two tracks of a ferrite of a supply filter between two pins of one IC, on nets of its own, the longer one leaves by a via and crosses nothing, near or far |
| F51 | a supply ferrite went 16 mm from the pin it filters: its pads pulled to their nets equally, and any point between the pin's capacitors and the rail's source cost the same | the pad on the filtered side pulls to the pin and its capacitors with a capacitor's weight (they keep the front of the pin), and the rail does not pull |
| F52 | the inductor of a radio's SIMO converter (from LXA to LXB) went before the capacitors (F47) and took the front of VPAX: its 1 µF 2.9 mm from the pin | an inductor between two switch pins goes outside its converter's capacitors: the input one does not reserve its site, and the outputs within 1.5 mm of a switch pin get their capacitor before it |
| F53 | an NTC tied by a `near` to the crystal, placed before the decoupling, took the only gap in front of a supply pin: its 2.2 µF 2.7 mm away | a part tied by a rule leaves free the site of each pending capacitor whose pin is near what the rule names (not on an IC the rule names), if it keeps its rule so and its track does not take that site either |
| F54 | a capacitor with a `near` of 2.1 mm to its pin was left at 2.19 mm: the valid site that kept it was 0.1 mm away, off the placer's grids (0.25 mm, and 0.1 mm next to what the rule names) | if the site chosen misses a `near`, the valid sites round it within 0.25 mm, on a grid of 0.025 mm, where it meets one more are tried, the closest first, and taken if they cost no more |
| F55 | the DC/DC of a radio SoC (DCC → inductor → DECD, an output pin of its own): the input capacitor, its ground bound to VSS beyond DCC, lay across the front of DCC and the inductor went 1.75 mm from it; the output capacitor, bound to the inductor, 2.1 mm from DECD | for an inductor back to a `power_out` pin of its IC, the input capacitor has no ground loop (it keeps F47's reservation), and the output one is bound to that pin |
| F56 | a 2.2 Ω before the VBUS pin of a radio SoC, and its 4.7 µF, stayed 34 mm from the pin, by the PMIC at the other end of the line | a resistor above 0 Ω and up to 100 Ω that feeds the power pins of one IC and their capacitors is placed as a supply ferrite (F51) |
| F57 | the placer did not read the `separate` rules, only `measure` did: a 10 nF 0.75 mm from a crystal (its rule: at least 0.8), and the inductor of a DC/DC met its 2 mm from it by chance | a `separate` costs 100 per mm it falls short, like a `near`, for the parts on either side of it, and `orient` does not turn a pad towards what it names |
| F58 | four capacitors and the inductor of a radio SoC, tied by `near` rules to five pins 0.4 mm apart: two rules broken by 0.15 and 0.27 mm, and a capacitor with no route to its pin; no part, moved alone, fixed one without breaking another | the parts whose rules compete are searched at once (`together.py`): up to 5, a beam search over their sites, measured like the rest; a way stays if it blocks and breaks no more than before and costs less |
| F59 | the output capacitor of a radio SoC's DC/DC, with every rule met, left 0.65 mm for three tracks (switch node, output and supply), where one fits: each had a route measured alone, and the way with the pass free cost the same | `measure` tells the tracks that do not fit in the pass they go through (`passes.py`); the group search of F58 adds their detour, searches again with the pass wide enough, and also starts where a pass is too narrow with no rule broken |
| F60 | on the placer's grid of copper, lifting a part freed a cell or two (0.05-0.1 mm) beyond its copper, and only what touched the copper itself was painted again: its neighbours lost that edge, more of them the longer the run, and a track could go through where it does not fit | everything that touches the cells freed is painted again; a part lifted and put back leaves the grid as it was |
| F61 | a decoupling capacitor met its `near` (2 mm, straight) from behind an inductor, with 6 mm of track to its pin or none, since six series resistors held the front of the row; no rule was broken, so the group search did not start | a `near` met with a track that has no route or goes round by more than 1.5 mm starts the group search too, with up to 8 parts if 5 are not enough; the detour counts in the quick cost, and a way that frees a track may cost a little more |
| F62 | seven parts in front of a radio, every rule met and every track but one with a route of its own: laid together, three of them did not fit. And the wavefront of the local routing gave up after one step that reached nothing new, as every other one is along a pass one cell wide at 45°: "no route" where there was one | `measure` tells the short tracks that do not fit on F.Cu with the others (`joint.py`, `tracks_left_out`); the group search counts them, and also starts from each; the wavefront gives up after two such steps |
| F63 | one `--force` for two refusals: on a routed board it is always needed because of the tracks, and it also accepted a part moved by hand, which went back to where the file has it; the report did not tell it from the parts the proposal moves (issue #1) | `force_routed` and `force_mismatched`, each refusal names its own; `moved_back` lists the parts that went back |
| F64 | the series resistors of a differential pair, placed one at a time, ended up apart and not level: 3.3 mm on the board of the report, 5.9 mm with another pair between them and 51 mm on private boards (issue #2) | the two are placed as one part, side by side, in the order of the IC's pins (`pairs.py`); `measure` tells the pairs that are not (`pairs_apart`) |
| F65 | the supply pin of a radio, between its inductor's track and a capacitor: its own track did not fit on the front, and there was no room for a via either, so with the placement finished it could not be routed; the tool said only that the track needed a via | `measure` looks for a place for the via of each track left out, and tells the pads that have none (`pads_shut_in`); the placer frees them, first by moving a part or two next to the pin aside by up to 0.3 mm, then by placing the group again |
| F66 | a short track left out where one part 0.05 mm aside would let it through: the group search looks at the sites of a grid and found nothing better | when the group search frees nothing, one or two of the parts next to the track are moved aside by up to 0.3 mm, as F65 did only for the pads shut in |
| F67 | two capacitors tied to neighbouring pins, with no room for both to meet their rules: the group search looked for each part only where it meets its own, found nothing and left them further from their pins than needed. The same when one part of the group had no site at all | when nothing is found, a second search lets each part go up to 1 mm further than its rule allows, or stay where it is; a part with no site stays, and the others go on without it |
| F68 | a pin next to a crystal's, with the crystal's track going past it 0.7 mm away: no way out on the front and no room for a via. Its net went across the board, so no check looked at it, and it was found with the routing already begun | `measure` looks at every pad that has to go farther than the short tracks, and tells the ones with no way out (`shut_in`, counted in `pads_shut_in`) |
| F69 | a pin with no way out (F68) was only told: with the placement finished, `place` left the crystal that shut it in where it was, and it had to be moved by hand | the placer frees these pins too, moving one or two parts next to them a little; in `conservative` also those that comply, up to 0.3 mm and only for this |
| F70 | on a routed board, `measure` said that two decoupling capacitors were blocked by their own ground pad, and there was nothing wrong with them. The track of one was already laid, straight; the other was measured towards the capacitor of another pin, because the module they decouple has a power output and counted as the source of the net it only consumes | a way whose track is laid straight is not blocked, nor is the way to a capacitor that the power does not come from |
| F71 | whether a capacitor's own ground pad is in the way was judged with KiCad's default track and clearance, 0.2 mm each, whatever the board. With 0.15 mm of clearance, `measure` told as blocked a capacitor whose track then went straight. With supply tracks of 0.4 mm, it missed two that had to go round. And on a board with its parts still beside it, it told 42 capacitors as blocked, over 40 mm away from their pins | the clearance and track width of each net's class are used; nothing is blocked where there is no way on the front, or beyond 8 mm |
| F72 | on the input pin of a converter, the 10 µF took the site at the pin and the 100 nF went behind it, 1.95 mm away; on finished boards the small one is nearer | when the bulk one ends up nearer, the two are placed again as a pair, the small one nearer the pin; not if a "near" rule ties either of them |
| F73 | on a board just created with its project, before the parts are brought from the schematic, `measure`, `orient` and `place` stopped with an error of a library's that said nothing ("Array should be of object dtype"); eight private boards were like that. A constraint naming a part that is not on the board stopped them too, with only its reference (`KeyError`) | they say that the board has no parts and which KiCad menu brings them. A constraint naming what is not there is told and not applied, as `decoupling` rules already were, and the others are |
| F74 | on a board already routed, placed again from scratch, the small parts took the room left between the tracks, and an inductor, two diodes and four large capacitors found none. They were left where they were, no one counted on them, and the others went on top: 14 overlaps, on another board shorts too. `place` said not to apply it | a part without a site takes it from others not larger, that are placed again; if there is none, it stays where it was and the others go round it |
| F75 | placed from scratch, the resistor in series with a clock went anywhere along its line, up to 59 mm from the pin that drives it (the designer: 2.2), and the capacitor that filters an ADC input 24 mm from its pin (1.0): for track length, any point of a line costs the same | series resistors at the pin that drives the line or at the gate, capacitors between two pins of an IC at both, and filter capacitors at the pin that reads them pull to that pin like a feedback resistor |
| F76 | on a private board placed from scratch, two net ties went to the same site, pad on pad: a short between four nets, and `measure` said nothing. Neither of them looked at net ties, as they have no body: other parts could go on top of them too | they count as obstacles and are measured by their copper: under a part or touching their own net they are fine, on another net they are an overlap. `place` leaves them outside the courtyards, unless a "near" between pads asks for less. With them in the way, conservative also moved a shunt off the net tie a rule puts it at, to be a little less far from another: it no longer breaks more rules than it did |
| F77 | placed from scratch, the pull-down and the series resistor of a boot pin went 32 and 34 mm from it (the designer: 1.2 and 2.3), and the divider of an ADC input 22 mm (5.2): the weak side of a resistor and the driven one cost the same in track length. Conservative also moved such resistors from where the designer had them | the resistors on a net that only resistors of 1 kΩ or more hold, read by a single pin, pull to that pin |
| F78 | on a crowded private board placed from scratch, two resistors stayed at 2.24 and 2.88 mm from pins where a rule asks for 2.0 at most: each way that met both rules left one more track going round something, and the group search took none of those | a way that meets a rule may leave one more detour, but not a track without a route nor a capacitor blocked. If none serves, the search is made again with the capacitors of the pins between those of the rules in the group too, and with loose parts from farther away |
| F79 | the ESD diodes of two USB connectors of a private board, without the rules that tied them, went 54 to 76 mm from them, and one of an SMA input 50 mm (the designer: 0.9 to 3.7): for track length any point of the line is the same, and `measure` said nothing | a protection diode, known by its name, pulls to the connector its line comes in by (or to the fuse behind it, or to the button), and `measure` tells the ones farther than 10 mm |
| F80 | the resistor that sets the current limit of a pin went 10 mm from it (the designer: 2.5), as its other pad finds ground anywhere; two 0 Ω in series with the outputs of a PHY went 11.6 and 17.5 mm from them (4.7 and 2.8); and values with the name of a library ("R0402_10K_1%") were read as 0.04 Ω | a resistor to ground alone on the net of an IC pin goes at that pin; the series ones go to their driver from 0 Ω up; those values are read. A part that a "near" of 2 mm or less already puts at a pin is not pulled any harder |
| F81 | placing the largest private board (279 parts) from scratch took over 20 minutes. More than a quarter of it (up to half, on smaller boards) went into checking in full every site where a part might go, to use the cheapest few, and into computing again what had not changed | only the cheapest sites are checked in full, and what does not change is kept (see [Performance](#performance)); the result is the same, bit by bit |
| F82 | placed from scratch, the resistors of three of the four RC filters of an ADC went 5, 19 and 20 mm from their capacitors on a private board (the designer: 1.9, 1.1 and 4.9), and one of PRUEBA_INA 14 mm (1.6): only the capacitor had a criterion (F75), and for track length any point of the line is the same for the resistor | the resistor pulls to its capacitor, like the parts that belong at a pin, and the capacitor is placed just before it. Not one to ground, in parallel with the capacitor, nor an LED's |
| F83 | placed from scratch without their hand-written rules, the seven resistors in series between a processor and a connector went up to 59 mm from their pins on a private board: the pins are bidirectional, and F75 asks for an output. With them at their pins, on a denser board the only capacitor of a supply pin lost its site: without one within 5 mm, it was placed after every resistor | a resistor of up to 120 Ω goes to the only pin that can drive its line (a bidirectional one, with a connector or only inputs at the other end), unless it has a `near`. The first capacitor of the pin a rule names takes its reserve site in its turn |
| F84 | placed from scratch, the 10 µF of the two inputs of a power multiplexer went to the transistors those come through, 13 and 4 mm from its pins on a private board (the designer: 0.6): the schematic draws them nearer the transistors. On another one, a capacitor well placed gave its site to a resistor, to uncross two tracks, and ended 4.1 mm from its pin | a transistor or a resistor network does not own a capacitor if an IC of its sheet has a supply pin on its net. To uncross two tracks, a capacitor does not end more than 2 mm farther from its pin for a part that is not one |
| F85 | placed from scratch, the resistors of four dividers read by four pins in a row, 0.5 mm apart, were placed one at a time on a private board: the first one stood in front of three of the pins, and the last ones ended up 5 to 7 mm from theirs | when one of them is more than 3 mm from its pin, those of the pins next to each other are placed again at once, if they come nearer with no more tracks that cross or do not fit. Nothing else moves |
| F86 | placed from scratch, the 22 µF at the output of two bucks went last, as plain parts, their ground 7.8 and 13.2 mm from the converter's on a private board: the net, U4_VOUT, has neither a supply's name nor a power pin. Where the symbol draws SW as a power output, or the net is called 5V_SW, the bulk capacitors went to the load | the output of a converter is the pad of its inductor away from the switch node, whatever the names and the types of the pins: its bulk capacitors go there, the first one right after the inductor. Not if the converter feeds its own IC. A ferrite bead called L1 is no converter |
| F87 | placed from scratch, the 1 kΩ of a BOOT button went to the button, and left a stub of 49 mm on the line it hangs from, a 50 MHz one of the Ethernet PHY, on a private board (the designer: 4.9): for track length, any point between the two is the same | a resistor that takes a branch off a line between ICs, to where there is none, goes at the IC that receives the line. Not on a slow line (an open output or a capacitor on it), nor if there is no telling which IC receives it |
| F88 | with that resistor there, two capacitors tied to a supply pin of the PHY ended up farther from it. A later search, for a track left out, found how to put them back with nothing worse, and threw it away because it did not free that track | the last search for a track left out, if it frees none, keeps a way that leaves the parts nearer to the rules they break. At the end, each part that breaks a rule is looked at again on its own, and moves if that leaves no more tracks out. Both only to meet one more, or to come 0.1 mm nearer in all |
| F89 | on a private board with the footprints of a reference design, 160 of 245 without a courtyard, `measure` told 73 overlaps that were not there, and the real ones were lost among them. In conservative, `place` moved 43 parts because of them, out of 50. Each of those parts had been given a box 0.25 mm around its pads, in the axes of the board | the outline is assumed as the part is turned, with 0.1 mm around a chip, and without the corners of a part with pads on its four sides. 7 of the 73 are left, 5 of them on a courtyard that is drawn, and conservative moves 16 parts, 7 for an overlap. `measure` tells how many parts have no courtyard and which overlaps are a guess, after the others. A new site leaves the room of KiCad's footprints |
| F90 | on the same board, `apply` said `ok: false` with the parts where they had to be: a capacitor's footprint, converted from another program, had polygons with their first point repeated at the end, and KiCad 10.0.9 drops it | a repeated point is no change. The part is listed in `library_mismatch_risk`, since the library still has the point |
| F91 | the README said that an ambiguous match is told, and `measure` never did: `decoupling_ambiguous` was always 0. The doubt was only looked for in capacitors without a pin, and since the matching (F13) all have one. On 64 boards, 36 capacitors on 9 of them have a pin of another IC less than 1 mm farther than their own, or even nearer | a question (F92) has its two pins and the distance to each, and the report has them in `other` and `other_mm`. A `decoupling` rule, or a `near` to the IC, settles it. After `place`, a pin is in doubt only if it was read from where the capacitor was, not if the placer chose it. The doubt changes no placement: the pin of the matching is still taken |
| F92 | what the board does not tell was said in sentences: the assistant had to work out the rule from them, some were only said by `place`, and the protections whose line goes to several connectors were not told. Once the assistant knew that the choice of the tool was right, there was no way to close the doubt | `questions` in `measure`, `place` and `orient`: the candidates, the pin taken, the distances and the rule to write for each answer. `settled` closes one without a rule. Placements do not change |
| F93 | the assistant had to edit the rules file by hand to write the rule of an answer: it could take away or change what was there, and a wrong pin only came out in the next `measure`, as a warning | `add_rules`: checks the rules against the board and against the ones in the file, and adds them all or none, with the reason of each. What was in the file stays as it was |
| F94 | `place` refused for a clearance of the `.kicad_dru` between a net and a zone, which does not depend on where the parts are: there was no sensible barrier to write, only `force`. For the ones that do, the assistant had to translate the condition | the condition is read as KiCad does. What cannot depend on the placement is left out, and the rest are questions with the barrier written and checked on the pads of the board. In doubt, `place` still refuses |
| F95 | with some ICs still outside the board, `place` from scratch took their parts to the point of the edge nearest to them, up to 94 mm from the pin they were "next to". Those ICs also took capacitors from the ones on the board: seven 100 nF of a microcontroller went to the memory outside, found no room there, and ended at another memory, most of them about 20 mm from their pins | an anchor not placed yet draws no part. What goes only with it stays where it is and is listed in `waiting`, with the reason. On that board, 27 parts wait, the seven capacitors are at the microcontroller's pins, and the mean decoupling route goes from 13.85 to 1.21 mm. Its converters are not measured either |
| F96 | when the value of an inductor was its part number (LQP03HQ2N4B02D), the matching inductors of an antenna were taken for a converter's: six of the ten switch nodes that `measure` gave on a private board. They went next to their pin only for that: with the value written as 2n4 two of them went 5.5 and 6.6 mm away, as the radio's network was not seen as one | the value is read from the part numbers of known RF series, and an inductor at a pin called RFI, RFO, RF or ANT is no converter's. The network is laid from the radio's pin, though the symbol does not say which of its pins is the supply of its output stage. An inductor of nH before a supply pin, with capacitors to ground there, is that pin's filter. On that board the four real switch nodes are left, and the 18 parts of the radio's networks are 0.8 mm from the designer's on average instead of 2.0. Also ferrites of two more makers, and antenna connectors by their name or footprint, with the inductor that feeds an active antenna on their line |
| F97 | the reference texts travel with their parts, and after `apply` they were over the pads and the silkscreen of the new neighbours: with the two public boards placed from scratch, KiCad's DRC gave 64 and 73 clashes of references, to mend by hand one by one | `apply` moves the ones that clash to another place next to their part, in the same commit, and `measure` counts them. On those two boards none is left, nor new ones in conservative mode; saved by KiCad and checked with its DRC (10.0.9 and the 11 nightly of 12-17), with no footprint different from its library because of it |
| F98 | the ESD arrays of an HDMI connector (`PUSB3F96X`) and two diodes with "5V" as their value were not known as protections, on two demo boards; nor were 39 % of the ones in JLCPCB's catalogue, while RS-232 drivers and Zeners were. One behind a 0 Ω link or a ferrite had nowhere to go. An array counted by its nearest line, so a line far from it was not told | the families of the catalogues (86 % of them, 95 % by stock), the field with the part number, and a diode's description. A fitted link, shunt or ferrite counts as the fuse did, and of several connectors, the only one that takes a cable. `measure` counts the farthest line, and tells the IC that a line meets before its protection |
| F99 | after `apply`, the DRC of KiCad 10.0.9 found a bridged jumper of a private board different from its library, and the report had nothing about it: KiCad writes its group of joined pads as "1, 2", and the library has "1,2" | the part is listed in `library_mismatch_risk`, if its group is not written as KiCad does |
| F100 | the TVS of a power jack called DC1, on a demo board, was not measured nor taken to it; and on another and on a private one, nine supply pins of the USB connectors, USB701 and USB1, were told as an IC's without a capacitor | a connector is known by the name of its footprint too, whatever its reference, and there is a single definition for the whole tool |
| F101 | on a private board placed from scratch, the 1 µF of a microcontroller's VREF+ went 15.6 mm away, with room at 1.7: there it covered the exits of six pins, 3 mm of cost each, and two of them were of pins without a net | the pins that KiCad gives an `unconnected-…` net have no exit to keep. That capacitor is now 1.4 mm away, and the mean track to the pin on that board goes from 2.33 to 1.88 mm |
| F102 | on five of KiCad's demos, routed and with axial resistors, `place` ended in an error: "The ordinate (last) dimension should be 2 or 3, got 0" | the pad 2 of those resistors is an oval as wide as it is tall, so it has no straight part, and the cross that stands for a pad in the quick filter came out empty; its corners were made before looking at that. Such a pad now goes with its real outline, like a round one |
| F103 | on a private board placed from scratch, the resistor of a Zener clamp and the diode in series with it went over 80 mm from the Zener (the designer: 7 and 11): their two nets cross the whole board, and nothing said that the three work together | the resistor that feeds a Zener goes to it, and what is in series with it, to the resistor, which until then looks through it to the net behind. The two are now 2.7 and 2.8 mm from the designer's place, without a rule |
| F104 | on a private board placed from scratch, three capacitors of a converter went 7 to 9 mm from their pins, with room next to them: the tracks and vias there were the old ones of those same parts, which the proposal itself left joining nothing | a track or a via counts only while it joins two things that are still in their place. The three are now at about 1 mm. `warnings` says what to delete before routing again. Those left far from their pin get a second turn, and a capacitor of doubtful owner goes to one of its two ICs |
| F105 | on a private board placed from scratch, the bootstrap capacitor of a converter went 6 mm from the switch pin and two resistors of its feedback, 7 and 15 mm from theirs: they go last, and the inductor and the capacitors had taken the room | the parts around that converter are placed again together, and the arrangement that suits them best as a whole is kept, never at the expense of the first capacitor of a pin or of the input one. They are now at 3, 2 and 4 mm; the third resistor of the feedback pays for it, from 5 to 8, and the second capacitor of the output, from 2 to 9 |
| F106 | the silkscreen of a private board had three references outside the board and six parts with no mark of pin 1 that could be seen, two of them dots of 0.14 and 0.2 mm, and `measure` told none. On the screen they are easy to miss, as KiCad shows the numbers of the pads | `measure` tells both. The mark of pin 1 is whatever is no longer there when the drawing is turned with the part, and it has to measure 0.23 mm. The lines about the silkscreen are no longer cut from the list of problems |
| F107 | `measure` told 726 overlaps on a public panel that has none: its parts repeat their references, and since F49 all those of a reference took the place of the last one. `place` and `orient` lost all but one | each part is kept as it is. Those that share a reference do not move, as `apply` does not touch them either, and a warning gives the passives among them |
| F108 | no board with one of the 43 horizontal through-hole LED of KiCad's library was read: their leads are drawn as rectangles of no width, and shapely ended in an error with them since F97. So it did with any outline without a fill that crosses itself, and `place` with a courtyard of no area. None of the 64 test boards has any, and it was seen when every footprint of the library was measured for F106 | what has no fill is read as the line it is, and what has no area, as KiCad prints it. Every footprint of KiCad 10 and 11 is now read and measured, and the 64 boards give the same as before |
| F109 | on a board already placed, `measure` told the references that clash or are outside the board (F106), and they had to be moved by hand: `apply` moves only those that the parts it moves would make clash. Measuring it on 64 boards showed two faults of F97: twice the clearance between two texts, and a text left over another that had to stay | a new action, `texts`, proposes another place for them with the parts still, and `apply` takes it to KiCad. The gap between two texts is the clearance of the board, and a text that loses its place looks for another or is listed |
| F110 | on a private board, `place` from scratch left eight pairs of 0201 and 0402 parts of its matching networks pad against pad, three of them one on top of the other, and neither `place` nor `measure` said so (nor does KiCad's DRC: they are of the same net). Contact between pads of the same net is forgiven by taking 0.1 mm around them off the overlap (F11), and that is all the outline a chip without a courtyard has (F89). The room for a new site would have told them apart, but the lines of M9 took the parts as the board has them, without it | the lines are laid with the room of any new site; contact is only forgiven with what the part already touches where it is, so no new site is chosen that way; and pads on top of each other count as an overlap. The eight pairs are gone, and the 26 parts of the networks are still in their lines, 27.7 mm in all from where the designer put them (29.8 before). On the 64 boards `measure` finds no new pair |
| F111 | on a private board, `place` from scratch left the two resistors at the input of an amplifier, one in series and one to ground, 5 mm from where the designer has them, with that site free. Each part counts the way to the nearest pad of its net, which for these two was the other one, and the improvement lifts the parts one at a time: neither gained by moving alone | once the improvement has settled, two parts that hold each other are lifted and placed again one after the other, and measured in the same way where they were. After that, no part moves if its pair loses. They are now 0.2 mm from the designer's, and their two nets go from 12.4 to 3.9 mm |
