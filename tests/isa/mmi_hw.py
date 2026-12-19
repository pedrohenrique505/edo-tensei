import argparse
import re
import sys
from pathlib import Path

EXPECTED = Path(__file__).with_name("ps2autotests_mmi_muldiv.expected")
FUNCTIONS = {
    "pmaddh": (0x10, 0x09), "pmsubh": (0x14, 0x09), "pmulth": (0x1C, 0x09),
    "phmadh": (0x11, 0x09), "phmsbh": (0x15, 0x09),
    "pmthi": (0x08, 0x29), "pmtlo": (0x09, 0x29),
}
HILO = {
    "C_HILO": (0x0123456789ABCDEF, 0x23456789ABCDEF01, 0x123456789ABCDEF0, 0x456789ABCDEF0123),
    "C_HILO_ZERO": (0, 0, 0, 0),
    "C_HILO_PATTERN": (0, 0, 0x10001234, 0xF000ABCD),
}
WORDS = {
    "C_ZERO": (0, 0, 0, 0),
    "C_S16_MAX": (0x7FFF, 0, 0, 0),
    "C_S16_MIN": (0xFFFF8000, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
    "C_S32_MAX": (0x7FFFFFFF, 0, 0, 0),
    "C_S32_MIN": (0x80000000, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
    "C_S64_MAX": (0xFFFFFFFF, 0x7FFFFFFF, 0, 0),
    "C_S64_MIN": (0, 0x80000000, 0xFFFFFFFF, 0xFFFFFFFF),
    "C_NEGONE": (0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF),
    "C_ONE": (1, 0, 0, 0),
    "C_GARBAGE1": (0x1337, 0x1338, 0x1339, 0x133A),
    "C_GARBAGE2": (0xDEADBEEF, 0xDEADBEEE, 0xDEADBEED, 0xDEADBEEC),
    "C_P_S8_A": (0x80808080, 0xFFFFFFFF, 0x12345678, 0x7F7F7F7F),
    "C_P_S8_B": (0x80FF127F, 0xFF807F34, 0x567F80FF, 0x7F78FF80),
    "C_P_S16_A": (0x80008000, 0xFFFFFFFF, 0x12345678, 0x7FFF7FFF),
    "C_P_S16_B": (0x8000FFFF, 0x12347FFF, 0xFFFF8000, 0x7FFF5678),
    "C_P_S32_A": (0x80000000, 0xFFFFFFFF, 0x12345678, 0x7FFFFFFF),
    "C_P_S32_B": (0xFFFFFFFF, 0x80000000, 0x7FFFFFFF, 0x12345678),
    "C_P_S32_C": (0x80000000, 0xFFFFFFFF, 0x12345678, 0x7FFFFFFF),
    "C_P_S32_D": (0x7FFFFFFF, 0x12345678, 0xFFFFFFFF, 0x80000000),
    "C_P_S32_E": (0, 0x7FFFFFFF, 0xFFFFFFFF, 0x80000000),
    "C_P_S32_F": (0xFFFFFFFF, 0x80000000, 0, 0x7FFFFFFF),
    "C_TWOTWOTWOTWO": (2, 2, 2, 2),
    "C_ONEONEONEONE": (1, 1, 1, 1),
}
RD_ONLY = ("phmadh", "phmsbh")
LINE = re.compile(r"  (\w+) ([\w-]+)(?:, ([\w-]+))?(?: \((\w+)\))?: ([0-9a-f ]{35}) H: (\w+) (\w+) L: (\w+) (\w+)$")
RD, RS, RT = 1, 2, 3


def operand(text):
    if text in WORDS:
        low, high = WORDS[text][:2], WORDS[text][2:]
        return low[0] | low[1] << 32, high[0] | high[1] << 32
    value = int(text) & ((1 << 64) - 1)
    return value, value


def encode(name):
    sa, function = FUNCTIONS[name]
    rt, rd = (0, 0) if name in ("pmthi", "pmtlo") else (RT, RD)
    return 0x1C << 26 | RS << 21 | rt << 16 | rd << 11 | sa << 6 | function


def parse():
    cases = []
    for line in EXPECTED.read_text().splitlines():
        match = LINE.match(line)
        if not match:
            continue
        name, rs, rt, hilo, rd, hi, hi1, lo, lo1 = match.groups()
        words = [int(word, 16) for word in rd.split()]
        expected = [words[3] | words[2] << 32, words[1] | words[0] << 32] + [int(v, 16) for v in (hi, hi1, lo, lo1)]
        if rt is None:
            expected = [None, None] + expected[2:]
        elif name in RD_ONLY:
            expected = expected[:2] + [None] * 4
        cases.append((line.strip(), name, operand(rs), operand(rt or "0"), HILO[hilo or "C_HILO"], expected))
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["generate", "verify"])
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()
    cases = parse()
    names = list(FUNCTIONS)
    if args.command == "generate":
        args.dir.mkdir(parents=True, exist_ok=True)
        (args.dir / "encodings.txt").write_text("".join("%08x\n" % encode(name) for name in names))
        with open(args.dir / "cases.txt", "w") as handle:
            for _, name, rs, rt, hilo, _ in cases:
                handle.write("%d " % names.index(name) + " ".join("%016x" % v for v in (*rs, *rt, *hilo)) + "\n")
        return 0
    results = [[int(v, 16) for v in line.split()] for line in (args.dir / "result.txt").read_text().splitlines()]
    if len(results) != len(cases) or {case[1] for case in cases} != set(names):
        print("mmi-hw: cobertura incompleta")
        return 1
    failures = {}
    for case, result in zip(cases, results):
        expected = case[5]
        if any(want is not None and want != got for want, got in zip(expected, result)):
            failures.setdefault(case[1], []).append((case[0], result))
    for name, items in failures.items():
        print("mmi-hw: %s %d divergencias; primeira:\n  hardware: %s\n  recomp:   %s"
              % (name, len(items), items[0][0], " ".join("%016x" % v for v in items[0][1])))
    print("mmi-hw: %d vetores, %d divergencias" % (len(cases), sum(map(len, failures.values()))))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
