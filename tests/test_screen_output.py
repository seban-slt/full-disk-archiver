"""Test Screen OFF, progress scaling and display restoration in the CPU harness.

DisplayMachine samples memory at CIO/SIO boundaries; unlike Altirra tests,
it cannot observe real DMA or a rendered frame. It verifies register values,
sector-by-sector progress and cleanup after failures. See ../docs/TESTING.md.
"""

import unittest

from test_fda_cpu import LABELS, Machine, sample_disk
from fda import encode
from support import word
from recover_fda import GEOMETRIES


class DisplayMachine(Machine):
    """Record display/progress memory at file and disk I/O boundaries."""

    def __init__(self, enabled):
        super().__init__(capacity=721)
        self.mem[LABELS['SCREEN_ENABLED']] = int(enabled)
        # SDMCTL is the OS DMA shadow. Distinct initial colours/priority below
        # make incomplete display restoration observable after a transfer.
        self.mem[0x22F] = 0x21
        self.sector_dma = []
        self.chunk_dma = []
        self.header_dma = []
        self.positions = []
        self.colors = []
        self.shapes = []
        self.mem[0x2C0:0x2C3] = [0x22, 0x44, 0x66]
        self.mem[0x26F] = 0x20

    def cio(self):
        """Distinguish single-byte header reads from buffered archive reads."""
        if self.mem[0x352] == 7:
            samples = self.chunk_dma if word(self.mem, 0x358) else self.header_dma
            samples.append(self.mem[0x22F])
        super().cio()

    def sio(self):
        # Archive creation also reads PERCOM/status, before screen blanking.
        """Sample DMA shadow, marker position, colours and shapes during sector transfers."""
        if self.mem[0x302] == ord('P') or (
                self.operation == 'pack' and self.mem[0x302] == ord('R')):
            self.sector_dma.append(self.mem[0x22F])
            # HPOSP0=$D000; PCOLR0-2=$02C0-$02C2; GRAFP0-2=$D00D-$D00F.
            self.positions.append(self.mem[0xD000])
            self.colors.append(tuple(self.mem[0x2C0:0x2C3]))
            self.shapes.append(tuple(self.mem[0xD00D:0xD010]))
        super().sio()


