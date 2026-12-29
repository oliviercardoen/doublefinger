#!/bin/bash
# Run the test suite with the project's own interpreter (.venv), from the
# checkout, so the tests exercise the sources being edited. Extra arguments
# go to unittest, e.g. ./run_tests.sh -v
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$PROJECT_DIR/.venv/bin/python"

if [ ! -x "$PYTHON" ]; then
    echo "No virtualenv in $PROJECT_DIR/.venv: run ./install.sh first." >&2
    exit 1
fi

cd "$PROJECT_DIR"
exec "$PYTHON" -m unittest discover -s tests -t . "$@"
