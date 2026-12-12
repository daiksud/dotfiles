#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "${DOTFILES_UPDATE_RESTARTED:-}" != 1 ]]; then
  git -C "$repo_dir" pull --ff-only
  DOTFILES_UPDATE_RESTARTED=1 exec bash "$repo_dir/update.sh"
fi

# Install newly declared dependencies and relink the current configuration.
bash "$repo_dir/bootstrap.sh"

# The bootstrap's Homebrew environment was scoped to its process.
export HOMEBREW_NO_INSTALL_CLEANUP=1
brew_bin="$(command -v brew || printf '%s' /opt/homebrew/bin/brew)"
eval "$("$brew_bin" shellenv)"
brew upgrade --no-ask

# Use the linked keg's install time so fresh installs start the same 7-day window.
if ! mise_installed_at="$(brew info --formula --json=v2 mise | jq -r '
  .formulae[0]
  | if .outdated == false then empty
    else
      .linked_keg as $linked_keg
      | first(.installed[]? | select(.version == $linked_keg) | .time | numbers) // "unknown"
    end
')"; then
  mise_installed_at=unknown
fi

if [[ "$mise_installed_at" =~ ^[1-9][0-9]*$ ]]; then
  now="$(date +%s)"
  if (( now - mise_installed_at >= 7 * 24 * 60 * 60 )); then
    (
      trap 'brew pin --formula mise || exit $?' EXIT
      trap 'exit 129' HUP
      trap 'exit 130' INT
      trap 'exit 143' TERM
      brew unpin --formula mise
      brew upgrade --formula --no-ask mise
    )
  fi
elif [[ -n "$mise_installed_at" ]]; then
  echo 'Warning: skipping mise upgrade because its install time could not be determined.' >&2
fi

# Retire the old tab-label plugins; Herdr's workspace/pane navigation needs neither.
# Keep their saved plugin configuration and state untouched.
if command -v herdr >/dev/null; then
  for herdr_plugin_id in daiksud.tab-agent-status dev-shimada.auto-tab-name; do
    herdr_plugins="$(herdr plugin list --plugin "$herdr_plugin_id" --json)"
    if jq -e --arg id "$herdr_plugin_id" '.result.plugins | any(.plugin_id == $id)' <<<"$herdr_plugins" >/dev/null; then
      herdr plugin uninstall "$herdr_plugin_id"
    fi
  done
fi

if [[ -f "$HOME/.apm/apm.yml" ]]; then
  apm update --global --yes
  apm compile --global
  apm outdated --global
else
  echo "Skipping global APM: $HOME/.apm/apm.yml does not exist."
fi

for extension in gh-qw gh-settings gh-infra; do
  gh extension upgrade "$extension"
done

echo "Update complete."
