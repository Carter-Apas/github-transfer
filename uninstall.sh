#!/usr/bin/env bash
# Stop and remove the github-transfer service. Safe to run any time.
#
# Stops and disables the systemd user unit and deletes it. This checkout, .env
# and the agent's state are left alone, so ./deploy.sh brings the service back
# where it left off.
#
# Usage: ./uninstall.sh
set -euo pipefail

name=github-transfer
unit="$HOME/.config/systemd/user/$name.service"

if systemctl --user is-active --quiet "$name"; then
  systemctl --user stop "$name"
  echo "Stopped $name."
fi

if [ -f "$unit" ]; then
  systemctl --user disable --quiet "$name"
  rm "$unit"
  systemctl --user daemon-reload
  echo "Removed $unit"
else
  echo "No unit installed at $unit"
fi
systemctl --user reset-failed "$name" 2>/dev/null || true

echo "Left in place:"
echo "  $(cd "$(dirname "$(readlink -f "$0")")" && pwd) (this checkout and its .env)"
echo "  ~/.local/state/github-transfer, or STATE_DIR if .env sets it (state; delete it to make a new install start from scratch)"
if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ]; then
  echo "  lingering for $USER; if nothing else needs it: sudo loginctl disable-linger $USER"
fi
