#!/usr/bin/env bash
# Synthesize rtl/ow_search_master.v with Yosys; print FF/latch totals and
# write the gate netlist + JSON + stat log under build/synth/.
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v yosys >/dev/null 2>&1; then
  for d in "$SOLO_TOOL_DIR/../eda/bin" "$HOME/.local/eda/bin" "/opt/eda/bin"; do
    if [ -x "$d/yosys" ]; then export PATH="$d:$PATH"; break; fi
  done
fi
python3 scripts/ow_synth.py "$@"
