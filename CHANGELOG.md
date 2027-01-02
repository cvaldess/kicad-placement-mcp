# Changelog

What changes for users in each version, newest first.

The [README](README.md) explains the commands, options and rules named here. The numbers such as F85 are the entries of
[DESIGN.md](DESIGN.md#field-failures), with the case behind each change and its measurements.

All versions so far are alphas. The same board may be placed differently by a new version, and options may change.

## [Unreleased]

### Fixed

- **`place` no longer puts two parts with their pads of the same net touching, or one on top of the other.** It happened
  in RF matching networks of small parts without a courtyard: on a private board, eight pairs of 0201 and 0402 parts were
  pad against pad, and three of them could not be soldered. Now there are none, and the same parts make up each network.
  Parts that already touch on the board are left where they are (F110).
- **`measure` tells when a pad is on top of one of another part, also if they are of the same net.** KiCad's DRC says
  nothing about it. Pads that only touch still do not count (F110).
- **`place` no longer leaves two parts in series far from what they join when their site is free.** Each took the other
  for the end of its connection, so they stayed together wherever they had been put first. On a private board, the two
  resistors at the input of an amplifier were 5 mm from where its designer has them; now they are 0.2 mm away, and their
  nets go from 12.4 to 3.9 mm. On one of the public boards, an LED and its resistor were 36 and 41 mm away; now they are
  4 and 1 mm away. Only when placing from scratch, and where it moves a pair it takes longer: that public board, 30
  seconds instead of 17 (F111).

## [0.1.0a32] - 2027-01-02

### Added

- **`texts`, a new action that tidies up the reference texts of a board already placed.** It finds another place, next to
  their part, for those that clash on the silkscreen, are outside the board or are covered by another part. No part moves.
  Like `place`, it only proposes, and `apply` moves the texts on the board open in KiCad, as one change you can undo. The
  reference of a part locked in KiCad moves too, unless the text itself is locked. On a private board, moving six texts
  mends five clashes, three references outside the board and three that were covered (F109).
- **`measure` tells which references are outside the board**, where nobody prints them (`silk_off_board` in the summary).
  Before, it told only those cut by its edge. On a private board, three were outside (F106).
- **`measure` tells which parts have no mark of pin 1**, or one too small to be seen (`no_pin1_mark`). It is easy to
  miss in KiCad, where the screen shows the numbers of the pads: the mark may be on a layer that is not printed, or be a
  dot of 0.2 mm. Only the parts that also fit on their pads turned the other way round are looked at (F106).

### Changed

- The lines about the silkscreen are always in the list of problems. On a board with more than 40 problems they were left
  out, as they go last (F106).
- **The resistor that feeds a Zener goes next to it**, and what is in series with it goes next to the resistor, without
  a rule. On a private board where those nets cross the whole board, the two went over 80 mm away from the Zener. Now they
  are 4 and 8 mm away. The Zener is recognised by its value, footprint, part number or description (F103).
- **On a routed board, `place` from scratch no longer keeps clear of the tracks that its own proposal leaves without use.**
  A track or a via counts while it joins two things that are still in their place. Before, the old tracks of a converter
  kept its capacitors away from it: on a private board, three of them were 7 to 9 mm from their pins, and now they are at
  about 1 mm. On 33 routed boards, the capacitors more than 6 mm from every pin they could serve go from 46 to 24.
  With more sites to try it takes longer: on five of those boards, about twice as long, and three times on one (F104).
- **A part left far from its pin gets a second turn**: those that took its room are placed again after it, if that leaves
  fewer of them far away or costs less. It never does so by taking a capacitor away from its pin. And a capacitor that may
  be of either of two ICs goes to one of the two, not to a third one on the same rail (F104).
- **The bootstrap capacitor and the feedback of a converter keep their room at its pins.** They go last, and the inductor
  and the capacitors had taken it. When a part ends up far from its converter pin, `place` from scratch now places again
  all those around that converter together, and keeps the arrangement that suits them best as a whole, unless it leaves
  a pin without its capacitor, more capacitors far from theirs or with the way blocked, or a longer switch node and input
  loop. On a private board, the bootstrap capacitor goes from 6 to 3 mm from the switch pin, and two of the three feedback
  resistors, from 7 and 15 to 2 and 4 mm. Not all of them fit there: the third one goes from 5 to 8, and the second
  capacitor of the output, from 2 to 9 (F105).
- **Delete the tracks left behind before routing again**, as there may be pads on them now. `warnings` says how many track
  pieces and vias no longer join anything, and of which nets. Loose vias always count, and conservative mode keeps clear of
  all the copper, as before (F104).

### Fixed

- **Parts that share a reference are no longer taken for one** (`REF**`, `G***`, the copies of a panel). Since 0.1.0a15,
  `measure` put all of them where the last one is: a public panel had 726 overlaps that were not there. Now `place` and
  `orient` leave them where they are, as `apply` cannot tell them apart. A warning gives the ones that would have moved:
  annotate the schematic and update the board (F107).
- **A board with a horizontal through-hole LED of KiCad's library is read again** (the 43 `LED_THT:LED_*_Horizontal_*`).
  0.1.0a31 ended in an error with any of them, as it did with a drawing on the silkscreen or the solder mask that
  crosses itself and is not filled. A courtyard that encloses nothing now counts as not drawn, instead of ending in an
  error too (F108).
- **Two reference texts that keep the silkscreen clearance of the board are no longer told as a clash.** `measure` asked for
  twice that clearance between them, and `apply` moved texts that were fine. Boards with a clearance of 0, as KiCad sets
  it, were not affected (F109).
- **`apply` no longer leaves a reference over another one that could not move.** It gave it the place of a text that was to
  leave and then found nowhere to go. Now it looks for another place, and if there is none the text is listed in
  `texts_no_room` (F109).

## [0.1.0a31] - 2026-12-28

### Added

- **`apply` moves the reference texts that would clash on the silkscreen.** They travel with their part and ended over the
  pads and the texts of the new neighbours: on the two public boards, placed from scratch, KiCad's DRC gave 64 and 73
  clashes of references, and now none. The new place is next to the part, in the same change (one Ctrl+Z). Hidden and
  locked texts are not touched, nor are the clashes there were between parts that have not moved. The ones moved are
  listed in `texts_moved`. The ones with no place are left as they were, in `texts_no_room`. With `--keep-texts`
  (`keep_texts` in the server) no text is moved (F97).
- `measure` counts the references over pads, over other silkscreen or cut by the edge of the board, as `silk_clashes`, and
  names them in the problems. `place` and `orient` count them as `apply` will leave them. They do not change the score
  (F97).
- **`measure` tells when an IC comes before the protection of its line.** An ESD or TVS diode does little if the line
  meets a transistor or an IC on its way to it. The problems name that pad, `protections` has it in `after`, and the
  summary counts them in `protections_after` (F98).
- With KiCad 11.0.0-rc1, `apply` warns of the references that it will save turned to the angle of their part. It is a fault
  of that version, mended for the final 11.0.0 (F97).

### Changed

- **Many more ESD and TVS protections are recognised**, so they go to the connector they protect: 86 % of the ones in
  JLCPCB's catalogue instead of 61 %. The name is also looked for in the field with the part number (`MPN`,
  `Manufacturer Part Number`…), for the diodes that only have "5V" as their value, and in the description of the diodes
  (F98).
