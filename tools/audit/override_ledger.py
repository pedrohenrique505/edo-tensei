#!/usr/bin/env python3
import argparse
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ps2elf import Elf

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs" / "override-ledger.json"
GUARDS = ROOT / "runtime" / "overrides" / "edo_override_guards.inc"
SOURCES = [*sorted((ROOT / "runtime").rglob("*.cpp")), ROOT / "runtime/overrides/edo_sdk_bindings.inc"]
SITE = re.compile(r"(?:replaceFunction|registerFunction)\(\s*(0x[0-9A-Fa-f]{8})u?|sdkHandlers\(\)\[(0x[0-9A-Fa-f]{8})u?\]"
                  r"|^\{(0x[0-9A-Fa-f]{8})u?,\s*\"", re.M)
UNBOUNDED_WINDOW = 16
MODULES = [("SLES_556.05", "game/SLES_556.05", "ghidra/export/SLES_556.05.csv")] + [
    (f"{o}.BIN", f"ghidra/export/overlays/{o}.elf", f"ghidra/export/overlays/{o}.csv") for o in ("BTL", "ADV", "ETC")]


def fnv1a32(data: bytes) -> int:
    h = 0x811C9DC5
    for b in data:
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h


def override_sites():
    sites = {}
    for src in SOURCES:
        text = src.read_text(errors="replace")
        for m in SITE.finditer(text):
            addr = int(next(g for g in m.groups() if g), 16)
            line = text.count("\n", 0, m.start()) + 1
            sites.setdefault(addr, []).append(f"{src.relative_to(ROOT)}:{line}")
    return sites


def load_modules():
    out = []
    for name, elf, table in MODULES:
        elf, table = ROOT / elf, ROOT / table
        if not (elf.exists() and table.exists()):
            continue
        with table.open() as f:
            starts = {int(r["Start"], 16): (r["Name"], int(r["End"], 16)) for r in csv.DictReader(f)}
        out.append((name, Elf(elf), starts))
    return out


def prove(addr, modules):
    proofs = []
    for name, elf, starts in modules:
        if addr in starts:
            fn, end = starts[addr]
            body = elf.read(addr, end - addr)
            if body is not None:
                proofs.append({"module": name, "function": fn, "size": end - addr, "fnv1a32": f"0x{fnv1a32(body):08X}"})
    if proofs:
        return proofs
    for name, elf, _ in modules:
        window = elf.read(addr, UNBOUNDED_WINDOW)
        if window is not None and any(window):
            proofs.append({"module": name, "function": None, "size": UNBOUNDED_WINDOW,
                           "fnv1a32": f"0x{fnv1a32(window):08X}"})
    return proofs


def build():
    modules = load_modules()
    return {f"0x{a:08X}": {"proofs": prove(a, modules)} for a in sorted(override_sites())}


def write_guards(ledger):
    rows = []
    for addr, entry in ledger.items():
        for p in entry["proofs"]:
            if p["module"] == "SLES_556.05":
                rows.append(f"{{{addr}u, {p['size']}u, {p['fnv1a32']}u}},")
    GUARDS.write_text("\n".join(rows) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check", "write"])
    args = ap.parse_args()
    if not (ROOT / "game/SLES_556.05").exists():
        print("override-ledger: skip (game/SLES_556.05 ausente)")
        return 0
    actual = build()
    if args.mode == "write":
        LEDGER.write_text(json.dumps(actual, indent=1) + "\n")
        write_guards(actual)
        print(f"override-ledger: {len(actual)} endereços gravados")
        return 0
    expected = json.loads(LEDGER.read_text())
    sites = override_sites()
    problems = []
    for addr in sorted(set(actual) | set(expected)):
        if addr not in expected:
            problems.append(f"{addr}: override novo fora do ledger ({sites[int(addr, 16)][0]}); rode 'write' e revise")
        elif addr not in actual:
            problems.append(f"{addr}: no ledger mas sem override no código")
        elif not actual[addr]["proofs"]:
            problems.append(f"{addr}: endereço sem prova em nenhum módulo")
        else:
            got = {p["module"]: p for p in actual[addr]["proofs"]}
            for p in expected[addr]["proofs"]:
                if got.get(p["module"]) != p:
                    problems.append(f"{addr}: bytes de {p['module']} mudaram ({p} != {got.get(p['module'])})")
    for p in problems:
        print(f"override-ledger: {p}")
    if not problems:
        print(f"override-ledger: ok ({len(actual)} endereços)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
