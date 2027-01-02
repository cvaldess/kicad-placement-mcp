"""MCP server: tools, output next to the board (placement/) and start over stdio the way an MCP client launches it.
`apply` against KiCad is tested in test_apply.py (Docker); here only that a missing proposal fails with a clear message.
"""
import json
import shutil
import sys
from pathlib import Path

import anyio
import pytest
from mcp import Client, StdioServerParameters

from kicad_placement.apply import read_moves, read_texts
from kicad_placement.kicad_pcb import read_board
from kicad_placement.mcp_server import server
from boards import BY1515, BY1515_RULES


def _call(server_or_params, name: str, args: dict):
    async def f():
        async with Client(server_or_params) as c:
            return await c.call_tool(name, args)
    return anyio.run(f)


def _data(res) -> dict:
    assert not res.is_error, res.content
    return res.structured_content if res.structured_content is not None else json.loads(res.content[0].text)


def test_tools():
    async def f():
        async with Client(server) as c:
            return (await c.list_tools()).tools
    tools = {t.name: t for t in anyio.run(f)}
    assert set(tools) == {"measure", "orient", "place", "texts", "add_rules", "apply"}
    assert tools["apply"].annotations.destructive_hint is True        # the only one that touches anything: KiCad
    assert all(tools[n].annotations.destructive_hint is False for n in ("measure", "orient", "place", "texts", "add_rules"))
    assert tools["apply"].input_schema["required"] == ["board", "proposal"]
    assert tools["apply"].input_schema["properties"]["keep_texts"]["default"] is False                  # F97


@pytest.mark.skipif(not BY1515.exists() or not BY1515_RULES.exists(), reason="missing the BY1515 board or its rules")
def test_measure_and_place_next_to_the_board(tmp_path):
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"BY1515_NUCLEO{ext}")
    (tmp_path / "placement").mkdir()
    shutil.copy(BY1515_RULES, tmp_path / "placement" / "BY1515_NUCLEO.rules.json")
    board = str(tmp_path / "BY1515_NUCLEO.kicad_pcb")

    m = _data(_call(server, "measure", {"board": board}))
    assert m["rules"].endswith("BY1515_NUCLEO.rules.json")          # the rules are found on their own
    assert [a.split(":")[0] for a in m["warnings"]] == ["routed board"]   # the .kicad_dru is covered (barrera_tc)
    assert ["C8"] in [q["refs"] for q in m["questions"]] and "more_questions" not in m      # F91, F92
    assert not any(p.startswith("barrier") for p in m["problems"])  # the hand placement complies with the barrier
    assert Path(m["json"]).is_file() and Path(m["png"]).is_file()
    assert Path(m["png"]).parent == tmp_path / "placement"

    r = _data(_call(server, "place", {"board": board, "movable": "R14, C4,C3,R13,C20"}))
    assert len(r["changed"]) + len(r["unchanged"]) + len(r["no_room"]) == 5
    assert not any(p.startswith("barrier") for p in r["problems"])
    assert m["summary"]["silk_clashes"] == r["summary"]["silk_clashes"]["before"] >= r["summary"]["silk_clashes"]["after"]
    assert r["texts_no_room"] == [] and set(r["texts_moved"]) <= {h.ref for h in read_board(board).footprints}     # F97
    assert json.loads(Path(r["proposal"]).read_text(encoding="utf-8"))["questions"] == r["questions"]
    moves = read_moves(json.loads(Path(r["proposal"]).read_text(encoding="utf-8")))
    assert sorted(x.ref for x in moves) == sorted([c.split()[0] for c in r["changed"]] + r["unchanged"])
    assert all("←" in c for c in r["changed"])                     # how much each one moves
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == [
        "BY1515_NUCLEO.kicad_dru", "BY1515_NUCLEO.kicad_pcb", "BY1515_NUCLEO.kicad_pro"]   # the board, untouched


@pytest.mark.skipif(not BY1515.exists(), reason="missing the BY1515 board")
def test_add_the_rule_of_an_answer(tmp_path):
    """F93: from the question to the rules file, which was not there, and the question is not asked again."""
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"b{ext}")
    board = str(tmp_path / "b.kicad_pcb")
    q, = [q for q in _data(_call(server, "measure", {"board": board}))["questions"] if q["refs"] == ["C8"]]
    new = [{"rule": q["answers"][0]["rule"], "why": "U3 datasheet"}]
    r = _data(_call(server, "add_rules", {"board": board, "new": new}))
    assert r["added"] == ["decoupling C8 → U3:16"] and Path(r["rules"]) == tmp_path / "placement" / "b.rules.json"
    m = _data(_call(server, "measure", {"board": board}))
    assert m["rules"] and not any("C8" in q["refs"] for q in m["questions"])
    res = _call(server, "add_rules", {"board": board, "new": [{"rule": q["answers"][1]["rule"], "why": "x"}]})
    assert res.is_error and "already have C8 → U3:16" in res.content[0].text
    res = _call(server, "add_rules", {"board": board, "new": new, "rules": str(tmp_path / "typo.json")})
    assert res.is_error and "does not exist" in res.content[0].text and not (tmp_path / "typo.json").exists()


@pytest.mark.skipif(not BY1515.exists(), reason="missing the BY1515 board")
def test_texts_proposes_and_touches_nothing(tmp_path):
    """F109: the references that are wrong on a board that is already placed."""
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"b{ext}")
    board = tmp_path / "b.kicad_pcb"
    r = _data(_call(server, "texts", {"board": str(board)}))
    assert [t.split()[0] for t in r["texts"]] == ["C16", "U5"] and r["texts_no_room"] == ["R15", "R16"]
    assert Path(r["proposal"]) == tmp_path / "placement" / "b.texts.json"
    proposal = json.loads(Path(r["proposal"]).read_text(encoding="utf-8"))
    assert read_moves(proposal) == [] and [t.ref for t in read_texts(proposal)] == ["C16", "U5"]
    assert board.read_bytes() == BY1515.read_bytes()


def test_clear_errors(tmp_path):
    res = _call(server, "measure", {"board": str(tmp_path / "missing.kicad_pcb")})
    assert res.is_error and "does not exist" in res.content[0].text
    res = _call(server, "measure", {"board": str(tmp_path / "board.kicad_sch")})
    assert res.is_error and ".kicad_pcb" in res.content[0].text
    if BY1515.exists():
        res = _call(server, "apply", {"board": str(BY1515), "proposal": str(tmp_path / "none.json")})
        assert res.is_error and "the proposal" in res.content[0].text and "does not exist" in res.content[0].text


def test_start_over_stdio():
    """The way an MCP client launches it: a separate process, `python -m kicad_placement.mcp_server`."""
    params = StdioServerParameters(command=sys.executable, args=["-I", "-X", "utf8", "-m", "kicad_placement.mcp_server"])

    async def f():
        async with Client(params) as c:
            return [t.name for t in (await c.list_tools()).tools]
    assert sorted(anyio.run(f)) == ["add_rules", "apply", "measure", "orient", "place", "texts"]
