#!/bin/sh
# Scrooge McToken global uninstaller (Linux / macOS).
#   ./uninstall.sh            remove the CLI, keep config and free-claude-code
#   ./uninstall.sh --all      also remove ~/.config/scrooge-mctoken and the free-claude-code tool
# Project installs are not touched: run `scrooge uninstall` inside each project first.
set -eu

DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/scrooge-mctoken"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/scrooge-mctoken"
BIN="$HOME/.local/bin/scrooge"

if [ -s "$CONFIG_DIR/projects.txt" ]; then
    printf '\033[33m!\033[0m These projects still have Scrooge installed (run `scrooge uninstall` in each):\n'
    sed 's/^/    /' "$CONFIG_DIR/projects.txt"
fi

rm -f "$BIN"
rm -rf "$DATA_DIR"
echo "Removed the scrooge CLI."

if [ "${1:-}" = "--all" ]; then
    rm -rf "$CONFIG_DIR"
    echo "Removed $CONFIG_DIR."
    if command -v uv >/dev/null 2>&1 && uv tool list 2>/dev/null | grep -q '^free-claude-code'; then
        pkill -f 'bin/fcc-server' 2>/dev/null || true
        uv tool uninstall free-claude-code
        echo "Removed free-claude-code. Its config and keys in ~/.fcc were kept; delete that folder yourself if unused."
    fi
else
    echo "Kept $CONFIG_DIR and free-claude-code (use --all to remove them)."
fi
