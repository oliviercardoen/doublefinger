#!/bin/bash
# Install doublefinger: a virtualenv in .venv, the project installed into it as
# a package, and the `doublefinger` command linked into ~/.local/bin.
#
# Follows ~/scripts/apps/SPECS.md. pyproject.toml is the only list of
# dependencies, and `pip install <project>` resolves them in one pass.
#
# Idempotent: a re-run upgrades the install from the current checkout and
# touches no user data (~/.config/doublefinger/config.toml, crawl outputs).
# A venv built by another Python (python3 upgraded since, e.g. 3.13 -> 3.14) is
# rebuilt: its packages would no longer be importable.
#
# Usage: ./install.sh [--no-system-deps]
#   --no-system-deps   skip every apt/sudo step (host provisioned separately)
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$PROJECT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
# Launcher written by doublefinger <= 0.3.0. It runs doublefinger.py, which no
# longer exists, and /usr/local/bin may come first in PATH.
LEGACY_LAUNCHER=/usr/local/bin/doublefinger

system_deps=true
for arg in "$@"; do
    case "$arg" in
        --no-system-deps) system_deps=false ;;
        *) echo "Usage: $0 [--no-system-deps]" >&2; exit 1 ;;
    esac
done

if ! command -v python3 > /dev/null 2>&1; then
    echo "python3 not found: install it first (sudo apt install python3)." >&2
    exit 1
fi

if $system_deps; then
    echo "Installing system packages (python3-venv)..."
    sudo apt-get update -qq
    sudo apt-get install -y python3-venv
fi

python_version="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if [ -d "$VENV_DIR" ]; then
    venv_version="$(sed -n 's/^version[_a-z]* *= *\([0-9]*\.[0-9]*\).*/\1/p' "$VENV_DIR/pyvenv.cfg" 2>/dev/null | head -1)"
    if [ "$venv_version" != "$python_version" ] || ! "$VENV_DIR/bin/python" -c '' 2>/dev/null; then
        echo "Rebuilding $VENV_DIR: built for Python ${venv_version:-?}, python3 is now $python_version."
        rm -rf "$VENV_DIR"
    elif [ "$(head -1 "$VENV_DIR/bin/pip" 2>/dev/null)" != "#!$VENV_DIR/bin/python3" ]; then
        # A venv's scripts hardcode its path in their shebang: a checkout moved
        # since (e.g. ~/doublefinger -> ~/apps/doublefinger) breaks them all.
        echo "Rebuilding $VENV_DIR: it was created elsewhere and moved here."
        rm -rf "$VENV_DIR"
    fi
fi
if [ ! -d "$VENV_DIR" ]; then
    echo "Creating virtualenv in $VENV_DIR (Python $python_version)..."
    python3 -m venv "$VENV_DIR"
else
    echo "Reusing virtualenv in $VENV_DIR (Python $python_version)."
fi

echo "Installing doublefinger and its dependencies..."
"$VENV_DIR/bin/pip" install --upgrade --quiet pip
"$VENV_DIR/bin/pip" install --upgrade --quiet "$PROJECT_DIR"

# Crawl4AI drives Chromium through Playwright. The browser goes to
# ~/.cache/ms-playwright (no sudo); its system libraries need apt.
echo "Installing Playwright Chromium..."
"$VENV_DIR/bin/playwright" install chromium
if $system_deps; then
    # Playwright knows Ubuntu and Debian package names; on other distributions
    # (Kali) it may fail although the libraries are already there.
    sudo "$VENV_DIR/bin/playwright" install-deps chromium \
        || echo "  playwright install-deps failed: if crawling with --browser fails, install Chromium's libraries by hand." >&2
fi

mkdir -p "$BIN_DIR"
ln -sfn "$VENV_DIR/bin/doublefinger" "$BIN_DIR/doublefinger"
echo "Linked $BIN_DIR/doublefinger -> $VENV_DIR/bin/doublefinger"

if [ -f "$LEGACY_LAUNCHER" ] && grep -q 'doublefinger\.py' "$LEGACY_LAUNCHER"; then
    if $system_deps; then
        echo "Removing the old launcher $LEGACY_LAUNCHER..."
        sudo rm -f "$LEGACY_LAUNCHER"
    else
        echo "Warning: $LEGACY_LAUNCHER is the old launcher and no longer works;" >&2
        echo "  remove it: sudo rm $LEGACY_LAUNCHER" >&2
    fi
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Warning: $BIN_DIR is not on your PATH; add it in your shell profile." >&2 ;;
esac

# Settings live in ~/.config/doublefinger/config.toml, created with defaults
# by the first command that needs them; nothing to bootstrap here.
echo "Installed: $("$BIN_DIR/doublefinger" --version)"
