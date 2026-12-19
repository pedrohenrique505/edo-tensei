#!/usr/bin/env python3
"""Gera executor nativo C++ para microprogramas VU capturados com EDO_DUMP_VU1_DIR.

  gen_vu1_native.py --routines DIR SAIDA.cpp   rotinas da VU1 (DIR tem *.bin e entries.txt)
  gen_vu1_native.py IMG.bin... SAIDA.inc       imagens inteiras (VU0, 4 KiB)

No modo --routines cada funcao cobre so os pares alcancaveis a partir de um PC de entrada, e o
despacho compara esses pares com a VU1 Code RAM. Imagens que diferem apenas em codigo nao
executado usam a mesma funcao, inclusive imagens que nunca foram capturadas.

As funcoes sao registradas via ps2_vu1_register_native_executor(), preservando:
  - latencia de 7 ciclos do DIV/SQRT/RSQRT (mesmo sem WAITQ);
  - latencia de 4 ciclos das flags MAC para FMAND;
  - latencia de 29 ciclos do ESIN + WAITP/MFP;
  - shadow de registrador VF quando upper e lower acessam o mesmo VF no mesmo par;
  - delay de 1 ciclo de escrita em VI para branches inteiros (IBEQ/IBNE/IBLTZ/IBGEZ);
  - delay slot de branches e de E-bit;
  - XGKICK com parsing de GIFtag (PACKED/REGLIST/IMAGE) e envio via Path1.
"""
import glob
import os
import re
import struct
import sys

