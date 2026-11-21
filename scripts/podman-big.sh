#!/usr/bin/env bash
# podman with its image store on the large /workspace disk. The root disk is too small.
exec "$HOME/.local/bin/podman" --root /workspace/.podman/storage \
  --storage-opt overlay.mount_program="$HOME/.local/podman-static/usr/local/bin/fuse-overlayfs" \
  --storage-opt overlay.ignore_chown_errors=true "$@"