class ScreenOutputTests(unittest.TestCase):
    """Check transfer visibility, progress arithmetic and cleanup after success/errors."""

    def test_both_directions_keep_setting_and_restore_display(self):
        blocks = sample_disk(0)
        expected = encode(b''.join(blocks), 0)
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                machine = DisplayMachine(enabled)
                machine.source = blocks
                machine.run('pack', 0, same_drive=True)
                self.assertIsNone(machine.error)
                self.assertEqual(bytes(machine.archive), expected)
                self.assertEqual(set(machine.sector_dma), {0x21 if enabled else 0})
                self.assertEqual(machine.mem[0x22F], 0x21)
                self.assert_progress(machine, enabled, 0xCA)
                machine.sector_dma.clear()
                machine.positions.clear()
                machine.colors.clear()
                machine.shapes.clear()
                machine.run('restore', 0, same_drive=True)
                self.assertIsNone(machine.error)
                self.assertEqual(machine.written, blocks)
                self.assertEqual(set(machine.sector_dma), {0x21 if enabled else 0})
                self.assertEqual(machine.mem[0x22F], 0x21)
                self.assertEqual(machine.mem[LABELS['SCREEN_ENABLED']], int(enabled))
                self.assertEqual(set(machine.header_dma), {0x21})
                self.assertEqual(set(machine.chunk_dma), {0x21 if enabled else 0})
                self.assertEqual(machine.mem[0xD00D:0xD010], [0, 0, 0])
                self.assertEqual(machine.mem[0x2C0:0x2C3], [0x22, 0x44, 0x66])
                self.assertEqual(machine.mem[0x26F], 0x20)
                self.assert_progress(machine, enabled, 0x26)

    def assert_progress(self, machine, enabled, color):
        """Check sampled progress and restoration of the pre-transfer display state."""
        # The transfer must restore saved colours/priority and hide the markers.
        self.assertEqual(machine.mem[0xD00D:0xD010], [0, 0, 0])
        self.assertEqual(machine.mem[0x2C0:0x2C3], [0x22, 0x44, 0x66])
        self.assertEqual(machine.mem[0x26F], 0x20)
        if enabled:
            self.assertEqual(set(machine.colors), {(0x22, 0x44, 0x66)})
            self.assertEqual(set(machine.shapes), {(0, 0, 0)})
        else:
            self.assertEqual(set(machine.colors), {(color, 8, 8)})
            self.assertEqual(set(machine.shapes), {(0xC0, 0xC0, 0xC0)})
            self.assertEqual(machine.positions, [64 + n * 128 // 720 for n in range(720)])
            self.assertEqual(machine.mem[0xD000], 192)

    def test_uncompressed_read_has_green_progress(self):
        machine = DisplayMachine(False)
        machine.source = sample_disk(0)
        machine.run('pack', 0, packed=False, same_drive=True)
        self.assertIsNone(machine.error)
        self.assertEqual(bytes(machine.archive), encode(b''.join(machine.source), 0, packed=False))
        self.assert_progress(machine, False, 0xCA)

    def test_read_error_does_not_advance_progress_on_retries(self):
        machine = DisplayMachine(False)
        machine.source = sample_disk(0)
        machine.read_fail = 10
        machine.run('pack', 0)
        self.assertEqual(machine.error, ('io', 144))
        self.assertEqual(machine.positions, [64 + n * 128 // 720 for n in range(9)] + [65] * 3)
        self.assertEqual(machine.mem[LABELS['PROGRESS_POSITION']], 65)
        self.assertEqual(machine.mem[0x22F], 0x21)
        self.assertEqual(machine.mem[0xD00D:0xD010], [0, 0, 0])
        self.assertEqual(machine.mem[0x2C0:0x2C3], [0x22, 0x44, 0x66])
        self.assertEqual(machine.mem[0x26F], 0x20)

    def test_restore_error_makes_display_visible(self):
        machine = DisplayMachine(False)
        machine.archive = bytearray(encode(b''.join(sample_disk(0)), 0))
        machine.write_fail = 5
        machine.run('restore', 0)
        self.assertEqual(machine.error, ('io', 144))
        self.assertEqual(set(machine.sector_dma), {0})
        self.assertEqual(machine.mem[0x22F], 0x21)
        self.assertEqual(machine.mem[LABELS['SCREEN_ENABLED']], 0)
        self.assertEqual(machine.mem[0xD00D:0xD010], [0, 0, 0])
        self.assertEqual(machine.mem[LABELS['PROGRESS_POSITION']], 64)

    def test_first_chunk_error_restores_display_and_colors(self):
        machine = DisplayMachine(False)
        machine.archive = bytearray(encode(b''.join(sample_disk(0)), 0))
        machine.cio_fail = 9  # Eight validated header bytes, then the first buffer.
        machine.run('restore', 0)
        self.assertEqual(machine.error, ('io', 144))
        self.assertEqual(machine.chunk_dma, [0])
        self.assertEqual(machine.positions, [])
        self.assertEqual(machine.mem[0x22F], 0x21)
        self.assertEqual(machine.mem[0xD00D:0xD010], [0, 0, 0])
        self.assertEqual(machine.mem[0x2C0:0x2C3], [0x22, 0x44, 0x66])
        self.assertEqual(machine.mem[0x26F], 0x20)

    def test_progress_scales_exactly_for_every_disk_geometry(self):
        cycles = set()
        for density, (count, _) in enumerate(GEOMETRIES):
            machine = DisplayMachine(False)
            cpu, mem = machine.cpu, machine.mem
            word(mem, LABELS['DISK_SECTOR_COUNT'], count)
            mem[LABELS['PROGRESS_SHAPE']] = 0xC0
            mem[LABELS['PROGRESS_POSITION']] = 64
            word(mem, LABELS['PROGRESS_REMAINDER'], 0)
            for sector in range(1, count + 1):
                cpu.stPushWord(0x1FF)
                cpu.pc = LABELS['ADVANCE_TRANSFER_PROGRESS']
                cpu.x, cpu.y = 0x36, 0x79
                before = cpu.processorCycles
                while cpu.pc != 0x200:
                    cpu.step()
                cycles.add(cpu.processorCycles - before + 6)  # Include caller JSR.
                # Integer progress maps all sectors into the inclusive x=64..192 interval.
                self.assertEqual(mem[LABELS['PROGRESS_POSITION']], 64 + sector * 128 // count,
                                 (density, sector))
                self.assertEqual((cpu.x, cpu.y), (0x36, 0x79))
            self.assertEqual(mem[0xD000], 192)
            self.assertEqual(word(mem, LABELS['PROGRESS_REMAINDER']), 0)
        print(f'Progress update incl. JSR: {min(cycles)}-{max(cycles)} CPU cycles/sector')


if __name__ == '__main__':
    unittest.main()
