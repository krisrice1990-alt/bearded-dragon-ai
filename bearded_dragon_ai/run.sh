#!/usr/bin/env bash
# Add-on entrypoint. /data is the persistent add-on storage.
set -euo pipefail

mkdir -p /data/snapshots /data/uncertain

exec python3 -u /app/main.py
