#!/usr/bin/env python3
"""Golden reference for the 1-Wire Search ROM master.

This is an independent, cycle-ish accurate model of the protocol implemented
by rtl/ow_search_master.v.  It is used by scripts/verify.py to cross-check the
real RTL simulation and to generate scenario configurations.

ROM numbering convention
------------------------
A 64-bit ROM code is written the usual way, byte 0 (family) first, e.g.
``28112233445566CC``.  On the 1-Wire bus bits are transmitted LSB-first of
each byte, so search bit position ``p`` (1..64) is ROM bit
``(p-1) // 8`` byte, bit ``(p-1) % 8``.

The search order is the classic 1-Wire binary-tree walk with the 0 branch
taken first at every discrepancy, i.e. IDs are ordered by the bit-serial
sequence starting at ROM bit 0.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from typing import Optional

# ---- timing constants (must match the Verilog parameters, units = 1 us) ----
T_RST_LOW = 480
T_RST_WAIT = 300          # release -> end of reset phase
T_RST_CAP = 72            # capture point for synchronized presence (~70 us)
T_SLOT_LEN = 61
T_RD_LOW = 2
T_RD_CAP = 12             # synchronized capture (~10 us after slot start)
T_W1_LOW = 2
T_W0_LOW = 60

CMD_SEARCH_ROM = 0xF0

MAX_DEVS = 4
TICK_BUDGET_3DEV = 47000


def crc8_maxim(data: bytes) -> int:
    """Dallas/Maxim CRC-8 (poly 0x31 reflected = 0x8C), init 0."""
    crc = 0
    for byte in data:
        inb = byte
        for _ in range(8):
            mix = (crc ^ inb) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
            inb >>= 1
    return crc & 0xFF


def make_rom(prefix7: bytes, *, corrupt_crc: bool = False) -> str:
    """Build a canonical 16-hex ROM string from the first 7 bytes."""
    if len(prefix7) != 7:
        raise ValueError("prefix must be 7 bytes")
    crc = crc8_maxim(prefix7)
    if corrupt_crc:
        crc ^= 0xFF
    return (prefix7 + bytes([crc])).hex().upper()


def canon_to_tx_bits(rom_hex: str) -> list[int]:
    """Return 64 transmission-order bits: index k == search position k+1."""
    b = bytes.fromhex(rom_hex)
    if len(b) != 8:
        raise ValueError("ROM must be 8 bytes / 16 hex chars")
    bits = [0] * 64
    for j in range(8):
        for m in range(8):
            bits[8 * j + m] = (b[j] >> m) & 1
    return bits


def tx_bits_to_canon(bits: list[int]) -> str:
    """Inverse of :func:`canon_to_tx_bits`."""
    out = bytearray(8)
    for j in range(8):
        v = 0
        for m in range(8):
            v |= bits[8 * j + m] << m
        out[j] = v
    return out.hex().upper()


def crc_bad(rom_hex: str) -> bool:
    b = bytes.fromhex(rom_hex)
    return crc8_maxim(b[:7]) != b[7]


@dataclass
class FaultSpec:
    dev: int = -1          # probe index (0-based); -1 = no fault
    round: int = 1         # 1-based search round
    bit: int = 1           # 1..64 search bit position


@dataclass
class ReportedID:
    seq: int
    rom: str               # canonical hex
    crc_calc: int
    crc_bad: bool
    ticks_at_handshake: int = 0


@dataclass
class GoldenResult:
    status: str = ""                    # complete | empty | fault
    reported: list[ReportedID] = field(default_factory=list)
    fault_round: Optional[int] = None  # injected round where observed
    fault_bit: int = 0                 # RTL-reported double-1 position (0=none)
    ticks: int = 0
    ticks_no_stall: int = 0

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "reported": [
                {
                    "seq": r.seq,
                    "id": r.rom,
                    "crc_calc": f"{r.crc_calc:02X}",
                    "crc_bad": r.crc_bad,
                }
                for r in self.reported
            ],
            "fault_bit": self.fault_bit,
            "ticks": self.ticks,
        }


def _round_ticks_producing_id() -> int:
    """Cycles of one search round that yields one ID and keeps going."""
    return (
        T_RST_LOW
        + T_RST_WAIT
        + 8 * T_SLOT_LEN                      # 0xF0 command
        + 64 * (3 * T_SLOT_LEN + 2)          # 3 slots + decide + next
        + 1                                  # CRC state
        + 2                                  # OFFER wait+handshake (ready=1)
    )


def estimate_ticks(n_devices: int, fetch_delay: int = 0,
                    fault: Optional[FaultSpec] = None,
                    fault_observed_round: int = 0,
                    fault_observed_bit: int = 0) -> int:
    """Estimate total simulation ticks with the RTL cycle accounting."""
    per_round = _round_ticks_producing_id()
    if n_devices == 0 and fault is None:
        # reset low + wait until presence sample then... RTL runs full wait
        return T_RST_LOW + T_RST_WAIT + 2
    if fault is not None and fault_observed_round:
        # rounds before the fault round each produce an ID
        before = fault_observed_round - 1
        ticks = before * per_round
        # fault round: reset + cmd + (p-1) full bit groups + partial bit group
        p = fault_observed_bit
        ticks += T_RST_LOW + T_RST_WAIT + 8 * T_SLOT_LEN
        ticks += (p - 1) * (3 * T_SLOT_LEN + 2)
        # the failing bit: two read slots + decide + fault terminal
        ticks += 2 * T_SLOT_LEN + 1 + 2
        # host fetch stalls for the `before` delivered IDs
        ticks += before * fetch_delay
        return ticks
    # normal complete search: n rounds, each yields one ID
    ticks = n_devices * per_round + 1  # final done
    ticks += n_devices * fetch_delay
    return ticks


def search(ids: list[str], fault: Optional[FaultSpec] = None,
           fetch_delay: int = 0) -> GoldenResult:
    """Run the reference search.

    ``ids`` are canonical ROM strings (0..4).  ``fault`` optionally removes
    one probe from the bus from ``(round, bit)`` onward.
    """
    dev_bits = [canon_to_tx_bits(x) for x in ids]
    n = len(ids)
    result = GoldenResult()

    if n == 0:
        result.status = "empty"
        result.ticks = estimate_ticks(0)
        result.ticks_no_stall = result.ticks
        return result

    last_disc = 0          # previous pass LastDiscrepancy (1..64)
    rom = [0] * 64        # persistent path buffer (holds last found ID)
    round_no = 0
    delivered = 0
    total = 0

    while True:
        round_no += 1
        # ---- reset + presence ----
        # The fault target still gives the round-R reset presence (the drop
        # starts at bit P of round R, after the reset preamble).
        present = False
        for i in range(n):
            if fault and i == fault.dev:
                if round_no <= fault.round:
                    present = True
                # round > R: gone for good
            else:
                present = True
        total += T_RST_LOW + T_RST_WAIT
        if not present:
            result.status = "empty"
            result.ticks = total
            return result

        total += 8 * T_SLOT_LEN  # Search ROM command

        last_zero = 0
        fault_bit = 0
        stop = False
        # Every slave rejoins after reset + 0xF0.  During the pass a slave
        # keeps responding only while its ROM bit matches the direction the
        # master wrote in each triplet's third slot (binary-tree pruning).
        matched = list(range(n))

        for p in range(1, 65):
            # forced-fault mask at this (round, bit)
            fault_gone = set()
            if fault:
                for i in range(n):
                    if i == fault.dev and (
                        round_no > fault.round
                        or (round_no == fault.round and p >= fault.bit)
                    ):
                        fault_gone.add(i)
            active = [i for i in matched if i not in fault_gone]

            if not active:
                a = b = 1  # pull-up, nobody drives
            else:
                a = 1
                b = 1
                for i in active:
                    bit = dev_bits[i][p - 1]
                    a &= bit          # read of ROM bit (high if all 1)
                    b &= (1 - bit)    # read of complement
            total += 3 * T_SLOT_LEN + 2

            if a == 1 and b == 1:
                fault_bit = p
                stop = True
                break

            if a != b:
                direction = a
            else:  # discrepancy (both reads 0)
                if p == last_disc:
                    direction = 1
                elif p > last_disc:
                    direction = 0
                else:
                    direction = rom[p - 1]
                if direction == 0:
                    last_zero = p

            rom[p - 1] = direction
            # slaves whose ROM bit equals the written direction stay on path
            matched = [i for i in matched if dev_bits[i][p - 1] == direction]

        if stop:
            result.status = "fault"
            result.fault_bit = fault_bit
            result.fault_round = round_no
            total += 1 + 2  # decide->fault terminal bookkeeping
            total += delivered * fetch_delay
            result.ticks = total
            result.ticks_no_stall = total - delivered * fetch_delay
            return result

        # full ID assembled
        canon = tx_bits_to_canon(rom)
        calc = crc8_maxim(bytes.fromhex(canon)[:7])
        bad = calc != bytes.fromhex(canon)[7]
        rec = ReportedID(seq=delivered, rom=canon, crc_calc=calc, crc_bad=bad)
        delivered += 1
        total += 1 + 2  # CRC + offer/handshake (ready immediate)
        total += fetch_delay
        result.reported.append(rec)

        last_disc = last_zero
        if last_zero == 0:
            result.status = "complete"
            total += 1  # done
            result.ticks = total
            result.ticks_no_stall = total - (delivered * fetch_delay)
            return result
        # next round


# ---- preset scenarios -------------------------------------------------------

def preset_scenarios() -> dict:
    """Deterministic demo scenarios used by verify.py and the web UI."""
    # Three good probes with hand-picked ROMs.  We choose serial bytes so the
    # search order (bit-serial, 0-first) is easy to reason about; CRCs valid.
    id_a = make_rom(bytes.fromhex("28010203040506"))   # 28010203040506..
    id_b = make_rom(bytes.fromhex("28102030405060"))
    id_c = make_rom(bytes.fromhex("28AABBCCDDEE00"))
    # One deliberately bad-CRC probe
    id_bad = make_rom(bytes.fromhex("31001122334455"), corrupt_crc=True)

    # Fault-tree probes: D0 family 0x28 (tx bit1=0); D1 family 0x29
    # (bit1=1, bit2=0); D2 family 0x2B (bit1=1, bit2=1).  0-first walk
    # reports D0 (round 1), D1 (round 2); round 3 selects D2 at bit 2 and
    # the drop at round 3 bit 3 empties the matched set -> double 1 at pos 3.
    f_d0 = make_rom(bytes.fromhex("28000000000000"))
    f_d1 = make_rom(bytes.fromhex("29000000000000"))
    f_d2 = make_rom(bytes.fromhex("2B000000000000"))

    scenarios = {
        "empty": {
            "name": "空总线（0只探头）",
            "ids": [],
            "fault": None,
            "fetch_delay": 0,
        },
        "one": {
            "name": "单只探头（CRC正确）",
            "ids": [id_a],
            "fault": None,
            "fetch_delay": 0,
        },
        "three_perf": {
            "name": "3只探头性能与顺序（≤47000拍）",
            "ids": [id_a, id_b, id_c],
            "fault": None,
            "fetch_delay": 0,
        },
        "four_mixed": {
            "name": "4只探头含坏CRC号 + 取号延迟反压",
            "ids": [id_a, id_b, id_c, id_bad],
            "fault": None,
            "fetch_delay": 1200,
        },
        "fault_drop": {
            "name": "3探头：第3轮第3位D2掉线（已交2只，双1停搜于位3）",
            "ids": [f_d0, f_d1, f_d2],
            "fault": {"dev": 2, "round": 3, "bit": 3},
            "fetch_delay": 0,
        },
        "fault_branch": {
            "name": "2探头：第2轮第2位右支探头掉线（已交1只，停搜于位2）",
            "ids": [f_d0, f_d1],
            "fault": {"dev": 1, "round": 2, "bit": 2},
            "fetch_delay": 0,
        },
        "fault_first_bit": {
            "name": "单探头第1轮第1位掉线（0只交出，停搜于位1）",
            "ids": [id_a],
            "fault": {"dev": 0, "round": 1, "bit": 1},
            "fetch_delay": 0,
        },
    }
    return scenarios


def main() -> int:
    ap = argparse.ArgumentParser(description="1-Wire search golden model")
    ap.add_argument("--scenario", help="preset name")
    ap.add_argument("--ids", nargs="*", default=[], help="canonical ROM hex list")
    ap.add_argument("--fault-dev", type=int, default=-1)
    ap.add_argument("--fault-round", type=int, default=1)
    ap.add_argument("--fault-bit", type=int, default=1)
    ap.add_argument("--fetch-delay", type=int, default=0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.scenario:
        sc = preset_scenarios()[args.scenario]
        ids = sc["ids"]
        f = sc["fault"]
        fault = FaultSpec(**f) if f else None
        delay = sc["fetch_delay"]
    else:
        ids = args.ids
        fault = (FaultSpec(args.fault_dev, args.fault_round, args.fault_bit)
                 if args.fault_dev >= 0 else None)
        delay = args.fetch_delay

    res = search(ids, fault, delay)
    if args.json:
        print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(f"status={res.status} fault_bit={res.fault_bit} ticks~{res.ticks}")
        for r in res.reported:
            print(f"  #{r.seq} {r.rom} crc_calc={r.crc_calc:02X} bad={int(r.crc_bad)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
