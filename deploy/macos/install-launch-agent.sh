#!/bin/zsh
# Install and start a Study Hub LaunchAgent for the current user.
# Usage: deploy/macos/install-launch-agent.sh [/path/to/oms-study-automation] [label]
# label: com.omsstudy.hub (default), com.omsstudy.boards-pull, com.omsstudy.boards-export,
#        com.omsstudy.boards-cards
#        or com.omsstudy.boards-calendar (store the feed URL first: oms-hub boards calendar-url)
set -euo pipefail

hub_root="${1:-$(cd "$(dirname "$0")/../.." && pwd)}"
label="${2:-com.omsstudy.hub}"
if [[ ! -f "$(dirname "$0")/$label.plist" ]]; then
  echo "No LaunchAgent named $label in $(dirname "$0")." >&2
  exit 1
fi
target="$HOME/Library/LaunchAgents/$label.plist"

if [[ ! -x "$hub_root/.venv/bin/oms-hub" ]]; then
  echo "No $hub_root/.venv/bin/oms-hub; create the venv first." >&2
  exit 1
fi
if [[ ! -f "$hub_root/.env" ]]; then
  echo "No $hub_root/.env; copy .env.example and fill it in first." >&2
  exit 1
fi

mkdir -p "$HOME/Library/Logs/OMSStudyHub" "$HOME/Library/LaunchAgents"
sed -e "s|@HUB_ROOT@|$hub_root|g" -e "s|@HOME@|$HOME|g" \
  "$(dirname "$0")/$label.plist" > "$target"
plutil -lint "$target"

# Replace a running copy, then start the new one.
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$target"
echo "Started $label. Logs: $HOME/Library/Logs/OMSStudyHub/"
