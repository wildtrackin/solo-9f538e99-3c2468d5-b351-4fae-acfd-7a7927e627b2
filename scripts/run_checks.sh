#!/usr/bin/env bash
# Reproduce the full verification matrix (presets + random cross-check +
# backpressure + Yosys synthesis) and write evidence to build/verification/.
set -euo pipefail
cd "$(dirname "$0")/.."

# Allow a user-space conda EDA prefix created by the environment setup.
if ! command -v iverilog >/dev/null 2>&1; then
  for d in "$SOLO_TOOL_DIR/../eda/bin" "$HOME/.local/eda/bin" "/opt/eda/bin"; do
    if [ -x "$d/iverilog" ]; then export PATH="$d:$PATH"; break; fi
  done
fi

echo "iverilog: $(command -v iverilog)  ($(iverilog -V 2>/dev/null | head -1))"
echo "yosys:    $(command -v yosys)    ($(yosys -V 2>/dev/null | head -1))"
python3 scripts/verify.py "$@"