def hash64(b: bytes) -> int:
    h = 14695981039346656037
    for i in range(0, len(b), 8):
        w = struct.unpack_from("<Q", b, i)[0]
        h = ((h ^ w) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h

def imm11(instr: int) -> int:
    v = instr & 0x7FF
    return v - 0x800 if (v & 0x400) else v

def dest_mask(instr: int) -> int:
    return (instr >> 21) & 0xF

def lanes_from_dest(dest: int):
    return [c for c in range(4) if dest & (8 >> c)]

def upper_write_reg(hi: int) -> int:
    op = hi & 0x3F
    if op == 0x3F and ((hi >> 6) & 0x1F) == 0x0B:
        return 0  # NOP
    if op <= 0x2F:
        return (hi >> 6) & 0x1F  # fd
    if op >= 0x3C:
        sp = (hi & 3) | ((hi >> 4) & 0x7C)
        if 0x10 <= sp <= 0x17 or sp == 0x1D:
            return (hi >> 16) & 0x1F  # ft
    return 0

def upper_read_lanes(hi: int):
    """Returns dict {reg: lane_mask} for VF reads of upper instruction."""
    op = hi & 0x3F
    if op == 0x3F and ((hi >> 6) & 0x1F) == 0x0B:
        return {}
    dest = dest_mask(hi)
    fs = (hi >> 11) & 0x1F
    ft = (hi >> 16) & 0x1F
    reads = {}
    def add(r, m):
        if r != 0 and m != 0:
            reads[r] = reads.get(r, 0) | m
    if op <= 0x2F:
        if op == 0x2E:  # OPMSUB
            add(fs, 0xE)
            add(ft, 0xE)
        else:
            add(fs, dest)
            if op <= 0x1B:
                add(ft, 8 >> (op & 3))
            elif op >= 0x28:
                add(ft, dest)
    elif op >= 0x3C:
        sp = (hi & 3) | ((hi >> 4) & 0x7C)
        if sp in (0x2F, 0x30):
            return {}
        if sp == 0x2E:  # OPMULA
            add(fs, 0xE)
            add(ft, 0xE)
        elif sp == 0x1F:  # CLIP
            add(fs, 0xE)
            add(ft, 0x1)
        else:
            add(fs, dest)
            if sp <= 0x0F or (0x18 <= sp <= 0x1B):
                add(ft, 8 >> (sp & 3))
            elif 0x28 <= sp <= 0x2D:
                add(ft, dest)
    return reads

def lower_vf_lanes(lo: int, i_bit: bool):
    """Returns (reads_dict, write_reg, write_mask) for VF accesses of lower instruction."""
    if i_bit or lo == 0x8000033C or lo == 0:
        return {}, 0, 0
    top = (lo >> 25) & 0x7F
    dest = dest_mask(lo)
    fs = (lo >> 11) & 0x1F
    ft = (lo >> 16) & 0x1F
    reads = {}
    def add(r, m):
        if r != 0 and m != 0:
            reads[r] = reads.get(r, 0) | m
    if top == 0x00:  # LQ
        return reads, ft, dest
    if top == 0x01:  # SQ
        add(fs, dest)
        return reads, 0, 0
    if top == 0x40:
        lop = lo & 0x3F
        if lop >= 0x3C:
            f2 = (lo & 3) | ((lo >> 4) & 0x7C)
            if f2 in (0x30, 0x31):  # MOVE/MR32
                add(fs, 0xF if f2 == 0x31 else dest)
                return reads, ft, dest
            if f2 in (0x34, 0x36):  # LQI/LQD
                return reads, ft, dest
            if f2 in (0x35, 0x37):  # SQI/SQD
                add(fs, dest)
                return reads, 0, 0
            if f2 in (0x38, 0x3A):  # DIV/RSQRT
                add(fs, 8 >> ((lo >> 21) & 3))
                add(ft, 8 >> ((lo >> 23) & 3))
                return reads, 0, 0
            if f2 == 0x39:  # SQRT
                add(ft, 8 >> ((lo >> 23) & 3))
                return reads, 0, 0
            if f2 == 0x3C:  # MTIR
                add(fs, 8 >> ((lo >> 21) & 3))
                return reads, 0, 0
            if f2 in (0x3D, 0x64):  # MFIR/MFP
                return reads, ft, dest
            if 0x70 <= f2 <= 0x7A:  # EFU
                add(fs, 8 >> ((lo >> 21) & 3))
                return reads, 0, 0
    return reads, 0, 0

def lower_vi_write(lo: int, i_bit: bool) -> int:
    """Returns VI register written by instructions with delaysNextBranchRead=true (matching ps2_vu1_core.cpp)."""
    if i_bit or lo == 0x8000033C or lo == 0:
        return 0
    top = (lo >> 25) & 0x7F
    vis = (lo >> 11) & 0x1F
    vit = (lo >> 16) & 0x1F
    vid = (lo >> 6) & 0x1F
    if top in (0x08, 0x09):  # IADDIU, ISUBIU (NOT ILW, NOT FMAND!)
        return vit & 0xF
    if top == 0x40:
        lop = lo & 0x3F
        if lop in (0x30, 0x31, 0x34, 0x35):  # IADD, ISUB, IAND, IOR
            return vid & 0xF
        if lop == 0x32:  # IADDI
            return vit & 0xF
        if lop >= 0x3C:
            f2 = (lo & 3) | ((lo >> 4) & 0x7C)
            if f2 in (0x34, 0x36):  # LQI, LQD
                return vis & 0xF
            if f2 in (0x35, 0x37):  # SQI, SQD
                return vit & 0xF
            if f2 == 0x3C:  # MTIR (NOT XTOP/XITOP!)
                return vit & 0xF
    return 0

PRODUCT_SUM = re.compile(r"(normFast\(acc\[\d\]\)) ([+-]) (normFast\(.+?\)) \* (normFast\(.+\))$")


def emit_upper(hi: int, lines: list, need_mac: bool) -> bool:
    """Emits C++ for upper instruction. Returns True if opcode supported."""
    op = hi & 0x3F
    if op == 0x3F and ((hi >> 6) & 0x1F) == 0x0B:
        return True  # NOP
    dest = dest_mask(hi)
    lanes = lanes_from_dest(dest)
    fs = (hi >> 11) & 0x1F
    ft = (hi >> 16) & 0x1F
    fd = (hi >> 6) & 0x1F

    def emit_fmac(target_expr: str, expr_fn, is_acc=False):
        if not lanes:
            return
        lines.append("    {")
        for c in lanes:
            lines.append(f"      float r{c} = {expr_fn(c)};")
        if need_mac:
            lines.append("      uint32_t mac = 0u, sticky = 0u;")
            for c in lanes:
                bit = 8 >> c
                parts = PRODUCT_SUM.match(expr_fn(c))
                if parts:
                    acc, sign, left, right = parts.groups()
                    lines.append(f"      {{ const double product = double({left}) * double({right});")
                    lines.append(f"        r{c} = normMacExact(r{c}, double({acc}) {sign} product, {bit}u, mac); sticky |= exactFlags(product); }}")
                else:
                    lines.append(f"      r{c} = normMac(r{c}, {bit}u, mac);")
            lines.append("      pushMac(mac, sticky, cyc + 4u);")
        if is_acc:
            for c in lanes:
                lines.append(f"      acc[{c}] = r{c};")
        elif fd != 0:
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
        lines.append("    }")

    # Standard FMAC ops
    if 0x00 <= op <= 0x03:  # ADDbc
        bc = op & 3
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(vf[{ft}][{bc}])")
        return True
    if 0x04 <= op <= 0x07:  # SUBbc
        bc = op & 3
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(vf[{ft}][{bc}])")
        return True
    if 0x08 <= op <= 0x0B:  # MADDbc
        bc = op & 3
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{bc}])")
        return True
    if 0x0C <= op <= 0x0F:  # MSUBbc
        bc = op & 3
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{bc}])")
        return True
    if 0x10 <= op <= 0x13:  # MAXbc
        bc = op & 3
        if fd != 0 and lanes:
            lines.append("    {")
            lines.append(f"      float bcv = vf[{ft}][{bc}];")
            for c in lanes:
                lines.append(f"      float r{c} = vuMinMax(vf[{fs}][{c}], bcv, true);")
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
            lines.append("    }")
        return True
    if 0x14 <= op <= 0x17:  # MINIbc
        bc = op & 3
        if fd != 0 and lanes:
            lines.append("    {")
            lines.append(f"      float bcv = vf[{ft}][{bc}];")
            for c in lanes:
                lines.append(f"      float r{c} = vuMinMax(vf[{fs}][{c}], bcv, false);")
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
            lines.append("    }")
        return True
    if 0x18 <= op <= 0x1B:  # MULbc
        bc = op & 3
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{bc}])")
        return True
    if op == 0x1C:  # MULq
        lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(q)")
        return True
    if op == 0x1D:  # MAXi
        if fd != 0 and lanes:
            lines.append("    {")
            for c in lanes:
                lines.append(f"      float r{c} = vuMinMax(vf[{fs}][{c}], ireg, true);")
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
            lines.append("    }")
        return True
    if op == 0x1E:  # MULi
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(ireg)")
        return True
    if op == 0x1F:  # MINIi
        if fd != 0 and lanes:
            lines.append("    {")
            for c in lanes:
                lines.append(f"      float r{c} = vuMinMax(vf[{fs}][{c}], ireg, false);")
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
            lines.append("    }")
        return True
    if op == 0x20:  # ADDq
        lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(q)")
        return True
    if op == 0x21:  # MADDq
        lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(q)")
        return True
    if op == 0x22:  # ADDi
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(ireg)")
        return True
    if op == 0x23:  # MADDi
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(ireg)")
        return True
    if op == 0x24:  # SUBq
        lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(q)")
        return True
    if op == 0x25:  # MSUBq
        lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(q)")
        return True
    if op == 0x26:  # SUBi
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(ireg)")
        return True
    if op == 0x27:  # MSUBi
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(ireg)")
        return True
    if op == 0x28:  # ADD
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(vf[{ft}][{c}])")
        return True
    if op == 0x29:  # MADD
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{c}])")
        return True
    if op == 0x2A:  # MUL
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{c}])")
        return True
    if op == 0x2B:  # MAX
        if fd != 0 and lanes:
            lines.append("    {")
            for c in lanes:
                lines.append(f"      float r{c} = vuMinMax(vf[{fs}][{c}], vf[{ft}][{c}], true);")
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
            lines.append("    }")
        return True
    if op == 0x2C:  # SUB
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(vf[{ft}][{c}])")
        return True
    if op == 0x2D:  # MSUB
        emit_fmac(f"vf[{fd}]", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{c}])")
        return True
    if op == 0x2E:  # OPMSUB
        exprs = {
            0: f"normFast(acc[0]) - normFast(vf[{fs}][1]) * normFast(vf[{ft}][2])",
            1: f"normFast(acc[1]) - normFast(vf[{fs}][2]) * normFast(vf[{ft}][0])",
            2: f"normFast(acc[2]) - normFast(vf[{fs}][0]) * normFast(vf[{ft}][1])",
            3: "0.0f",
        }
        emit_fmac(f"vf[{fd}]", lambda c: exprs[c])
        return True
    if op == 0x2F:  # MINI
        if fd != 0 and lanes:
            lines.append("    {")
            for c in lanes:
                lines.append(f"      float r{c} = vuMinMax(vf[{fs}][{c}], vf[{ft}][{c}], false);")
            for c in lanes:
                lines.append(f"      vf[{fd}][{c}] = r{c};")
            lines.append("    }")
        return True

    if op >= 0x3C:
        sp = (hi & 3) | ((hi >> 4) & 0x7C)
        if 0x00 <= sp <= 0x03:  # ADDAbc
            bc = sp & 3
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(vf[{ft}][{bc}])", is_acc=True)
            return True
        if 0x04 <= sp <= 0x07:  # SUBAbc
            bc = sp & 3
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(vf[{ft}][{bc}])", is_acc=True)
            return True
        if 0x08 <= sp <= 0x0B:  # MADDAbc
            bc = sp & 3
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{bc}])", is_acc=True)
            return True
        if 0x0C <= sp <= 0x0F:  # MSUBAbc
            bc = sp & 3
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{bc}])", is_acc=True)
            return True
        if 0x10 <= sp <= 0x13:  # ITOF0/4/12/15
            scales = {0x10: "1.0f", 0x11: "(1.0f/16.0f)", 0x12: "(1.0f/4096.0f)", 0x13: "(1.0f/32768.0f)"}
            if ft != 0 and lanes:
                lines.append("    {")
                for c in lanes:
                    lines.append(f"      int32_t iv{c}; std::memcpy(&iv{c}, &vf[{fs}][{c}], 4);")
                for c in lanes:
                    lines.append(f"      vf[{ft}][{c}] = static_cast<float>(iv{c}) * {scales[sp]};")
                lines.append("    }")
            return True
        if 0x14 <= sp <= 0x17:  # FTOI0/4/12/15
            scales = {0x14: "1.0f", 0x15: "16.0f", 0x16: "4096.0f", 0x17: "32768.0f"}
            if ft != 0 and lanes:
                lines.append("    {")
                for c in lanes:
                    lines.append(f"      int32_t iv{c} = vuFloatToInt(normFast(vf[{fs}][{c}]), {scales[sp]});")
                for c in lanes:
                    lines.append(f"      std::memcpy(&vf[{ft}][{c}], &iv{c}, 4);")
                lines.append("    }")
            return True
        if 0x18 <= sp <= 0x1B:  # MULAbc
            bc = sp & 3
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{bc}])", is_acc=True)
            return True
        if sp == 0x1C:  # MULAq
            lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(q)", is_acc=True)
            return True
        if sp == 0x1D:  # ABS
            if ft != 0 and lanes:
                lines.append("    {")
                for c in lanes:
                    lines.append(f"      float r{c} = std::fabs(normFast(vf[{fs}][{c}]));")
                for c in lanes:
                    lines.append(f"      vf[{ft}][{c}] = r{c};")
                lines.append("    }")
            return True
        if sp == 0x1E:  # MULAi
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(ireg)", is_acc=True)
            return True
        if sp == 0x20:  # ADDAq
            lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(q)", is_acc=True)
            return True
        if sp == 0x21:  # MADDAq
            lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(q)", is_acc=True)
            return True
        if sp == 0x22:  # ADDAi
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(ireg)", is_acc=True)
            return True
        if sp == 0x23:  # MADDAi
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(ireg)", is_acc=True)
            return True
        if sp == 0x24:  # SUBAq
            lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(q)", is_acc=True)
            return True
        if sp == 0x25:  # MSUBAq
            lines.append("    if (qPending && cyc >= qReady) { q = qVal; qPending = false; }")
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(q)", is_acc=True)
            return True
        if sp == 0x26:  # SUBAi
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(ireg)", is_acc=True)
            return True
        if sp == 0x27:  # MSUBAi
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(ireg)", is_acc=True)
            return True
        if sp == 0x28:  # ADDA
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) + normFast(vf[{ft}][{c}])", is_acc=True)
            return True
        if sp == 0x29:  # MADDA
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) + normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{c}])", is_acc=True)
            return True
        if sp == 0x2A:  # MULA
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{c}])", is_acc=True)
            return True
        if sp == 0x2C:  # SUBA
            emit_fmac("acc", lambda c: f"normFast(vf[{fs}][{c}]) - normFast(vf[{ft}][{c}])", is_acc=True)
            return True
        if sp == 0x2D:  # MSUBA
            emit_fmac("acc", lambda c: f"normFast(acc[{c}]) - normFast(vf[{fs}][{c}]) * normFast(vf[{ft}][{c}])", is_acc=True)
            return True
        if sp == 0x2E:  # OPMULA
            exprs = {
                0: f"normFast(vf[{fs}][1]) * normFast(vf[{ft}][2])",
                1: f"normFast(vf[{fs}][2]) * normFast(vf[{ft}][0])",
                2: f"normFast(vf[{fs}][0]) * normFast(vf[{ft}][1])",
                3: "0.0f",
            }
            emit_fmac("acc", lambda c: exprs[c], is_acc=True)
            return True
        if sp in (0x2F, 0x30):  # NOP
            return True
    return False

