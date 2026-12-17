#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

REGION_BYTES = 1 << 20


def load(path: Path, key_field: str | None = None):
    frames = {}
    with path.open() as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                print(f"{path}:{n}: linha truncada ignorada", file=sys.stderr)
                continue
            key = row["frame"] if key_field is None else row.get("fields", {}).get(key_field)
            if key is not None:
                frames.setdefault(key, row)
    return frames


def parse_regions(spec: str):
    out = set()
    for part in filter(None, spec.split(",")):
        lo, _, hi = part.partition("-")
        out.update(range(int(lo, 0), int(hi or lo, 0) + 1))
    return out


def first_divergence(a, b, ignore_regions, fields_only, field_filter):
    for frame in sorted(set(a) & set(b), key=lambda k: (isinstance(k, str), int(k, 16) if isinstance(k, str) else k)):
        ra, rb = a[frame], b[frame]
        if not fields_only:
            if ra["gpr"] != rb["gpr"]:
                return frame, "gpr", ra["gpr"], rb["gpr"]
            for i, (x, y) in enumerate(zip(ra["regions"], rb["regions"])):
                if i not in ignore_regions and x != y:
                    span = f"0x{i * REGION_BYTES:08X}-0x{(i + 1) * REGION_BYTES - 1:08X}"
                    return frame, f"region[{i}] {span}", x, y
        fa, fb = ra.get("fields", {}), rb.get("fields", {})
        for name in sorted(set(fa) & set(fb)):
            if field_filter and name not in field_filter:
                continue
            if fa[name] != fb[name]:
                return frame, f"field {name}", fa[name], fb[name]
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Falha no primeiro frame e campo em que dois traces divergem.")
    ap.add_argument("expected", type=Path, help="trace de referência (oráculo)")
    ap.add_argument("actual", type=Path)
    ap.add_argument("--ignore-regions", default="", help="ex.: 0,30-31")
    ap.add_argument("--fields-only", action="store_true", help="compara só os campos (oráculo externo)")
    ap.add_argument("--field", action="append", default=[])
    ap.add_argument("--min-frames", type=int, default=1)
    ap.add_argument("--start", type=lambda v: int(v, 0), default=0, help="ignora chaves menores (frames pré-inicialização)")
    ap.add_argument("--key-field", help="alinha os traces pelo valor deste campo (contador de frames do jogo)")
    args = ap.parse_args()
    a, b = load(args.expected, args.key_field), load(args.actual, args.key_field)
    numeric = lambda k: int(k, 16) if isinstance(k, str) else k
    a = {k: v for k, v in a.items() if numeric(k) >= args.start}
    b = {k: v for k, v in b.items() if numeric(k) >= args.start}
    common = set(a) & set(b)
    if len(common) < args.min_frames:
        print(f"compare: só {len(common)} frames em comum (mínimo {args.min_frames})")
        return 1
    hit = first_divergence(a, b, parse_regions(args.ignore_regions), args.fields_only, set(args.field))
    if hit:
        frame, what, x, y = hit
        print(f"compare: DIVERGE frame {frame} {what}: esperado {x} obtido {y}")
        return 1
    print(f"compare: ok, {len(common)} frames idênticos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
