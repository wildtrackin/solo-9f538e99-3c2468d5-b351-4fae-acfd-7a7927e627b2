#!/usr/bin/env bash
# Compile the RTL and testbench and run one configuration.
# Usage: sim/run_sim.sh [config.json] [extra vvp plusargs...]
#   sim/run_sim.sh configs/example_three.json
#   sim/run_sim.sh "" +NUM=1 +ID0=280102030405069E
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v iverilog >/dev/null 2>&1; then
  for d in "$SOLO_TOOL_DIR/../eda/bin" "$HOME/.local/eda/bin" "/opt/eda/bin"; do
    if [ -x "$d/iverilog" ]; then export PATH="$d:$PATH"; break; fi
  done
fi
WORK="$(mktemp -d /tmp/ow-sim.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
iverilog -g2012 -Wall -o "$WORK/ow.vvp" rtl/ow_search_master.v sim/ow_tb.v
if [ -n "${1:-}" ] && [ -f "$1" ]; then
  python3 scripts/ow_runner.py --config "$1" --workdir "$WORK/run"
else
  vvp "$WORK/ow.vvp" "${@:2}"
fi
