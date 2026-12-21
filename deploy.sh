#!/usr/bin/env bash
# Install or update the github-transfer service. Safe to run any time.
#
# Pulls this repo, installs the systemd user unit if it is missing or changed,
# and restarts the service when anything new arrived or it is not running.
# In a terminal it also turns on lingering (with sudo) if it is off, so the
# service keeps running after you log out.
# rules.md is read on every agent run, so a change to it alone needs no restart.
#
# Usage: ./deploy.sh [--no-pull]
set -euo pipefail

# Everything is inside main() so bash reads the whole file before running it:
# the git pull below may replace this script while it runs.
main() {
  cd "$(dirname "$(readlink -f "$0")")"
  name=github-transfer
  unit_dir="$HOME/.config/systemd/user"

  [ -f .env ] || { echo "No .env: cp .env.example .env and fill it in first." >&2; exit 1; }

  before=$(git rev-parse HEAD)
  if [ "${1:-}" != "--no-pull" ]; then
    git pull --ff-only --quiet
  fi
  after=$(git rev-parse HEAD)

  restart=no
  if [ "$before" != "$after" ]; then
    echo "Updated $(git rev-parse --short "$before") -> $(git rev-parse --short "$after"):"
    git log --oneline "$before..$after" | sed 's/^/  /'
    if git diff --name-only "$before" "$after" | grep -qv '^rules\.md$'; then
      restart=yes
    fi
  fi

  mkdir -p "$unit_dir"
  if ! cmp -s "$name.service" "$unit_dir/$name.service"; then
    cp "$name.service" "$unit_dir/"
    systemctl --user daemon-reload
    echo "Installed $unit_dir/$name.service"
    restart=yes
  fi

  systemctl --user enable --quiet "$name"
  if ! systemctl --user is-active --quiet "$name"; then
    restart=yes
  fi

  if [ "$restart" = yes ]; then
    systemctl --user restart "$name"
    echo "Restarted $name."
  else
    echo "Nothing to restart: $name is running the latest code."
  fi

  if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != yes ]; then
    if [ -t 0 ]; then
      echo "Enabling lingering so $name keeps running when you log out (needs sudo)..."
      sudo loginctl enable-linger "$USER" \
        || echo "Could not enable lingering: run sudo loginctl enable-linger $USER" >&2
    else
      echo "Note: the service stops when you log out. To keep it running: sudo loginctl enable-linger $USER"
    fi
  fi
  echo "Logs: journalctl --user -u $name -f"
}

main "$@"
exit
