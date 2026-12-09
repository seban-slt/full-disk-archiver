"""6502 codec harness, independent token decoder and deterministic sector cases.

The 46,688 cases cover every single-run length and placement in 128/256-byte
sectors, marker selection, constant sectors and reproducible random data.
Byte I/O is intercepted; encoder/decoder instructions execute in Py65.
See ../docs/FORMAT.md for tokens and ../docs/TESTING.md for the test layers.
"""

import random

from py65.devices.mpu6502 import MPU
from support import rts, word


class Codec:
    """Execute one sector at a time between caller-supplied assembly labels.

    entry/end delimit encoding; put intercepts emitted bytes. dec_entry/dec_end
    and get do the same for decoding. Each direction owns a separate CPU/memory.
    The fixed workspace addresses below match src/full_disk_archiver.xsm.
    """

    def __init__(self, name, memory, entry, end, put, dec_entry, dec_end, get):
        self.name = name
        self.encoder = MPU(memory=memory.copy())
        self.decoder = MPU(memory=memory.copy())
        self.entry, self.end, self.put = entry, end, put
        self.dec_entry, self.dec_end, self.get = dec_entry, dec_end, get

    def encode(self, data):
        """Return (encoded_record, checksum) while intercepting archive-byte writes."""
        cpu = self.encoder
        cpu.reset()
        cpu.pc = self.entry
        mem = cpu.memory
        mem[0x400:0x400+len(data)] = data
        # Workspace: sector buffer $0400, DCB byte count $0308, FDA checksum $009A.
        word(mem, 0x308, len(data))
        word(mem, 0x9a, 0)
        encoded = bytearray()
        for _ in range(30000):
            if cpu.pc == self.end:
                return bytes(encoded), word(mem, 0x9a)
            if cpu.pc == self.put:
                encoded.append(cpu.a)
                rts(cpu)
            else:
                cpu.step()
        raise AssertionError('Encoder instruction limit')

    def decode(self, encoded, size):
        """Return (sector_bytes, input_bytes_consumed), rejecting reads past the record."""
        cpu = self.decoder
        cpu.reset()
        cpu.pc = self.dec_entry
        word(cpu.memory, 0x308, size)
        pos = 0
        for _ in range(30000):
            if cpu.pc == self.dec_end:
                return bytes(cpu.memory[0x400:0x400+size]), pos
            if cpu.pc == self.get:
                if pos == len(encoded):
                    raise AssertionError('Decoder read past encoded sector')
                cpu.a = encoded[pos]
                pos += 1
                # Intercepted reads must reproduce LDA-style N/Z flags, not just accumulator A.
                cpu.p = (cpu.p & ~0x82) | (cpu.a & 0x80) | (2 if cpu.a == 0 else 0)
                rts(cpu)
            else:
                cpu.step()
        raise AssertionError('Decoder instruction limit')


def reference_decode(encoded):
    """Expand all tokens independently of the expected sector length.

    Used only on encoder output. Return None for a zero tag, whose length is
    not encoded in the record. This helper is not the strict archive validator.
    """
    marker = encoded[0]
    if marker == 0:
        return None  # zero sector: length comes from disk geometry
    if marker == 1:
        return encoded[1:]
    result = bytearray()
    pos = 1
    while pos < len(encoded):
        value = encoded[pos]
        pos += 1
        if value == marker:
            count, value = encoded[pos:pos+2]
            pos += 2
            result.extend([value] * count)
        else:
            result.append(value)
    return bytes(result)


def corpus():
    """Yield (category, description, sector_bytes) in a stable, reproducible order."""
    for size in (128, 256):
        # Every run length at every possible start, with distinct neighbours.
        for length in range(1, size + 1):
            background = bytes(0x12 if i & 1 else 0x34 for i in range(size))
            for start in range(size - length + 1):
                yield ('run_position', f'n={size},len={length},start={start}',
                       background[:start] + b'A' * length + background[start+length:])
        for value in range(256):
            yield 'constant', f'n={size},value={value}', bytes([value]) * size
        rng = random.Random(1993 + size)
        for case in range(2000):
            # Includes random full-alphabet data and frequent short/long runs.
            if case % 2:
                data = bytes(rng.randrange(256) for _ in range(size))
            else:
                data = bytearray()
                while len(data) < size:
                    data.extend([rng.randrange(256)] * rng.randrange(1, 80))
                data = bytes(data[:size])
            yield 'random', f'n={size},case={case}', data
    # Exercise every marker candidate, including the reserved values 0 and 1.
    for missing in range(256):
        data = bytes(v for v in range(256) if v != missing)
        data += data[:1]
        yield 'alphabet_missing_one', f'missing={missing}', data
    for value in range(256):
        for start in (0, 1):
            other = bytes([(value + 1) & 255])
            data = other + bytes([value])*255 if start else bytes([value])*255 + other
            yield 'long_run_values', f'value={value},start={start}', data
    rng = random.Random(6502)
    for case in range(256):
        data = list(range(256))
        rng.shuffle(data)
        yield 'all_values', f'permutation={case}', bytes(data)
