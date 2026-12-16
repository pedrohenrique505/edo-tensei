import argparse
import random
import sys
from pathlib import Path

MASK64 = (1 << 64) - 1
MASK32 = (1 << 32) - 1
INT32_MIN = -(1 << 31)

WINDOW_BASE = 0x20000
WINDOW_SIZE = 64
CODE_BASE = 0x10000
TRACKED_REGISTERS = 6
HIGH_REGISTER = TRACKED_REGISTERS - 1

SPECIAL = 0
R_TYPE_FUNCTIONS = {
    "ADDU": 0x21, "SUBU": 0x23, "DADDU": 0x2D, "DSUBU": 0x2F,
    "AND": 0x24, "OR": 0x25, "XOR": 0x26, "NOR": 0x27,
    "SLT": 0x2A, "SLTU": 0x2B, "MOVZ": 0x0A, "MOVN": 0x0B,
}
VARIABLE_SHIFT_FUNCTIONS = {
    "SLLV": 0x04, "SRLV": 0x06, "SRAV": 0x07,
    "DSLLV": 0x14, "DSRLV": 0x16, "DSRAV": 0x17,
}
IMMEDIATE_SHIFT_FUNCTIONS = {
    "SLL": 0x00, "SRL": 0x02, "SRA": 0x03,
    "DSLL": 0x38, "DSRL": 0x3A, "DSRA": 0x3B,
    "DSLL32": 0x3C, "DSRL32": 0x3E, "DSRA32": 0x3F,
}
IMMEDIATE_OPCODES = {
    "ADDIU": 0x09, "DADDIU": 0x19, "ANDI": 0x0C, "ORI": 0x0D,
    "XORI": 0x0E, "SLTI": 0x0A, "SLTIU": 0x0B, "LUI": 0x0F,
}
MULTIPLY_DIVIDE_FUNCTIONS = {"MULT": 0x18, "MULTU": 0x19, "DIV": 0x1A, "DIVU": 0x1B}
LOAD_OPCODES = {"LB": (0x20, 1), "LH": (0x21, 2), "LW": (0x23, 4), "LBU": (0x24, 1),
                "LHU": (0x25, 2), "LWU": (0x27, 4), "LD": (0x37, 8)}
STORE_OPCODES = {"SB": (0x28, 1), "SH": (0x29, 2), "SW": (0x2B, 4), "SD": (0x3F, 8)}

EDGE_VALUES = [
    0, 1, 2, 3, 31, 32, 63, 64, MASK64, MASK64 - 1,
    0x7FFFFFFF, 0x80000000, 0x80000001, 0xFFFFFFFF, 0xFFFFFFFE, 0x100000000, 0x100000001,
    0x7FFFFFFFFFFFFFFF, 0x8000000000000000, 0x8000000000000001, 0xFFFFFFFF80000000,
    0xFFFFFFFF7FFFFFFF, 0x00000000FFFF8000, 0x0000FFFF, 0xFFFF0000, 0x7FFF, 0x8000, 0xFFFF,
]


def sign_extend32(value):
    value &= MASK32
    return (value | ~MASK32) & MASK64 if value & 0x80000000 else value


def signed32(value):
    value &= MASK32
    return value - (1 << 32) if value & 0x80000000 else value


class ValueSource:
    def __init__(self, rng):
        self.rng = rng

    def value(self):
        rng = self.rng
        pick = rng.randrange(10)
        if pick < 3:
            return rng.choice(EDGE_VALUES)
        if pick == 3:
            return (rng.choice(EDGE_VALUES) + rng.randrange(-3, 4)) & MASK64
        if pick == 4:
            return sign_extend32(rng.getrandbits(32))
        if pick == 5:
            return rng.getrandbits(32)
        if pick == 6:
            return sign_extend32(rng.choice(EDGE_VALUES))
        if pick == 7:
            return rng.getrandbits(rng.randrange(1, 65))
        return rng.getrandbits(64)


class Encoding:
    def __init__(self, name, family, raw, rs, rt, rd, memory_offset=None, access_size=0):
        self.name = name
        self.family = family
        self.raw = raw
        self.rs = rs
        self.rt = rt
        self.rd = rd
        self.memory_offset = memory_offset
        self.access_size = access_size


