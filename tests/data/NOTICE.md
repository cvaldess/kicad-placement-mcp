# Test boards

The boards in this folder are copies of open-hardware designs by the author of this tool, used here only as test
fixtures. They keep their own licence, the **CERN Open Hardware Licence Version 2 – Strongly Reciprocal
(CERN-OHL-S-2.0)**, not the GPL of the code:

| Folder | Source | Commit |
|---|---|---|
| `BY1515_NUCLEO/` | <https://github.com/cvaldess/BY1515Controller_Nucleo-64_Hat> (`kicad/`) | `93ab71c` |
| `PRUEBA_INA/` | <https://github.com/cvaldess/INA350_Nucleo-64_Hat> (`kicad/`) | `9c37d5b` |

The full licence text is in each source repository. `BY1515_NUCLEO/placement/BY1515_NUCLEO.rules.json` (the placement
rules for that board) and `BY1515_NUCLEO/oracle_ipc.json` (footprints and pads as KiCad's IPC API reports them, used to
check the file reader) were written for this tool and are covered by the repository licence (GPL-3.0-or-later).
