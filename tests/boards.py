"""Public test boards (tests/data), taken from the author's open-hardware repositories (CERN-OHL-S-2.0, see
tests/data/NOTICE.md), and the rules written for them."""
import json
from pathlib import Path

DATA = Path(__file__).parent / "data"
BY1515 = DATA / "BY1515_NUCLEO" / "BY1515_NUCLEO.kicad_pcb"
BY1515_RULES = DATA / "BY1515_NUCLEO" / "placement" / "BY1515_NUCLEO.rules.json"
INA = DATA / "PRUEBA_INA" / "PRUEBA_INA.kicad_pcb"


def rules(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
