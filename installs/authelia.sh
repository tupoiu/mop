#!/usr/bin/env bash
# Authelia in podman, run by systemd through a Quadlet unit. See specs/authelia-auth/spec.md.
# Usage: installs/authelia.sh <username>
# Asks for the user's password the first time. Run it again to update the config or
# the image; secrets, users and the database are kept.
set -euo pipefail

USER_NAME="${1:?usage: installs/authelia.sh <username>}"
HERE="$(cd "$(dirname "$0")" && pwd)/authelia"
IMAGE="$(sed -n 's/^Image=//p' "$HERE/authelia.container")"

# Quadlet came in podman 4.4.
version="$(podman --version | awk '{print $3}')"
if [ "$(printf '%s\n4.4\n' "$version" | sort -V | head -1)" != "4.4" ]; then
  echo "podman $version has no Quadlet. Authelia needs podman 4.4 or later." >&2
  exit 1
fi

sudo install -d -m 755 /etc/authelia/config /var/lib/authelia
sudo install -d -m 700 /etc/authelia/secrets
sudo install -m 644 "$HERE/configuration.yml" /etc/authelia/config/configuration.yml

for name in session storage jwt; do
  file="/etc/authelia/secrets/$name"
  if ! sudo test -s "$file"; then
    head -c 64 /dev/urandom | base64 -w0 | tr -d '/+=' | sudo tee "$file" >/dev/null
    sudo chmod 600 "$file"
  fi
done

users=/etc/authelia/config/users_database.yml
if ! sudo test -s "$users"; then
  read -rsp "Password for $USER_NAME: " password
  echo
  hash="$(sudo podman run --rm "$IMAGE" \
    authelia crypto hash generate argon2 --password "$password" | sed -n 's/^Digest: //p')"
  [ -n "$hash" ] || { echo "Could not hash the password." >&2; exit 1; }
  printf 'users:\n  %s:\n    displayname: "%s"\n    password: "%s"\n' \
    "$USER_NAME" "$USER_NAME" "$hash" | sudo tee "$users" >/dev/null
  sudo chmod 600 "$users"
fi

sudo install -d -m 755 /etc/containers/systemd
sudo install -m 644 "$HERE/authelia.container" /etc/containers/systemd/authelia.container
sudo podman pull -q "$IMAGE"
sudo systemctl daemon-reload
sudo systemctl restart authelia
sudo systemctl --no-pager status authelia | head -5
