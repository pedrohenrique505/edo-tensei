#!/usr/bin/env python3
import json
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRAME_ADDR, HP_ADDR, PTR_ADDR, TARGET = 0x00400000, 0x00400010, 0x00400020, 0x00500000


def serve(listener, memory, frames):
    conn, _ = listener.accept()
    with conn:
        while True:
            head = conn.recv(5)
            if len(head) < 5:
                return
            size, opcode = struct.unpack("<IB", head)
            args = conn.recv(size - 5) if size > 5 else b""
            if opcode == 0x0C:
                text = b"SLES-55605\0"
                body = struct.pack("<I", len(text)) + text
            else:
                address = struct.unpack("<I", args)[0]
                width = {0: 1, 1: 2, 2: 4, 3: 8}[opcode]
                if address == FRAME_ADDR:
                    frames[0] += 1
                    memory[HP_ADDR] = 100 - frames[0] // 3
                value = (frames[0] // 3) if address == FRAME_ADDR else memory.get(address, 0)
                body = value.to_bytes(width, "little")
            conn.sendall(struct.pack("<IB", 5 + len(body), 0) + body)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/pine.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(path)
        listener.listen(1)
        thread = threading.Thread(target=serve, args=(listener, {PTR_ADDR: TARGET, TARGET + 4: 0x77}, [0]), daemon=True)
        thread.start()
        out = Path(tmp) / "oracle.jsonl"
        ram_map = Path(tmp) / "ram-map.json"
        ram_map.write_text(json.dumps({"binary": "x", "fields": []}))
        subprocess.run([sys.executable, str(HERE / "pcsx2_pine.py"), "--socket", path, "--out", str(out),
                        "--frames", "4", "--poll", "0", "--ram-map", str(ram_map),
                        "--watch", f"frame=0x{FRAME_ADDR:X}:4", "--watch", f"hp=0x{HP_ADDR:X}:4",
                        "--watch", f"ptr=*0x{PTR_ADDR:X}+0x4:4",
                        "--frame-field", "frame"], check=True, capture_output=True)
        rows = [json.loads(l) for l in out.read_text().splitlines()]
        frames = [r["frame"] for r in rows]
        if len(rows) != 4 or frames != sorted(set(frames)):
            print(f"test_pcsx2_pine: frames inesperados {frames}")
            return 1
        if any(r["fields"]["frame"] != hex(r["frame"]) for r in rows):
            print(f"test_pcsx2_pine: campo frame não bate com a chave {rows}")
            return 1
        if any(r["fields"]["ptr"] != "0x77" for r in rows):
            print(f"test_pcsx2_pine: campo via ponteiro errado {rows}")
            return 1
    print("test_pcsx2_pine: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
