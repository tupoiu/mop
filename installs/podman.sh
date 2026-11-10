#!/usr/bin/env bash
# Rootless static podman for the sandboxed dev container.
# The install does not survive a container rebuild. Run this again after one.
# Usage: installs/podman.sh   (then call ~/.local/bin/podman)
set -euo pipefail

PREFIX="$HOME/.local/podman-static"
CONF="$HOME/.config/containers"
URL="https://github.com/mgoltzsche/podman-static/releases/latest/download/podman-linux-amd64.tar.gz"

mkdir -p "$PREFIX" "$CONF" "$HOME/.local/bin"
curl -fsSL "$URL" | tar xz -C "$PREFIX" --strip-components=1

BIN="$PREFIX/usr/local/bin"
LIB="$PREFIX/usr/local/lib/podman"

# The sandbox has no /dev/net/tun, cannot mount /proc and blocks sethostname.
# So containers share the host network, pid and uts namespaces.
cat > "$CONF/containers.conf" <<EOF
[containers]
netns = "host"
pidns = "host"
utsns = "host"
cgroups = "disabled"

[engine]
runtime = "crun"
cgroup_manager = "cgroupfs"
events_logger = "file"
helper_binaries_dir = ["$LIB", "$BIN"]
conmon_path = ["$LIB/conmon"]

[engine.runtimes]
crun = ["$BIN/crun"]
EOF

# Only one uid is mapped (no /etc/subuid), so chown inside images must not fail.
cat > "$CONF/storage.conf" <<EOF
[storage]
driver = "overlay"

[storage.options.overlay]
mount_program = "$BIN/fuse-overlayfs"
ignore_chown_errors = "true"
EOF

cat > "$CONF/policy.json" <<EOF
{"default": [{"type": "insecureAcceptAnything"}]}
EOF

cat > "$CONF/registries.conf" <<EOF
unqualified-search-registries = ["docker.io"]
EOF

cat > "$HOME/.local/bin/podman" <<EOF
#!/usr/bin/env bash
export PATH="$BIN:\$PATH"
exec "$BIN/podman" "\$@"
EOF
chmod +x "$HOME/.local/bin/podman"

"$HOME/.local/bin/podman" --version
