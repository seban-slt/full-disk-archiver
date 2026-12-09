#!/usr/bin/env python3
"""Execute FDA's actual 6502 codec and disk/file loops in Py65.

Machine replaces CIO/SIO, keyboard input and time waits with deterministic
Python callbacks. FDA's buffering, retries and stack unwinding still execute
as 6502 instructions. This does not model drive mechanics or SIO wire timing.
Build first, then run with Py65; see ../docs/TESTING.md.
"""

import json
import hashlib
import random
import sys
import unittest

from py65.devices.mpu6502 import MPU
from support import ROOT, load_program, read_labels, rts, word

sys.path.insert(0, str(ROOT))
from recover_fda import GEOMETRIES, decode
from fda import encode, encode_sector

LABELS = read_labels()
MEMORY = load_program()
COUNTS = {}


def status(cpu, value):
    """Emulate the OS result in Y and N/Z flags, preserving the other CPU flags."""
    cpu.y = value
    # N reflects an error status (high bit set); Z mirrors a zero status byte.
    cpu.p = (cpu.p & ~0x82) | (value & 0x80) | (2 if not value else 0)


def percom(density):
    """Return the 12-byte drive-geometry block used by FDA for one geometry index."""
    return bytes((
        [40, 40, 40, 40, 80][density],  # Tracks per side.
        1,                              # Step rate used by the FDA template.
        0, 26 if density == 1 else 18,  # Sectors per track, high byte first.
        1 if density >= 3 else 0,       # Number of sides minus one.
        0 if density == 0 else 4,       # FM for SD, MFM otherwise.
        1 if density >= 2 else 0,       # Sector size, high byte first.
        0 if density >= 2 else 128,
        0, 0, 0, 0,                     # Unused fields in this template.
    ))


