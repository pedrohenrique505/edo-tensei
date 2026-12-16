#!/usr/bin/env python3
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ps2elf import Elf

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).resolve().parent / "drift-allowlist.json"
SIMULATION = ["runtime/overrides", "runtime/debug"]
EVERYWHERE = ["runtime", "tools", "tests"]
RULES = {
    "host-clock": (SIMULATION, re.compile(
        r"std::chrono::\w+_clock|\bclock_gettime\b|\bgettimeofday\b|\bSDL_GetTicks|\bGetTime\(|(?<![\w.:>])time\(\s*(?:nullptr|NULL|0)\s*\)")),
    "host-rng": (EVERYWHERE, re.compile(
        r"(?<![\w.:>])s?rand\(|random_device|\bmt19937|\bdefault_random_engine\b|\bGetRandomValue\(|\brandf\(|\brandi\(")),
    "delta-time": (SIMULATION, re.compile(r"\b(?:delta_?[tT]ime|frameDelta|dt)\b\s*[*]")),
    "fast-math": (["CMakeLists.txt", "runtime", "tools", "tests"], re.compile(r"-ffast-math|-Ofast|-funsafe-math|/fp:fast")),
}
SOURCE_SUFFIXES = {".cpp", ".h", ".hpp", ".inc", ".c", ".txt", ".cmake", ".sh"}
CALLER = re.compile(r"\bra\s*==\s*(0x[0-9A-Fa-f]{8})u?")
JAL, SPECIAL, JALR = 3, 0, 9


def files(roots):
    for r in roots:
        p = ROOT / r
        if p.is_file():
            yield p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.suffix in SOURCE_SUFFIXES and "__pycache__" not in f.parts and f != Path(__file__):
                    yield f


def scan():
    hits = Counter()
    where = {}
    for rule, (roots, pattern) in RULES.items():
        for f in files(roots):
            rel = str(f.relative_to(ROOT))
            for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                for _ in pattern.finditer(line):
                    hits[(rel, rule)] += 1
                    where.setdefault((rel, rule), []).append(n)
    return hits, where


def tracked_generated():
    r = subprocess.run(["git", "-C", str(ROOT), "ls-files", "generated", "generated_ctors", "ghidra/export/output"],
                       capture_output=True, text=True)
    return [l for l in r.stdout.splitlines() if l]


def caller_sites():
    elf_path = ROOT / "game/SLES_556.05"
    if not elf_path.exists():
        return []
    elfs = [Elf(elf_path)] + [Elf(p) for p in sorted((ROOT / "ghidra/export/overlays").glob("*.elf"))]
    problems = []
    for f in files(SIMULATION):
        for n, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
            for m in CALLER.finditer(line):
                ra = int(m.group(1), 16)
                words = [w for w in (e.word(ra - 8) for e in elfs) if w is not None]
                if not any(w >> 26 == JAL or (w >> 26 == SPECIAL and w & 0x3F == JALR) for w in words):
                    problems.append(f"{f.relative_to(ROOT)}:{n}: ra 0x{ra:08X} não é retorno de JAL/JALR no binário")
    return problems


def main() -> int:
    allow = json.loads(ALLOWLIST.read_text())
    hits, where = scan()
    problems = []
    for (rel, rule), count in sorted(hits.items()):
        limit = allow.get(rel, {}).get(rule, {}).get("max", 0)
        if count > limit:
            problems.append(f"{rel}: {rule} {count} > {limit} (linhas {where[(rel, rule)]})")
    for rel, rules in allow.items():
        for rule, spec in rules.items():
            if hits.get((rel, rule), 0) < spec["max"]:
                problems.append(f"{rel}: {rule} caiu para {hits.get((rel, rule), 0)}; reduza max no allowlist")
    problems += [f"{p}: código gerado versionado; gere por script" for p in tracked_generated()]
    problems += caller_sites()
    for p in problems:
        print(f"no-drift: {p}")
    if not problems:
        print("no-drift: ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