def emit_lower(pc: int, lo: int, lines: list, pc_mask: int = 0x3FF8) -> bool:
    if lo == 0x8000033C or lo == 0:
        return True
    top = (lo >> 25) & 0x7F
    dest = dest_mask(lo)
    lanes = lanes_from_dest(dest)
    fs = (lo >> 11) & 0x1F
    ft = (lo >> 16) & 0x1F
    vis = fs & 0xF
    vit = ft & 0xF
    vid = ((lo >> 6) & 0x1F) & 0xF
    im11 = imm11(lo)

    if top == 0x00:  # LQ
        if ft != 0 and lanes:
            lines.append(f"    {{ uint32_t a = ((uint32_t)(int32_t)(vi[{vis}] + ({im11})) * 16u) & dataMask;")
            if dest == 0xF:
                lines.append(f"      std::memcpy(vf[{ft}], vuData + a, 16u); }}")
            else:
                lines.append(f"      float t[4]; std::memcpy(t, vuData + a, 16u);")
                for c in lanes:
                    lines.append(f"      vf[{ft}][{c}] = t[{c}];")
                lines.append("    }")
        return True
    if top == 0x01:  # SQ
        if lanes:
            lines.append(f"    {{ uint32_t a = ((uint32_t)(int32_t)(vi[{vit}] + ({im11})) * 16u) & dataMask;")
            if dest == 0xF:
                lines.append(f"      std::memcpy(vuData + a, vf[{fs}], 16u); }}")
            else:
                for c in lanes:
                    lines.append(f"      std::memcpy(vuData + a + {c*4}u, &vf[{fs}][{c}], 4u);")
                lines.append("    }")
        return True
    if top == 0x04:  # ILW
        comp = 0 if (dest & 8) else (1 if (dest & 4) else (2 if (dest & 2) else 3))
        if vit != 0:
            lines.append(f"    {{ uint32_t a = ((uint32_t)(int32_t)(vi[{vis}] + ({im11})) * 16u) & dataMask;")
            lines.append(f"      uint32_t v; std::memcpy(&v, vuData + a + {comp*4}u, 4u); vi[{vit}] = (int32_t)(int16_t)(v & 0xFFFFu); }}")
        return True
    if top == 0x05:  # ISW
        lines.append(f"    {{ uint32_t a = ((uint32_t)(int32_t)(vi[{vis}] + ({im11})) * 16u) & dataMask;")
        lines.append(f"      uint32_t v = (uint32_t)(uint16_t)(vi[{vit}] & 0xFFFF);")
        for c in lanes:
            lines.append(f"      std::memcpy(vuData + a + {c*4}u, &v, 4u);")
        lines.append("    }")
        return True
    if top == 0x08:  # IADDIU
        imm15 = ((lo >> 10) & 0x7800) | (lo & 0x7FF)
        if vit != 0:
            lines.append(f"    vi[{vit}] = (int32_t)(int16_t)((vi[{vis}] + {imm15}) & 0xFFFF);")
        return True
    if top == 0x09:  # ISUBIU
        imm15 = ((lo >> 10) & 0x7800) | (lo & 0x7FF)
        if vit != 0:
            lines.append(f"    vi[{vit}] = (int32_t)(int16_t)((vi[{vis}] - {imm15}) & 0xFFFF);")
        return True
    if top == 0x15:  # FSSET
        imm12 = (((lo >> 21) & 1) << 11) | (lo & 0x7FF)
        lines.append(f"    pushFsset(0x{imm12 & 0xFC0:03X}u, cyc + 4u);")
        return True
    if top == 0x16:  # FSAND
        imm12 = (((lo >> 21) & 1) << 11) | (lo & 0x7FF)
        lines.append("    commitMac(cyc);")
        if vit != 0:
            lines.append(f"    vi[{vit}] = (int32_t)((statusReg & 0xFFFu) & 0x{imm12:03X}u);")
        return True
    if top == 0x1A:  # FMAND
        lines.append("    commitMac(cyc);")
        if vit != 0:
            lines.append(f"    vi[{vit}] = (int32_t)(int16_t)(macReg & (uint32_t)(uint16_t)vi[{vis}]);")
        return True
    if top == 0x20:  # B
        tgt = (pc + 8 + im11 * 8) & pc_mask
        lines.append(f"    branchPending = true; branchDelay = 1; branchTarget = 0x{tgt:04X}u;")
        return True
    if top == 0x21:  # BAL
        tgt = (pc + 8 + im11 * 8) & pc_mask
        ret_addr = ((pc + 16) // 8) & 0xFFFF
        if vit != 0:
            lines.append(f"    vi[{vit}] = {ret_addr};")
        lines.append(f"    branchPending = true; branchDelay = 1; branchTarget = 0x{tgt:04X}u;")
        return True
    if top == 0x24:  # JR
        lines.append(f"    branchPending = true; branchDelay = 1; branchTarget = ((uint32_t)(uint16_t)readBranchVi({vis}) * 8u) & 0x{pc_mask:04X}u;")
        return True
    if top == 0x28:  # IBEQ
        tgt = (pc + 8 + im11 * 8) & pc_mask
        lines.append(f"    if ((int16_t)readBranchVi({vis}) == (int16_t)readBranchVi({vit})) {{ branchPending = true; branchDelay = 1; branchTarget = 0x{tgt:04X}u; }}")
        return True
    if top == 0x29:  # IBNE
        tgt = (pc + 8 + im11 * 8) & pc_mask
        lines.append(f"    if ((int16_t)readBranchVi({vis}) != (int16_t)readBranchVi({vit})) {{ branchPending = true; branchDelay = 1; branchTarget = 0x{tgt:04X}u; }}")
        return True
    if top == 0x2C:  # IBLTZ
        tgt = (pc + 8 + im11 * 8) & pc_mask
        lines.append(f"    if ((int16_t)readBranchVi({vis}) < 0) {{ branchPending = true; branchDelay = 1; branchTarget = 0x{tgt:04X}u; }}")
        return True
    if top == 0x2F:  # IBGEZ
        tgt = (pc + 8 + im11 * 8) & pc_mask
        lines.append(f"    if ((int16_t)readBranchVi({vis}) >= 0) {{ branchPending = true; branchDelay = 1; branchTarget = 0x{tgt:04X}u; }}")
        return True
    if top == 0x40:
        lop = lo & 0x3F
        if lop == 0x30:  # IADD
            if vid != 0:
                lines.append(f"    vi[{vid}] = (int32_t)(int16_t)((vi[{vis}] + vi[{vit}]) & 0xFFFF);")
            return True
        if lop == 0x31:  # ISUB
            if vid != 0:
                lines.append(f"    vi[{vid}] = (int32_t)(int16_t)((vi[{vis}] - vi[{vit}]) & 0xFFFF);")
            return True
        if lop == 0x34:  # IAND
            if vid != 0:
                lines.append(f"    vi[{vid}] = vi[{vis}] & vi[{vit}];")
            return True
        if lop == 0x35:  # IOR
            if vid != 0:
                lines.append(f"    vi[{vid}] = vi[{vis}] | vi[{vit}];")
            return True
        if lop >= 0x3C:
            f2 = (lo & 3) | ((lo >> 4) & 0x7C)
            if f2 == 0x30:  # MOVE
                if ft != 0 and lanes:
                    lines.append("    {")
                    for c in lanes:
                        lines.append(f"      float t{c} = vf[{fs}][{c}];")
                    for c in lanes:
                        lines.append(f"      vf[{ft}][{c}] = t{c};")
                    lines.append("    }")
                return True
            if f2 == 0x31:  # MR32
                if ft != 0 and lanes:
                    lines.append(f"    {{ float t[4] = {{vf[{fs}][1], vf[{fs}][2], vf[{fs}][3], vf[{fs}][0]}};\n")
                    for c in lanes:
                        lines.append(f"      vf[{ft}][{c}] = t[{c}];")
                    lines.append("    }")
                return True
            if f2 == 0x34:  # LQI
                lines.append(f"    {{ uint32_t a = ((uint32_t)(uint16_t)vi[{vis}] * 16u) & dataMask;")
                if ft != 0 and lanes:
                    if dest == 0xF:
                        lines.append(f"      std::memcpy(vf[{ft}], vuData + a, 16u);")
                    else:
                        lines.append(f"      float t[4]; std::memcpy(t, vuData + a, 16u);")
                        for c in lanes:
                            lines.append(f"      vf[{ft}][{c}] = t[{c}];")
                if vis != 0:
                    lines.append(f"      vi[{vis}] = (int32_t)(int16_t)(vi[{vis}] + 1);")
                lines.append("    }")
                return True
            if f2 == 0x35:  # SQI
                lines.append(f"    {{ uint32_t a = ((uint32_t)(uint16_t)vi[{vit}] * 16u) & dataMask;")
                if lanes:
                    if dest == 0xF:
                        lines.append(f"      std::memcpy(vuData + a, vf[{fs}], 16u);")
                    else:
                        for c in lanes:
                            lines.append(f"      std::memcpy(vuData + a + {c*4}u, &vf[{fs}][{c}], 4u);")
                if vit != 0:
                    lines.append(f"      vi[{vit}] = (int32_t)(int16_t)(vi[{vit}] + 1);")
                lines.append("    }")
                return True
            if f2 == 0x38:  # DIV
                fsf = (lo >> 21) & 3
                ftf = (lo >> 23) & 3
                lines.append("    if (qPending) { if (cyc < qReady) cyc = qReady; q = qVal; qPending = false; }")
                lines.append(f"    {{ float num = normFast(vf[{fs}][{fsf}]), den = normFast(vf[{ft}][{ftf}]);")
                lines.append("      qVal = (den == 0.0f) ? ((std::signbit(num) != std::signbit(den)) ? -3.402823466e+38f : 3.402823466e+38f) : normFast(num / den);")
                lines.append("      qReady = cyc + 7u; qPending = true; }")
                return True
            if f2 == 0x3B:  # WAITQ
                lines.append("    if (qPending) { if (cyc < qReady) cyc = qReady; q = qVal; qPending = false; }")
                return True
            if f2 == 0x3D:  # MFIR
                if ft != 0 and lanes:
                    lines.append(f"    {{ int32_t v = (int32_t)(int16_t)(vi[{vis}] & 0xFFFF); float f; std::memcpy(&f, &v, 4);")
                    for c in lanes:
                        lines.append(f"      vf[{ft}][{c}] = f;")
                    lines.append("    }")
                return True
            if f2 == 0x64:  # MFP
                lines.append("    if (pPending && cyc >= pReady) { p = pVal; pPending = false; }")
                if ft != 0 and lanes:
                    for c in lanes:
                        lines.append(f"    vf[{ft}][{c}] = p;")
                return True
            if f2 == 0x68:  # XTOP
                if vit != 0:
                    lines.append(f"    vi[{vit}] = (int32_t)(st.top & 0x3FFu);")
                return True
            if f2 == 0x69:  # XITOP
                if vit != 0:
                    lines.append(f"    vi[{vit}] = (int32_t)(st.itop & 0x3FFu);")
                return True
            if f2 == 0x6C:  # XGKICK
                lines.append(f"    flushXgkick(); xgkickPending = true; xgkickAddr = (uint32_t)(uint16_t)vi[{vis}];")
                return True
            if f2 == 0x79:  # ESIN
                comp = (lo >> 21) & 3
                lines.append("    if (pPending) { if (cyc < pReady) cyc = pReady; p = pVal; pPending = false; }")
                lines.append(f"    pVal = vuEsin(normFast(vf[{fs}][{comp}])); pReady = cyc + 29u; pPending = true;")
                return True
            if f2 == 0x7B:  # WAITP
                lines.append("    if (pPending) { if (cyc < pReady) cyc = pReady; p = pVal; pPending = false; }")
                return True
    return False

def lower_top(lo: int, hi: int) -> int:
    return -1 if hi & 0x80000000 else (lo >> 25) & 0x7F


def vi_bits(*regs) -> set[int]:
    return {r & 0xF for r in regs} - {0}


def lower_vi_reads(lo: int, hi: int) -> set[int]:
    top = lower_top(lo, hi)
    vis, vit = (lo >> 11) & 0x1F, (lo >> 16) & 0x1F
    if lo in (0, 0x8000033C):
        return set()
    if top in (0x00, 0x04, 0x08, 0x09, 0x18, 0x1A, 0x1B, 0x24, 0x25, 0x2C, 0x2D, 0x2E, 0x2F):
        return vi_bits(vis)
    if top == 0x01:
        return vi_bits(vit)
    if top in (0x05, 0x28, 0x29):
        return vi_bits(vis, vit)
    if top != 0x40:
        return set()
    op = lo & 0x3F
    if op in (0x30, 0x31, 0x34, 0x35):
        return vi_bits(vis, vit)
    if op == 0x32:
        return vi_bits(vis)
    special = (lo & 3) | ((lo >> 4) & 0x7C)
    if special in (0x34, 0x36, 0x3D, 0x3E, 0x6C):
        return vi_bits(vis)
    if special in (0x35, 0x37):
        return vi_bits(vit)
    if special == 0x3F:
        return vi_bits(vis, vit)
    return set()


def slow_vi_write(lo: int, hi: int) -> int:
    top = lower_top(lo, hi)
    if top == 0x04 or (top == 0x40 and lo & 0x3F >= 0x3C and ((lo & 3) | ((lo >> 4) & 0x7C)) == 0x3E):
        return (lo >> 16) & 0xF
    return 0


def writes_mac(hi: int) -> bool:
    op = hi & 0x3F
    if op <= 0x2F:
        return not (0x10 <= op <= 0x17 or op in (0x1D, 0x1F, 0x2B, 0x2F))
    special = (hi & 3) | ((hi >> 4) & 0x7C)
    return not (0x10 <= special <= 0x17 or special in (0x1D, 0x1F, 0x2F, 0x30))


def jr_targets(pairs, reach, reg: int, mask: int, entry_vi) -> set[int]:
    def links(indices):
        return {((i + 2) * 8) & mask for i in indices
                if lower_top(*pairs[i]) in (0x21, 0x25) and (pairs[i][0] >> 16) & 0xF == reg}
    constants = {((((lo >> 10) & 0x7800) | (lo & 0x7FF)) * 8) & mask
                 for lo, hi in (pairs[i] for i in reach)
                 if lower_top(lo, hi) == 0x08 and (lo >> 11) & 0xF == 0 and (lo >> 16) & 0xF == reg}
    return links(reach) | constants or {(vi[reg] * 8) & mask for vi in entry_vi} or links(range(len(pairs)))


def control_flow(data: bytes, roots, entry_vi=()) -> dict[int, set[int]]:
    mask = len(data) - 8
    pairs = [struct.unpack_from("<II", data, i) for i in range(0, len(data), 8)]
    graph = {}
    jr_slots = {}
    visited = set()
    work = [(root, None, None, False) for root in roots]
    while True:
        while work:
            state = work.pop()
            if state in visited:
                continue
            visited.add(state)
            pc, pending, jr_reg, ends = state
            lo, hi = pairs[pc // 8]
            out = graph.setdefault(pc // 8, set())
            if ends or (lo == 0 and hi == 0):
                continue
            ebit = bool(hi & 0x40000000)
            following = (pc + 8) & mask
            if pending is not None:
                out.add(pending // 8)
                work.append((pending, None, None, ebit))
                continue
            if jr_reg is not None:
                jr_slots.setdefault(jr_reg, set()).add((pc // 8, ebit))
                continue
            out.add(following // 8)
            top = lower_top(lo, hi)
            target = (pc + 8 + imm11(lo) * 8) & mask
            if top in (0x24, 0x25):
                work.append((following, None, (lo >> 11) & 0xF, ebit))
            elif top in (0x20, 0x21):
                work.append((following, target, None, ebit))
            else:
                if top in (0x28, 0x29, 0x2C, 0x2D, 0x2E, 0x2F):
                    work.append((following, target, None, ebit))
                work.append((following, None, None, ebit))
        for reg, slots in jr_slots.items():
            for target in jr_targets(pairs, graph, reg, mask, entry_vi):
                for slot, ebit in slots:
                    if target // 8 not in graph[slot]:
                        graph[slot].add(target // 8)
                        work.append((target, None, None, ebit))
        if not work:
            return graph


ACC_LANES = 128


def raw_after(lo: int, hi: int, raw: int) -> int:
    def lane_bits(reg, lanes):
        return sum(1 << (reg * 4 + c) for c in lanes)
    i_bit = bool(hi & 0x80000000)
    before = raw
    _, l_write, l_mask = lower_vf_lanes(lo, i_bit)
    if l_write:
        raw |= lane_bits(l_write, lanes_from_dest(l_mask))
        if lower_top(lo, hi) == 0x40:
            special = (lo & 3) | ((lo >> 4) & 0x7C)
            fs = (lo >> 11) & 0x1F
            if special in (0x30, 0x31):
                for c in lanes_from_dest(l_mask):
                    source = c if special == 0x30 else (c + 1) & 3
                    if not before >> (fs * 4 + source) & 1:
                        raw &= ~(1 << (l_write * 4 + c))
            elif special == 0x64:
                raw &= ~lane_bits(l_write, lanes_from_dest(l_mask))
    op = hi & 0x3F
    special = (hi & 3) | ((hi >> 4) & 0x7C) if op >= 0x3C else -1
    lanes = lanes_from_dest(dest_mask(hi))
    write = upper_write_reg(hi)
    if write:
        if writes_mac(hi) or 0x10 <= special <= 0x13 or special == 0x1D:
            raw &= ~lane_bits(write, lanes)
        else:
            raw |= lane_bits(write, lanes)
    elif special >= 0 and writes_mac(hi):
        raw &= ~sum(1 << (ACC_LANES + c) for c in lanes)
    return raw & ~0xF


def raw_operands(pairs, graph, roots) -> dict[int, int]:
    everything = ((1 << (ACC_LANES + 4)) - 1) & ~0xF
    state = {root // 8: everything for root in roots}
    work = list(state)
    while work:
        i = work.pop()
        after = raw_after(*pairs[i], state[i])
        for j in graph[i]:
            merged = state.get(j, 0) | after
            if j not in state or merged != state[j]:
                state[j] = merged
                work.append(j)
    return state


OPERAND = re.compile(r"normFast\((vf|acc)\[(\d+)\](?:\[(\d)\])?\)")


def clamp_operands(lines: list, start: int, raw: int) -> None:
    def replace(match):
        kind, a, b = match.groups()
        bit = ACC_LANES + int(a) if kind == "acc" else int(a) * 4 + int(b)
        return match.group(0).replace("normFast", "clampRaw") if raw >> bit & 1 else match.group(0)
    for i in range(start, len(lines)):
        lines[i] = OPERAND.sub(replace, lines[i])


def mac_producers(pairs, graph) -> set[int]:
    status = any(lower_top(*pairs[i]) in (0x14, 0x16, 0x17) for i in graph)
    if status:
        return {i for i in graph if writes_mac(pairs[i][1])}
    previous = {}
    for i, following in graph.items():
        for j in following:
            previous.setdefault(j, set()).add(i)
    needed = set()
    visited = set()
    work = [(i, 0) for i in graph if lower_top(*pairs[i]) in (0x18, 0x1A, 0x1B)]
    while work:
        i, distance = work.pop()
        if (i, distance) in visited:
            continue
        visited.add((i, distance))
        for j in previous.get(i, ()):
            d = min(distance + 1, 4)
            if writes_mac(pairs[j][1]):
                needed.add(j)
                if d == 4:
                    continue
            work.append((j, d))
    return needed


def gen_program(name: str, h64: int, data: bytes, entry: int | None = None, entry_vi=()) -> str:
    pc_mask = len(data) - 8
    pairs = [struct.unpack_from("<II", data, i) for i in range(0, len(data), 8)]
    if entry is None:
        graph = control_flow(data, [i * 8 for i, pair in enumerate(pairs) if pair != (0, 0)])
    else:
        graph = control_flow(data, [entry], entry_vi)
        pairs = [pair if i in graph else (0, 0) for i, pair in enumerate(pairs)]
    if entry is not None and any(pairs[i] == (0, 0) for i in graph):
        raise RuntimeError("Reachable pair is all zeros")

    # Pre-check which pairs have non-zero instructions
    valid_pcs = [i * 8 for i, (lo, hi) in enumerate(pairs) if (lo != 0 or hi != 0)]
    valid_pc_set = set(valid_pcs)
    branch_targets = set()
    entry_labels = {0}
    has_branch = [False] * len(pairs)
    direct_branch_tgt = [None] * len(pairs)
    has_ebit = [False] * len(pairs)
    has_jr = False
    jr_extra_targets = set()
    for i, (lo, hi) in enumerate(pairs):
        if lo == 0 and hi == 0:
            if i + 1 < len(pairs) and (pairs[i + 1][0] or pairs[i + 1][1]):
                entry_labels.add((i + 1) * 8)
            continue
        if hi & 0x40000000:
            has_ebit[i] = True
            if i + 2 < len(pairs) and (pairs[i + 2][0] or pairs[i + 2][1]):
                entry_labels.add((i + 2) * 8)
        if (hi & 0x80000000) == 0:
            top = (lo >> 25) & 0x7F
            if top in (0x20, 0x21, 0x28, 0x29, 0x2C, 0x2D, 0x2E, 0x2F):
                has_branch[i] = True
                tgt = (i * 8 + 8 + imm11(lo) * 8) & pc_mask
                if tgt in valid_pc_set:
                    branch_targets.add(tgt)
                    direct_branch_tgt[i] = tgt
                if i + 2 < len(pairs) and (pairs[i + 2][0] or pairs[i + 2][1]):
                    jr_extra_targets.add((i + 2) * 8)
            elif top in (0x24, 0x25):
                has_branch[i] = True
                has_jr = True
                if i + 2 < len(pairs) and (pairs[i + 2][0] or pairs[i + 2][1]):
                    jr_extra_targets.add((i + 2) * 8)
            elif top == 0x08:  # IADDIU viT, vi0, imm15 -> potential jump target address
                vis = (lo >> 11) & 0xF
                if vis == 0:
                    imm15 = ((lo >> 10) & 0x7800) | (lo & 0x7FF)
                    tgt = (imm15 * 8) & pc_mask
                    if tgt in valid_pc_set:
                        jr_extra_targets.add(tgt)
    if entry is not None:
        entry_labels = {entry}
        jr_extra_targets = {j * 8 for i in graph for j in graph[i]
                            if i > 0 and lower_top(*pairs[i - 1]) in (0x24, 0x25)}
    if has_jr:
        branch_targets |= (entry_labels | jr_extra_targets) & valid_pc_set
    if len(data) <= 4096:
        entry_labels |= valid_pc_set
    all_labels = (entry_labels | branch_targets) & valid_pc_set
    all_labels_sorted = sorted(all_labels)
    branch_targets_sorted = sorted(branch_targets)

    producers = mac_producers(pairs, graph)
    raw = raw_operands(pairs, graph, [entry] if entry is not None else [i * 8 for i in graph])
    pair_needs_mac = [i in producers for i in range(len(pairs))]
    is_vi_branch = [lower_top(*pair) in (0x24, 0x25, 0x28, 0x29, 0x2C, 0x2D, 0x2E, 0x2F) for pair in pairs]
    block_start = [0] * len(pairs)
    for i in range(len(pairs)):
        block_start[i] = i if i == 0 or i * 8 in all_labels or pairs[i - 1] == (0, 0) else block_start[i - 1]
    # Only save viBakReg on pairs that can immediately precede an integer branch (next pair or branch delay slot).
    pair_needs_vi_bak = [False] * len(pairs)
    for i in range(len(pairs)):
        if (i + 1 < len(pairs) and is_vi_branch[i + 1]) or (i > 0 and has_branch[i - 1]):
            pair_needs_vi_bak[i] = True
    has_fmand = any(lower_top(*pair) in (0x14, 0x15, 0x16, 0x17, 0x18, 0x1A, 0x1B) for pair in pairs)
    HOT_O2_HASHES = {0xCAF5A9A4CBD538BA, 0x03CB84BF2160F87A}
    opt_attr = '"O2", "no-gcse", "no-tree-pre"' if entry is not None or h64 in HOT_O2_HASHES else '"O1"'

    out = []
    out.append(f"__attribute__((optimize({opt_attr}))) static bool run_{name}(VU1State &st, uint8_t * __restrict vuData, uint32_t dataSize, GS &gs, PS2Memory *memory, uint64_t *outGifHash, uint64_t *outGifBytes, bool replaySink) {{")
    out.append(f"  uint32_t pc = st.pc & 0x{pc_mask:04X}u;")
    out.append("  switch (pc) {")
    for pc in (all_labels_sorted if entry is None else [entry]):
        out.append(f"  case 0x{pc:04X}u: break;")
    out.append("  default: return false;")
    out.append("  }")
    out.append("  const uint32_t dataMask = dataSize - 1u;")
    out.append("  float (* __restrict vf)[4] = st.vf;")
    out.append("  float * __restrict acc = st.acc;")
    out.append("  int32_t * __restrict vi = st.vi;")
    out.append("  float q = st.q, p = st.p, ireg = st.i;")
    out.append("  uint32_t macReg = st.mac;")
    out.append("  uint32_t statusReg = st.status;")
    out.append("  uint32_t cyc = 0u;")
    out.append("  uint32_t vfReady[32][4]{};")
    out.append("  uint32_t viReady[16]{};")
    out.append("  bool qPending = false; float qVal = 0.0f; uint32_t qReady = 0u;")
    out.append("  bool pPending = false; float pVal = 0.0f; uint32_t pReady = 0u;")
    if has_fmand:
        out.append("  struct MacSlot { uint32_t mac; uint32_t status; uint32_t ready; uint32_t issue; bool isFsset; bool writesStatus; };")
        out.append("  MacSlot macPipe[8]; uint32_t macHead = 0u; uint32_t macMask = 0u;")
        out.append("  auto commitMac = [&](uint32_t c) noexcept {")
        out.append("    if (!macMask) return;")
        out.append("    for (uint32_t k = 0; k < 8u; ++k) {")
        out.append("      uint32_t idx = (macHead + k) & 7u;")
        out.append("      if ((macMask & (1u << idx)) && macPipe[idx].ready <= c) {")
        out.append("        if (macPipe[idx].isFsset) { statusReg = (statusReg & 0x3Fu) | macPipe[idx].status; }")
        out.append("        else { macReg = macPipe[idx].mac; if (macPipe[idx].writesStatus) { uint32_t s = ((macReg & 0xFu) ? 1u : 0u) | ((macReg & 0xF0u) ? 2u : 0u) | ((macReg & 0xF00u) ? 4u : 0u) | ((macReg & 0xF000u) ? 8u : 0u); statusReg = (statusReg & 0xFC0u) | s | ((s | macPipe[idx].status) << 6); } }")
        out.append("        macMask &= ~(1u << idx);")
        out.append("      }")
        out.append("    }")
        out.append("  };")
        out.append("  auto pushMac = [&](uint32_t m, uint32_t sticky, uint32_t r) noexcept {")
        out.append("    uint32_t idx = macHead & 7u; if (macMask & (1u << idx)) commitMac(cyc); macPipe[idx] = {m, sticky, r, cyc, false, true}; macMask |= (1u << idx); ++macHead;")
        out.append("  };")
        out.append("  auto pushFsset = [&](uint32_t s, uint32_t r) noexcept {")
        out.append("    if (macMask) { for (uint32_t k = 0; k < 8u; ++k) { if ((macMask & (1u << k)) && macPipe[k].issue == cyc) macPipe[k].writesStatus = false; } }")
        out.append("    uint32_t idx = macHead & 7u; if (macMask & (1u << idx)) commitMac(cyc); macPipe[idx] = {0u, s, r, cyc, true, false}; macMask |= (1u << idx); ++macHead;")
        out.append("  };")
    out.append("  bool branchPending = false; int branchDelay = 0; uint32_t branchTarget = 0u;")
    out.append("  bool ebit = false;")
    out.append("  bool xgkickPending = false; uint32_t xgkickAddr = 0u;")
    out.append("  auto flushXgkick = [&]() { if (xgkickPending) { xgkickPending = false; vu1Xgkick(xgkickAddr, vuData, dataSize, gs, memory, outGifHash, outGifBytes, replaySink); } };")
    out.append("  int viBakReg = 0; int32_t viBakVal = 0;")
    out.append("  auto readBranchVi = [&](int r) noexcept -> int32_t { return (r != 0 && r == viBakReg) ? viBakVal : vi[r]; };")
    if entry is not None:
        out.append("  bool handled = true;")
    out.append("  switch (pc) {")
    for pc in all_labels_sorted:
        out.append(f"  case 0x{pc:04X}u: goto L_{pc:04X};")
    out.append("  default: goto done;")
    out.append("  }")
    out.append("branch_dispatch:")
    out.append("  flushXgkick();")
    out.append("  switch (pc) {")
    for pc in branch_targets_sorted:
        out.append(f"  case 0x{pc:04X}u: goto L_{pc:04X};")
    if entry is None:
        out.append("  default: goto done;")
    else:
        out.append("  default: handled = false; goto done;")
    out.append("  }")

    for idx in range(len(pairs)):
        pc = idx * 8
        lo, hi = pairs[idx]
        if lo == 0 and hi == 0:
            continue
        i_bit = (hi & 0x80000000) != 0
        e_bit = (hi & 0x40000000) != 0
        if pc in all_labels:
            out.append(f"L_{pc:04X}:")
        out.append("  {")

        r_lanes = upper_read_lanes(hi)
        l_lanes, l_write, l_wmask = lower_vf_lanes(lo, i_bit)
        reads = dict(r_lanes)
        for r, m in l_lanes.items():
            reads[r] = reads.get(r, 0) | m
        recent = range(max(block_start[idx], idx - 3), idx)
        near_start = idx - block_start[idx] < 3
        recent_vf = {}
        recent_vi = set()
        for j in recent:
            w = upper_write_reg(pairs[j][1])
            if w:
                recent_vf[w] = recent_vf.get(w, 0) | dest_mask(pairs[j][1])
            _, w, m = lower_vf_lanes(pairs[j][0], bool(pairs[j][1] & 0x80000000))
            if w:
                recent_vf[w] = recent_vf.get(w, 0) | m
            recent_vi.add(slow_vi_write(*pairs[j]))
        waits = [f"vfReady[{r}][{c}]" for r in sorted(reads)
                 for c in lanes_from_dest(reads[r] if near_start else reads[r] & recent_vf.get(r, 0))]
        waits += [f"viReady[{r}]" for r in sorted(lower_vi_reads(lo, hi)) if near_start or r in recent_vi]
        for wait in waits:
            out.append(f"    if ({wait} > cyc) {{ cyc = {wait}; viBakReg = 0; }}")

        # Pipeline stalls for lower FDIV (WAITQ/DIV/SQRT/RSQRT) and EFU (WAITP/E*) happen BEFORE upper executes!
        if not i_bit and ((lo >> 25) & 0x7F) == 0x40 and (lo & 0x3F) >= 0x3C:
            f2_pre = (lo & 3) | ((lo >> 4) & 0x7C)
            if f2_pre in (0x38, 0x39, 0x3A, 0x3B):
                out.append("    if (qPending) { if (cyc < qReady) { cyc = qReady; viBakReg = 0; } q = qVal; qPending = false; }")
            elif f2_pre == 0x7B or (0x70 <= f2_pre <= 0x7D):
                out.append("    if (pPending) { if (cyc < pReady) { cyc = pReady; viBakReg = 0; } p = pVal; pPending = false; }")

        u_write = upper_write_reg(hi)
        u_wmask = dest_mask(hi) if u_write != 0 else 0
        shadow_reg = u_write if (u_write != 0 and (u_write in l_lanes or u_write == l_write)) else 0
        vi_w = lower_vi_write(lo, i_bit)
        need_vibak_here = pair_needs_vi_bak[idx]

        if need_vibak_here and vi_w != 0:
            out.append(f"    int32_t oldVi = vi[{vi_w}];")

        need_mac_here = pair_needs_mac[idx]
        body_start = len(out)
        if i_bit:
            if not emit_upper(hi, out, need_mac_here):
                raise RuntimeError(f"Unsupported upper op 0x{hi:08X} at pc=0x{pc:04X}")
            fval = struct.unpack("<f", struct.pack("<I", lo))[0]
            out.append(f"    {{ uint32_t ib = 0x{lo:08X}u; std::memcpy(&ireg, &ib, 4); }}")
        elif shadow_reg != 0:
            out.append(f"    float oldVf[4], upVf[4]; std::memcpy(oldVf, vf[{shadow_reg}], 16);")
            if not emit_upper(hi, out, need_mac_here):
                raise RuntimeError(f"Unsupported upper op 0x{hi:08X} at pc=0x{pc:04X}")
            out.append(f"    std::memcpy(upVf, vf[{shadow_reg}], 16); std::memcpy(vf[{shadow_reg}], oldVf, 16);")
            if not emit_lower(pc, lo, out, pc_mask):
                raise RuntimeError(f"Unsupported lower op 0x{lo:08X} at pc=0x{pc:04X}")
            for c in lanes_from_dest(u_wmask):
                out.append(f"    vf[{shadow_reg}][{c}] = upVf[{c}];")
        else:
            if not emit_upper(hi, out, need_mac_here):
                raise RuntimeError(f"Unsupported upper op 0x{hi:08X} at pc=0x{pc:04X}")
            if not emit_lower(pc, lo, out, pc_mask):
                raise RuntimeError(f"Unsupported lower op 0x{lo:08X} at pc=0x{pc:04X}")

        clamp_operands(out, body_start, raw.get(idx, 0))

        if need_vibak_here:
            if vi_w != 0:
                out.append(f"    viBakReg = {vi_w}; viBakVal = oldVi;")
            else:
                out.append("    viBakReg = 0;")

        if u_write != 0:
            for c in lanes_from_dest(u_wmask):
                out.append(f"    vfReady[{u_write}][{c}] = cyc + 4u;")
        if l_write != 0 and l_write != u_write:
            for c in lanes_from_dest(l_wmask):
                out.append(f"    vfReady[{l_write}][{c}] = cyc + 4u;")
        if slow_vi_write(lo, hi):
            out.append(f"    viReady[{slow_vi_write(lo, hi)}] = cyc + 4u;")
        elif vi_w != 0:
            out.append(f"    viReady[{vi_w}] = 0u;")

        out.append("    ++cyc;")
        next_pc = (pc + 8) & pc_mask
        may_be_ebit_delay = (idx > 0 and has_ebit[idx - 1])
        may_be_branch_delay = (idx > 0 and has_branch[idx - 1]) or has_branch[idx]
        if may_be_ebit_delay:
            out.append("    bool wasEbit = ebit;")
            if e_bit:
                out.append("    ebit = true;")
            out.append(f"    if (wasEbit) {{ pc = branchPending && branchDelay == 0 ? branchTarget : 0x{next_pc:04X}u; goto done; }}")
        elif e_bit:
            out.append("    ebit = true;")
        if may_be_branch_delay:
            if idx > 0 and direct_branch_tgt[idx - 1] is not None and not has_branch[idx] and not (idx >= 2 and has_branch[idx - 2]) and pc not in all_labels:
                dtgt = direct_branch_tgt[idx - 1]
                out.append(f"    if (branchPending) {{ branchPending = false; flushXgkick(); goto L_{dtgt:04X}; }}")
            else:
                out.append("    if (branchPending) { if (branchDelay > 0) { --branchDelay; } else { pc = branchTarget; branchPending = false; goto branch_dispatch; } }")
        out.append("  }")

    out.append("done:")
    out.append("  flushXgkick();")
    out.append("  if (qPending) { q = qVal; }")
    out.append("  if (pPending) { p = pVal; }")
    if has_fmand:
        out.append("  commitMac(0xFFFFFFFFu);")
    out.append("  vf[0][0] = 0.0f; vf[0][1] = 0.0f; vf[0][2] = 0.0f; vf[0][3] = 1.0f;")
    out.append("  vi[0] = 0;")
    out.append("  st.q = q; st.p = p; st.i = ireg; st.mac = macReg; st.status = statusReg;")
    out.append("  st.pc = pc; st.ebit = false; st.branchPending = false;")
    out.append("  st.cycles += cyc;")
    out.append("  return true;" if entry is None else "  return handled;")
    out.append("}\n")
    return "\n".join(out)

def load_routines(directory: str):
    """Returns ([(entry, reach, data, entry_vi)], {(image hash, entry): routine index})."""
    images = {}
    routines = []
    index = {}
    captured = {}
    with open(os.path.join(directory, "entries.txt")) as f:
        lines = sorted({line.strip() for line in f if line.strip()})
    for line in lines:
        name, pc = line.split()
        entry = int(pc, 16)
        if name not in images:
            with open(os.path.join(directory, f"{name}.bin"), "rb") as f:
                images[name] = f.read()
            if f"{hash64(images[name]):016x}" != name:
                raise RuntimeError(f"Corrupt VU1 capture {name}")
        data = images[name]
        entry_vi = set()
        for path in glob.glob(os.path.join(directory, f"{name}_{entry:04x}_*.in")):
            with open(path, "rb") as f:
                entry_vi.add(struct.unpack_from("<16i", f.read(576), 512))
        reach = control_flow(data, [entry], entry_vi).keys()
        key = (entry, tuple((i, data[i * 8:i * 8 + 8]) for i in sorted(reach)))
        if key not in index:
            index[key] = len(routines)
            routines.append((entry, reach, data, entry_vi))
        captured[(name, entry)] = index[key]
    return routines, captured


def gen_routines(directory: str) -> tuple[list[str], list[str], int]:
    routines, captured = load_routines(directory)
    bodies = []
    table = []
    runs = []
    native = {}
    for i, (entry, reach, data, entry_vi) in enumerate(routines):
        name = f"routine_{i}_{entry:04x}"
        try:
            bodies.append(gen_program(name, 0, data, entry, entry_vi))
        except RuntimeError as e:
            print(f"aviso: rotina em 0x{entry:04X} fica no interpretador: {e}", file=sys.stderr)
            continue
        native[i] = len(table)
        first_run = len(runs)
        ordered = sorted(reach)
        for pair in ordered:
            if len(runs) > first_run and sum(runs[-1]) == pair:
                runs[-1][1] += 1
            else:
                runs.append([pair, 1])
        digest = hash64(b"".join(data[p * 8:p * 8 + 8] for p in ordered))
        table.append(f"  {{0x{entry:04X}u, {first_run}u, {len(runs) - first_run}u, 0x{digest:016X}ull, &run_{name}}},")
    out = ["using RoutineFn = bool (*)(VU1State &, uint8_t *, uint32_t, GS &, PS2Memory *, uint64_t *, uint64_t *, bool);",
           "struct PairRun { uint16_t first, count; };",
           "struct Routine { uint32_t entry, firstRun, runCount; uint64_t hash; RoutineFn fn; };",
           "struct Captured { uint64_t codeHash; uint32_t entry; uint32_t routine; };",
           "constexpr PairRun kRuns[] = {"]
    out += [f"  {{{first}, {count}}}," for first, count in runs]
    out += ["};", "constexpr Routine kRoutines[] = {"] + table + ["};", "constexpr Captured kCaptured[] = {"]
    out += [f"  {{0x{name.upper()}ull, 0x{entry:04X}u, {native[i]}u}},"
            for (name, entry), i in captured.items() if i in native]
    out.append("""};

struct Key {
  uint64_t codeHash;
  uint32_t pc;
  bool operator==(const Key &) const = default;
};
struct KeyHash {
  size_t operator()(const Key &k) const noexcept { return k.codeHash ^ (k.pc * 0x9E3779B97F4A7C15ull); }
};

const Routine *matchRoutine(const uint8_t *code, uint32_t pc) {
  for (const Routine &r : kRoutines) {
    if (r.entry != pc) continue;
    uint64_t h = 14695981039346656037ull;
    for (uint32_t i = 0; i < r.runCount; ++i) {
      const PairRun &run = kRuns[r.firstRun + i];
      for (uint32_t p = run.first; p < uint32_t(run.first) + run.count; ++p) {
        uint64_t w;
        std::memcpy(&w, code + p * 8u, 8u);
        h = (h ^ w) * 1099511628211ull;
      }
    }
    if (h == r.hash) return &r;
  }
  return nullptr;
}

bool edoVu1NativeExecute(uint64_t codeHash, VU1State &st, uint8_t *vuData, uint32_t dataSize,
                         GS &gs, PS2Memory *memory, uint64_t *outGifHash, uint64_t *outGifBytes, bool replaySink) {
  if (dataSize != 16384u) return false;
  static std::unordered_map<Key, const Routine *, KeyHash> cache = [] {
    std::unordered_map<Key, const Routine *, KeyHash> m;
    for (const Captured &c : kCaptured) m.emplace(Key{c.codeHash, c.entry}, &kRoutines[c.routine]);
    return m;
  }();
  const Key key{codeHash, st.pc};
  auto it = cache.find(key);
  if (it == cache.end()) {
    if (!memory) return false;
    const Routine *match = matchRoutine(memory->getVU1Code(), st.pc);
    if (!match)
      std::fprintf(stderr, "[edo-vu1] sem rotina nativa: imagem %016llx pc=0x%04X (interpretador, lento; "
                           "capture com EDO_DUMP_VU1_DIR)\\n", static_cast<unsigned long long>(codeHash), st.pc);
    it = cache.emplace(key, match).first;
  }
  return it->second && it->second->fn(st, vuData, dataSize, gs, memory, outGifHash, outGifBytes, replaySink);
}
""")
    return bodies, out, len(table)


def main():
    inputs = sys.argv[1:-1]
    out_path = sys.argv[-1]
    routines_dir = inputs[1] if len(inputs) == 2 and inputs[0] == "--routines" else None
    if routines_dir:
        inputs = []
    programs = {}
    for path in inputs:
        with open(path, "rb") as capture:
            data = capture.read()
        programs.setdefault(hash64(data), data)
    progs = [(f"prog_{i}_{h:016x}", h, data) for i, (h, data) in enumerate(programs.items())]

    header = """// Gerado por tools/gen_vu1_native.py - Executor nativo VU1 para microprogramas quentes.
#include "runtime/ps2_vu1.h"
#include "runtime/gs/gs_frontend.h"
#include "runtime/gs/ps2_gif_arbiter.h"
#include "runtime/ps2_memory.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <unordered_map>
#include <vector>

using Ps2Vu1NativeFn = bool (*)(uint64_t codeHash, VU1State &st, uint8_t *vuData, uint32_t dataSize,
                                GS &gs, PS2Memory *memory, uint64_t *outGifHash, uint64_t *outGifBytes, bool replaySink);
extern void ps2_vu1_register_native_executor(Ps2Vu1NativeFn fn);

namespace {

inline float normFast(float value) noexcept {
    // MXCSR FTZ+DAZ (0x8040) is enabled by VU1Interpreter::run() on x86-64.
    return value;
}

inline float normMac(float value, uint32_t laneBit, uint32_t &mac) noexcept {
    uint32_t bits = 0;
    std::memcpy(&bits, &value, 4);
    const uint32_t exp = (bits >> 23) & 0xFFu;
    if (bits & 0x80000000u) mac |= (laneBit << 4);
    if (exp == 0u) {
        if (bits & 0x007FFFFFu) mac |= (laneBit << 8);
        mac |= laneBit;
        bits &= 0x80000000u;
        std::memcpy(&value, &bits, 4);
    } else if (exp == 0xFFu) {
        mac |= (laneBit << 12);
        bits = (bits & 0x80000000u) | 0x7F7FFFFFu;
        std::memcpy(&value, &bits, 4);
    }
    return value;
}

inline uint32_t exactFlags(double exact) noexcept {
    const double magnitude = std::fabs(exact);
    uint32_t flags = std::signbit(exact) ? 2u : 0u;
    if (magnitude == 0.0) flags |= 1u;
    else if (magnitude > double(std::numeric_limits<float>::max())) flags |= 8u;
    else if (magnitude < double(std::numeric_limits<float>::min())) flags |= 5u;
    return flags;
}

inline float normMacExact(float value, double exact, uint32_t laneBit, uint32_t &mac) noexcept {
    const uint32_t flags = exactFlags(exact);
    for (uint32_t i = 0; i < 4u; ++i)
        if (flags & (1u << i)) mac |= laneBit << (4u * i);
    if (flags & 8u) return std::copysign(std::numeric_limits<float>::max(), exact < 0.0 ? -1.0f : 1.0f);
    if (flags & 1u) return (flags & 2u) ? -0.0f : 0.0f;
    return value;
}

inline float clampRaw(float value) noexcept {
    uint32_t bits = 0;
    std::memcpy(&bits, &value, 4);
    if ((bits & 0x7F800000u) == 0x7F800000u) {
        bits = (bits & 0x80000000u) | 0x7F7FFFFFu;
        std::memcpy(&value, &bits, 4);
    }
    return value;
}

inline float vuMinMax(float a, float b, bool maximum) noexcept {
    int32_t left, right;
    std::memcpy(&left, &a, 4);
    std::memcpy(&right, &b, 4);
    const bool reverse = left < 0 && right < 0;
    const bool chooseLeft = (maximum != reverse) ? left > right : left < right;
    const int32_t bits = chooseLeft ? left : right;
    float res;
    std::memcpy(&res, &bits, 4);
    return res;
}

inline int32_t vuFloatToInt(float value, float scale) noexcept {
    const double scaled = static_cast<double>(value) * static_cast<double>(scale);
    if (scaled >= static_cast<double>(std::numeric_limits<int32_t>::max()))
        return std::numeric_limits<int32_t>::max();
    if (scaled <= static_cast<double>(std::numeric_limits<int32_t>::min()))
        return std::numeric_limits<int32_t>::min();
    return static_cast<int32_t>(scaled);
}

inline float vuEsin(float value) noexcept {
    constexpr float c[] = {1.0f, -0.166666567325592f, 0.008333025500178f, -0.000198074136279f, 0.000002601886990f};
    const float sq = value * value;
    float poly = c[4];
    for (int i = 3; i >= 0; --i) poly = c[i] + sq * poly;
    return value * poly;
}

static void vu1Xgkick(uint32_t qwordAddr, uint8_t *vuData, uint32_t dataSize,
                      GS &gs, PS2Memory *memory, uint64_t *outGifHash, uint64_t *outGifBytes, bool replaySink) {
    if (!vuData || dataSize == 0u) return;
    const uint32_t mask = dataSize - 1u;
    const uint32_t startSrc = (qwordAddr * 16u) & mask;
    uint32_t src = startSrc;
    // Zero-copy fast path: single EOP GIFtag that does not wrap VU1 data RAM.
    {
        uint64_t tagLo = 0;
        std::memcpy(&tagLo, vuData + src, 8u);
        const bool eop = ((tagLo >> 15) & 1u) != 0u;
        if (eop) {
            const uint32_t nloop = static_cast<uint32_t>(tagLo & 0x7FFFu);
            const uint32_t flg = static_cast<uint32_t>((tagLo >> 58) & 3u);
            uint32_t nreg = static_cast<uint32_t>((tagLo >> 60) & 0xFu);
            if (nreg == 0u) nreg = 16u;
            uint64_t tagBytes = 16u;
            if (flg == 0u) tagBytes += static_cast<uint64_t>(nloop) * nreg * 16u;
            else if (flg == 1u) tagBytes += ((static_cast<uint64_t>(nloop) * nreg + 1ull) & ~1ull) * 8u;
            else tagBytes += static_cast<uint64_t>(nloop) * 16u;
            if (tagBytes <= 65536u && startSrc + tagBytes <= dataSize) {
                const uint32_t copied = static_cast<uint32_t>(tagBytes);
                const uint8_t *ptr = vuData + startSrc;
                if (outGifHash && outGifBytes) {
                    uint64_t h = *outGifHash;
                    for (uint32_t i = 0; i < copied; ++i) h = (h ^ ptr[i]) * 1099511628211ull;
                    *outGifHash = h;
                    *outGifBytes += copied;
                }
                if (replaySink) return;
                if (memory) memory->submitGifPacket(GifPathId::Path1, ptr, copied);
                else gs.processGIFPacket(ptr, copied);
                return;
            }
        }
    }
    static thread_local uint8_t pkt[65536];
    uint32_t copied = 0u;
    while (copied + 16u <= sizeof(pkt)) {
        uint64_t tagLo = 0;
        std::memcpy(&tagLo, vuData + src, 8u);
        const uint32_t nloop = static_cast<uint32_t>(tagLo & 0x7FFFu);
        const bool eop = ((tagLo >> 15) & 1u) != 0u;
        const uint32_t flg = static_cast<uint32_t>((tagLo >> 58) & 3u);
        uint32_t nreg = static_cast<uint32_t>((tagLo >> 60) & 0xFu);
        if (nreg == 0u) nreg = 16u;
        uint64_t tagBytes = 16u;
        if (flg == 0u) tagBytes += static_cast<uint64_t>(nloop) * nreg * 16u;
        else if (flg == 1u) tagBytes += ((static_cast<uint64_t>(nloop) * nreg + 1ull) & ~1ull) * 8u;
        else tagBytes += static_cast<uint64_t>(nloop) * 16u;
        if (copied + tagBytes > sizeof(pkt)) break;
        uint32_t rem = static_cast<uint32_t>(tagBytes);
        while (rem > 0u) {
            const uint32_t chunk = std::min<uint32_t>(rem, dataSize - src);
            std::memcpy(pkt + copied, vuData + src, chunk);
            copied += chunk;
            src = (src + chunk) & mask;
            rem -= chunk;
        }
        if (eop) break;
    }
    if (copied == 0u) return;
    if (outGifHash && outGifBytes) {
        uint64_t h = *outGifHash;
        for (uint32_t i = 0; i < copied; ++i) h = (h ^ pkt[i]) * 1099511628211ull;
        *outGifHash = h;
        *outGifBytes += copied;
    }
    if (replaySink) return;
    if (memory) memory->submitGifPacket(GifPathId::Path1, pkt, copied);
    else gs.processGIFPacket(pkt, copied);
}

"""
    count = len(progs)
    if routines_dir:
        bodies, dispatch, count = gen_routines(routines_dir)
    else:
        bodies = [gen_program(name, h, b) for name, h, b in progs]
        dispatch = ["static bool edoVu1NativeExecute(uint64_t codeHash, VU1State &st, uint8_t *vuData, uint32_t dataSize,",
                    "                                GS &gs, PS2Memory *memory, uint64_t *outGifHash, uint64_t *outGifBytes, bool replaySink) {",
                    "  switch (codeHash) {"]
        for name, h, _ in progs:
            dispatch.append(f"  case 0x{h:016X}ull:")
            dispatch.append(f"    return run_{name}(st, vuData, dataSize, gs, memory, outGifHash, outGifBytes, replaySink);")
        dispatch.append("  default: return false;")
        dispatch.append("  }")
        dispatch.append("}")
        dispatch.append("")
    dispatch.append("struct EdoVu1NativeAutoRegister {")
    dispatch.append("  EdoVu1NativeAutoRegister() {")
    dispatch.append("    const char *dis = std::getenv(\"EDO_DISABLE_VU1_NATIVE\");")
    dispatch.append("    if (!dis || !*dis || *dis == '0') ps2_vu1_register_native_executor(&edoVu1NativeExecute);")
    dispatch.append("  }")
    dispatch.append("} g_edoVu1NativeAutoRegister;")
    dispatch.append("} // namespace")

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        f.write(header)
        for body in bodies:
            f.write(body)
        f.write("\n".join(dispatch) + "\n")
    print(f"Generated {out_path} with {count} native VU microprograms.")

if __name__ == "__main__":
    main()
