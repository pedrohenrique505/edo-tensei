#!/usr/bin/env python3
import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STAMP = ROOT / "docs" / "generated-stamp.json"


def trees():
    yield "ghidra/export/output"
    yield "generated_ctors"
    for d in sorted(ROOT.glob("generated_ovl_*")):
        yield str(d.relative_to(ROOT))


def digest(tree: Path):
    h = hashlib.sha256()
    count = 0
    for f in sorted(p for p in tree.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(tree)).encode() + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
        count += 1
    return {"files": count, "sha256": h.hexdigest()}


def main() -> int:
    ap = argparse.ArgumentParser(description="Detecta edição manual do código gerado pelo lifter.")
    ap.add_argument("mode", choices=["check", "write"])
    args = ap.parse_args()
    actual = {t: digest(ROOT / t) for t in trees() if (ROOT / t).is_dir()}
    if args.mode == "write":
        STAMP.write_text(json.dumps(actual, indent=2) + "\n")
        print(f"generated-stamp: {len(actual)} árvores gravadas")
        return 0
    expected = json.loads(STAMP.read_text())
    failed = False
    for tree, stamp in expected.items():
        got = actual.get(tree)
        if got is None:
            print(f"generated-stamp: skip {tree}")
        elif got != stamp:
            print(f"generated-stamp: {tree} difere da saída registrada do lifter; regenere em vez de editar")
            failed = True
    if not failed:
        print("generated-stamp: ok")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
