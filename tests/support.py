"""Read XASM labels/XEX segments and emulate small 6502 test primitives.

These helpers use a plain 64 KB byte-addressable memory array; they do not
implement Atari hardware or run XEX INIT/RUN vectors. See ../docs/TESTING.md.
XEX binary layout: https://cc65.github.io/doc/atari.html (Binary format).
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_labels():
    """Map uppercase XASM symbol names to addresses from the current build."""
    result = {}
    for line in (ROOT / 'build/full_disk_archiver.lab').read_text().splitlines():
        match = re.search(r'\b([0-9A-F]{4}) ([A-Z0-9_?]+)$', line)
        if match:
            result[match[2]] = int(match[1], 16)
    return result


def segments(path):
    """Yield (load_address, bytes) for validated XEX segments; end addresses are inclusive."""
    blob = path.read_bytes()
    pos = 0
    while pos < len(blob):
        # XEX allows $FFFF markers before the first or a later segment header.
        if blob[pos:pos+2] == b'\xff\xff':
            pos += 2
            continue
        assert pos + 4 <= len(blob)
        start = int.from_bytes(blob[pos:pos+2], 'little')
        end = int.from_bytes(blob[pos+2:pos+4], 'little')
        pos += 4
        assert end >= start and pos + end - start + 1 <= len(blob)
        # The XEX end address is inclusive, unlike a Python slice endpoint.
        yield start, blob[pos:pos+end-start+1]
        pos += end-start+1


def load_program():
    """Load XEX segments into zero-filled 64 KB memory without executing entry vectors."""
    mem = [0] * 65536
    for addr, data in segments(ROOT / 'build/full_disk_archiver.xex'):
        mem[addr:addr+len(data)] = data
    return mem


def word(mem, addr, value=None):
    """Read or write a little-endian 16-bit value in emulated memory."""
    if value is None:
        return mem[addr] | mem[addr+1] << 8
    mem[addr:addr+2] = [value & 255, value >> 8]


def rts(cpu):
    """Finish an intercepted subroutine using the 6502 RTS stack/PC convention."""
    # JSR pushes the address before the next instruction; RTS adds one.
    cpu.pc = (cpu.stPopWord() + 1) & 65535
