"""`add_rules` (F93): writes in the rules file the rules that come with the answers of `questions`."""
import json
import shutil
from dataclasses import replace

import pytest
from shapely.geometry import box

from kicad_placement import actions
from kicad_placement.add_rules import add
from kicad_placement.cli import main
from kicad_placement.kicad_pcb import read_board
from kicad_placement.model import Board, Footprint, Pad
from kicad_placement.questions import ask
from kicad_placement.rules import check
from kicad_placement.verify import verify
from boards import BY1515, BY1515_RULES

missing_by = pytest.mark.skipif(not BY1515.exists(), reason="missing the BY1515 board")


def _part(ref: str, x: float, y: float, *nets: str, margin: float = 0.2) -> Footprint:
    pads = [Pad(str(i + 1), n, x + i, y, 0.6, 0.6, 0, "rect", "smd", ("F.Cu",)) for i, n in enumerate(nets)]
    return Footprint(ref, "", "", x, y, 0, "F", pads, box(x - 0.3 - margin, y - 0.3 - margin, x + len(nets) - 0.7 + margin, y + 0.3 + margin))


def _board() -> Board:
    """U1 and U2 on VCC, two capacitors, a resistor to the gates of Q1 and Q2, and a connector."""
    return Board("f93", "0", [
        _part("U1", 5, 5, "VCC", "GND", "VCC"), _part("U2", 30, 5, "VCC", "GND", "SIG"), _part("C1", 15, 5, "VCC", "GND"),
        _part("C2", 15, 10, "VCC", "GND"), _part("R1", 15, 15, "SIG", "GATE"), _part("Q1", 5, 20, "GATE", "GND", "OUT"),
        _part("Q2", 30, 20, "GATE", "GND", "OUT"), _part("J1", 5, 25, "VCC", "GND", "OUT")], box(0, 0, 40, 30))


def _rule(why: str = "datasheet", **rule) -> dict:
    return {"rule": rule, "why": why}


def _near(a: str, b: str, mx: float = 5.0, **notes) -> dict:
    return {"type": "near", "a": a, "b": b, "max": mx, **notes}


def _refused(rules: dict, *new: dict, board: Board | None = None) -> str:
    with pytest.raises(ValueError, match="^nothing added: ") as e:
        add(board or _board(), json.dumps(rules), list(new))
    return str(e.value).removeprefix("nothing added: ")


# ------------------------------------------------------------------ what is written

NEW = [_rule(decoupling={"C1": "U1:1"}), {"rule": {"settled": {"C2": "the reserve"}}},
       _rule("schematic, sheet 2", constraints=[_near("R1", "Q1:1")])]


@pytest.mark.parametrize("before, after", [
    (None,                                                                       # there was no file
     '{\n  "decoupling": {\n    "C1": "U1:1"\n  },\n  "_why": {\n    "C1": "datasheet"\n  },\n'
     '  "settled": {\n    "C2": "the reserve"\n  },\n  "constraints": [\n'
     '    {"type": "near", "a": "R1", "b": "Q1:1", "max": 5.0, "_why": "schematic, sheet 2"}\n  ]\n}\n'),
    ('{"decoupling": {"C9": "U9:1"}}',                                           # all in one line
     '{"decoupling": {"C9": "U9:1", "C1": "U1:1"}, "_why": {"C1": "datasheet"}, "settled": {"C2": "the reserve"}, '
     '"constraints": [{"type": "near", "a": "R1", "b": "Q1:1", "max": 5.0, "_why": "schematic, sheet 2"}]}'),
    ('{\n "constraints": [\n  {\n   "type": "side",\n   "ref": "U1",\n   "side": "F"\n  }\n ],\n'      # one key per line
     ' "settled": {},\n "_why": {"C9": "é"},\n "decoupling": {"C9": "U9:1",\n                "C8": "U9:2"}\n}',
     '{\n "constraints": [\n  {\n   "type": "side",\n   "ref": "U1",\n   "side": "F"\n  },\n'
     '  {\n   "type": "near",\n   "a": "R1",\n   "b": "Q1:1",\n   "max": 5.0,\n   "_why": "schematic, sheet 2"\n  }\n ],\n'
     ' "settled": {\n  "C2": "the reserve"\n },\n "_why": {"C9": "é", "C1": "datasheet"},\n'
     ' "decoupling": {"C9": "U9:1",\n                "C8": "U9:2",\n                "C1": "U1:1"}\n}'),
    ('{\r\n\t"_why": "by hand",\r\n\t"constraints": [\r\n\t\t{"type": "side", "ref": "U1", "side": "F"}\r\n\t]\r\n}\r\n',
     '{\r\n\t"_why": "by hand",\r\n\t"constraints": [\r\n\t\t{"type": "side", "ref": "U1", "side": "F"},\r\n'
     '\t\t{"type": "near", "a": "R1", "b": "Q1:1", "max": 5.0, "_why": "schematic, sheet 2"}\r\n\t],\r\n'
     '\t"decoupling": {\r\n\t\t"C1": "U1:1"\r\n\t},\r\n\t"_why2": {\r\n\t\t"C1": "datasheet"\r\n\t},\r\n'
     '\t"settled": {\r\n\t\t"C2": "the reserve"\r\n\t}\r\n}\r\n'),
], ids=["new", "one line", "expanded", "tabs and CRLF"])
def test_added_with_the_layout_of_the_file(before, after):
    text, added, there = add(_board(), before, NEW)
    assert text == after and check(json.loads(text)) == []
    assert added == ["decoupling C1 → U1:1", "settled C2", "near R1–Q1:1"] and there == []


