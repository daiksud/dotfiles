# Homebrew
if [[ -x /opt/homebrew/bin/brew ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
fi

autoload -Uz compinit
compinit
bindkey -e

# Ghostty remaps Ctrl+E and Ctrl+D to End and Delete.
bindkey '^[[F' end-of-line
bindkey '^[[3~' delete-char
setopt ignore_eof hist_ignore_all_dups hist_ignore_space share_history auto_cd
zstyle ':completion:*' matcher-list 'm:{a-zA-Z-_}={A-Za-z_-}'
zstyle ':completion:*:cd:*' matcher 'l:|=* r:|?=**'

export EDITOR=nvim
export FZF_DEFAULT_OPTS_FILE="$HOME/.config/fzf/options"

eval "$(sheldon source)"
eval "$(starship init zsh)"
eval "$(mise activate zsh)"
eval "$(gh qw shell-init zsh)"

# Custom history search, repository navigation, and GitHub identities.
[[ -f "$HOME/.zsh/fzf-select-history.zsh" ]] && source "$HOME/.zsh/fzf-select-history.zsh"
[[ -f "$HOME/.zsh/fzf-select-ghqw.zsh" ]] && source "$HOME/.zsh/fzf-select-ghqw.zsh"
[[ -f "$HOME/.zsh/gh-account.zsh" ]] && source "$HOME/.zsh/gh-account.zsh"
