"""The PNG says which font its labels use, once per process: a preview that looks different on another machine can be
explained from the server log (review comment of 14-12-2026 on render.py)."""
import logging

from kicad_placement import render


def test_font_logged_once(caplog):
    render._font_used.cache_clear()
    with caplog.at_level(logging.INFO, logger="kicad_placement.render"):
        for size in (9, 18, 20):
            assert render._font(size) is not None
    lines = [r.getMessage() for r in caplog.records if r.name == "kicad_placement.render"]
    assert len(lines) == 1 and lines[0].startswith("PNG labels: ")
