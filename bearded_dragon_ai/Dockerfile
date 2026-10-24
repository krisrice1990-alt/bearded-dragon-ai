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
#
# Which requirement set gets installed is decided HERE, at build time:
# Home Assistant builds this image locally on the user's own machine, so
# the build host is the run host. Current onnxruntime wheels require
# AVX2; on an x86_64 CPU without it (older Intel PCs) the legacy pins in
# requirements-legacy-cpu.txt are installed instead. aarch64 and AVX2
# machines get requirements.txt, exactly as before. If the cpuinfo check
# itself fails, the build falls back to the legacy set — the safe
# direction, since that stack also runs fine on modern CPUs.
COPY requirements.txt requirements-legacy-cpu.txt /tmp/
RUN if [ "$(uname -m)" = "x86_64" ] && ! grep -qw avx2 /proc/cpuinfo; then \
        echo "x86_64 CPU without AVX2 detected: installing legacy-CPU requirements"; \
        pip install --no-cache-dir --prefer-binary -r /tmp/requirements-legacy-cpu.txt; \
    else \
        pip install --no-cache-dir --prefer-binary -r /tmp/requirements.txt; \
    fi \
    && rm -f /tmp/requirements.txt /tmp/requirements-legacy-cpu.txt

COPY run.sh /
COPY app /app
RUN chmod a+x /run.sh

WORKDIR /app
# Headless worker: no EXPOSE, no published ports, no server of any kind —
# the add-on only makes outbound connections.
CMD [ "/run.sh" ]