- A protection behind a 0 Ω link, a shunt or a ferrite goes next to it, as it did behind a fuse. If its line reaches
  several connectors and only one is for a cable from outside (USB, HDMI, RJ45, a jack…), it goes to that one and nothing
  is asked (F98).
- The distance of a protection with several lines is now that of the farthest one, not the nearest. An array next to one
  pad of its connector may be told as far because of another (F98).

### Fixed

- RS-232 and RS-485 drivers with `ESD` in the code of their reel (`MAX3232ESD+T`) and Zeners such as `SMBJ5342B` are no
  longer taken for protections (F98).
- `apply` tells when KiCad's DRC may find a footprint with joined pads (a net tie, a bridged jumper) different from its
  library. KiCad writes the group of pads as `"1, 2"` where the library may have `"1,2"`: the same pads are joined, and
  nothing else changes. The part is in `library_mismatch_risk` (F99).
- **Connectors are recognised whatever their reference**, by the name of their footprint: a jack called `DC1`, an `RJ2`, a
  card socket called `TF1`. Their ESD and TVS protections go to them and are measured. A connector called `USB1` is no
  longer taken for an IC, so `measure` does not ask for capacitors at its supply pins (F100).
- **The unused pins of an IC no longer keep its parts away.** `place` leaves room in front of each pin for its track, and
  it did so for the pins that go nowhere too. On a private board, the capacitor of a microcontroller's reference pin
  ended 15.6 mm away because of it, and now it is 1.4 mm away. Other parts change place too, on half of the boards
  tried from scratch: more of them get better than worse, but not all (F101).
- **`place` no longer ends in an error on routed boards with round pads drawn as ovals**, as those of KiCad's axial
  resistors: "The ordinate (last) dimension should be 2 or 3, got 0". It happened on five of KiCad's demos (F102).

