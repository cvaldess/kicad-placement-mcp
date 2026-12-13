"""Starts the KiCad placement server for the Claude plugin.

The server is the kicad-placement-mcp package from PyPI, at the version pinned in uv.lock. uv starts this file in the
plugin folder; relative board paths are read from the user's project instead, when Claude says where it is.
"""
import os

from kicad_placement.mcp_server import main

project = os.environ.get("CLAUDE_PROJECT_DIR")
if project and os.path.isdir(project):
    os.chdir(project)
main()
