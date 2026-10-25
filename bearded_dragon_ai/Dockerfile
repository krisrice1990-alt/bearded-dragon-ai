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
# If the cpuinfo check itself fails, the build falls back to the legacy
# set — the safe direction, since that stack also runs fine on modern
# CPUs.
COPY requirements.txt requirements-legacy-cpu.txt requirements-armv7.txt requirements-live.txt /tmp/
# The chosen set and the live-view set are installed in ONE pip run,
# in a single resolver pass — never as a second, separate install.
# A separate live-view install has nothing holding the base set's
# pins, so pip upgrades shared packages past them: shipped in
# v1.5.0, it replaced the legacy path's numpy 1.26.4 (the last
# numpy whose wheel runs on pre-x86-64-v2 CPUs) with numpy 2.x
# (wheel baseline x86-64-v2), and the add-on crash-looped at
# import time on exactly the old PCs the legacy set exists for
# (live failure 2026-10-24, "NumPy was built with baseline
# optimizations: (X86_V2) but your machine doesn't support").
# In one pass the resolver instead picks the OpenCV build that
# fits the pinned numpy (4.11.x beside numpy 1.26.4). armv7 is the
# exception: it has no live-view wheel at all, so it installs its
# own set alone and the panel uses the latest-frame view there.
RUN if [ "$(uname -m)" = "armv7l" ]; then \
        echo "armv7 detected: installing NCNN-engine requirements (no live-view wheel for armv7; panel uses the latest-frame view)"; \
        pip install --no-cache-dir --prefer-binary --break-system-packages -r /tmp/requirements-armv7.txt; \
    elif [ "$(uname -m)" = "x86_64" ] && ! grep -qw avx2 /proc/cpuinfo; then \
        echo "x86_64 CPU without AVX2 detected: installing legacy-CPU requirements + live-view requirements in one pass"; \
        pip install --no-cache-dir --prefer-binary -r /tmp/requirements-legacy-cpu.txt -r /tmp/requirements-live.txt; \
    else \
        pip install --no-cache-dir --prefer-binary -r /tmp/requirements.txt -r /tmp/requirements-live.txt; \
    fi \
    && rm -f /tmp/requirements.txt /tmp/requirements-legacy-cpu.txt /tmp/requirements-armv7.txt /tmp/requirements-live.txt

COPY run.sh /
COPY app /app
RUN chmod a+x /run.sh

WORKDIR /app
# Headless worker: no EXPOSE, no published ports, no server of any kind —
# the add-on only makes outbound connections.
CMD [ "/run.sh" ]
