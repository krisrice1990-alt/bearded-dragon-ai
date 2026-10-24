# Home Assistant add-on image.
#
# Base: Debian (glibc) — deliberately NOT the Alpine (musl) Home Assistant
# base images. onnxruntime publishes manylinux (glibc) wheels only; there
# is NO musllinux wheel, so an Alpine base cannot pip-install it (proven
# 2026-10-24 by wheel resolution against PyPI). The Supervisor passes
# --build-arg BUILD_FROM per build.yaml; the default below is for local
# builds. Python 3.12 matches the stack the detector was verified on.
ARG BUILD_FROM=python:3.12-slim-bookworm
FROM ${BUILD_FROM}

# The official python image ships bash (run.sh is a bash script) and pip.
# Every requirement resolves to a prebuilt manylinux wheel on this base,
# so no compiler toolchain is needed.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --prefer-binary -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY run.sh /
COPY app /app
RUN chmod a+x /run.sh

WORKDIR /app
# Headless worker: no EXPOSE, no published ports, no server of any kind —
# the add-on only makes outbound connections.
CMD [ "/run.sh" ]
