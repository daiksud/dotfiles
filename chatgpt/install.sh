#!/usr/bin/env bash
set -euo pipefail

brew_bin="$(command -v brew || printf '%s' /opt/homebrew/bin/brew)"
if "$brew_bin" list --cask chatgpt >/dev/null 2>&1 || [[ -d /Applications/ChatGPT.app ]]; then
  exit 0
fi
"$brew_bin" install --cask chatgpt
