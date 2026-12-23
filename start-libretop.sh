#!/usr/bin/env bash
# Start LibreTop with the project's virtual environment.
# Works from any working directory.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -x "$DIR/.venv/bin/python" ]]; then
    echo "Virtual environment not found at $DIR/.venv" >&2
    echo "Create it with:  python3 -m venv .venv && .venv/bin/pip install -e ." >&2
    exit 1
fi

exec "$DIR/.venv/bin/python" -m libretop "$@"