## [0.1.0a30] - 2026-12-28

### Added

- **The tool writes the rule that an isolation clearance needs.** When the board's custom rules (its `.kicad_dru` file)
  keep two parts of the circuit 1 mm or more apart, the placer needs a `barrier` in the rules file. Now `measure` asks
  which side to keep apart from the rest, and each answer has its `barrier`, ready for `add_rules`. It also says where
  the `barrier` is stricter than the clearance. Until now it was a warning, and the assistant had to work out the nets and
  the footprints from the condition of the custom rule (F94).

### Changed

- Those warnings are now `questions`, the first ones in the list. A warning is left only when the condition does not tell
  the two sides. When `place` refuses, its message has the `barrier` written too (F94).

### Fixed

- **`place` no longer refuses because of a clearance that does not depend on where the parts are**, such as the one
  between a net and a copper zone, or between two pads of the same part. There was no sensible `barrier` to write for it,
  and the only way out was to force it (F94).
- **`place` from scratch no longer places parts around an IC or a connector that is still outside the board.** Its parts
  went to the edge of the board, up to 94 mm from the pin they were said to be next to, and it took capacitors from the
  ICs already placed. Now the parts that go only with it stay where they are, in a new list, `waiting`, with the reason:
  "U6 is not placed yet". The ones that go with something on the board are placed as before (F95).
- `measure` and `place` no longer count the switch node and the loops of a converter whose IC is still outside the board.
  They hid those of the other converters (F95).
- **The matching inductors of an antenna are no longer taken for a converter's.** It happened when their value was the
  part number, such as `LQP03HQ2N4B02D`: `measure` listed the pins of the radio as switch nodes. Now the value is read
  from the part numbers of the known series of RF inductors. In the others, an inductor at a pin called `RFI`, `RFO`, `RF`
  or `ANT` is not a converter's (F96).
- **`place` lays more matching networks as a line from the pin of the radio**: those with part numbers as values, those of
  a radio whose symbol does not mark the supply of its output stage as a power output, and those of two pins side by side.
  On a private board, the 18 parts of the radio's networks end up 0.8 mm from where the designer put them, on average,
  instead of 2.0 (F96).
- An inductor below 1 µH between a supply and a pin of an IC, with capacitors to ground at the pin, goes next to that pin
  with its capacitors, as a ferrite bead does. Before, only its nets pulled it, and it could end up anywhere along them
  (F96).
- The inductor that feeds an active antenna, between a supply and the antenna connector, goes to that line as an RF choke,
  with its capacitors at its supply pad. It was placed well only when it was taken for a converter's (F96).
- Ferrite beads `CBW…` and `742792…` with `L` as their reference are known as ferrites, and `UFL1`, `SMA1` and the parts with
  the footprint of an antenna connector, as connectors. They were taken for an inductor and an IC (F96).

## [0.1.0a29] - 2026-12-28

### Added

- **The tool asks what the board does not tell, with the rule to write for each answer.** For example, which of two ICs
  a capacitor belongs to when it is drawn as near one as the other. `measure`, `place` and `orient` return them as
  `questions`: the possible answers, how far the part is from each, the one the tool took and the rule to add for each.
  The answers that would move a part the most go first. They were sentences in the warnings, and some were only said by
  `place`. Where parts are placed does not change (F92).
- It also asks by which connector a surge comes in, when the line of a protection goes to several (F92).
- `settled`, a new key of the rules file, closes a question when what the tool does is right:
  `"settled": {"R27": "why"}` (F92).
- **`add_rules`, a new action that writes in the rules file the rules of those answers**, each with its reason. Until now
  the assistant had to edit the file by hand. It adds all the rules of a call or none, and what was in the file stays as it
  was. It refuses a rule that names something that is not on the board, or that contradicts one that is there. On the
  command line it is `kicad-placement add-rules` (F93).

### Changed

- The warnings about a doubtful owner of a capacitor, a reset with several pins and a net with several gates are now
  questions. In the JSON of `place` and `orient` there is a new list, `questions` (F92).

### Fixed

- **`measure` says when it is not clear which IC a capacitor decouples**, as the README promised. It gives the two pins
  and how far each one is, for example C8, 2.4 mm from U3:16 and 3.3 from U5:8. Until now the count,
  `decoupling_ambiguous`, was always 0. On 64 boards, 36 capacitors on 9 of them are in doubt (F91).

## [0.1.0a28] - 2026-12-28

### Added

- `measure` warns when footprints have no courtyard, and says how many (F89).

### Changed

