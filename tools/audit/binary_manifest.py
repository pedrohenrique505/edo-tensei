#!/usr/bin/env python3
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ps2elf import Elf

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "docs" / "binary-manifest.json"
GAME = ROOT / "game"
ARTIFACTS = ["SLES_556.05", "SYSTEM.CNF", "PRG/BTL.BIN", "PRG/ADV.BIN", "PRG/ETC.BIN"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head(path: Path) -> str | None:
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def patch_series() -> str:
    h = hashlib.sha256()
    for p in sorted((ROOT / "patches" / "ps2recomp").glob("*.patch")):
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def describe() -> dict:
    artifacts = {}
    for rel in ARTIFACTS:
        p = GAME / rel
        artifacts[rel] = {"sha256": sha256(p), "size": p.stat().st_size} if p.exists() else None
    elf = Elf(GAME / "SLES_556.05")
    return {
        "title": "Naruto Shippuden: Ultimate Ninja 5",
        "region": "PAL",
        "serial": "SLES_556.05",
        "artifacts": artifacts,
        "elf": {
            "entry": f"0x{elf.entry:08X}",
            "loads": [
                {"vaddr": f"0x{s.vaddr:08X}", "filesz": s.filesz, "memsz": s.memsz, "flags": s.flags}
                for s in elf.loads
            ],
        },
        "pins": {
            "PS2Recomp": git_head(ROOT / "external" / "PS2Recomp"),
            "paraLLEl-GS": git_head(ROOT / ".cache" / "parallel-gs-source"),
            "patches/ps2recomp": patch_series(),
        },
    }


def diff(expected, actual, path=""):
    if isinstance(expected, dict) and isinstance(actual, dict):
        for k in sorted(set(expected) | set(actual)):
            yield from diff(expected.get(k), actual.get(k), f"{path}.{k}" if path else k)
    elif expected != actual:
        yield path, expected, actual


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check", "write"])
    args = ap.parse_args()
    if not (GAME / "SLES_556.05").exists():
        print("binary-manifest: skip (game/SLES_556.05 ausente)")
        return 0
    actual = describe()
    if args.mode == "write":
        MANIFEST.write_text(json.dumps(actual, indent=2) + "\n")
        print(f"binary-manifest: gravado {MANIFEST.relative_to(ROOT)}")
        return 0
    expected = json.loads(MANIFEST.read_text())
    problems = [(k, e, a) for k, e, a in diff(expected, actual) if not (k.startswith("pins.") and a is None)]
    for k, e, a in problems:
        print(f"binary-manifest: {k}: esperado {e!r}, obtido {a!r}")
    if problems:
        return 1
    print("binary-manifest: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
