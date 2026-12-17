#!/usr/bin/env bash
# Add a user to Authelia's users file. Asks for the password.
# Usage: installs/authelia-add-user.sh <username>
# Restarts Authelia if it is running, because it reads the file only at start.
set -euo pipefail

NAME="${1:?usage: installs/authelia-add-user.sh <username>}"
HERE="$(cd "$(dirname "$0")" && pwd)/authelia"
IMAGE="$(sed -n 's/^Image=//p' "$HERE/authelia.container")"
USERS=/etc/authelia/config/users_database.yml

if ! [[ "$NAME" =~ ^[a-z0-9][a-z0-9._-]*$ ]]; then
  echo "Username must be lowercase letters, digits, '.', '_' or '-'." >&2
  exit 1
fi
if sudo test -s "$USERS" && sudo grep -q "^  $NAME:$" "$USERS"; then
  echo "$NAME is already in $USERS." >&2
  exit 1
fi

read -rsp "Password for $NAME: " password
echo
read -rsp "Again: " again
echo
[ "$password" = "$again" ] || { echo "The passwords differ." >&2; exit 1; }
[ -n "$password" ] || { echo "The password is empty." >&2; exit 1; }

hash="$(sudo podman run --rm "$IMAGE" \
  authelia crypto hash generate argon2 --password "$password" | sed -n 's/^Digest: //p')"
[ -n "$hash" ] || { echo "Could not hash the password." >&2; exit 1; }

sudo install -d -m 755 "$(dirname "$USERS")"
sudo test -s "$USERS" || echo "users:" | sudo tee "$USERS" >/dev/null
printf '  %s:\n    displayname: "%s"\n    password: "%s"\n' "$NAME" "$NAME" "$hash" \
  | sudo tee -a "$USERS" >/dev/null
sudo chmod 600 "$USERS"
echo "Added $NAME."

if systemctl is-active --quiet authelia; then
  sudo systemctl restart authelia
  echo "Restarted Authelia."
fi
