#!/usr/bin/env python3
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAP = ROOT / "docs" / "ram-map.json"
ELF_PATH = ROOT / "game" / "SLES_556.05"
OVERLAYS = {"BTL.BIN": ROOT / "game" / "PRG" / "BTL.BIN"}
MWO3_MAGIC = 0x336F574D
MWO3_HDR = 0x40
TYPES = {"u8", "s8", "u16", "s16", "u32", "s32", "f32"}
ROLES = {"access", "base"}
MEM_OPS = {
    0x20: "lb", 0x24: "lbu", 0x21: "lh", 0x25: "lhu", 0x23: "lw", 0x27: "lwu",
    0x37: "ld", 0x1E: "lq", 0x31: "lwc1", 0x28: "sb", 0x29: "sh", 0x2B: "sw",
    0x3F: "sd", 0x1F: "sq", 0x39: "swc1",
}


def parse_hex(value, what):
    if not isinstance(value, str) or not value.lower().startswith("0x"):
        raise ValueError(f"{what}: esperado string hex 0x..., obtido {value!r}")
    return int(value, 16)


def load_elf_segments(path):
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise ValueError("SLES_556.05 nao e ELF32 little-endian")
    phoff = struct.unpack_from("<I", data, 0x1C)[0]
    phentsize, phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(phnum):
        p_type, p_off, p_vaddr, _, p_filesz, _, _, _ = struct.unpack_from("<8I", data, phoff + i * phentsize)
        if p_type == 1 and p_filesz:
            segs.append((p_vaddr, data[p_off:p_off + p_filesz]))
    return segs


def load_overlay_segments(path):
    raw = path.read_bytes()
    if len(raw) < MWO3_HDR:
        raise ValueError(f"{path.name}: arquivo pequeno")
    magic, _, base = struct.unpack_from("<3I", raw, 0)
    if magic != MWO3_MAGIC:
        raise ValueError(f"{path.name}: magic MWo3 invalido")
    return [(base, raw)]


def read_word(segs, addr):
    for vaddr, blob in segs:
        if vaddr <= addr and addr + 4 <= vaddr + len(blob):
            return struct.unpack_from("<I", blob, addr - vaddr)[0]
    return None


def validate_schema(doc):
    errors = []
    if not isinstance(doc, dict):
        return ["raiz nao e objeto"]
    if doc.get("binary") != "SLES_556.05":
        errors.append("binary deve ser 'SLES_556.05'")
    fields = doc.get("fields")
    if not isinstance(fields, list) or not fields:
        errors.append("fields deve ser lista nao vazia")
        return errors
    names = set()
    for idx, f in enumerate(fields):
        tag = f"fields[{idx}]"
        if not isinstance(f, dict):
            errors.append(f"{tag}: nao e objeto")
            continue
        name = f.get("name")
        tag = f"{tag}({name})"
        if not isinstance(name, str) or not name:
            errors.append(f"{tag}: name ausente")
        elif name in names:
            errors.append(f"{tag}: name duplicado")
        names.add(name)
        if f.get("type") not in TYPES:
            errors.append(f"{tag}: type invalido {f.get('type')!r}")
        kinds = [k for k in ("address", "base", "struct") if k in f]
        if len(kinds) != 1:
            errors.append(f"{tag}: exatamente um entre address/base/struct")
        if "address" in f:
            if "offset" in f:
                errors.append(f"{tag}: address nao admite offset")
        elif "offset" not in f:
            errors.append(f"{tag}: offset obrigatorio com base/struct")
        for key in ("address", "base", "offset", "observed_base"):
            if key in f:
                try:
                    parse_hex(f[key], f"{tag}.{key}")
                except ValueError as e:
                    errors.append(str(e))
        ev = f.get("evidence")
        if not isinstance(ev, list) or not ev:
            errors.append(f"{tag}: evidence vazio")
            continue
        for j, e in enumerate(ev):
            etag = f"{tag}.evidence[{j}]"
            if not isinstance(e, dict):
                errors.append(f"{etag}: nao e objeto")
                continue
            if e.get("module") not in ("SLES_556.05", *OVERLAYS):
                errors.append(f"{etag}: module invalido {e.get('module')!r}")
            if e.get("role", "access") not in ROLES:
                errors.append(f"{etag}: role invalido")
            if e.get("role") == "base" and "base" not in f:
                errors.append(f"{etag}: role base exige campo com base")
            for key in ("insn", "word"):
                try:
                    parse_hex(e.get(key), f"{etag}.{key}")
                except ValueError as ex:
                    errors.append(str(ex))
    return errors