- **The output capacitors of a converter go next to its inductor.** The output is now known by the inductor, not by
  the name of the net or the pin types of the symbol. On a private board placed from scratch, the ground of these
  capacitors was 7.8 and 13.2 mm from the ground of their converters. Now it is at 4.1 and 3.7 mm (F86).
- **A resistor that takes a branch off a line goes to the IC that receives the line.** The resistor of a boot button used
  to go next to the button, and left a stub of 49 mm on a fast line. Now the stub is 2.4 mm. It does not apply to slow
  lines, nor when the tool cannot tell which IC receives the line (F87).
- **Parts that break a distance rule are looked at again at the end**, when the others are already in place. They move
  only if one more rule is met, or if they come at least 0.1 mm nearer in all. On 240 random boards, 15 end up closer to
  their rules and none farther. On one private board, this added a crossing between two tracks (F88).

### Fixed

- A ferrite bead with a reference such as `L1` is no longer taken for the inductor of a converter (F86).
- **Parts without a courtyard no longer overlap neighbours they do not touch.** The tool assumes an outline for them, and
  it was too big. On a private board where 160 of 245 footprints have no courtyard, `measure` reported 73 overlaps of
  this kind. Now it reports 7, says that their outline is assumed, and lists them after the others. `place` with
  `conservative` moves 16 parts on that board instead of 50 (F89).
- `place` with `conservative` says that a part is outside the board, instead of too close to its edge (F89).
- `apply` no longer says `ok: false` when KiCad drops a repeated point from a polygon of a footprint. The shape is the
  same. The part is listed in `library_mismatch_risk`, because the DRC may say that it differs from the library (F90).

## [0.1.0a27] - 2026-12-24

### Changed

- A bulk capacitor goes to the IC that takes the supply, not to the transistor the supply comes through (F84).
- A capacitor moves at most 2 mm farther from its pin to uncross two tracks (F84).
- Dividers read by neighbouring pins are placed together, so the first one no longer blocks the others (F85).

## [0.1.0a26] - 2026-12-24

### Changed

- The resistor of an RC filter goes next to its capacitor (F82).
- A resistor in series with a line goes to the only pin that can drive it, also when that pin is bidirectional (F83).

## [0.1.0a25] - 2026-12-24

### Changed

- `place` takes 27 to 50% less time from scratch and 42 to 74% less in `conservative`, with the same result (F81).

## [0.1.0a24] - 2026-12-24

### Added

- `measure` lists the ESD and TVS diodes that are far from where their line enters the board (F79).

### Changed

- `place` puts ESD and TVS diodes at their connector (F79).
- The resistor that sets a pin, such as a current limit, goes at that pin (F80).

### Fixed

- Values written as `R0402_10K_1%` or `R_10k_0402` were misread (F80).

## [0.1.0a23] - 2026-12-23

### Changed

- The resistors of a divider or of a boot pin go next to the pin that reads them (F77).
- `place` accepts a longer track if that meets one more rule, and looks further before giving up on a rule (F78).

## [0.1.0a22] - 2026-12-23

### Changed

- Series resistors, filter capacitors and capacitors between two pins of a chip go next to their pin (F75).
- `conservative` no longer moves a part to a site where it breaks more rules than before (F76).

### Fixed

- Net ties were ignored, and `place` could put one on top of another: a short circuit. If you used an earlier version on
  a board with net ties, run `measure` on it again (F76).

## [0.1.0a21] - 2026-12-23

### Changed

- At the input of a converter, the small capacitor goes nearer the pin than the large one (F72).

### Fixed

- `measure` called some good decoupling capacitors "blocked" (F70, F71).
- A board without parts, or a rule that names a missing part, gives a warning instead of an error (F73).
- `place` could put parts on top of a large one that had no site (F74).

## [0.1.0a20] - 2026-12-23

### Changed

- `place` also frees the pads of long nets that have no way out, moving one or two parts by up to 0.3 mm (F69).

## [0.1.0a19] - 2026-12-23

### Added

- `measure` lists the pads that cannot be routed with the parts where they are (F65, F68).

### Changed

- `place` tries small shifts to free those pads and to fit more short tracks (F65, F66).
- When the rules of neighbouring parts do not all fit, each part gets as close to its rule as it can (F67).

## [0.1.0a18] - 2026-12-22

### Added

