import struct
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Segment:
    vaddr: int
    offset: int
    filesz: int
    memsz: int
    flags: int


@dataclass(frozen=True)
class Section:
    name: str
    addr: int
    offset: int
    size: int
    flags: int
    kind: int


class Elf:
    PT_LOAD = 1
    PF_X = 1
    SHF_EXECINSTR = 4

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = self.path.read_bytes()
        if self.data[:4] != b"\x7fELF" or self.data[4] != 1 or self.data[5] != 1:
            raise ValueError(f"{path}: não é ELF32 little-endian")
        (self.entry, phoff, shoff, _, _, phentsize, phnum, shentsize, shnum, shstrndx) = struct.unpack_from(
            "<IIIIHHHHHH", self.data, 0x18)
        self.segments = [Segment(*self._phdr(phoff + i * phentsize)) for i in range(phnum)]
        raw = [struct.unpack_from("<IIIIIIIIII", self.data, shoff + i * shentsize) for i in range(shnum)]
        strtab = raw[shstrndx][4] if shnum else 0
        self.sections = [
            Section(self._cstr(strtab + r[0]), r[3], r[4], r[5], r[2], r[1]) for r in raw
        ]

    def _phdr(self, at):
        kind, offset, vaddr, _, filesz, memsz, flags, _ = struct.unpack_from("<IIIIIIII", self.data, at)
        return (vaddr, offset, filesz, memsz, flags) if kind == self.PT_LOAD else (0, 0, 0, 0, -1)

    def _cstr(self, at):
        return self.data[at:self.data.index(b"\0", at)].decode("ascii", "replace")

    @property
    def loads(self):
        return [s for s in self.segments if s.flags >= 0]

    def word(self, vaddr: int) -> int | None:
        for s in self.loads:
            if s.vaddr <= vaddr and vaddr + 4 <= s.vaddr + s.filesz:
                return struct.unpack_from("<I", self.data, s.offset + vaddr - s.vaddr)[0]
        return None

    def read(self, vaddr: int, size: int) -> bytes | None:
        for s in self.loads:
            if s.vaddr <= vaddr and vaddr + size <= s.vaddr + s.filesz:
                start = s.offset + vaddr - s.vaddr
                return self.data[start:start + size]
        return None

    def code_sections(self):
        return [s for s in self.sections if s.flags & self.SHF_EXECINSTR and s.size]
