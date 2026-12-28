"""The clearances of the .kicad_dru (F94): which ones need a "barrier", and which one."""
import shutil

import pytest
from shapely.geometry import box

from kicad_placement import actions, dru
from kicad_placement.kicad_pcb import read_board
from kicad_placement.model import Board, Footprint, Pad
from kicad_placement.questions import ask, line
from kicad_placement.verify import verify
from boards import BY1515, BY1515_RULES, INA

ONE = "A.memberOfFootprint('J1') && B.memberOfFootprint('J1')"


def _part(ref: str, *nets: str, library: str = "lib:part") -> Footprint:
    pads = [Pad(str(i), n, i, 0.0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",)) for i, n in enumerate(nets, 1)]
    return Footprint(ref, "", library, 0.0, 0.0, 0.0, "F", pads, box(0, -1, len(nets) + 1, 1))


def _board(condition: str = "", mm: float = 2.0, **names: str) -> Board:
    """J1 has high voltage and a data line; R1 and U1 high voltage, one of each class; U2 and U3 only the rest."""
    of = {"rule": condition, **names}
    return Board("", "", [_part("J1", "/HV1", "/D"), _part("R1", "/HV1", "/HV2"), _part("U1", "/LOW", "/HV2"),
                          _part("U2", "GND", "/D", "/LOW", library="ic:SO"), _part("U3", "GND", "VCC")], box(0, 0, 50, 50),
                 net_class={"/HV1": "HV", "/HV2": "HV", "/LOW": "HV_LOW", "VCC": "Power"},
                 dru_clearances={n: mm for n in of}, dru_conditions=of)


def _sides(condition: str) -> list[tuple[dict, str | None]]:
    return [(s.rule, s.note) for s in dru.sides(_board(), 2.0, condition)]


# ------------------------------------------------------------------ which ones do not depend on where the parts are

@pytest.mark.parametrize("condition, matters", [
    ("A.NetClass == 'HV' && B.Type == 'Zone'", False),                     # the fill keeps away on its own
    ("(A.NetClass == '*diff*')&&(B.Type == 'Zone')&&(A.Layer == B.Layer)", False),
    ("A.Type == 'zone' && B.NetName == '/HV1'", False),
    ("A.NetClass == 'HV' && !(B.Type != 'Zone')", False),
    (ONE, False),                                                          # two pads of the same part
    (ONE + " && A.hasNetclass('HV') && !B.hasNetclass('HV')", False),
    (f"({ONE}) || ({ONE.replace('J1', 'J2')})", False),
    ("A.NetClass == 'HV' && B.Type != 'Zone'", True),
    ("A.NetClass == 'HV' && !(B.Type == 'Zone')", True),
    ("A.NetClass == 'HV' && (B.Type == 'Zone' || B.Type == 'Pad')", True),
    ("A.NetClass == 'HV' || B.Type == 'Zone'", True),
    ("A.NetClass == 'HV' && B.Type == '*'", True),
    ("A.memberOfFootprint('J1') && B.memberOfFootprint('J2')", True),
    ("A.memberOfFootprint('J*') && B.memberOfFootprint('J1')", True),
    ("A.memberOfFootprint('lib:J') && B.memberOfFootprint('lib:J')", True),   # several parts may have that footprint
    ("A.memberOfFootprint('J1')", True),
    ("A.NetClass == 'HV'", True),
    ("", True),
    ("A.NetClass == 'HV' && B.Type == 'Zone' && (", True),                 # not understood: it could be
    ("A.NetClass = 'HV' # B.Type == 'Zone'", True),
    ("B.Type == 'Zone' A.Type == 'Pad'", True),
])
def test_about_placement(condition, matters):
    assert dru.about_placement(condition) == matters


def test_the_reader_leaves_them_out():
    rule = '(rule "{}" (condition "{}") (constraint clearance (min {})))\n'
    text = "(version 1)\n" + rule.format("zone", "A.NetClass == 'HV' && B.Type == 'Zone'", "1mm") \
        + rule.format("inside", ONE, "1mm") + rule.format("iso", "A.NetClass == 'HV'", "60mil") \
        + rule.format("fine", "A.NetClass == 'HV'", "0.9mm") + '(rule "all" (constraint clearance (min 1mm)))\n'
    mm, conditions = dru.clearances(text)
    assert mm == pytest.approx({"iso": 1.524, "all": 1.0}) and conditions == {"iso": "A.NetClass == 'HV'", "all": ""}


# ------------------------------------------------------------------ how KiCad reads a condition

@pytest.mark.parametrize("condition, holds", [
    ("A.NetName == 'no' && A.NetName == '/D' || A.NetName == '/D'", False),   # `||` first, not as in other languages
    ("A.NetName == '/D' || A.NetName == '/D' && A.NetName == 'no'", False),
    ("A.NetName == 'no' || A.NetName == '/D' && B.NetName == 'GND' || A.NetName == 'no'", True),
    ("A.NetName == 'gnd' && B.netname == '/d'", True),                     # no case, and A and B either way
    ("A.NetName == 'G*' && B.NetName == '/?'", True),
    ("A.memberOfFootprint('U*') && B.memberOfFootprint('J1')", True),
    ("A.memberOfFootprint('u2')", False),
    ("A.memberOfFootprint('ic:SO')", True),
    ("A.NetClass == 'Default' && B.NetClass == 'default'", True),
    ("A.hasNetclass('default')", False),
    ("A.NetClass != B.NetClass", False),                                   # neither has one
    ("A.NetName != B.NetName && A.Net != B.Net", True),
    ("A.insideCourtyard('J1')", None),
    ("A.NetName == '/D' && A.insideCourtyard('J1')", None),
    ("A.NetName == 'no' && A.insideCourtyard('J1')", False),
    ("!A.NetName == '/D'", None),
    ("A.Width > 0.5mm || AB.isCoupledDiffPair() || L == 'F.Cu'", None),
])
def test_conditions_as_kicad(condition, holds):
    """Tried with the DRC of KiCad 10: 60 conditions made at random mark the same pads."""
    items = {"A": dru._Item("J1", "lib:part", "/D", "Default"), "B": dru._Item("U2", "ic:SO", "GND", "Default")}
    leaves = []
    tree = dru._shorten(dru.parse(condition), leaves)
    a, b = (([dru._value(n, lambda x: dru._holds(x, items[k])) for n in leaves], "Default") for k in "AB")
    both = [dru._value(tree, lambda n: dru._between(n, p, q)) for p, q in ((a, b), (b, a))]
    assert (True if True in both else None if None in both else False) is holds


def test_a_net_with_a_class_is_in_default_too():
    x = dru._Item("R1", "", "/HV1", "HV")
    assert all(dru._holds(dru.parse(c), x) for c in ("A.NetClass == 'Default'", "A.hasNetclass('Default')", "A.NetClass == 'HV'"))
    assert not dru._holds(dru.parse("A.NetClass == 'Power'"), x)
    assert dru._holds(dru.parse("A.NetClass == 'HV'"), x._replace(net_class=None)) is None      # no .kicad_pro: not known


# ------------------------------------------------------------------ the side

def test_the_side_of_each_condition():
    hv = {"classes": ["HV"]}
    assert _sides("A.hasNetclass('HV') && !B.hasNetclass('HV')") == [(hv, None)]
    assert _sides("B.NetClass != 'hv' && A.NetClass == 'hv'") == [(hv, None)]
    assert _sides("(A.NetName == '/hv1' || A.NetName == '/HV2' || A.NetName == '/gone') && !(B.NetName == '/HV?')") \
        == [({"nets": ["/HV1", "/HV2"]}, None)]
    assert _sides("A.NetName == '/HV*' && B.NetName != '/HV*'") == [({"nets": ["/HV*"]}, None)]
    assert _sides("(A.memberOfFootprint('U3') || A.NetName == '/HV*') && !(B.memberOfFootprint('U3') || B.NetName == '/HV*')") \
        == [({"nets": ["/HV*"], "footprints": ["U3"]}, None)]
    # between two pads on the same net there is no clearance, so there is nothing to say of them
    assert _sides("A.NetName == '/HV1'") == [({"nets": ["/HV1"]}, None)]
    # HV would leave out /HV1 with /HV2, so it is not offered
    assert _sides("A.NetClass == 'HV' && A.NetName == '/HV1'") == [({"nets": ["/HV1"]}, None)]


def test_both_sides_named_in_each_part_of_an_or():
    sides = lambda c: sorted(str(r) for r, _ in _sides(c))
    # written in both directions, though KiCad already looks at both
    # /D is in Default today, but the side names it: if it changes class, the barrier still keeps it apart
    assert sides("(A.NetName == '/HV1' || (A.NetName == '/D' && A.NetClass != 'Default')) && B.NetName == 'GND'") \
        == ["{'nets': ['/HV1', '/D']}", "{'nets': ['GND']}"]
    both = "(A.NetName == '/HV1' && B.NetName == 'VCC') || (B.NetName == '/HV1' && A.NetName == 'VCC')"
    assert sides(both) == ["{'nets': ['/HV1']}", "{'nets': ['VCC']}"]
    # two different pairs: what the same item is in one or in the other
    assert sides("(A.NetName == '/HV1' && B.NetName == '/D') || (A.NetName == '/HV2' && B.NetName == 'GND')") \
        == ["{'nets': ['/D', 'GND']}", "{'nets': ['/HV1', '/HV2']}"]


def test_what_it_asks_in_excess_is_said():
    # HV_LOW may be nearer: the barrier cannot say it
    ((rule, note),) = _sides("A.NetClass == 'HV' && B.NetClass != 'HV' && B.NetClass != 'HV_LOW'")
    assert rule == {"classes": ["HV"]} and note == "stricter than the .kicad_dru with net /LOW"
    # the exception of J1 is not a side
    ((rule, note),) = _sides("A.NetClass == 'HV' && B.NetClass != 'HV' && !(B.Type == 'Pad' && B.memberOfFootprint('J1'))")
    assert rule == {"classes": ["HV"]} and note == "stricter than the .kicad_dru with J1"
    # two sides are named: either keeps them apart, first the one that asks the least of the rest
    two = _sides("A.NetClass == 'HV' && B.NetClass == 'Power'")
    assert [r for r, _ in two] == [{"classes": ["Power"]}, {"classes": ["HV"]}] and all(n for _, n in two)


def test_who_is_named_in_the_excess_is_not_who_has_to_keep_it():
    note = lambda c: _sides(c)[0][1]
    # the pads of R1 on HV; R1 is also on this side, and its other net does have to keep the clearance
    assert note("A.NetClass == 'HV' && B.NetClass != 'HV' && A.NetName != '/HV2'") == "stricter than the .kicad_dru with net /HV2"
    assert note("A.memberOfFootprint('J1') && !B.memberOfFootprint('J1') && A.NetName != '/D'") == "stricter than the .kicad_dru with net /D"
    # J1 and not /HV1, which R1 has too
    assert note("A.NetClass == 'HV' && B.NetClass != 'HV' && !A.memberOfFootprint('J1')") == "stricter than the .kicad_dru with J1"


def test_two_pads_of_a_part_are_not_an_excess():
    b = Board("", "", [_part("J1", "/X", "/Y"), _part("R1", "/Z")], box(0, 0, 9, 9))
    assert [tuple(s) for s in dru.sides(b, 2.0, "A.NetName == '/X' && B.NetName != '/Y'")] == [({"nets": ["/X"]}, None)]


def test_what_it_leaves_out_is_said_or_not_offered():
    ((rule, note),) = _sides("A.NetClass == 'HV'")                         # also between two of its nets
    less = "it does not keep the nets of this side apart from each other, as the .kicad_dru does"
    assert rule == {"classes": ["HV"]} and note == less
    assert _sides("A.NetClass == 'HV' && B.NetClass != 'HV_LOW'") == [(rule, less + "; stricter than the .kicad_dru with net /LOW")]
    for condition in ("A.NetClass == 'HV' && B.NetClass == 'HV'", "", "A.NetClass == 'gone'", "A.insideArea('X')",
                      "A.NetClass == 'HV' || A.insideArea('X')", "A.NetClass == 'HV' &&", "A.NetClass != B.NetClass"):
        assert _sides(condition) == [], condition


def test_nets_with_brackets_are_escaped():
    b = _board()
    b.footprints.append(_part("U9", "/D[0]", "/D[1]"))
    (s,) = dru.sides(b, 2.0, "(A.NetName == '/D[0]' || A.NetName == '/D[1]') && B.NetName != '/D[?]'")
    assert s.rule == {"nets": ["/D[[]0]", "/D[[]1]"]} and s.note is None


def test_without_net_classes_a_class_tells_nothing():
    b = _board("A.NetClass == 'HV' && B.NetClass != 'HV'")
    b.net_class = {}
    (g,) = dru.gaps(b, None)
    assert g.sides == [] and '"nets": [...]' in dru.missing(b, g)
    for other in ("B.NetClass == 'HV'", "A.NetClass != B.NetClass"):        # not known: it could be
        assert [s.rule for s in dru.sides(b, 2.0, f"A.NetName == '/HV1' && {other}")] == [{"nets": ["/HV1"]}]


# ------------------------------------------------------------------ as a question

def test_the_question_and_its_rule():
    b = _board("A.NetClass == 'HV' && B.NetClass != 'HV'", back="B.NetClass == 'HV' && A.NetClass != 'HV'")
    (q,) = [q for q in ask(b, None, verify(b, None).decoupling) if q["about"] == "barrier"]
    rule = {"type": "barrier", "dru": ["rule", "back"], "min": 2.0, "classes": ["HV"]}
    assert q["answers"] == [{"to": "classes HV", "rule": {"constraints": [rule]}}] and q["dru"] == ["rule", "back"]
    assert q["refs"] == []                                                 # as in every question, for who looks for a part
    assert line(q) == "which side do rule and back (2 mm) of the .kicad_dru keep apart from the rest? classes HV"
    assert not [w for w in verify(b, None).warnings if "kicad_dru" in w]
    rules = q["answers"][0]["rule"]
    assert dru.gaps(b, rules) == [] and not [q for q in ask(b, rules, []) if q["about"] == "barrier"]


def test_rules_with_another_clearance_are_another_question():
    b = _board("A.NetClass == 'HV' && B.NetClass != 'HV'", more="A.NetClass == 'HV' && B.NetClass != 'HV'")
    b.dru_clearances["more"] = 3.0
    assert [(g.names, g.mm) for g in dru.gaps(b, None)] == [(["rule"], 2.0), (["more"], 3.0)]


def test_the_note_goes_with_the_answer():
    b = _board("A.NetClass == 'HV' && B.NetClass != 'HV' && B.NetClass != 'HV_LOW'")
    (q,) = [q for q in ask(b, None, []) if q["about"] == "barrier"]
    note = "stricter than the .kicad_dru with net /LOW"
    assert q["answers"][0]["note"] == note and line(q).endswith(f"? classes HV ({note})")


def test_a_condition_that_does_not_tell_is_a_warning():
    b = _board("A.insideArea('X')")
    assert [w for w in verify(b, None).warnings if '"rule" (clearance 2 mm)' in w and '"nets": [...]' in w]
    assert not [q for q in ask(b, None, []) if q["about"] == "barrier"]


@pytest.mark.skipif(not BY1515.exists(), reason="missing board")
def test_by1515_as_the_designer_wrote_them(tmp_path):
    """The two barriers come out as the designer wrote them by hand, and added with `add_rules` they let `place` go on."""
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"b{ext}")
    board, path = tmp_path / "b.kicad_pcb", tmp_path / "placement" / "b.rules.json"
    asked = [q for q in actions.measure(board).questions if q["about"] == "barrier"]
    said = actions.add_rules(board, [{"rule": q["answers"][0]["rule"], "why": "b.kicad_dru"} for q in asked], path)
    assert len(said["added"]) == 2
    plain = lambda cs: [{k: sorted(v) if isinstance(v, list) else v for k, v in c.items() if k in ("dru", "min", "nets", "footprints")}
                        for c in cs if c["type"] == "barrier"]
    by_hand = actions.read_rules(BY1515_RULES)
    rules = actions.read_rules(path)
    assert plain(rules["constraints"]) == plain(by_hand["constraints"])
    assert dru.gaps(read_board(board), rules) == []


@pytest.mark.skipif(not INA.exists(), reason="missing board")
def test_place_does_not_refuse_for_a_zone(tmp_path, monkeypatch):
    for ext in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(INA.with_suffix(ext), tmp_path / f"b{ext}")
    rule = "(version 1)\n(rule \"antipad\" (condition \"A.Type == 'Pad' && A.NetName == 'GND' && {}\")" \
           " (constraint clearance (min 1mm)))\n"
    (tmp_path / "b.kicad_dru").write_text(rule.format("B.Type == 'Zone'"), encoding="utf-8")
    assert dru.gaps(read_board(tmp_path / "b.kicad_pcb"), None) == []
    (tmp_path / "b.kicad_dru").write_text(rule.format("B.Type != 'Zone'"), encoding="utf-8")
    with pytest.raises(ValueError, match='"dru": "antipad", "min": 1.0, "nets": \\["GND"\\]'):
        actions.place(tmp_path / "b.kicad_pcb")
    (tmp_path / "b.kicad_dru").write_text(rule.format("B.insideArea('X')").replace("A.NetName == 'GND'", "A.Net > 0"), encoding="utf-8")
    with pytest.raises(ValueError, match='"dru": "antipad", "min": 1, "nets": \\[...\\]'):          # the condition does not tell
        actions.place(tmp_path / "b.kicad_pcb")

    def placing(*_, **__):
        raise RuntimeError("placing")
    monkeypatch.setattr("kicad_placement.place.place", placing)
    with pytest.raises(RuntimeError, match="placing"):
        actions.place(tmp_path / "b.kicad_pcb", force=True)