def test_a_rule_that_is_there_is_not_repeated():
    text, *_ = add(_board(), None, NEW)
    assert add(_board(), text, NEW) == (text, [], ["decoupling C1 → U1:1", "settled C2", "near R1–Q1:1"])
    swapped = _rule("another reason", constraints=[_near("Q1:1", "R1", 5, source="x")])       # the reason there stays
    assert add(_board(), text, [swapped]) == (text, [], ["near Q1:1–R1"])
    twice = [_rule(decoupling={"C1": "U1:1"})] * 2
    assert add(_board(), None, twice)[1:] == (["decoupling C1 → U1:1"], ["decoupling C1 → U1:1"])


def test_a_reason_left_from_a_rule_taken_out_stays():
    text, *_ = add(_board(), '{"_why": {"C1": "old"}}', NEW[:1])
    assert json.loads(text) == {"_why": {"C1": "old"}, "decoupling": {"C1": "U1:1"}, "_why2": {"C1": "datasheet"}}


def test_a_reason_already_in_the_constraint_stays():
    text, *_ = add(_board(), None, [_rule("b", constraints=[_near("R1", "Q1:1", _why="a")])])
    assert json.loads(text)["constraints"][0]["_why"] == "a"


# ------------------------------------------------------------------ what is refused

@pytest.mark.parametrize("rule, said", [
    ({"decoupling": {"C9": "U1:1"}}, "decoupling C9 → U1:1: C9 is not on the board"),
    ({"decoupling": {"C1": "U1:9"}}, "decoupling C1 → U1:9: U1:9 is not a pin on the board"),
    ({"decoupling": {"C1": "U2:3"}}, "decoupling C1 → U2:3: C1 is not on the net of U2:3 (SIG)"),
    ({"decoupling": {"R1": "U2:3"}}, "decoupling R1 → U2:3: R1 does not go from a net to ground"),
    ({"settled": {"C9": "x"}}, "settled C9: C9 is not on the board"),
    ({"settled": {"X*": "x"}}, "settled X*: no part on the board is X*"),
    ({"constraints": [_near("R1", "Q1:7")]}, "near R1–Q1:7: Q1:7 is not a pad on the board"),
    ({"constraints": [_near("R*", "Q1")]}, "near R*–Q1: R* is not on the board"),
    ({"constraints": [{"type": "separate", "a": ["J1:1", "J1:8"], "b": ["*"], "min": 2}]}, "separate J1:1,J1:8–*: J1:8 is not a pad on the board"),
    ({"constraints": [{"type": "outside", "footprint": "J9", "refs": ["C*", "L*"], "except": ["R7"]}]},
     "outside of J9: J9 is not on the board, no part on the board is L*, R7 is not on the board"),
    ({"constraints": [{"type": "zone", "refs": "D?", "rect": [0, 0, 9, 9]}]}, "zone D?: no part on the board is D?"),
    ({"constraints": [{"type": "edge", "ref": "J9", "edge": "left"}]}, "edge J9 (left): J9 is not on the board"),
    ({"constraints": [{"type": "side", "ref": "U9", "side": "F"}]}, "side U9: U9 is not on the board"),
    ({"constraints": [{"type": "barrier", "dru": "iso", "min": 3, "nets": ["VCC", "/ISO*"], "footprints": ["U9"], "classes": ["HV"]}]},
     "barrier iso: U9 is not on the board, no net on the board is /ISO*, no net on the board is of the class HV"),
])
def test_refused_if_it_is_not_on_the_board(rule, said):
    assert _refused({}, _rule(**rule)) == said


