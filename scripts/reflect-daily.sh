#!/usr/bin/env bash
# One run of the daily reflection sweep, for a timer to start.
#
# A timer starts with a short PATH; claude is usually installed in ~/.local/bin.
# The exit status is the run's own: 0 with or without a draft, 1 on an error.

set -eu

cd "$(dirname "$0")/.."

PATH="$HOME/.local/bin:$PATH"
export PATH

py=".venv/bin/python"
[ -x "$py" ] || py="python3"

exec "$py" -m reflect run
