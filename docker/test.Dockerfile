# Image for the `apply` tests without a GUI (tests/test_apply.py): the pinned nightly + what the package needs.
# The code does not go inside: it is mounted on /src and used with PYTHONPATH=/src/src.
#   docker build -t kicad-placement-test:nightly-20261027 -f docker/test.Dockerfile docker
ARG BASE=kicad-placement-kicad:nightly-20261027
FROM ${BASE}
RUN pip install --no-cache-dir "shapely>=2.0" numpy "pillow>=10"
