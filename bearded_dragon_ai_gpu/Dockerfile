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

# The official python image ships bash (run.sh is a bash script) and pip,
# and so does the Debian base below once its Python is installed. Every
# requirement resolves to a prebuilt wheel on these bases, so no
# compiler toolchain is needed.
#
# 32-bit ARM (armv7) is the exception: build.yaml gives it a plain
# debian:bookworm-slim base (no Python at all), because onnxruntime has
# no armv7l wheel and the armv7 build runs a different engine (below).
# Install Debian's system Python 3.11 plus its armhf numpy/Pillow
# builds — PyPI publishes no armv7l wheels for numpy or Pillow either,
# so apt is the official source for them on this architecture.
RUN if [ "$(uname -m)" = "armv7l" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends \
            python3 python3-pip python3-numpy python3-pil \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# ffmpeg (v1.11.0, RTSP-only): the one shared RTSP session
# (app/rtsp_source.py) is an ffmpeg process — it demuxes the
# camera's RTSP stream into detection frames, the panel live
# view, and the audio track. ffmpeg comes from apt, so every
# architecture (including armv7, which never had an OpenCV
# live-view wheel) gets a live view. Installed unconditionally.
# mesa-va-drivers rides along so ffmpeg can use VA-API
# hardware decode when the container can see the host GPU
# (config.yaml maps /dev/dri through): on the owner's 2-core
# Core 2 Duo box the R7 240 then decodes the H.264 stream
# instead of the cores. On a host with no GPU the package is
# inert — ffmpeg simply finds no render node and decodes on
# the CPU. The driver is what the Mesa radeonsi VA-API
# backend ships as on Debian bookworm.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg mesa-va-drivers vainfo \
    && rm -rf /var/lib/apt/lists/*

# Which requirement set gets installed is decided HERE, at build time:
# Home Assistant builds this image locally on the user's own machine, so
# the build host is the run host.
#
# - armv7: requirements-armv7.txt — the NCNN engine (official ncnn wheel;
#   it publishes armv7l builds) running the NCNN conversion of the
#   model. The app selects NCNN by architecture at runtime; the user
#   never picks an engine.
# - x86_64 without AVX2 (older Intel PCs): the legacy pins in
#   requirements-legacy-cpu.txt. QEMU CPU-restriction testing
#   (2026-10-24) verified that set runs real inference on profiles down
#   to the SSE3 baseline, while newer pins keep raising the floor (e.g.
#   numpy >= 2.5 requires x86-64-v2) — the legacy set is the
#   conservative choice for old CPUs.
# - Everything else (AVX2 x86_64, aarch64): requirements.txt.
#
# The Kaggle CLI (kaggle==2.2.5) rides in all three sets
# (v1.12.9): it is a pure-Python wheel, and its one
# transitive dependency without an armv7l wheel (PyYAML)
# builds pure-Python from its sdist when libyaml headers are
# absent — which is exactly this image (no compiler, no
# -dev packages) — so the armv7 build does not fail on it.
# PyYAML is pinned in requirements-armv7.txt to guard
# against a future release changing its build backend.
# (v1.12.8 wrongly omitted the CLI from armv7 on the
# assumption that the sdist build would fail; corrected
# v1.12.9, with a real armv7 image-build test still owed.)
#
# If the cpuinfo check itself fails, the build falls back to the legacy
# set — the safe direction, since that stack also runs fine on modern
# CPUs.
COPY requirements.txt requirements-legacy-cpu.txt requirements-armv7.txt /tmp/
# The chosen set is installed in ONE pip run. OpenCV is gone
# (v1.11.0): ffmpeg decodes the frames now, so there is no
# live-view requirement set any more — the old
# requirements-live.txt (OpenCV) is deleted.
RUN if [ "$(uname -m)" = "armv7l" ]; then \
        echo "armv7 detected: installing NCNN-engine requirements"; \
        pip install --no-cache-dir --prefer-binary --break-system-packages -r /tmp/requirements-armv7.txt; \
    elif [ "$(uname -m)" = "x86_64" ] && ! grep -qw avx2 /proc/cpuinfo; then \
        echo "x86_64 CPU without AVX2 detected: installing legacy-CPU requirements"; \
        pip install --no-cache-dir --prefer-binary -r /tmp/requirements-legacy-cpu.txt; \
    else \
        pip install --no-cache-dir --prefer-binary -r /tmp/requirements.txt; \
    fi \
    && rm -f /tmp/requirements.txt /tmp/requirements-legacy-cpu.txt /tmp/requirements-armv7.txt

COPY run.sh /
COPY app /app
RUN chmod a+x /run.sh

WORKDIR /app
# No EXPOSE and no published host ports. The one server in the
# image is the sidebar panel's HTTP server (app/webui.py),
# reachable only through Home Assistant's authenticated
# Ingress proxy; every other connection the add-on makes is
# outbound.
CMD [ "/run.sh" ]
