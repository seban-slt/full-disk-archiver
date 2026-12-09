"""Test format selection, the TOMS drive mask and IRQ register preservation.

Py65 executes the real handler with synthetic POKEY/PIA inputs. These tests
check handler decisions and CPU cycles, not serial timing in a drive model.
FormatMachine extends the CIO/SIO harness from test_fda_cpu.py.
Build/setup: ../docs/TESTING.md; menu behaviour: ../README.md.
"""

import unittest

from py65.devices.mpu6502 import MPU
from test_fda_cpu import LABELS, MEMORY, Machine, percom, sample_disk, status
from support import rts, word
from fda import encode


def call(cpu, address):
    """Run a subroutine with a synthetic return address and a bounded instruction budget."""
    # The artificial JSR return address makes RTS stop at $0200.
    cpu.stPushWord(0x1FF)
    cpu.pc = address
    for _ in range(10000):
        if cpu.pc == 0x200:
            return
        cpu.step()
    raise AssertionError(f'Routine did not return: {cpu.pc:04x}')


def irq_frame(memory, device, command, cpu=None):
    """Run output-ready/output-complete IRQ paths for a command frame.

    Return the command-frame AUX2 turbo marker and AUDF3 divisor. The chained
    OS handler is replaced by a sentinel, so no serial hardware is simulated.
    """
    if cpu is None:
        cpu = MPU(memory=memory.copy())
    m = cpu.memory
    word(m, LABELS['TOMS_IRQ?CHAIN_IRQ'] + 1, 0x200)
    # OS command frame at $023A: device, command, AUX1, AUX2.
    # PACTL bit 3 selects the command phase; IRQST bits 4/3 are active-low.
    m[0x23A:0x23E] = [device, ord(command), 0, 0]
    m[0xD303], m[0x10], m[0x3B], m[0xD204] = 0, 8, 1, 0x28
    # Trigger output-ready, then output-complete. The handler may mark AUX2
    # and switch AUDF3 ($D204) to the turbo divisor after the command frame.
    for irqst in (0xEF, 0xF7):
        m[0xD20E] = irqst
        cpu.a, cpu.x, cpu.y = 0x55, 0x76, 0x98
        cpu.p = 0x2C  # D remains set: the IRQ must not depend on binary ADC/SBC.
        cpu.pc = LABELS['TOMS_IRQ']
        for _ in range(100):
            if cpu.pc == 0x200:
                break
            cpu.step()
        else:
            raise AssertionError('IRQ did not chain to the OS')
        assert (cpu.a, cpu.x, cpu.y, cpu.sp) == (0x55, 0x76, 0x98, 255)
        assert cpu.p & 8
    return m[0x23D], m[0xD204]


class FormatMachine(Machine):
    """Extend virtual-drive SIO with geometry matching, readability and format failures."""

    def __init__(self, mode, toms, matching, fail=False, unreadable=False):
        super().__init__(capacity=721)
        self.matching, self.fail, self.unreadable = matching, fail, unreadable
        self.mem[LABELS['FORMAT_MODE']] = mode
        self.mem[LABELS['TOMS_ENABLED']] = toms
        self.original_irq = LABELS['TOMS_IRQ'] if toms else 0xC030
        word(self.mem, 0x216, self.original_irq)
        self.format_frames = []

    def sio(self):
        """Observe format IRQ selection, inject requested failures, then delegate normal I/O."""
        m, c = self.mem, self.cpu
        command = chr(m[0x302])
        if command == 'N' and self.matching:
            self.destination_percom = percom(self.density)
        if command == 'R' and self.operation == 'restore':
            assert word(m, 0x30A) == 1 and word(m, 0x308) == 128
            self.commands.append(('R', 128, 1))
            status(c, 144 if self.unreadable else 1)
            rts(c)
            return
        if command == '!':
            assert word(m, 0x30A) == 0
            vector = word(m, 0x216)
            frame = irq_frame(m, 0x30 + m[0x301], '!') if vector == LABELS['TOMS_IRQ'] else (0, 0x28)
            self.format_frames.append(frame)
            if self.fail:
                status(c, 144)
                rts(c)
                return
        else:
            assert word(m, 0x216) == self.original_irq, command
        super().sio()