def test_an_edge_needs_an_outline():
    rule = _rule(constraints=[{"type": "edge", "ref": "J1", "edge": "left"}])
    assert add(_board(), None, [rule])[1] == ["edge J1 (left)"]
    assert _refused({}, rule, board=replace(_board(), outline=None)) == "edge J1 (left): the board has no outline"


@pytest.mark.parametrize("rules, rule, said", [
    ({"decoupling": {"C1": "U2:1"}}, {"decoupling": {"C1": "U1:1"}}, "the rules already have C1 → U2:1"),
    ({"settled": {"C?": "x"}}, {"decoupling": {"C1": "U1:1"}}, 'C1 is in "settled" (C?)'),
    ({"decoupling": {"C1": "U2:1"}}, {"settled": {"C1": "x"}}, "there is already a rule for C1: C1 → U2:1"),
    ({"constraints": [_near("R1", "Q1:1")]}, {"settled": {"R1": "x"}}, "there is already a rule for R1: near R1–Q1:1"),
    ({"settled": {"R1": "x"}}, {"constraints": [_near("R1", "Q1:1")]}, 'R1 is in "settled" (R1)'),
    ({"constraints": [_near("C1", "U2")]}, {"decoupling": {"C1": "U1:1"}}, "the rules would have it both at U1:1 and near U2"),
    ({"constraints": [_near("C1:1", "U1:3")]}, {"decoupling": {"C1": "U1:1"}}, "the rules would have it both at U1:1 and near U1:3"),
    ({"decoupling": {"C1": "U1:1"}}, {"constraints": [_near("U2:1", "C1")]}, "the rules would have it both at U1:1 and near U2:1"),
    ({"constraints": [_near("R1", "Q1:1", 2)]}, {"constraints": [_near("Q1:1", "R1", 5)]}, 'the rules already have it with "max": 2'),
    ({"constraints": [{"type": "side", "ref": "U1", "side": "B"}]}, {"constraints": [{"type": "side", "ref": "U1", "side": "F"}]},
     'the rules already have it with "side": "B"'),
    ({"constraints": [{"type": "edge", "ref": "J1", "edge": "left"}]}, {"constraints": [{"type": "edge", "ref": "J1", "edge": "left", "max": 2}]},
     'the rules already have it with "max": 1.0'),
    ({"constraints": [{"type": "separate", "a": "J1", "b": ["*"], "min": 2}]}, {"constraints": [{"type": "separate", "a": ["J1"], "b": "*", "min": 3}]},
     'the rules already have it with "min": 2'),
    ({"constraints": [{"type": "separate", "a": ["Q*"], "b": ["R1"], "min": 5.1}]}, {"constraints": [_near("R1:2", "Q1:1")]},
     'the rules already have separate Q*–R1 with "min": 5.1'),
    ({"constraints": [_near("R1:2", "Q1:1")]}, {"constraints": [{"type": "separate", "a": ["R1:2"], "b": ["*"], "min": 6}]},
     'the rules already have near R1:2–Q1:1 with "max": 5.0'),
])
def test_refused_if_it_contradicts_a_rule(rules, rule, said):
    assert _refused(rules, _rule(**rule)).split(": ", 1)[1] == said


def test_contradictions_inside_the_same_call():
    assert "C1 → U2:1: the rules already have C1 → U1:1" in _refused({}, _rule(decoupling={"C1": "U1:1"}), _rule(decoupling={"C1": "U2:1"}))


@pytest.mark.parametrize("rules, rule", [
    ({"settled": {"C1": "x"}}, {"constraints": [_near("R1", "C1")]}),                                  # R1 goes to C1: not about C1's owner
    ({"decoupling": {"C1": "U1:1"}}, {"constraints": [_near("C1:2", "U2:2")]}),                        # its ground, not its supply
    ({"decoupling": {"C1": "U1:1"}}, {"constraints": [_near("C1", "J1:1")]}),                          # a connector is no owner
    ({"decoupling": {"C1": "U1:1"}, "constraints": [_near("C1", "U1")]}, {"constraints": [_near("C1", "U1:3")]}),   # one of them agrees
    ({"constraints": [_near("C1", "U1")]}, {"decoupling": {"C1": "U1:1"}}),                            # the same IC
    ({"constraints": [_near("C1", "U2")], "decoupling": {"C1": "U1:1"}}, {"constraints": [_near("C1", "R1")]}),     # it was so before
    ({"constraints": [_near("R1", "Q1:1")]}, {"constraints": [_near("R1", "Q2:1")]}),                  # between the two, on purpose
    ({"constraints": [{"type": "separate", "a": ["Q1"], "b": ["R1"], "min": 5}]}, {"constraints": [_near("R1", "Q1")]}),
    ({"constraints": [{"type": "separate", "a": ["Q1"], "b": ["R1"], "min": 5.3}]}, {"constraints": [_near("R1", "Q1")]}),   # outline to copper
    ({"constraints": [{"type": "separate", "a": ["R1:1"], "b": ["Q1"], "min": 6}]}, {"constraints": [_near("R1:2", "Q1:1")]}),  # another pad
    ({"constraints": [{"type": "separate", "a": ["R1", "Q1"], "b": ["*"], "min": 9}]}, {"constraints": [_near("R1:2", "Q1:1")]}),   # both on one side
])
def test_not_a_contradiction(rules, rule):
    text, added, there = add(_board(), json.dumps(rules), [_rule(**rule)])
    assert len(added) == 1 and there == []


