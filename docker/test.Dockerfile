# Image for the `apply` tests without a GUI (tests/test_apply.py): the pinned nightly + what the package needs.
# The code does not go inside: it is mounted on /src and used with PYTHONPATH=/src/src.
# kicad-python is the version users get from pyproject.toml; the base may carry an older one (the PPA only keeps the
# latest nightly, so the pinned KiCad cannot be rebuilt: the kipy version is changed here instead).
#   docker build -t kicad-placement-test:nightly-20261027 -f docker/test.Dockerfile docker
# The tests use that tag; another one goes in the KICAD_PLACEMENT_TEST_IMAGE environment variable.
ARG BASE=kicad-placement-kicad:nightly-20261027
FROM ${BASE}
RUN pip install --no-cache-dir "shapely>=2.1" numpy "pillow>=10" kicad-python==0.9.3