def sample_disk(density, zeros=False):
    """Return deterministic sector byte strings, optionally an entirely zero disk."""
    count, size = GEOMETRIES[density]
    rng = random.Random(1993 + density)
    sectors = []
    for number in range(count):
        length = 128 if number < 3 else size
        kind = number % 6
        if zeros or kind == 0:
            data = bytes(length)
        elif kind == 1:
            data = b'A' * (length - 1) + b'B'
        elif kind == 2:
            data = bytes(range(length))
        elif kind == 3:
            data = bytes([number & 255]) * length
        elif kind == 4:
            data = bytes(rng.randrange(256) for _ in range(length))
        else:
            data = bytes([0, 1, 254, 255]) * (length // 4)
        sectors.append(data)
    return sectors


class Machine:
    """Run the real file/disk loops with a DOS-like CIO and virtual drives.

    Only CIO, SIO, keyboard/time waits and filename entry are intercepted.
    Buffering, geometry, format selection, retry/error paths and stack unwinding
    execute as 6502 instructions. The mock CIO deliberately changes the DCB.
    """

    def __init__(self, capacity=0x8500):
        """Set up memory, archive storage and optional I/O failure injection points."""
        self.cpu = MPU(memory=MEMORY.copy())
        self.mem = self.cpu.memory
        self.capacity = capacity
        # MEMLO ($02E7) sets the simulated DOS allocation boundary.
        word(self.mem, 0x2e7, LABELS['FILE_BUFFER_LIMIT'] - capacity)
        word(self.mem, LABELS['FILE_BUFFER_CAPACITY'], capacity)
        self.archive = bytearray()
        self.source = []
        self.written = []
        self.read_fail = None
        self.write_fail = None
        self.cio_fail = None
        self.cio_write_fail = None
        self.close_fail = False

    def run(self, operation, density, packed=True, same_drive=False):
        """Execute pack or restore until it returns to the menu or sentinel.

        capacity can force frequent buffer flushes/refills; same_drive exercises
        swap prompts. Preserve archive/source inputs but reset per-operation logs.
        """
        self.operation = operation
        self.density = density
        self.cursor = 0
        self.commands = []
        self.error = None
        self.formats = []
        self.cio_reads = self.cio_writes = 0
        self.written = []
        # Destination deliberately starts with different geometry.
        self.destination_percom = percom((density + 1) % 5)
        self.mem[LABELS['SOURCE_DRIVE']] = ord('1')
        self.mem[LABELS['DESTINATION_DRIVE']] = ord('1' if same_drive else '2')
        self.mem[LABELS['COMPRESSION_ENABLED']] = int(packed)
        self.cpu.sp = 255
        self.mem[LABELS['MENU_STACK_POINTER']] = 255
        self.cpu.p = 0x30
        # Synthetic caller: RTS lands at $0200. A fresh stack exposes leaked frames.
        self.cpu.stPushWord(0x01ff)
        entry = 'CREATE_ARCHIVE' if operation == 'pack' else 'RESTORE_ARCHIVE'
        self.cpu.pc = LABELS[entry]
        template_address = LABELS['PERCOM_DCB_TEMPLATE']
        template = bytes(self.mem[template_address:template_address+12])
        for _ in range(200000000):
            pc = self.cpu.pc
            if pc in (LABELS['MAIN_MENU'], 0x0200):
                assert bytes(self.mem[template_address:template_address+12]) == template
                assert self.cpu.sp == 255, f'Stack leaked: {self.cpu.sp:02x}'
                return
            if pc in (LABELS['PROMPT_FILENAME'], LABELS['PROMPT_FILENAME?SET_DRIVE']):
                self.cpu.p &= ~1
                rts(self.cpu)
            elif pc in (LABELS['WAIT_KEY'], LABELS['WAIT_FRAME'],
                        LABELS['PLAY_COMPLETION_TONE'], LABELS['ALERT_AND_WAIT']):
                rts(self.cpu)
            elif pc == LABELS['ABORT_IO_ERROR']:
                self.error = ('io', self.cpu.y)
                self.cpu.step()
            elif pc == LABELS['ABORT_WITH_MESSAGE']:
                self.error = ('message', word(self.mem, LABELS['MESSAGE_LMS']))
                self.cpu.step()
            elif pc == 0xe456:
                self.cio()
            elif pc == 0xe459:
                self.sio()
            else:
                self.cpu.step()
        raise AssertionError(f'Instruction budget exceeded at ${self.cpu.pc:04x}')

    def cio(self):
        """Simulate IOCB #1 file I/O, including short reads, errors and DCB clobbering."""
        m, c = self.mem, self.cpu
        # IOCB #1: command $0352, buffer $0354/5, length $0358/9, mode $035A.
        # CIO commands here are OPEN=3, GET=7, PUT=11 and CLOSE=12.
        command = m[0x352]
        length = word(m, 0x358)
        addr = word(m, 0x354)
        value = 1
        if command == 3:
            self.cursor = 0
            if m[0x35a] == 8:
                self.archive.clear()
        elif command == 7:
            self.cio_reads += 1
            if self.cio_fail == self.cio_reads:
                value = 144
                word(m, 0x358, 0)
            elif length:
                part = self.archive[self.cursor:self.cursor+length]
                m[addr:addr+len(part)] = part
                self.cursor += len(part)
                word(m, 0x358, len(part))
                if len(part) < length:
                    value = 136
            elif self.cursor < len(self.archive):
                c.a = self.archive[self.cursor]
                self.cursor += 1
            else:
                value = 136
        elif command == 11:
            assert length, 'Zero-length CIO PUT would append an unintended byte'
            self.cio_writes += 1
            if self.cio_write_fail == self.cio_writes:
                value = 144
            else:
                self.archive.extend(m[addr:addr+length])
        elif command == 12 and self.close_fail:
            value = 144
        elif command != 12:
            raise AssertionError(f'Unexpected CIO command {command}')
        # A DOS file read may reuse the global disk DCB. Deliberately clobber it
        # so a lost restore-after-refill step cannot pass this test by accident.
        m[0x300:0x30c] = [0x31, 1, ord('R'), 0x40, 0, 0x18, 6, 0, 128, 0, 10, 0]
        status(c, value)
        rts(c)

    def sio(self):
        """Simulate status/PERCOM/format/sector commands from the OS DCB."""
        m, c = self.mem, self.cpu
        # DCB: command $0302, buffer $0304/5, byte count $0308/9, sector $030A/B.
        command = chr(m[0x302])
        addr, length, sector = (word(m, a) for a in (0x304, 0x308, 0x30a))
        self.commands.append((command, length, sector))
        value = 1
        # S reads status; N/O read/write PERCOM geometry; ! formats;
        # R/P read/write a sector.
        if command == 'S':
            assert length == 4
            m[addr:addr+4] = [0, 0xff, 0xe0, 0]
        elif command == 'N':
            assert length == 12
            data = percom(self.density) if self.operation == 'pack' else self.destination_percom
            m[addr:addr+12] = data
        elif command == 'O':
            assert length == 12
            self.destination_percom = bytes(m[addr:addr+12])
            assert self.destination_percom == percom(self.density)
        elif command == '!':
            expected = 128 if self.density < 2 else 256
            assert length == expected, (self.density, length)
            self.formats.append(self.destination_percom)
            m[addr:addr+length] = [255] * length
        elif command == 'R':
            assert self.operation == 'pack'
            if sector == self.read_fail:
                value = 144
            else:
                data = self.source[sector - 1]
                assert length == len(data) and addr == LABELS['SECTOR_BUFFER']
                m[addr:addr+length] = data
        elif command == 'P':
            if sector == self.write_fail:
                value = 144
            else:
                assert sector == len(self.written) + 1
                assert length == (128 if sector <= 3 else GEOMETRIES[self.density][1])
                assert addr == LABELS['SECTOR_BUFFER']
                self.written.append(bytes(m[addr:addr+length]))
        else:
            raise AssertionError(f'Unexpected SIO {command!r}')
        status(c, value)
        rts(c)


class FDATests(unittest.TestCase):
    """Check complete operations, exact buffering boundaries, retries and stack cleanup."""

    def test_all_geometries_pack_modes_and_repeated_operations(self):
        machine = Machine(capacity=721)
        for density in range(5):
            for packed in (False, True):
                with self.subTest(density=density, packed=packed):
                    sectors = sample_disk(density)
                    machine.source = sectors
                    machine.run('pack', density, packed)
                    self.assertIsNone(machine.error)
                    archive = encode(b''.join(sectors), density, packed=packed)
                    self.assertEqual(bytes(machine.archive), archive)
                    self.assertEqual(decode(archive).payload, b''.join(sectors))
                    machine.archive = bytearray(archive)
                    for same in (False, True):
                        machine.run('restore', density, same_drive=same)
                        self.assertIsNone(machine.error)
                        self.assertEqual(machine.written, sectors)
                        self.assertEqual(machine.formats, [percom(density)])
                        self.assertGreater(machine.cio_reads, 9)
        COUNTS['full_disk_pack_restore_scenarios'] = 20

    def test_exact_buffer_flush_does_not_append_a_byte(self):
        machine = Machine(capacity=365)
        machine.source = sample_disk(0, zeros=True)
        machine.run('pack', 0)
        self.assertIsNone(machine.error)
        self.assertEqual(len(machine.archive), 730)
        self.assertEqual(machine.cio_writes, 2)
        self.assertEqual(decode(machine.archive).payload, bytes(720 * 128))

    def test_io_errors_retry_and_unwind(self):
        machine = Machine()
        machine.source = sample_disk(0)
        machine.read_fail = 5
        machine.run('pack', 0)
        self.assertEqual(machine.error, ('io', 144))
        self.assertEqual(sum(cmd == ('R', 128, 5) for cmd in machine.commands), 3)
        machine.read_fail = None
        machine.run('pack', 0)
        self.assertIsNone(machine.error)
        machine.write_fail = 5
        machine.run('restore', 0)
        self.assertEqual(machine.error, ('io', 144))
        self.assertEqual(len(machine.written), 4)
        self.assertEqual(sum(cmd == ('P', 128, 5) for cmd in machine.commands), 3)
        machine.write_fail = None
        machine.cio_fail = 9  # first bulk archive read, after eight header bytes
        machine.run('restore', 0)
        self.assertEqual(machine.error, ('io', 144))
        self.assertEqual(machine.written, [])

    def test_truncation_and_invalid_run_abort(self):
        valid = b'FDA1.0\x00\x01' + bytes(720) + bytes(2)
        for blob in (valid[:4], valid[:8], valid[:-1],
                     valid[:6] + b'\x05' + valid[7:],
                     valid[:7] + b'\x02' + valid[8:],
                     valid[:8] + b'\xff\xff\x81A' + valid[9:],
                     valid[:8] + b'\xff\xff\x00A' + valid[9:]):
            with self.subTest(header=blob[:12], length=len(blob)):
                machine = Machine(capacity=29)
                machine.archive = bytearray(blob)
                machine.run('restore', 0)
                self.assertIsNotNone(machine.error)

    def test_archive_write_and_close_errors_are_reported(self):
        machine = Machine(capacity=721)
        machine.source = sample_disk(0)
        machine.cio_write_fail = 1
        machine.run('pack', 0)
        self.assertEqual(machine.error, ('io', 144))
        machine.cio_write_fail = None
        machine.close_fail = True
        machine.run('pack', 0)
        self.assertEqual(machine.error, ('io', 144))
        machine.close_fail = False
        machine.run('pack', 0)
        self.assertIsNone(machine.error)


def audit_codec():
    """Compare Atari/Python encoding, decoding, framing and checksums for every sector case."""
    from codec_cases import Codec, corpus, reference_decode
    codec = Codec('fda', MEMORY,
                  LABELS['CREATE_ARCHIVE?ENCODE_SECTOR'],
                  LABELS['CREATE_ARCHIVE?SECTOR_DONE'], LABELS['WRITE_ARCHIVE_BYTE'],
                  LABELS['RESTORE_ARCHIVE?DECODE_SECTOR'],
                  LABELS['RESTORE_ARCHIVE?WRITE_SECTOR'], LABELS['READ_ARCHIVE_BYTE'])
    count = 0
    for _, description, data in corpus():
        encoded, checksum = codec.encode(data)
        assert encode_sector(data) == encoded, description
        decoded, consumed = codec.decode(encoded, len(data))
        assert decoded == data and consumed == len(encoded), description
        assert checksum == sum(data) & 65535, description
        reference = reference_decode(encoded)
        assert reference is None or reference == data, description
        count += 1
    COUNTS['codec_boundary_cases'] = count
    print(f'Codec: {count} cases; Python/6502 encoders identical; '
          'no data, framing or checksum failures.', flush=True)


if __name__ == '__main__':
    audit_codec()
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(FDATests))
    (ROOT / 'build/cpu_tests.json').write_text(json.dumps(
        dict(COUNTS, successful=result.wasSuccessful(), tests=result.testsRun,
             xex_sha256=hashlib.sha256((ROOT/'build/full_disk_archiver.xex').read_bytes()).hexdigest()),
        indent=2)+'\n')
    raise SystemExit(not result.wasSuccessful())
