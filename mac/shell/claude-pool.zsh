# Claude CLI pool (Desktop keeps its own login)
# Source this from ~/.zshrc:  source <repo>/mac/shell/claude-pool.zsh
function claude() { command "$HOME/.local/bin/claude-pool" "$@"; }
function cswap() { command "$HOME/.local/bin/cswap-pool" "$@"; }
