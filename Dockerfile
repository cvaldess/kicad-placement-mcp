# MCP server (stdio) of kicad-placement-mcp, for the Docker MCP Toolkit or any MCP client that runs containers.
#
#   docker run -i --rm -v /path/to/boards:/boards ghcr.io/cvaldess/kicad-placement-mcp:latest
#
# The boards must be mounted: the tools read them by their path inside the container (/boards/...), and write their
# proposals next to them, in placement/. `apply` needs the KiCad IPC socket, which a container cannot reach on Windows
# or macOS: there, run measure / place / orient in the container and apply from a local install.
FROM python:3.13-slim

LABEL io.modelcontextprotocol.server.name="io.github.cvaldess/kicad-placement-mcp"
LABEL org.opencontainers.image.source="https://github.com/cvaldess/kicad-placement-mcp"
LABEL org.opencontainers.image.description="Component placement for KiCad boards: MCP server"
LABEL org.opencontainers.image.licenses="GPL-3.0-or-later"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && rm -rf /app/src

RUN useradd --create-home --uid 1000 placement
USER placement
WORKDIR /boards

ENTRYPOINT ["kicad-placement-mcp"]