def r_type(rs, rt, rd, sa, function):
    return (SPECIAL << 26) | (rs << 21) | (rt << 16) | (rd << 11) | (sa << 6) | function


def i_type(opcode, rs, rt, immediate):
    return (opcode << 26) | (rs << 21) | (rt << 16) | (immediate & 0xFFFF)


def make_encoding(name, rng):
    reg = lambda: rng.randrange(0, HIGH_REGISTER + 1)
    nonzero = lambda: rng.randrange(1, HIGH_REGISTER + 1)
    if name in R_TYPE_FUNCTIONS:
        rs, rt, rd = reg(), reg(), reg()
        return Encoding(name, "alu", r_type(rs, rt, rd, 0, R_TYPE_FUNCTIONS[name]), rs, rt, rd)
    if name in VARIABLE_SHIFT_FUNCTIONS:
        rs, rt, rd = reg(), reg(), reg()
        return Encoding(name, "alu", r_type(rs, rt, rd, 0, VARIABLE_SHIFT_FUNCTIONS[name]), rs, rt, rd)
    if name in IMMEDIATE_SHIFT_FUNCTIONS:
        rt, rd, sa = reg(), reg(), rng.choice([0, 1, 31, rng.randrange(32), rng.randrange(32)])
        return Encoding(name, "alu", r_type(0, rt, rd, sa, IMMEDIATE_SHIFT_FUNCTIONS[name]), 0, rt, rd)
    if name in IMMEDIATE_OPCODES:
        rs = 0 if name == "LUI" else reg()
        rt = reg()
        immediate = rng.choice([0, 1, 0x7FFF, 0x8000, 0xFFFF, 0xFFFE, rng.getrandbits(16), rng.getrandbits(16)])
        return Encoding(name, "alu", i_type(IMMEDIATE_OPCODES[name], rs, rt, immediate), rs, rt, rt)
    if name in MULTIPLY_DIVIDE_FUNCTIONS:
        rs = reg()
        rt = nonzero() if name.startswith("DIV") else reg()
        rd = rng.choice([0, 0, reg()])
        return Encoding(name, name.lower(), r_type(rs, rt, rd, 0, MULTIPLY_DIVIDE_FUNCTIONS[name]), rs, rt, rd)
    if name in LOAD_OPCODES or name in STORE_OPCODES:
        opcode, size = (LOAD_OPCODES | STORE_OPCODES)[name]
        rs, rt = nonzero(), reg()
        offset = rng.randrange(-24 // size, 24 // size + 1) * size
        family = "load" if name in LOAD_OPCODES else "store"
        return Encoding(name, family, i_type(opcode, rs, rt, offset), rs, rt, rt, offset, size)
    raise KeyError(name)


ALL_OPERATIONS = (
    list(R_TYPE_FUNCTIONS) + list(VARIABLE_SHIFT_FUNCTIONS) + list(IMMEDIATE_SHIFT_FUNCTIONS)
    + list(IMMEDIATE_OPCODES) + list(MULTIPLY_DIVIDE_FUNCTIONS) + list(LOAD_OPCODES) + list(STORE_OPCODES)
)


def valid_division(encoding, registers):
    dividend = registers[encoding.rs] if encoding.rs else 0
    divisor = registers[encoding.rt] if encoding.rt else 0
    if divisor & MASK32 == 0:
        return False
    if encoding.name == "DIV" and signed32(dividend) == INT32_MIN and signed32(divisor) == -1:
        return False
    return True


WORD_OPERATIONS = {
    "ADDU", "SUBU", "ADDIU", "SLL", "SRL", "SRA", "SLLV", "SRLV", "SRAV",
    "MULT", "MULTU", "DIV", "DIVU",
}


def make_registers(source, canonical_words):
    registers = [0] + [source.value() for _ in range(HIGH_REGISTER)]
    if canonical_words:
        registers = [sign_extend32(value) for value in registers]
    return registers


def make_case(encoding, source, rng, allow_noncanonical_words):
    for _ in range(1000):
        registers = make_registers(source, encoding.name in WORD_OPERATIONS and not allow_noncanonical_words)
        window = None
        if encoding.family in ("load", "store"):
            width = encoding.access_size
            address = WINDOW_BASE + rng.randrange(0, (WINDOW_SIZE - 24 - 8) // width) * width + 24
            base = (address - encoding.memory_offset) & MASK64
            registers[encoding.rs] = base
            window = rng.randbytes(WINDOW_SIZE)
        if encoding.name in ("DIV", "DIVU") and not valid_division(encoding, registers):
            continue
        return registers, source.value(), source.value(), window
    raise RuntimeError("sem caso valido para " + encoding.name)


def format_case(index, registers, hi, lo, window):
    fields = [str(index)] + ["%016x" % value for value in registers[1:]] + ["%016x" % hi, "%016x" % lo]
    fields.append(window.hex() if window is not None else "-")
    return " ".join(fields)


def generate(args):
    rng = random.Random(args.seed)
    source = ValueSource(rng)
    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    operations = args.ops.split(",") if args.ops else ALL_OPERATIONS
    encodings = []
    for name in operations:
        for _ in range(args.encodings_per_op):
            encodings.append(make_encoding(name, rng))
    with open(out / "encodings.txt", "w") as handle:
        handle.write("\n".join("%08x" % encoding.raw for encoding in encodings) + "\n")
    with open(out / "meta.txt", "w") as handle:
        for index, encoding in enumerate(encodings):
            handle.write("%d %s %s %d %d %d\n" % (index, encoding.name, encoding.family, encoding.rs, encoding.rt, encoding.rd))
    with open(out / "cases.txt", "w") as handle:
        for name in operations:
            group = [index for index, encoding in enumerate(encodings) if encoding.name == name]
            for case_number in range(args.cases):
                index = group[case_number % len(group)]
                registers, hi, lo, window = make_case(encodings[index], source, rng, args.allow_noncanonical_words)
                handle.write(format_case(index, registers, hi, lo, window) + "\n")


def parse_case(line):
    fields = line.split()
    index = int(fields[0])
    registers = [0] + [int(value, 16) for value in fields[1:HIGH_REGISTER + 1]]
    hi = int(fields[HIGH_REGISTER + 1], 16)
    lo = int(fields[HIGH_REGISTER + 2], 16)
    window = None if fields[HIGH_REGISTER + 3] == "-" else bytes.fromhex(fields[HIGH_REGISTER + 3])
    return index, registers, hi, lo, window


def parse_result(line):
    fields = line.split()
    index = int(fields[0])
    registers = [int(value, 16) for value in fields[1:TRACKED_REGISTERS + 1]]
    hi = int(fields[TRACKED_REGISTERS + 1], 16)
    lo = int(fields[TRACKED_REGISTERS + 2], 16)
    window = bytes.fromhex(fields[TRACKED_REGISTERS + 3])
    return index, registers, hi, lo, window


def read_encoding_words(directory):
    return [int(token, 16) for token in (Path(directory) / "encodings.txt").read_text().split()]


class Oracle:
    def __init__(self):
        from unicorn import Uc, UC_ARCH_MIPS, UC_MODE_MIPS64, UC_MODE_LITTLE_ENDIAN
        from unicorn import mips_const
        self.mips_const = mips_const
        self.uc = Uc(UC_ARCH_MIPS, UC_MODE_MIPS64 | UC_MODE_LITTLE_ENDIAN)
        self.uc.ctl_set_cpu_model(mips_const.UC_CPU_MIPS64_5KC)
        self.uc.mem_map(CODE_BASE, 0x1000)
        self.uc.mem_map(WINDOW_BASE & ~0xFFF, 0x1000)
        self.registers = [getattr(mips_const, "UC_MIPS_REG_%d" % number) for number in range(32)]

    def run(self, raw, registers, hi, lo, window):
        uc = self.uc
        uc.mem_write(CODE_BASE, raw.to_bytes(4, "little") + bytes(4))
        uc.mem_write(WINDOW_BASE, window if window is not None else bytes(WINDOW_SIZE))
        for number in range(1, TRACKED_REGISTERS):
            uc.reg_write(self.registers[number], registers[number])
        uc.reg_write(self.mips_const.UC_MIPS_REG_HI, hi)
        uc.reg_write(self.mips_const.UC_MIPS_REG_LO, lo)
        uc.emu_start(CODE_BASE, CODE_BASE + 4, count=1)
        out_registers = [uc.reg_read(self.registers[number]) for number in range(TRACKED_REGISTERS)]
        return (out_registers, uc.reg_read(self.mips_const.UC_MIPS_REG_HI),
                uc.reg_read(self.mips_const.UC_MIPS_REG_LO), bytes(uc.mem_read(WINDOW_BASE, WINDOW_SIZE)))


MULTIPLY_DIVIDE_FAMILIES = {name.lower() for name in MULTIPLY_DIVIDE_FUNCTIONS}


def compared_registers(encoding):
    registers = range(TRACKED_REGISTERS)
    if encoding.family in MULTIPLY_DIVIDE_FAMILIES and encoding.rd != 0:
        return [number for number in registers if number != encoding.rd]
    return list(registers)


def describe_mismatch(encoding, raw, case, expected, actual, fields):
    _, registers, hi, lo, window = case
    lines = ["DIVERGENCIA em %s raw=0x%08x" % (encoding.name, raw),
             "  entrada: " + " ".join("r%d=%016x" % (n, registers[n]) for n in range(1, TRACKED_REGISTERS))
             + " hi=%016x lo=%016x" % (hi, lo)]
    if window is not None:
        lines.append("  janela de memoria inicial @0x%x: %s" % (WINDOW_BASE, window.hex()))
    for field in fields:
        lines.append("  %s esperado(unicorn)=%s obtido(recomp)=%s" % (field, expected[field], actual[field]))
    return "\n".join(lines)


def snapshot(registers, hi, lo, window):
    result = {"r%d" % n: "%016x" % registers[n] for n in range(TRACKED_REGISTERS)}
    result["hi"] = "%016x" % hi
    result["lo"] = "%016x" % lo
    result["mem"] = window.hex()
    return result


def verify(args):
    directory = Path(args.dir)
    words = read_encoding_words(directory)
    meta = {}
    for line in (directory / "meta.txt").read_text().splitlines():
        index, name, family, rs, rt, rd = line.split()
        meta[int(index)] = Encoding(name, family, words[int(index)], int(rs), int(rt), int(rd))
    cases = [parse_case(line) for line in (directory / "cases.txt").read_text().splitlines()]
    results = [parse_result(line) for line in (directory / "result.txt").read_text().splitlines()]
    if len(cases) != len(results):
        print("numero de resultados (%d) difere do de casos (%d)" % (len(results), len(cases)))
        return 1
    oracle = Oracle()
    counts = {}
    divergences = 0
    for case, result in zip(cases, results):
        index = case[0]
        encoding = meta[index]
        raw = words[index]
        oracle_raw = raw & ~(0x1F << 11) if encoding.family in MULTIPLY_DIVIDE_FAMILIES else raw
        expected_state = oracle.run(oracle_raw, case[1], case[2], case[3], case[4])
        expected = snapshot(*expected_state)
        actual = snapshot(*result[1:])
        keys = ["r%d" % n for n in compared_registers(encoding)] + ["hi", "lo", "mem"]
        differing = [key for key in keys if expected[key] != actual[key]]
        counts[encoding.name] = counts.get(encoding.name, 0) + 1
        if differing:
            divergences += 1
            print(describe_mismatch(encoding, raw, case, expected, actual, differing))
            if not args.keep_going:
                return 1
    for name in ALL_OPERATIONS:
        if name in counts:
            print("%-8s %6d casos" % (name, counts[name]))
    print("total: %d casos, %d divergencias" % (len(cases), divergences))
    return 1 if divergences else 0


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--dir", required=True)
    gen.add_argument("--cases", type=int, default=2000)
    gen.add_argument("--seed", type=int, default=1)
    gen.add_argument("--encodings-per-op", type=int, default=24)
    gen.add_argument("--ops", default="")
    gen.add_argument("--allow-noncanonical-words", action="store_true")
    ver = sub.add_parser("verify")
    ver.add_argument("--dir", required=True)
    ver.add_argument("--keep-going", action="store_true")
    args = parser.parse_args()
    if args.command == "generate":
        generate(args)
        return 0
    return verify(args)


if __name__ == "__main__":
    sys.exit(main())
