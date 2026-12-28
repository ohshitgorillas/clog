#!/usr/bin/env bash
# Production build for Vercel's static hosting (the buildCommand in vercel.json).
#
# Vercel's documentation does not promise a usable python3 or pip in a plain
# static build, so this build brings its own Python 3.12 through uv, and
# installs uv first when the build image has none.
#
# --allow-missing-denylist: the denylist is local and gitignored by design, so
# it cannot exist on the build machine.  The full gate, with the denylist, is
# the pre-commit hook (.githooks/pre-commit); here the built-in rules still run
# and still block the build on a finding.

set -euo pipefail

UV_VERSION="0.12.23"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf "https://astral.sh/uv/${UV_VERSION}/install.sh" | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

uv run --no-project --python 3.12 --with-requirements requirements.txt \
  python -m clonk build --allow-missing-denylist
