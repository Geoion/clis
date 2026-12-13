#!/bin/sh
# Local debug install. Chains an editable pip install with the native extension.
# Homebrew remains the public install and update path (clis update).

set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$ROOT"

if [ ! -x "$ROOT/.venv/bin/python" ]; then
    echo "+ python3 -m venv .venv"
    python3 -m venv "$ROOT/.venv"
fi

if ! "$ROOT/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
    echo "+ python -m ensurepip --upgrade"
    "$ROOT/.venv/bin/python" -m ensurepip --upgrade
fi

echo "+ python -m pip install -e \".[dev]\""
"$ROOT/.venv/bin/python" -m pip install -e ".[dev]"

if ! command -v cargo >/dev/null 2>&1; then
    echo "cargo is not on PATH. The editable install is in place; the native extension was not built." >&2
    echo "Install Rust, then re-run scripts/dev-install.sh" >&2
    exit 1
fi

echo "+ maturin develop --release"
PYO3_PYTHON="$ROOT/.venv/bin/python" \
    "$ROOT/.venv/bin/maturin" develop --release \
    --manifest-path "$ROOT/native/Cargo.toml"

echo "Dev install ready: $ROOT/.venv/bin/clis"
