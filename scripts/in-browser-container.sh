#!/usr/bin/env bash
# Run a command in the Playwright container, where Chromium can launch.
# Needs podman: run installs/podman.sh first.
# Usage: scripts/in-browser-container.sh pytest tests_e2e --browser chromium
#        scripts/in-browser-container.sh python scripts/debug_<slug>.py
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
PODMAN="${PODMAN:-$HOME/.local/bin/podman}"
# Keep the tag equal to the playwright version in uv.lock.
IMAGE="mcr.microsoft.com/playwright/python:v1.60.0-noble"

# The venv lives in a named volume. The host .venv is built for another Python.
# A second checkout that runs at the same time should set its own MOP_E2E_VOLUME.
VOLUME="${MOP_E2E_VOLUME:-mop-e2e}"
# Each run installs uv again. A new uv version writes a second copy of the cache.
UV_VERSION="0.13.5"
exec "$PODMAN" run --rm \
  -v "$REPO:/workspace" -v "$VOLUME:/opt/mop" -w /workspace \
  -e UV_PROJECT_ENVIRONMENT=/opt/mop/venv \
  -e UV_CACHE_DIR=/opt/mop/uv-cache \
  -e UV_LINK_MODE=copy \
  -e UV_PYTHON=3.13 \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -e UV_VERSION="$UV_VERSION" \
  "$IMAGE" bash -c '
    command -v uv >/dev/null || pip install -q --break-system-packages --root-user-action=ignore "uv==$UV_VERSION"
    # Several checkouts share this venv. One sync at a time.
    flock /opt/mop/sync.lock uv sync --group dev --frozen -q
    exec uv run --frozen "$@"
  ' -- "$@"
