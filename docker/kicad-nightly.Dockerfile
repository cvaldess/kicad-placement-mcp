# KiCad nightly (10.99 → 11), isolated, for testing `apply` through the IPC API without a GUI.
# The PPA only keeps the latest build: the built image IS the pinned version (tag it with the date). Without --no-cache,
# Docker reuses the layer of an earlier build and keeps that one's nightly.
#   docker build --no-cache -t kicad-placement-kicad:nightly-YYYYMMDD -f docker/kicad-nightly.Dockerfile docker
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends software-properties-common gpg-agent ca-certificates \
 && add-apt-repository -y ppa:kicad/kicad-dev-nightly \
 && apt-get update \
 && apt-cache policy kicad-nightly kicad-nightly-cli kicad 2>/dev/null | head -20 \
 && apt-get install -y --no-install-recommends kicad-nightly xvfb xauth python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir kicad-python==0.9.3
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /work