- The two series parts of a differential pair are placed side by side (F64, issue #2).
- `measure` lists the short tracks that do not fit next to the others, and `place` looks for room for them (F62).

### Changed

- **Breaking:** `apply --force` is now two options, `--force-routed` and `--force-mismatched` (F63, issue #1).

### Fixed

- Some tracks were reported as having no route through gaps where one track fits at 45° (F62).

## [0.1.0a17] - 2026-12-22

### Changed

- A decoupling capacitor that meets its `near` rule from behind another part is placed again (F61).

## [0.1.0a16] - 2026-12-22

### Added

- `measure` lists the tracks that leave a chip through a gap where they do not all fit.

### Changed

- Parts whose `near` rules compete are searched together, up to five at once.
- `place` and `orient` keep the `separate` rules. Before, these were only measured.

### Fixed

- The grid used for local routes lost the edge of some pads, so a track could be given a route where it does not fit.

## [0.1.0a15] - 2026-12-21

### Changed

- Each converter takes its own input and output capacitors, and `measure` reports the size of its loops.
- A `near` rule from a capacitor to an IC also decides which pin the capacitor decouples.
- A ferrite that filters the supply of one IC goes next to the pin it feeds.

## [0.1.0a14] - 2026-12-21

### Changed

- The inductor of a converter goes near its switch pin, and the input capacitor is placed before it.

## [0.1.0a13] - 2026-12-21

### Changed

- `measure` counts the tracks that cross as they leave a chip, and `place` avoids them.
- A capacitor whose route is blocked tries its other rotations where it is.

## [0.1.0a12] - 2026-12-20

### Added

- The matching network between a radio chip and its antenna is laid as a line, in the order of the schematic.

### Fixed

- 0201 parts were never moved, because of the extra pads of their KiCad footprints.
- Values such as `4n3`, `1p5` and `2u2` are read correctly.

## [0.1.0a11] - 2026-12-17

### Added

- Parts next to an IC turned 45° are turned with it, and `apply` can turn parts to 45°.
- Each copy of a repeated sheet takes the placement of the first one.

### Changed

- Parts can go in the notches of a courtyard that is not a rectangle.
- Needs shapely 2.1 and kicad-python 0.9.3, or later.

## [0.1.0a10] - 2026-12-14

### Changed

- The log says which font the preview image uses.

## [0.1.0a9] - 2026-12-11

### Fixed

- The same board and rules give the same proposal, wherever the parts were before (F36).

## [0.1.0a8] - 2026-12-11

### Fixed

- A `decoupling` rule to a pin of a part that `place` also moves could break the `near` rule of another part (F35).

## [0.1.0a7] - 2026-12-11

### Fixed

- The enable pin of a regulator was taken for a supply pin that needs a capacitor (F33).
- A `near` rule from a capacitor to a part that is not an IC is now kept (F34).
- The same board and rules give the same placement on every computer.

## [0.1.0a6] - 2026-12-10

### Changed

- Parts just brought from the schematic, still outside the board, are reported in one line as not placed yet (F32).

## [0.1.0a5] - 2026-12-08

### Fixed

- `apply` refuses if a part moved by hand in KiCad would go back to its old place (F31).

## [0.1.0a4] - 2026-12-06

### Added

- The server tells the assistant the format of the rules file, and a wrong key is an error that names it (F29).

### Changed

- The reason given for each part names its `near` rules, with the distance it ended up at (F30).

## [0.1.0a3] - 2026-12-06

### Fixed

- The warning about a capacitor with a doubtful owner says which pin it was placed at, and why (F28).

## [0.1.0a2] - 2026-12-04

Documentation only.

## [0.1.0a1] - 2026-12-04

First public alpha: `measure`, `place`, `orient` and `apply`, as an MCP server for AI assistants and as a command-line
tool (F1 to F27).

[Unreleased]: https://github.com/cvaldess/kicad-placement-mcp/compare/v0.1.0a32...HEAD
[0.1.0a32]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a32
[0.1.0a31]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a31
[0.1.0a30]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a30
[0.1.0a29]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a29
[0.1.0a28]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a28
[0.1.0a27]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a27
[0.1.0a26]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a26
[0.1.0a25]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a25
[0.1.0a24]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a24
[0.1.0a23]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a23
[0.1.0a22]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a22
[0.1.0a21]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a21
[0.1.0a20]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a20
[0.1.0a19]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a19
[0.1.0a18]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a18
[0.1.0a17]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a17
[0.1.0a16]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a16
[0.1.0a15]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a15
[0.1.0a14]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a14
[0.1.0a13]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a13
[0.1.0a12]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a12
[0.1.0a11]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a11
[0.1.0a10]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a10
[0.1.0a9]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a9
[0.1.0a8]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a8
[0.1.0a7]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a7
[0.1.0a6]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a6
[0.1.0a5]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a5
[0.1.0a4]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a4
[0.1.0a3]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a3
[0.1.0a2]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a2
[0.1.0a1]: https://github.com/cvaldess/kicad-placement-mcp/releases/tag/v0.1.0a1