class FormatModeTests(unittest.TestCase):
    """Check menu selection, all mask/device combinations, IRQ state and selector cycles."""

    def test_auto_shortcut_and_forced_format_independent_of_toms(self):
        blocks = sample_disk(0, zeros=True)
        for mode in range(3):
            for toms in (0, 1):
                for matching in (False, True):
                    with self.subTest(mode=mode, toms=toms, matching=matching):
                        machine = FormatMachine(mode, toms, matching)
                        machine.archive = bytearray(encode(b''.join(blocks), 0))
                        machine.run('restore', 0)
                        self.assertIsNone(machine.error)
                        self.assertEqual(machine.written, blocks)
                        formatted = mode != 0 or not matching
                        self.assertEqual(len(machine.formats), int(formatted))
                        self.assertEqual(machine.format_frames,
                                         ([(0x80, 6) if mode == 2 else (0, 0x28)] if formatted else []))
                        self.assertEqual(word(machine.mem, 0x216), machine.original_irq)
                        self.assertEqual(machine.mem[LABELS['TOMS_ENABLED']], toms)

    def test_explicit_formats_all_geometries_and_failure_unwinds(self):
        for density in range(5):
            for mode in (1, 2):
                for fail in (False, True):
                    with self.subTest(density=density, mode=mode, fail=fail):
                        machine = FormatMachine(mode, density & 1, True, fail=fail)
                        blocks = sample_disk(density, zeros=True)
                        machine.archive = bytearray(encode(b''.join(blocks), density))
                        machine.run('restore', density)
                        self.assertEqual(machine.error, ('io', 144) if fail else None)
                        self.assertEqual(machine.written, [] if fail else blocks)
                        self.assertEqual(word(machine.mem, 0x216), machine.original_irq)
                        self.assertEqual(machine.mem[LABELS['FORMAT_MODE']], mode)
                        if fail:
                            field = LABELS['MSG_IO_ERROR'] + 20
                            self.assertEqual(bytes(v & 127 for v in machine.mem[field:field+3]), b'144')

    def test_auto_formats_matching_but_unreadable_disk(self):
        machine = FormatMachine(0, 0, True, unreadable=True)
        machine.archive = bytearray(encode(bytes(720 * 128), 0))
        machine.run('restore', 0)
        self.assertIsNone(machine.error)
        self.assertEqual(machine.formats, [percom(0)])

    def test_irq_format_override_and_unchanged_sector_selection(self):
        for mode in range(3):
            for mask in (0, 1, 2, 0x12, 0x80, 0xff):
                memory = MEMORY.copy()
                memory[LABELS['FORMAT_MODE']] = mode
                memory[LABELS['TOMS_DRIVE_MASK']] = mask
                cpu = MPU(memory=memory)
                for device in range(256):
                    selected = 0x31 <= device <= 0x38 and mask & (1 << (device - 0x31))
                    for command in ('!', 'P'):
                        turbo = (mode == 2 if command == '!' and mode else selected)
                        expected = (0x80, 6) if turbo else (0, 0x28)
                        self.assertEqual(irq_frame(memory, device, command, cpu), expected,
                                         (mode, mask, device, command))

    def test_all_drive_masks_and_device_ids(self):
        cpu = MPU(memory=MEMORY.copy())
        for mask in range(256):
            cpu.memory[LABELS['TOMS_DRIVE_MASK']] = mask
            for device in range(256):
                selected = 0x31 <= device <= 0x38 and mask & (1 << (device - 0x31))
                self.assertEqual(irq_frame(cpu.memory, device, 'R', cpu),
                                 (0x80, 6) if selected else (0, 0x28), (mask, device))

    def test_selector_cycles_and_data_irq_bypass(self):
        for mask in (0, 2, 0xff):
            cpu = MPU(memory=MEMORY.copy())
            m = cpu.memory
            m[LABELS['TOMS_DRIVE_MASK']] = mask
            word(m, LABELS['TOMS_IRQ?CHAIN_IRQ'] + 1, 0x200)
            for device in range(0x31, 0x39):
                for command_active in (False, True):
                    m[0x23A:0x23E] = [device, ord('P'), 0, 0]
                    m[0xD20E], m[0xD303] = 0xEF, 0 if command_active else 8
                    cpu.a, cpu.x, cpu.y = 0x55, 0x76, 0x98
                    cpu.pc = LABELS['TOMS_IRQ']
                    begin = end = None
                    for _ in range(100):
                        if cpu.pc == LABELS['TOMS_IRQ?CHECK_DRIVE']:
                            begin = cpu.processorCycles
                        if begin is not None and end is None and cpu.pc in (
                                LABELS['TOMS_IRQ?MARK_TURBO'], LABELS['TOMS_IRQ?EXIT_IRQ']):
                            end = cpu.processorCycles
                        if cpu.pc == 0x200:
                            break
                        cpu.step()
                    else:
                        self.fail('IRQ did not chain')
                    self.assertEqual((cpu.a, cpu.x, cpu.y, cpu.sp), (0x55, 0x76, 0x98, 255))
                    if command_active:
                        self.assertEqual(end - begin, 30 if mask & (1 << (device - 0x31)) else 31)
                    else:
                        self.assertIsNone(begin)
                        self.assertEqual(m[0x23D], 0)

    def test_drive_editor_and_global_toggle_preserve_selection(self):
        cpu = MPU(memory=MEMORY.copy())
        m = cpu.memory
        original_irq = 0xC030
        word(m, LABELS['TOMS_IRQ?CHAIN_IRQ'] + 1, original_irq)
        word(m, 0x216, original_irq)
        field = LABELS['TOMS_DRIVES_VALUE']
        self.assertEqual(field, LABELS['SCREEN_LAYOUT'] + 16 * 32 + 9)
        self.assertEqual(bytes(m[field:field+8]), b'1-------')

        def edit(keys, mask, display):
            pending = iter(keys + '\x9b')
            cpu.stPushWord(0x1FF)
            cpu.pc = LABELS['SELECT_TOMS_DRIVES']
            for _ in range(5000):
                if cpu.pc == 0x200:
                    break
                if cpu.pc == LABELS['WAIT_KEY']:
                    cpu.a = ord(next(pending))
                    rts(cpu)
                else:
                    cpu.step()
            else:
                self.fail('Drive editor did not finish')
            self.assertEqual(cpu.sp, 255)
            self.assertEqual(m[LABELS['TOMS_DRIVE_MASK']], mask)
            self.assertEqual(bytes(v & 127 for v in m[field:field+8]), display)

        edit('12', 2, b'-2------')
        self.assertEqual(m[LABELS['TOMS_ENABLED']], 0)
        self.assertEqual(word(m, 0x216), original_irq)
        # Toggle redraw waits for a frame only via main menu, not this handler.
        for enabled in (1, 0, 1):
            call(cpu, LABELS['TOGGLE_TOMS'])
            self.assertEqual(m[LABELS['TOMS_ENABLED']], enabled)
            self.assertEqual(m[LABELS['TOMS_DRIVE_MASK']], 2)
            self.assertEqual(word(m, 0x216), LABELS['TOMS_IRQ'] if enabled else original_irq)
        edit('58', 0x92, b'-2--5--8')
        edit('258', 0, b'--------')
        edit('09At', 0, b'--------')  # Invalid keys do not change settings.
        self.assertEqual(m[LABELS['TOMS_ENABLED']], 1)
        self.assertEqual(word(m, 0x216), LABELS['TOMS_IRQ'])

    def test_menu_cycles_without_overwriting_neighbors(self):
        cpu = MPU(memory=MEMORY.copy())
        m = cpu.memory
        start, field = LABELS['SCREEN_LAYOUT'], LABELS['FORMAT_VALUE']
        self.assertEqual(field, start + 18 * 32 + 25)
        self.assertEqual(LABELS['MSG_MENU'] - start, 21 * 32)
        before = m[start:LABELS['MSG_MENU']]
        for expected in (b'NORMAL', b' TURBO', b' AUTO '):
            call(cpu, LABELS['CYCLE_FORMAT_MODE'])
            self.assertEqual(bytes(m[field:field+6]), expected)
            after = m[start:LABELS['MSG_MENU']]
            offset = field - start
            self.assertEqual(after[:offset], before[:offset])
            self.assertEqual(after[offset+6:], before[offset+6:])


if __name__ == '__main__':
    unittest.main(verbosity=2)
