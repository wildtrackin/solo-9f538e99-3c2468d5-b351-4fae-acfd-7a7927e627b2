#!/usr/bin/env python3
"""Full verification matrix for the 1-Wire search master.

For every preset (plus a seeded random matrix) it:
  1. runs the REAL Icarus RTL simulation via ow_runner,
  2. compares reported order / IDs / CRC flags / fault position / status
     against the independent Python golden model (owgolden),
  3. checks the 47000-tick budget for 3 probes without backpressure,
  4. checks backpressure hold behaviour (delay must stretch the session but
     not change order/loss),
  5. runs Yosys synthesis and checks FF <= 200 and latches == 0.

Writes report.json / report.md into /workspace/build/verification and
copies the three-probe VCD + synthesis log there as evidence.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import owgolden as g  # noqa: E402
from ow_runner import run_simulation, SimConfig, PROJECT_ROOT  # noqa: E402
from ow_synth import run_synthesis  # noqa: E402

EVID = PROJECT_ROOT / "build" / "verification"
LOGDIR = EVID / "logs"
RUNBASE = Path(os.environ.get("SOLO_CHECK_OUTPUT_DIR", "/tmp")) / "ow_verify"
RUNBASE.mkdir(parents=True, exist_ok=True)
LOGDIR.mkdir(parents=True, exist_ok=True)

FAILURES: list[str] = []
RESULTS: list[dict] = []


def golden_for(cfg: dict) -> g.GoldenResult:
    fault = cfg.get("fault")
    fs = g.FaultSpec(**fault) if fault else None
    return g.search(cfg["ids"], fs, int(cfg.get("fetch_delay", 0)))


def compare(name: str, cfg: dict, sim, gold: g.GoldenResult) -> dict:
    """Compare a SimResult against the golden result; record checks."""
    checks = []

    def chk(label: str, ok: bool, detail: str = ""):
        checks.append({"check": label, "pass": bool(ok), "detail": detail})
        if not ok:
            FAILURES.append(f"[{name}] {label}: {detail}")

    chk("sim_finished", sim.ok and sim.status != "error" and
        sim.status != "timeout", f"sim status={sim.status} rc={sim.returncode}")
    chk("status", sim.status == gold.status,
        f"rtl={sim.status} golden={gold.status}")

    rtl_ids = [(x["id"], x["crc_bad"]) for x in sim.ids]
    gold_ids = [(r.rom, r.crc_bad) for r in gold.reported]
    chk("id_order_and_crc_flags", rtl_ids == gold_ids,
        f"rtl={rtl_ids} golden={gold_ids}")
    chk("sequence_contiguous",
        [x["seq"] for x in sim.ids] == list(range(len(sim.ids))),
        f"seqs={[x['seq'] for x in sim.ids]}")
    chk("count_matches", sim.found == len(gold.reported) == len(sim.ids),
        f"found={sim.found} ids={len(sim.ids)} gold={len(gold.reported)}")
    chk("fault_bit", sim.fault_bit == gold.fault_bit,
        f"rtl={sim.fault_bit} golden={gold.fault_bit}")

    if sim.reset_low_width is not None:
        chk("reset_low_480us", sim.reset_low_width == 480,
            f"width={sim.reset_low_width}")
    if sim.cmd_byte is not None:
        chk("search_cmd_f0", sim.cmd_byte == "F0", f"cmd={sim.cmd_byte}")

    return {
        "name": name,
        "config": cfg,
        "rtl_status": sim.status,
        "gold_status": gold.status,
        "rtl_ids": sim.ids,
        "gold_ids": [{"seq": r.seq, "id": r.rom,
                      "crc_calc": f"{r.crc_calc:02X}",
                      "crc_bad": r.crc_bad} for r in gold.reported],
        "rtl_fault_bit": sim.fault_bit,
        "gold_fault_bit": gold.fault_bit,
        "rtl_ticks": sim.ticks,
        "rtl_time_ticks": sim.time_ticks,
        "gold_ticks_estimate": gold.ticks,
        "reset_low_width": sim.reset_low_width,
        "cmd_byte": sim.cmd_byte,
        "checks": checks,
        "all_pass": all(c["pass"] for c in checks),
    }


def run_case(name: str, cfg: dict, *, vcd: bool = False) -> tuple[dict, object]:
    wd = RUNBASE / name
    if wd.exists():
        shutil.rmtree(wd)
    t0 = time.time()
    sim = run_simulation(cfg, workdir=str(wd), vcd=vcd)
    (LOGDIR / f"{name}.log").write_text(
        sim.stdout + "\n---- STDERR ----\n" + sim.stderr)
    gold = golden_for(cfg)
    rec = compare(name, cfg, sim, gold)
    rec["wall_s"] = round(time.time() - t0, 2)
    RESULTS.append(rec)
    print(f"{'PASS' if rec['all_pass'] else 'FAIL'} {name:22s} "
          f"status={sim.status:8s} n={len(sim.ids)} fault={sim.fault_bit:2d} "
          f"ticks={sim.ticks:6d} ({rec['wall_s']}s)")
    if not rec["all_pass"]:
        for c in rec["checks"]:
            if not c["pass"]:
                print(f"    ✗ {c['check']}: {c['detail']}")
    return rec, sim


def random_configs(seed: int = 20261211, n: int = 18) -> list[tuple[str, dict]]:
    rng = random.Random(seed)
    out = []
    families = [0x28, 0x29, 0x2B, 0x31, 0x10, 0x42, 0x7E, 0x01]
    for ci in range(n):
        ndev = rng.randint(0, 4)
        ids = []
        used = set()
        for _ in range(ndev):
            fam = rng.choice(families)
            prefix = bytes([fam]) + bytes(rng.randrange(256) for _ in range(6))
            rom = g.make_rom(prefix, corrupt_crc=(rng.random() < 0.25))
            while rom in used:
                prefix = bytes([fam]) + bytes(rng.randrange(256) for _ in range(6))
                rom = g.make_rom(prefix, corrupt_crc=(rng.random() < 0.25))
            used.add(rom)
            ids.append(rom)
        fault = None
        if ndev > 0 and rng.random() < 0.7:
            fault = {"dev": rng.randrange(ndev),
                     "round": rng.randint(1, 4),
                     "bit": rng.randint(1, 64)}
        delay = rng.choice([0, 0, 0, 120, 400])
        cfg = {"ids": ids, "fault": fault, "fetch_delay": delay}
        out.append((f"rand{ci:02d}", cfg))
    return out


def main() -> int:
    print("== preset scenarios (real RTL vs golden) ==")
    presets = g.preset_scenarios()
    for key, sc in presets.items():
        cfg = {"ids": sc["ids"], "fault": sc["fault"],
               "fetch_delay": sc["fetch_delay"]}
        run_case(f"preset_{key}", cfg, vcd=(key == "three_perf"))

    # Hard performance requirement on the real simulation.
    perf = next(r for r in RESULTS if r["name"] == "preset_three_perf")
    perf_ok = perf["rtl_ticks"] <= g.TICK_BUDGET_3DEV
    perf["checks"].append({"check": "ticks<=47000 (3 probes, no backpressure)",
                          "pass": perf_ok,
                          "detail": f"rtl_ticks={perf['rtl_ticks']}"})
    perf["all_pass"] = all(c["pass"] for c in perf["checks"])
    if not perf_ok:
        FAILURES.append(f"[perf] ticks {perf['rtl_ticks']} > 47000")
    print(f"{'PASS' if perf_ok else 'FAIL'} perf_budget ticks="
          f"{perf['rtl_ticks']} <= {g.TICK_BUDGET_3DEV}")

    # Backpressure delta check on the 3-probe tree.
    base_ids = presets["three_perf"]["ids"]
    r0, s0 = run_case("bp_delay0", {"ids": base_ids, "fault": None,
                                    "fetch_delay": 0})
    D = 3000
    r1, s1 = run_case("bp_delay3000", {"ids": base_ids, "fault": None,
                                        "fetch_delay": D})
    delta = s1.ticks - s0.ticks
    expect_delta = 3 * D
    bp_ok = (r1["all_pass"] and abs(delta - expect_delta) <= 3 * 6 + 30
             and s1.status == "complete")
    bp_rec = {"name": "backpressure_delta", "delta_ticks": delta,
              "expected_approx": expect_delta, "ok": bp_ok}
    RESULTS.append(bp_rec)
    print(f"{'PASS' if bp_ok else 'FAIL'} backpressure delta={delta} "
          f"expected~{expect_delta} (IDs identical: "
          f"{[(x['id'],x['crc_bad']) for x in s1.ids] == [(x['id'],x['crc_bad']) for x in s0.ids]})")
    if not bp_ok:
        FAILURES.append(f"[backpressure] delta={delta} vs {expect_delta}")

    # Backpressure + fault stop: delivered IDs must survive a long stall.
    fd = presets["fault_drop"]
    run_case("bp_fault_delay500",
             {"ids": fd["ids"], "fault": fd["fault"], "fetch_delay": 500})

    print("== random cross-check matrix ==")
    for name, cfg in random_configs():
        run_case(name, cfg)

    print("== synthesis ==")
    syn = run_synthesis(EVID / "synth")
    syn_dict = syn.to_dict()
    print(f"{'PASS' if syn.ok else 'FAIL'} synthesis ok={syn.ok} "
          f"FF={syn.ff_count} (<=200:{syn.ff_count <= 200}) "
          f"LATCH={syn.latch_count} (==0:{syn.latch_count == 0}) "
          f"cells={syn.total_cells}")
    if not (syn.ok and syn.ff_count <= 200 and syn.latch_count == 0):
        FAILURES.append(f"[synth] ok={syn.ok} ff={syn.ff_count} "
                       f"latch={syn.latch_count} errors={syn.errors[:3]}")

    # Copy VCD evidence next to the report.
    vcd_src = RUNBASE / "preset_three_perf" / "ow_sim.vcd"
    if vcd_src.exists():
        shutil.copy2(vcd_src, EVID / "three_perf.vcd")

    report = {
        "generated_unix": time.time(),
        "toolchain": {
            "iverilog": shutil.which("iverilog") or "PATH/eda/bin",
            "yosys": shutil.which("yosys") or "PATH/eda/bin",
        },
        "summary": {
            "cases": len([r for r in RESULTS if "checks" in r]),
            "failures": FAILURES,
            "all_pass": not FAILURES,
            "synthesis": {k: syn_dict[k] for k in
                           ("ok", "ff_count", "latch_count", "total_cells",
                            "ff_within_limit", "no_latches", "cell_counts")},
        },
        "results": RESULTS,
        "synthesis_detail": {k: v for k, v in syn_dict.items()
                             if k not in ("stat_text",)},
    }
    (EVID / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False))

    # Markdown summary
    md = ["# 1-Wire Search Master — 验证报告", "",
          f"- 用例数: {report['summary']['cases']}",
          f"- 总体: {'**全部通过**' if not FAILURES else '**存在失败**'}",
          f"- 综合: FF={syn.ff_count}/200, 锁存器={syn.latch_count}, "
          f"单元={syn.total_cells}",
          f"- 3探头无反压总拍数: {perf['rtl_ticks']} / 47000", "",
          "| 用例 | 状态 | 报告ID数 | 故障位 | RTL拍数 | 结果 |",
          "|---|---|---|---|---|---|"]
    for r in RESULTS:
        if "checks" not in r:
            continue
        md.append(f"| {r['name']} | {r['rtl_status']} | {len(r['rtl_ids'])} "
                  f"| {r['rtl_fault_bit']} | {r['rtl_ticks']} | "
                  f"{'✅' if r['all_pass'] else '❌'} |")
    md += ["", "## 失败项", ""]
    md += [f"- {f}" for f in FAILURES] or ["- 无"]
    (EVID / "report.md").write_text("\n".join(md))
    print(f"\nReport -> {EVID / 'report.md'}")
    print("ALL PASS" if not FAILURES else f"FAILURES: {FAILURES}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
