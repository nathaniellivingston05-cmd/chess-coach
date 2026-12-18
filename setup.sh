#!/usr/bin/env bash
# One-shot bootstrap: installs the Stockfish 19 npm build and the Python libraries.
# Safe to re-run; does nothing if everything is already present.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
if [ ! -f node_modules/stockfish/package.json ]; then
  npm install --no-audit --no-fund --silent
fi
if ! python3 -c "import chess, cairosvg, requests, matplotlib" 2>/dev/null; then
  pip install -q --break-system-packages -r requirements.txt 2>/dev/null || pip install -q -r requirements.txt
fi
chmod +x sf.sh
# smoke test: the engine must answer UCI (the WASM build takes a moment to boot before it reads stdin)
if ! (printf 'uci\n'; sleep 3; printf 'quit\n') | timeout 30 ./sf.sh | grep -q '^uciok'; then
  echo "setup.sh: Stockfish did not start via ./sf.sh" >&2
  exit 1
fi
echo "setup.sh: ok ($(python3 -c 'import chess;print("python-chess",chess.__version__)'), stockfish $(node -p 'require("./node_modules/stockfish/package.json").version'))"