def test_wrong_ways_of_giving_the_rules():
    board = _board()
    for new in ([], {}, "x", None):
        with pytest.raises(ValueError, match="expected a list of rules, each such as"):
            add(board, None, new)
    for x in ({"decoupling": {"C1": "U1:1"}}, {"rule": {}}, {"rule": {"settled": {"C1": "x"}}, "reason": "x"}, 3):
        assert "rule 1 must be such as" in _refused({}, x)
    assert '"anchors", "_why" cannot be added here' in _refused({}, _rule(anchors=["C1"], _why="x"))
    assert 'rule 1: constraint 1 (near) is missing "max"' in _refused({}, _rule(constraints=[{"type": "near", "a": "R1", "b": "Q1"}]))
    for why in (None, " ", 3):
        assert 'needs its reason in "why"' in _refused({}, {"rule": {"decoupling": {"C1": "U1:1"}}, "why": why})
    assert '"settled" C1 needs its reason' in _refused({}, {"rule": {"settled": {"C1": ""}}})


# ------------------------------------------------------------------ on a board

def _copy(tmp_path):
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"b{ext}")
    return tmp_path / "b.kicad_pcb", tmp_path / "placement" / "b.rules.json"


@missing_by
def test_every_answer_added_closes_its_question():
    board, text = read_board(BY1515), BY1515_RULES.read_text(encoding="utf-8")
    rules = json.loads(text)
    for scratch in (False, True):
        qs = ask(board, rules, verify(board, rules).decoupling, scratch=scratch)
        assert qs
        for q in qs:
            for rule in [a["rule"] for a in q["answers"]] + [{"settled": dict.fromkeys(q["refs"], "why")}]:
                after = json.loads(add(board, text, [{"rule": rule, "why": "x"}])[0])
                left = ask(board, after, verify(board, after).decoupling, scratch=scratch)
                assert not {r for x in left for r in x["refs"]} & set(q["refs"])


@missing_by
def test_the_file_all_or_nothing(tmp_path):
    board, path = _copy(tmp_path)
    good, bad = _rule(decoupling={"C8": "U3:16"}), _rule(decoupling={"C99": "U3:16"})
    with pytest.raises(ValueError, match="C99 is not on the board"):
        actions.add_rules(board, [good, bad], path)
    assert not path.parent.exists()                                    # not even the folder
    res = actions.add_rules(board, [good], path)
    assert res == {"rules": str(path.resolve()), "added": ["decoupling C8 → U3:16"], "already_there": []}
    assert actions.read_rules(path) == {"decoupling": {"C8": "U3:16"}, "_why": {"C8": "datasheet"}}
    before = path.read_bytes()
    with pytest.raises(ValueError):
        actions.add_rules(board, [_rule(settled={"C9": "x"}), bad], path)
    assert path.read_bytes() == before and [p.name for p in path.parent.iterdir()] == ["b.rules.json"]
    path.write_text('{"anchor": []}', encoding="utf-8")                # what is there has to be right first
    with pytest.raises(ValueError, match='unknown key "anchor"'):
        actions.add_rules(board, [good], path)


@missing_by
def test_command_line(tmp_path, capsys):
    board, path = _copy(tmp_path)
    new = tmp_path / "new.json"
    new.write_text(json.dumps([_rule(decoupling={"C8": "U3:16"})]), encoding="utf-8")
    assert main(["add-rules", str(board), str(new)]) == 0 and path.is_file()
    assert capsys.readouterr().out.splitlines() == ["added: decoupling C8 → U3:16", str(path.resolve())]
    assert main(["add-rules", str(board), str(new), "--rules", str(path)]) == 0
    assert capsys.readouterr().out.startswith("already there: decoupling C8")
    new.write_text(json.dumps([_rule(decoupling={"C8": "U5:8"})]), encoding="utf-8")
    assert main(["add-rules", str(board), str(new)]) == 2 and "already have C8 → U3:16" in capsys.readouterr().err
