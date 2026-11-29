#!/bin/sh
# Local one-command launcher for the Atlas proxy and dashboard.
set -eu

REPO_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON="$REPO_ROOT/.venv/bin/python"

if [ ! -x "$PYTHON" ]; then
    printf '%s\n' "Atlas virtual environment is missing. Run ./install.sh first." >&2
    exit 2
fi

exec "$PYTHON" "$REPO_ROOT/setup/startup_launcher.py" "$@"
