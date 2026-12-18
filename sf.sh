#!/usr/bin/env bash
# UCI wrapper around the Stockfish 19 WASM build shipped in the `stockfish` npm package.
# python-chess talks to this script exactly as it would to a native stockfish binary.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE="$HERE/node_modules/stockfish/bin/stockfish-19.js"
if [ ! -f "$ENGINE" ]; then
  # fall back to whichever build the package resolves (older/newer layouts)
  ENGINE="$(cd "$HERE" && node -e 'process.stdout.write(require("stockfish/scripts/findEngine.js")())')"
fi
exec node "$ENGINE"
