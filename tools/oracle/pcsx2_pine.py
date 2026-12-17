#!/usr/bin/env python3
import argparse
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
READ = {1: 0, 2: 1, 4: 2, 8: 3}
MSG_TITLE, MSG_ID, MSG_STATUS = 0x0B, 0x0C, 0x0F
EXPECTED_ID = "SLES-55605"


class PineError(RuntimeError):
    pass


class Pine:
    def __init__(self, path: str):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(path)

    def call(self, opcode: int, args: bytes = b"") -> bytes:
        self.sock.sendall(struct.pack("<IB", 5 + len(args), opcode) + args)
        size = struct.unpack("<I", self._recv(4))[0]
        body = self._recv(size - 4)
        if body[0] != 0:
            raise PineError(f"PINE opcode 0x{opcode:02X} falhou")
        return body[1:]

    def _recv(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise PineError("conexão PINE encerrada")
            out += chunk
        return out

    def read(self, address: int, size: int) -> int:
        payload = self.call(READ[size], struct.pack("<I", address))
        return int.from_bytes(payload[:size], "little")

    def string(self, opcode: int) -> str:
        payload = self.call(opcode)
        length = struct.unpack_from("<I", payload)[0]
        return payload[4:4 + length].rstrip(b"\0").decode("utf-8", "replace")


def default_socket(slot: int) -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return f"{base}/pcsx2.sock" if slot == 28011 else f"{base}/pcsx2.sock.{slot}"


SIZES = {"u8": 1, "s8": 1, "u16": 2, "s16": 2, "u32": 4, "s32": 4, "f32": 4, "u64": 8}


def ram_map_fields(path: Path):
    doc = json.loads(path.read_text())
    out = {}
    for f in doc["fields"]:
        if "address" in f:
            out[f["name"]] = (int(f["address"], 16), None, SIZES[f["type"]])
        elif "base" in f:
            out[f["name"]] = (int(f["base"], 16), int(f["offset"], 16), SIZES[f["type"]])
    return out


def watch_spec(fields) -> str:
    return ",".join(f"{n}={'*' if o is not None else ''}0x{a:X}{f'+0x{o:X}' if o is not None else ''}:{s}"
                    for n, (a, o, s) in sorted(fields.items()))


def parse_watch(spec: str):
    name, _, rest = spec.partition("=")
    address, _, size = rest.partition(":")
    indirect = address.startswith("*")
    base, _, offset = address.lstrip("*").partition("+")
    return name, (int(base, 0), int(offset or "0", 0) if indirect else None, int(size or "4", 0))


def read_field(pine, address: int, offset, size: int) -> int:
    if offset is not None:
        address = pine.read(address, 4) + offset
    return pine.read(address, size)


def sample(pine: Pine, fields, frame_field: str, frames: int, out, poll: float):
    last = None
    written = 0
    while written < frames:
        frame = read_field(pine, *fields[frame_field])
        if frame == last:
            time.sleep(poll)
            continue
        last = frame
        values = {name: hex(read_field(pine, *spec)) for name, spec in sorted(fields.items())}
        out.write(json.dumps({"frame": frame, "fields": values}) + "\n")
        out.flush()
        written += 1
    return written


def wait_for_game(pine: Pine, seconds: float) -> str:
    deadline = time.monotonic() + seconds
    while True:
        try:
            return pine.string(MSG_ID)
        except PineError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)


def main() -> int:
    ap = argparse.ArgumentParser(description="Amostra campos da RAM do PCSX2 via PINE como oráculo externo.")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--frames", type=int, default=600)
    ap.add_argument("--frame-field", default="game.frame", help="campo de ram-map/--watch que conta frames do jogo")
    ap.add_argument("--watch", action="append", default=[], help="nome=0xADDR:tamanho")
    ap.add_argument("--ram-map", type=Path, default=ROOT / "docs" / "ram-map.json")
    ap.add_argument("--slot", type=int, default=28011)
    ap.add_argument("--socket")
    ap.add_argument("--poll", type=float, default=0.001)
    ap.add_argument("--any-game", action="store_true")
    ap.add_argument("--wait", type=float, default=60, help="segundos esperando o jogo iniciar")
    ap.add_argument("--print-watch", action="store_true", help="imprime o EDO_VERIFY_WATCH equivalente e sai")
    args = ap.parse_args()
    fields = ram_map_fields(args.ram_map) | dict(parse_watch(w) for w in args.watch)
    if args.print_watch:
        print(watch_spec(fields))
        return 0
    if args.frame_field not in fields:
        print(f"pcsx2-pine: campo de frame '{args.frame_field}' não está no ram-map nem em --watch", file=sys.stderr)
        return 2
    pine = Pine(args.socket or default_socket(args.slot))
    game = wait_for_game(pine, args.wait)
    if game != EXPECTED_ID and not args.any_game:
        print(f"pcsx2-pine: jogo em execução é {game!r}, esperado {EXPECTED_ID}", file=sys.stderr)
        return 1
    with args.out.open("w") as out:
        n = sample(pine, fields, args.frame_field, args.frames, out, args.poll)
    print(f"pcsx2-pine: {n} frames gravados em {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
