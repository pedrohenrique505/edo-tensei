#!/usr/bin/env python3
"""Recompila os construtores estaticos C++ (.ctors) de SLES_556.05 em generated_ctors/
para registro via edoRegisterCtorFunctions() sem precisar recompilar edo_generated.
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import struct
import subprocess
import sys


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PS2_RECOMP = os.path.join(ROOT, "external", "PS2Recomp", "out", "build", "ps2xRecomp", "ps2_recomp")
ELF_PATH = os.path.join(ROOT, "game", "SLES_556.05")
OUT_DIR = os.path.join(ROOT, "generated_ctors")
EXPORT_DIR = os.path.join(ROOT, "ghidra", "export")

CTORS_TABLE_VA = 0x005E7210
JR_RA = 0x03E00008

ENTRY_RE = re.compile(
    r"g_ps2RecompiledFunctionTable\[\d+\]\s*=\s*([A-Za-z_][A-Za-z0-9_]*)\s*;\s*//\s*(0x[0-9a-fA-F]+)"
)


def load_elf_segment(elf_path: str) -> tuple[bytes, int, int, int]:
    with open(elf_path, "rb") as f:
        data = f.read()
    e_phoff = struct.unpack_from("<I", data, 28)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 42)
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _p_paddr, p_filesz, _p_memsz = struct.unpack_from(
            "<6I", data, e_phoff + i * e_phentsize
        )
        if p_type == 1 and p_filesz > 0:
            return data, p_vaddr, p_off, p_filesz
    raise RuntimeError(f"Segmento PT_LOAD nao encontrado em {elf_path}")


def discover_ctors(elf_path: str) -> list[tuple[int, int]]:
    data, base_va, base_off, filesz = load_elf_segment(elf_path)
    max_va = base_va + filesz

    def rd(va: int) -> int:
        return struct.unpack_from("<I", data, base_off + (va - base_va))[0]

    starts: list[int] = []
    va = CTORS_TABLE_VA
    while va + 4 <= max_va:
        fn_va = rd(va)
        if fn_va == 0:
            break
        starts.append(fn_va)
        va += 4

    if not starts:
        raise RuntimeError(f"Tabela .ctors vazia em 0x{CTORS_TABLE_VA:08x}")

    starts = sorted(set(starts))
    funcs: list[tuple[int, int]] = []
    for idx, start in enumerate(starts):
        limit = starts[idx + 1] if idx + 1 < len(starts) else CTORS_TABLE_VA
        cur = start
        end = None
        while cur + 8 <= limit:
            if rd(cur) == JR_RA:
                end = cur + 8
                break
            cur += 4
        if end is None:
            raise RuntimeError(f"Nao encontrou jr ra para construtor em 0x{start:08x}")
        funcs.append((start, end))
    return funcs


def convert_register_ctors(out_dir: str) -> int:
    reg_src = os.path.join(out_dir, "register_functions.cpp")
    reg_dst = os.path.join(out_dir, "register_ctors.cpp")

    entries: list[tuple[int, str]] = []
    with open(reg_src, "r") as f:
        for line in f:
            m = ENTRY_RE.search(line)
            if m:
                addr = int(m.group(2), 16)
                if addr == 0x00100008:
                    continue
                entries.append((addr, m.group(1)))

    with open(reg_dst, "w") as f:
        f.write('#include "ps2_runtime.h"\n')
        f.write('#include "ps2_recompiled_functions.h"\n\n')
        f.write("void edoRegisterCtorFunctions(PS2Runtime &runtime)\n{\n")
        for addr, sym in entries:
            f.write(f"    runtime.registerFunction(0x{addr:08x}u, &{sym});\n")
        f.write("}\n")

    os.remove(reg_src)
    placeholder = os.path.join(out_dir, "ctor_entry_placeholder_0x100008.cpp")
    if os.path.exists(placeholder):
        os.remove(placeholder)
    vu1 = os.path.join(out_dir, "vu1_recompiled.cpp")
    if os.path.exists(vu1):
        os.remove(vu1)
    return len(entries)


def main() -> int:
    if not os.path.exists(PS2_RECOMP):
        print(f"ERRO: ps2_recomp nao encontrado em {PS2_RECOMP}", file=sys.stderr)
        return 1
    if not os.path.exists(ELF_PATH):
        print(f"ERRO: ELF nao encontrado em {ELF_PATH}", file=sys.stderr)
        return 1

    funcs = discover_ctors(ELF_PATH)
    os.makedirs(EXPORT_DIR, exist_ok=True)
    csv_path = os.path.join(EXPORT_DIR, "SLES_556.05.ctors.csv")
    toml_path = os.path.join(EXPORT_DIR, "SLES_556.05.ctors.toml")

    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Name", "Start", "End", "Size"])
        writer.writerow(["ctor_entry_placeholder", "0x00100008", "0x0010000C", 4])
        for start, end in funcs:
            writer.writerow([f"ctor_{start:08x}", f"0x{start:08X}", f"0x{end:08X}", end - start])

    with open(toml_path, "w") as f:
        f.write(
            "[general]\n"
            f'input = "{ELF_PATH}"\n'
            f'output = "{OUT_DIR}"\n'
            f'ghidra_output = "{csv_path}"\n'
            "single_file_output = false\n"
            "patch_syscalls = false\n"
            "patch_cop0 = true\n"
            "patch_cache = true\n"
            "stubs = []\n"
            "skip = []\n"
        )

    if os.path.exists(OUT_DIR):
        shutil.rmtree(OUT_DIR)
    os.makedirs(OUT_DIR, exist_ok=True)

    print(f"[recomp_ctors] {len(funcs)} construtores -> rodando ps2_recomp...")
    subprocess.run([PS2_RECOMP, toml_path], check=True)
    count = convert_register_ctors(OUT_DIR)
    print(f"[recomp_ctors] OK ({count} construtores em {OUT_DIR}/register_ctors.cpp)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