def elf_gp(path):
    raw = path.read_bytes()
    shoff, = struct.unpack_from("<I", raw, 0x20)
    shentsize, shnum = struct.unpack_from("<HH", raw, 0x2E)
    for i in range(shnum):
        kind, = struct.unpack_from("<I", raw, shoff + i * shentsize + 4)
        if kind == 0x70000006:
            offset, = struct.unpack_from("<I", raw, shoff + i * shentsize + 16)
            return struct.unpack_from("<I", raw, offset + 20)[0]
    return None


def sx16(v):
    return v - 0x10000 if v & 0x8000 else v


def main():
    if not ELF_PATH.exists() or any(not p.exists() for p in OVERLAYS.values()):
        print("skip: binarios do jogo ausentes (game/SLES_556.05, game/PRG/BTL.BIN)")
        return 0
    if not MAP.exists():
        print(f"FALHA: {MAP} ausente")
        return 1
    try:
        doc = json.loads(MAP.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"FALHA: JSON invalido: {e}")
        return 1
    errors = validate_schema(doc)
    if errors:
        print("FALHA: esquema invalido")
        for e in errors:
            print(f"  - {e}")
        return 1

    modules = {"SLES_556.05": load_elf_segments(ELF_PATH)}
    for name, path in OVERLAYS.items():
        modules[name] = load_overlay_segments(path)

    gp = elf_gp(ELF_PATH)
    failures = []
    total_ev = 0
    for f in doc["fields"]:
        for e in f["evidence"]:
            total_ev += 1
            insn = parse_hex(e["insn"], "insn")
            want = parse_hex(e["word"], "word")
            tag = f"{f['name']} @ {e['module']}:0x{insn:08X}"
            got = read_word(modules[e["module"]], insn)
            if got is None:
                failures.append(f"{tag}: endereco fora dos segmentos")
                continue
            if got != want:
                failures.append(f"{tag}: palavra no binario 0x{got:08X} != 0x{want:08X}")
                continue
            op = got >> 26
            if op not in MEM_OPS:
                failures.append(f"{tag}: opcode 0x{op:02X} nao e load/store MIPS")
                continue
            imm = got & 0xFFFF
            gp_relative = (got >> 21) & 0x1F == 28 and e["module"] == "SLES_556.05" and gp is not None
            if gp_relative and "offset" not in f or gp_relative and e.get("role") == "base":
                target = parse_hex(f["base"] if e.get("role") == "base" else f["address"], "base")
                if (gp + sx16(imm)) & 0xFFFFFFFF != target:
                    failures.append(f"{tag}: $gp{sx16(imm):+#x} = 0x{(gp + sx16(imm)) & 0xFFFFFFFF:08X} != 0x{target:08X}")
                continue
            if e.get("role", "access") == "base":
                expect = parse_hex(f["base"], "base") & 0xFFFF
                label = "baixos 16 bits de base"
            elif "offset" in f:
                expect = parse_hex(f["offset"], "offset") & 0xFFFF
                label = "offset"
            else:
                expect = parse_hex(f["address"], "address") & 0xFFFF
                label = "baixos 16 bits de address"
            if imm != expect:
                failures.append(
                    f"{tag}: {MEM_OPS[op]} imm16=0x{imm:04X} (={sx16(imm)}) != {label} 0x{expect:04X}"
                )

    if failures:
        print(f"FALHA: {len(failures)} problema(s) em {len(doc['fields'])} campo(s)")
        for m in failures:
            print(f"  - {m}")
        return 1
    print(f"OK: {len(doc['fields'])} campo(s), {total_ev} evidencia(s) verificadas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
