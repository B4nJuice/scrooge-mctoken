#!/bin/sh
# Scrooge McToken global installer (Linux / macOS).
#   From a clone:  ./install.sh
#   One-liner:     curl -fsSL https://raw.githubusercontent.com/B4nJuice/scrooge-mctoken/main/install.sh | sh
# Installs: the scrooge CLI (~/.local/share/scrooge-mctoken + ~/.local/bin/scrooge),
#           free-claude-code via `uv tool` (if missing), and the global config. Never touches ~/.claude.
set -eu

REPO_URL="https://github.com/B4nJuice/scrooge-mctoken"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/scrooge-mctoken"
BIN_DIR="$HOME/.local/bin"

say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf '\033[31mError:\033[0m %s\n' "$*" >&2; exit 1; }

say "Detecting environment: $(uname -s) $(uname -m)"
command -v git >/dev/null 2>&1 || die "git is required."
command -v claude >/dev/null 2>&1 || die "Claude Code is required: https://code.claude.com/docs/en/setup"
command -v uv >/dev/null 2>&1 || die "uv is required (it installs free-claude-code): curl -LsSf https://astral.sh/uv/install.sh | sh"

# Source: this clone, or a fresh shallow clone when piped from curl.
SRC=""
case "$0" in */*) d=$(cd "$(dirname "$0")" && pwd); [ -f "$d/scrooge/scrooge.py" ] && SRC="$d" ;; esac
if [ -z "$SRC" ]; then
    TMP=$(mktemp -d)
    trap 'rm -rf "$TMP"' EXIT
    say "Downloading $REPO_URL"
    git clone -q --depth 1 "$REPO_URL" "$TMP/src"
    SRC="$TMP/src"
fi

# Python >= 3.11 for the CLI (stdlib tomllib). Fall back to a uv-managed Python.
PY=""
for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        PY=$(command -v "$c"); break
    fi
done
if [ -z "$PY" ]; then
    say "No Python >= 3.11 found; installing one with uv"
    uv python install 3.12 >/dev/null
    PY=$(uv python find 3.12)
fi
say "Using Python: $PY"

say "Installing the scrooge CLI to $DATA_DIR"
rm -rf "$DATA_DIR"
mkdir -p "$DATA_DIR" "$BIN_DIR"
cp -R "$SRC/scrooge" "$SRC/plugin" "$SRC/.claude-plugin" "$DATA_DIR/"   # CLI + Claude Code plugin marketplace
cat > "$BIN_DIR/scrooge" <<EOF
#!/bin/sh
exec "$PY" "$DATA_DIR/scrooge/scrooge.py" "\$@"
EOF
chmod +x "$BIN_DIR/scrooge"

if command -v fcc-claude >/dev/null 2>&1 || [ -x "$(uv tool dir --bin 2>/dev/null)/fcc-claude" ]; then
    say "free-claude-code already installed (kept as is)"
else
    say "Installing free-claude-code (the local proxy to free providers)"
    uv tool install --python 3.14.10 free-claude-code
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) printf '\n\033[33m!\033[0m Add %s to your PATH (e.g. in ~/.zshrc or ~/.bashrc):\n    export PATH="%s:$PATH"\n' "$BIN_DIR" "$BIN_DIR" ;;
esac
TOOL_BIN=$(uv tool dir --bin 2>/dev/null || true)
case ":$PATH:" in
    *":$TOOL_BIN:"*) ;;
    *) [ -n "$TOOL_BIN" ] && printf '\033[33m!\033[0m Also add %s to PATH (run: uv tool update-shell)\n' "$TOOL_BIN" ;;
esac

say "Global setup"
PATH="$BIN_DIR:$TOOL_BIN:$PATH" "$BIN_DIR/scrooge" setup || true

cat <<'EOF'

Done. Next:
  scrooge health                # full check, pings the free model
  scrooge key nvidia_nim        # optional: faster, bigger models (free key at build.nvidia.com)
  cd your-project && scrooge install
EOF
