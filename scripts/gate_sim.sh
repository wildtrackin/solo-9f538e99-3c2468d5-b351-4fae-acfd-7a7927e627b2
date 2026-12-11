#!/usr/bin/env bash
# Gate-level check: synthesize the RTL with Yosys, then simulate the resulting
# generic gate netlist with Icarus + Yosys simlib.v + sim/gate_tbuf_model.v
# using the SAME testbench as the RTL simulation.  This proves the
# synthesized netlist (131 FFs, 0 latches, 1 open-drain TBUF) behaves like
# the RTL for the key scenarios.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v iverilog >/dev/null 2>&1 || ! command -v yosys >/dev/null 2>&1; then
  for d in "$SOLO_TOOL_DIR/../eda/bin" "$HOME/.local/eda/bin" "/opt/eda/bin"; do
    if [ -x "$d/iverilog" ] || [ -x "$d/yosys" ]; then export PATH="$d:$PATH"; fi
  done
fi
# Debian-style extracted Yosys needs its private lib dir on the loader path.
for ld in "$(dirname "$(command -v yosys 2>/dev/null)")/../lib/x86_64-linux-gnu"; do
  [ -d "$ld" ] && export LD_LIBRARY_PATH="$(readlink -f "$ld"):${LD_LIBRARY_PATH:-}"
done

mkdir -p build/verification
echo "[gate] yosys: $(yosys -V 2>/dev/null | head -1)"
echo "[gate] iverilog: $(iverilog -V 2>/dev/null | head -1)"

python3 scripts/ow_synth.py --outdir build/synth >/tmp/ow_gate_synth.log 2>&1
tail -1 /tmp/ow_gate_synth.log

YOSYS_BIN="$(command -v yosys)"
SHARE="$(dirname "$(dirname "$(readlink -f "$YOSYS_BIN")")")/share/yosys"
SIMLIB="$SHARE/simlib.v"
[ -f "$SIMLIB" ] || { echo "[gate] ERROR: simlib.v not found at $SIMLIB"; exit 1; }
echo "[gate] simlib: $SIMLIB"

WORK="$(mktemp -d /tmp/ow-gate.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
TBUF_MODEL="sim/gate_tbuf_model.v"
if grep -q 'module \\$_TBUF_' "$SIMLIB" 2>/dev/null; then TBUF_MODEL=""; fi

# shellcheck disable=SC2086
iverilog -g2012 -o "$WORK/gate.vvp" "$SIMLIB" $TBUF_MODEL \
  build/synth/ow_search_master_synth.v sim/ow_tb.v

run_case () {
  local name="$1"; shift
  vvp "$WORK/gate.vvp" "$@" > "build/verification/gate_${name}.log" 2>&1
  grep -E 'RESULT_END' "build/verification/gate_${name}.log" | tail -1
}

echo "[gate] three-probe performance/order:"
run_case three +NUM=3 \
  +ID0=28102030405060D6 +ID1=28AABBCCDDEE0039 +ID2=280102030405069E \
  +TIMEOUT=100000 | tee /tmp/ow_gate_three.end

echo "[gate] fault stop after two deliveries:"
run_case fault +NUM=3 \
  +ID0=280000000000001E +ID1=2900000000000023 +ID2=2B00000000000059 \
  +FAULT_DEV=2 +FAULT_RND=3 +FAULT_BIT=3 +TIMEOUT=100000 \
  | tee /tmp/ow_gate_fault.end

grep -q 'RESULT_END status=0 found=3' /tmp/ow_gate_three.end
T3=$(sed -n 's/.*run_ticks=\([0-9]*\).*/\1/p' /tmp/ow_gate_three.end)
[ "$T3" -le 47000 ]
grep -q 'id=28102030405060d6' build/verification/gate_three.log
grep -q 'id=28aabbccddee0039' build/verification/gate_three.log
grep -q 'id=280102030405069e' build/verification/gate_three.log
grep -q 'RESULT_END status=2 found=2 fault_bit=3' /tmp/ow_gate_fault.end
echo "[gate] ALL GATE CHECKS PASSED (three ticks=$T3)"
