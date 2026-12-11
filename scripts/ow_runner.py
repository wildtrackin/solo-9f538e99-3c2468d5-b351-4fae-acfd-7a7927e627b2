#!/usr/bin/env python3
"""Run the real Icarus-Verilog RTL simulation for one search configuration.

Used by scripts/verify.py (matrix checks) and web/server.py (the 联调台).
The runner compiles rtl/ow_search_master.v together with sim/ow_tb.v and
parses the tagged RESULT_* lines emitted by the testbench.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(os.environ.get("OW_PROJECT_ROOT",
                                   Path(__file__).resolve().parents[1]))
RTL_FILE = PROJECT_ROOT / "rtl" / "ow_search_master.v"
TB_FILE = PROJECT_ROOT / "sim" / "ow_tb.v"

# User-space conda prefix created during development (if present).
_EXTRA_BIN = []
_solo_tool = os.environ.get("SOLO_TOOL_DIR")
if _solo_tool:
    _EXTRA_BIN.append(str(Path(_solo_tool).parent / "eda" / "bin"))


def _tool(name: str, env_override: str) -> str:
    exe = os.environ.get(env_override)
    if exe and Path(exe).exists():
        return exe
    found = shutil.which(name)
    if found:
        return found
    for d in _EXTRA_BIN:
        cand = Path(d) / name
        if cand.exists():
            return str(cand)
    raise FileNotFoundError(
        f"{name} not found on PATH (set {env_override} or install iverilog)")


def iverilog() -> str:
    return _tool("iverilog", "IVERILOG")


def vvp() -> str:
    return _tool("vvp", "VVP")


_RESULT_ID = re.compile(
    r"RESULT_ID\s+seq=(?P<seq>\d+)\s+id=(?P<id>[0-9A-Fa-f]{16})\s+"
    r"crc_calc=(?P<crc>[0-9A-Fa-f]{2})\s+crc_bad=(?P<bad>[01])")
_RESULT_END = re.compile(
    r"RESULT_END\s+status=(?P<status>\w+)\s+found=(?P<found>\d+)\s+"
    r"fault_bit=(?P<fault>\d+)\s+run_ticks=(?P<rt>\d+)\s+"
    r"time_ticks=(?P<tt>\d+)")
_RESULT_TIMEOUT = re.compile(r"RESULT_TIMEOUT.*ticks=(?P<t>\d+)")
_RESET_LOW = re.compile(r"MON_RESET_LOW\s+width=(?P<w>\d+)")
_CMD = re.compile(r"MON_CMD\s+byte=(?P<b>[0-9A-Fa-f]{2})")
_CFG = re.compile(r"CFG\s+(?P<rest>.*)")


@dataclass
class SimConfig:
    ids: list[str] = field(default_factory=list)          # canonical 16-hex
    fault_dev: int = -1                                   # -1 none
    fault_round: int = 1
    fault_bit: int = 1
    fetch_delay: int = 0                                  # ticks per ID
    timeout_cyc: Optional[int] = None

    @staticmethod
    def from_dict(d: dict) -> "SimConfig":
        fault = d.get("fault") or None
        return SimConfig(
            ids=[str(x).strip().upper() for x in d.get("ids", [])],
            fault_dev=int(fault["dev"]) if fault else -1,
            fault_round=int(fault.get("round", 1)) if fault else 1,
            fault_bit=int(fault.get("bit", 1)) if fault else 1,
            fetch_delay=int(d.get("fetch_delay", 0)),
            timeout_cyc=d.get("timeout_cyc"),
        )

    def plusargs(self) -> list[str]:
        args = [f"+NUM={len(self.ids)}"]
        for i in range(4):
            hid = self.ids[i] if i < len(self.ids) else "0000000000000000"
            hid = hid.lower().replace("0x", "")
            if len(hid) != 16:
                raise ValueError(f"ID[{i}] must be 16 hex chars, got {hid!r}")
            int(hid, 16)  # validate
            args.append(f"+ID{i}={hid}")
        args += [
            f"+FAULT_DEV={self.fault_dev}",
            f"+FAULT_RND={self.fault_round}",
            f"+FAULT_BIT={self.fault_bit}",
            f"+FETCH_DELAY={self.fetch_delay}",
        ]
        if self.timeout_cyc is None:
            self.timeout_cyc = (
                200_000
                + max(1, len(self.ids)) * (self.fetch_delay + 8_000)
                + 60_000)
        args.append(f"+TIMEOUT={self.timeout_cyc}")
        return args


@dataclass
class SimResult:
    ok: bool
    status: str
    ids: list[dict]
    found: int
    fault_bit: int
    ticks: int
    time_ticks: int
    reset_low_width: Optional[int]
    cmd_byte: Optional[str]
    stdout: str
    stderr: str
    returncode: int
    workdir: str
    vcd: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "status": self.status,
            "ids": self.ids,
            "found": self.found,
            "fault_bit": self.fault_bit,
            "ticks": self.ticks,
            "time_ticks": self.time_ticks,
            "reset_low_width": self.reset_low_width,
            "cmd_byte": self.cmd_byte,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "returncode": self.returncode,
            "vcd": self.vcd,
        }


def run_simulation(cfg: SimConfig | dict, *,
                   workdir: Optional[str] = None,
                   vcd: bool = False,
                   keep_workdir: bool = False,
                   wall_timeout: float = 180.0) -> SimResult:
    if isinstance(cfg, dict):
        cfg = SimConfig.from_dict(cfg)

    own_dir = workdir is None
    if own_dir:
        base = os.environ.get("OW_RUN_DIR") or os.environ.get(
            "SOLO_CHECK_OUTPUT_DIR") or "/tmp"
        Path(base).mkdir(parents=True, exist_ok=True)
        workdir = tempfile.mkdtemp(prefix="ow_sim_", dir=base)
    wd = Path(workdir)
    wd.mkdir(parents=True, exist_ok=True)

    vvp_path = wd / "ow.vvp"
    compile_cmd = [iverilog(), "-g2012", "-o", str(vvp_path),
                   str(RTL_FILE), str(TB_FILE)]
    comp = subprocess.run(compile_cmd, cwd=str(wd),
                         capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        return SimResult(False, "compile_error", [], 0, 0, 0, 0, None, None,
                         comp.stdout + comp.stderr, comp.stderr,
                         comp.returncode, str(wd))

    sim_cmd = [vvp(), str(vvp_path)] + cfg.plusargs()
    if vcd:
        sim_cmd.append("+VCD")
    try:
        run = subprocess.run(sim_cmd, cwd=str(wd), capture_output=True,
                            text=True, timeout=wall_timeout)
        stdout, stderr, rc = run.stdout, run.stderr, run.returncode
    except subprocess.TimeoutExpired as e:
        stdout = e.stdout or ""
        stderr = (e.stderr or "") + "\nWALL TIMEOUT"
        rc = -1

    ids = []
    for m in _RESULT_ID.finditer(stdout):
        ids.append({
            "seq": int(m.group("seq")),
            "id": m.group("id").upper(),
            "crc_calc": m.group("crc").upper(),
            "crc_bad": m.group("bad") == "1",
        })

    end = _RESULT_END.search(stdout)
    if end:
        status_raw = end.group("status")
        status = {"0": "complete", "1": "empty", "2": "fault"}.get(
            status_raw, status_raw)
        found = int(end.group("found"))
        fault = int(end.group("fault"))
        ticks = int(end.group("rt"))
        time_ticks = int(end.group("tt"))
        ok = rc == 0
    elif _RESULT_TIMEOUT.search(stdout):
        status = "timeout"
        found = len(ids)
        fault = 0
        ticks = int(_RESULT_TIMEOUT.search(stdout).group("t"))
        time_ticks = ticks
        ok = False
    else:
        status = "error"
        found = len(ids)
        fault = 0
        ticks = 0
        time_ticks = 0
        ok = False

    rlw = _RESET_LOW.search(stdout)
    cmdm = _CMD.search(stdout)
    vcd_path = str(wd / "ow_sim.vcd") if vcd and (wd / "ow_sim.vcd").exists() \
        else None

    if own_dir and not keep_workdir and not vcd_path:
        shutil.rmtree(wd, ignore_errors=True)

    return SimResult(ok=ok, status=status, ids=ids, found=found,
                     fault_bit=fault, ticks=ticks, time_ticks=time_ticks,
                     reset_low_width=int(rlw.group("w")) if rlw else None,
                     cmd_byte=cmdm.group("b").upper() if cmdm else None,
                     stdout=stdout, stderr=stderr, returncode=rc,
                     workdir=str(wd), vcd=vcd_path)


def main() -> int:
    ap = __import__("argparse").ArgumentParser()
    ap.add_argument("--config", help="JSON config file")
    ap.add_argument("--scenario", help="preset name from owgolden")
    ap.add_argument("--vcd", action="store_true")
    ap.add_argument("--workdir")
    args = ap.parse_args()

    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import owgolden  # noqa

    if args.scenario:
        sc = owgolden.preset_scenarios()[args.scenario]
        cfg = {"ids": sc["ids"], "fault": sc["fault"],
               "fetch_delay": sc["fetch_delay"]}
    else:
        cfg = json.loads(Path(args.config).read_text())

    res = run_simulation(cfg, workdir=args.workdir, vcd=args.vcd)
    print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
    return 0 if res.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
