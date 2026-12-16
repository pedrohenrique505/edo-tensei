#!/usr/bin/env python3
import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ps2elf import Elf

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs" / "function-map.json"
INSN = re.compile(rb"^\s*// 0x([0-9a-f]+): 0x([0-9a-f]{1,8})\s+(\S+)", re.M)
DELAYED = re.compile(rb"^(j|jal|jr|jalr|b[a-z0-9]*)$")
HEADER = re.compile(rb"^// Address: 0x([0-9a-f]+) - 0x([0-9a-f]+)", re.M)


@dataclass
class Module:
    name: str
    elf: Path
    csv: Path
    output: Path
    report: dict = field(default_factory=dict)


def modules():
    yield Module("SLES_556.05", ROOT / "game/SLES_556.05", ROOT / "ghidra/export/SLES_556.05.csv",
                 ROOT / "ghidra/export/output")
    yield Module("SLES_556.05.ctors", ROOT / "game/SLES_556.05", ROOT / "ghidra/export/SLES_556.05.ctors.csv",
                 ROOT / "generated_ctors")
    for ovl in ("BTL", "ADV", "ETC"):
        yield Module(f"{ovl}.BIN", ROOT / f"ghidra/export/overlays/{ovl}.elf",
                     ROOT / f"ghidra/export/overlays/{ovl}.csv", ROOT / f"generated_ovl_{ovl.lower()}")


def read_functions(path: Path):
    with path.open() as f:
        for row in csv.DictReader(f):
            yield row["Name"], int(row["Start"], 16), int(row["End"], 16)


def index_output(output: Path):
    by_start = {}
    for cpp in output.glob("*.cpp"):
        blob = cpp.read_bytes()
        for m in HEADER.finditer(blob):
            by_start.setdefault(int(m.group(1), 16), []).append(cpp)
    return by_start


def lifted_words(files):
    words, delay_slots = {}, set()
    for cpp in files:
        for m in INSN.finditer(cpp.read_bytes()):
            addr = int(m.group(1), 16)
            words[addr] = int(m.group(2), 16)
            if DELAYED.match(m.group(3)):
                delay_slots.add(addr + 4)
    return words, delay_slots


def merge(ranges):
    out = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def audit(m: Module, verbose: bool):
    elf = Elf(m.elf)
    functions = list(read_functions(m.csv))
    index = index_output(m.output)
    missing, truncated, mismatched = [], [], []
    for name, start, end in functions:
        files = index.get(start)
        if not files:
            missing.append(f"{name}@0x{start:08X}")
            continue
        words, delay_slots = lifted_words(files)
        for addr in range(start, end, 4):
            got = words.get(addr)
            if got is None and addr in delay_slots:
                continue
            if got is None:
                truncated.append(f"{name}@0x{start:08X}: 0x{addr:08X} ausente")
                break
            want = elf.word(addr)
            if want is not None and got != want:
                mismatched.append(f"{name}@0x{start:08X}: 0x{addr:08X} gerado 0x{got:08X} elf 0x{want:08X}")
                break
    covered = merge((s, e) for _, s, e in functions)
    lo, hi = covered[0][0], covered[-1][1]
    gaps = []
    for (_, a), (b, _) in zip(covered, covered[1:]):
        nonzero = sum(1 for x in range(a, b, 4) if elf.word(x))
        if nonzero:
            gaps.append({"start": f"0x{a:08X}", "end": f"0x{b:08X}", "nonzero_words": nonzero})
    report = {
        "functions": len(functions),
        "span": [f"0x{lo:08X}", f"0x{hi:08X}"],
        "covered_bytes": sum(e - s for s, e in covered),
        "unlifted_functions": len(missing),
        "truncated_functions": len(truncated),
        "mismatched_functions": len(mismatched),
        "nonzero_gaps": gaps,
    }
    if verbose:
        for line in missing[:20] + truncated[:20] + mismatched[:20]:
            print(f"  {m.name}: {line}")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check", "write"])
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    ledger = {}
    for m in modules():
        if not (m.elf.exists() and m.csv.exists() and m.output.is_dir()):
            print(f"function-map: skip {m.name}")
            continue
        ledger[m.name] = audit(m, args.verbose)
        r = ledger[m.name]
        print(f"function-map: {m.name}: {r['functions']} funções, {r['unlifted_functions']} sem código, "
              f"{r['truncated_functions']} truncadas, {r['mismatched_functions']} divergentes, "
              f"{len(r['nonzero_gaps'])} lacunas não nulas")
    if args.mode == "write":
        LEDGER.write_text(json.dumps(ledger, indent=1) + "\n")
        return 0
    baseline = json.loads(LEDGER.read_text()) if LEDGER.exists() else {}
    failed = False
    for name, r in ledger.items():
        if r["truncated_functions"] or r["mismatched_functions"]:
            print(f"function-map: {name}: truncamento ou divergência de bytes")
            failed = True
        base = baseline.get(name)
        if base is None:
            continue
        if r["unlifted_functions"] > base["unlifted_functions"]:
            print(f"function-map: {name}: mais funções sem código que o ledger")
            failed = True
        new_gaps = {g["start"] for g in r["nonzero_gaps"]} - {g["start"] for g in base["nonzero_gaps"]}
        if new_gaps:
            print(f"function-map: {name}: lacunas novas {sorted(new_gaps)[:10]}")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
