#!/usr/bin/env python3
"""Synthesize rtl/ow_search_master.v with Yosys and report resource usage.

The web console and scripts/verify.py use this to show synthesis evidence:
flip-flop count (must be <= 200) and latch count (must be 0).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ow_runner import PROJECT_ROOT, _tool

RTL = PROJECT_ROOT / "rtl" / "ow_search_master.v"
DEFAULT_OUT = PROJECT_ROOT / "build" / "synth"


@dataclass
class SynthResult:
    ok: bool
    ff_count: int
    latch_count: int
    cell_counts: dict
    total_cells: int
    stat_text: str
    log: str
    netlist_v: str
    netlist_json: str
    errors: list[str]

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "ff_count": self.ff_count,
            "latch_count": self.latch_count,
            "total_cells": self.total_cells,
            "cell_counts": dict(sorted(self.cell_counts.items())),
            "ff_limit": 200,
            "ff_within_limit": self.ff_count <= 200,
            "no_latches": self.latch_count == 0,
            "stat_text": self.stat_text,
            "errors": self.errors,
            "netlist_v": self.netlist_v,
            "netlist_json": self.netlist_json,
        }


def run_synthesis(outdir: Path | str | None = None,
                  timeout: float = 240.0) -> SynthResult:
    out = Path(outdir) if outdir else DEFAULT_OUT
    out = out.resolve()  # absolute: yosys runs with cwd=out
    out.mkdir(parents=True, exist_ok=True)
    ys = _tool("yosys", "YOSYS")

    net_v = out / "ow_search_master_synth.v"
    net_json = out / "ow_search_master_synth.json"
    stat_txt = out / "yosys_stat.txt"
    script = out / "synth_run.ys"
    script.write_text(
        f"read_verilog {RTL}\n"
        # Lower open-drain tri-state drivers (assign dq = en ? 1'b0 : 1'bz)
        # to $_TBUF_ cells so the pad survives generic synthesis/netlist dump.
        f"tribuf\n"
        f"synth -top ow_search_master\n"
        f"check\n"
        f"stat\n"
        f"write_verilog -noattr {net_v}\n"
        f"write_json {net_json}\n"
    )

    proc = subprocess.run([ys, "-s", str(script)], cwd=str(out),
                         capture_output=True, text=True, timeout=timeout)
    log = proc.stdout + "\n" + proc.stderr
    stat = proc.stdout
    stat_txt.write_text(log)

    errors = [ln for ln in log.splitlines()
              if re.search(r"\bERROR\b", ln)]

    ff = latch = total = 0
    cell_counts: dict[str, int] = {}
    if net_json.exists():
        try:
            data = json.loads(net_json.read_text())
            for mod in data.get("modules", {}).values():
                for c in mod.get("cells", {}).values():
                    t = c.get("type", "")
                    cell_counts[t] = cell_counts.get(t, 0) + 1
                    total += 1
                    # Yosys generic flip-flop families: $_DFF_*, $_DFFE_*,
                    # $_SDFF_*, $_SDFFE_* (each cell is one FF bit).
                    if "DFF" in t:
                        ff += 1
                    elif "DLATCH" in t or t.startswith("$_LD"):
                        latch += 1
        except json.JSONDecodeError as e:
            errors.append(f"cannot parse yosys json: {e}")

    ok = proc.returncode == 0 and not errors and net_json.exists()
    return SynthResult(ok=ok, ff_count=ff, latch_count=latch,
                       cell_counts=cell_counts, total_cells=total,
                       stat_text=stat, log=log,
                       netlist_v=str(net_v), netlist_json=str(net_json),
                       errors=errors)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    r = run_synthesis(args.outdir)
    if args.json:
        print(json.dumps(r.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(r.stat_text[-4000:])
        print(f"\nFF={r.ff_count} (limit 200, ok={r.ff_count <= 200})  "
              f"LATCH={r.latch_count} (must be 0)  cells={r.total_cells}  "
              f"ok={r.ok}")
    return 0 if r.ok and r.ff_count <= 200 and r.latch_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
