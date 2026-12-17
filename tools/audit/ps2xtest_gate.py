#!/usr/bin/env python3
import re
import sys
from pathlib import Path

KNOWN = Path(__file__).resolve().parent / "ps2xtest-known-failures.txt"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
RUN = re.compile(r"\[Run\]: (.*)")
RESULT = re.compile(r"\[(Passed|Failed)\]")


def results(lines):
    out, current = {}, None
    for line in lines:
        line = ANSI.sub("", line)
        run = RUN.search(line)
        if run:
            current = re.split(r"\s{2,}|\s\[", run.group(1))[0].strip()
        verdict = RESULT.search(line)
        if verdict and current and current not in out:
            out[current] = verdict.group(1)
    return out


def main() -> int:
    seen = results(sys.stdin)
    if not seen:
        print("ps2xtest: nenhum resultado lido")
        return 1
    known = {l.strip() for l in KNOWN.read_text().splitlines() if l.strip()}
    failed = {name for name, v in seen.items() if v == "Failed"}
    new, fixed = sorted(failed - known), sorted(known - failed)
    for name in new:
        print(f"ps2xtest: falha nova: {name}")
    for name in fixed:
        print(f"ps2xtest: voltou a passar, remova de {KNOWN.name}: {name}")
    print(f"ps2xtest: {len(seen) - len(failed)}/{len(seen)} passaram, {len(failed & known)} falhas conhecidas")
    return 1 if new or fixed else 0


if __name__ == "__main__":
    sys.exit(main())
