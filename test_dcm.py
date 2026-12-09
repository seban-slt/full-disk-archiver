"""Check DCM decoding against hand-built records and expected sector bytes.

Fixtures encode all six record methods, pass transitions and malformed input
without calling a DCM encoder. See dcm.py for the record layout and references.
CLI cases also verify conversion and output preservation on failure.
"""

import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

from dcm import decode_dcm
from fda import main, make_atr, read_disk
from recover_fda import FormatError, decode


def dcm_pass(records, *, flags=0x81, sector=1, archive_type=0xfa):
    """Wrap hand-built records; defaults select the first and final single-file SD pass."""
    return bytes((archive_type, flags)) + struct.pack('<H', sector) + records


class DCMTests(unittest.TestCase):
    """Exercise record methods, pass rules, strict failures and CLI output protection."""

    def test_all_six_sector_methods_and_omitted_sectors(self):
        original = bytes(range(128))
        # Walk through raw, reversed prefix, suffix, repeat (including a gap),
        # DOS-style fill and alternating RLE spans. Bit $80 sets implicit sector advance.
        records = (b'\xc7' + original + b'\xc1\x02XYZ' + b'\xc4\x7cTAIL'
                   + b'\x46\x07\x00\xc6' + b'\xc2Qabcd'
                   + b'\xc3\x02ab\x06Z\x06\x80Y\x45')
        prefix = b'ZYX' + original[3:]
        suffix = prefix[:124] + b'TAIL'
        expected = (original + prefix + suffix * 2 + bytes(256) + suffix
                    + b'Q' * 124 + b'abcd' + b'ab' + b'Z' * 4 + b'Y' * 122
                    + bytes((720 - 9) * 128))
        disk = decode_dcm(dcm_pass(records))
        self.assertEqual(disk.atr(), make_atr(expected, 0))
        self.assertEqual(disk.report['sector_modes'],
                         {'41': 1, '42': 1, '43': 1, '44': 1, '46': 2, '47': 1})
        self.assertEqual(disk.report['omitted_sectors'], 713)
        self.assertFalse(disk.report['checksum_present'])

    def test_dd_boot_padding_full_run_and_literal_end_at_256(self):
        records = b''.join(b'\xc7' + bytes((i,)) * 128 + b'P' * 128 for i in (1, 2, 3))
        records += b'\xc3\x00\x00A'  # Empty literal, then 256 copies of A.
        records += b'\xc3\x01Z\x03X\x00' + bytes(range(253)) + b'\x45'
        expected = (b'\x01' * 128 + b'\x02' * 128 + b'\x03' * 128
                    + b'A' * 256 + b'ZXX' + bytes(range(253)) + bytes((720 - 5) * 256))
        self.assertEqual(decode_dcm(dcm_pass(records, flags=0xa1)).atr(), make_atr(expected, 2))

    def test_single_file_retains_previous_sector_multipart_resets_it(self):
        for archive_type in (0xfa, 0xf9):
            first = dcm_pass(b'\xc7' + b'A' * 128 + b'\x45', flags=1, archive_type=archive_type)
            second = dcm_pass(b'\xc6\x45', flags=0x82, sector=3, archive_type=archive_type)
            expected = b'A' * 128 + bytes(128)
            expected += b'A' * 128 if archive_type == 0xfa else bytes(128)
            expected += bytes((720 - 3) * 128)
            disk = decode_dcm(first + second)
            self.assertEqual(disk.payload, expected)
            self.assertEqual(disk.report['pass_numbers'], [1, 2])

    def test_empty_disks_dummy_end_addresses_and_zero_based_writer(self):
        for flags, density, count, size in ((0x81, 0, 720, 128), (0xc1, 1, 1040, 128),
                                           (0xa1, 2, 720, 256), (0x80, 0, 720, 128)):
            for dummy in (0, 0x45, 65535):
                disk = decode_dcm(dcm_pass(b'\x45', flags=flags, sector=dummy))
                self.assertEqual(disk.atr(), make_atr(bytes(384 + (count - 3) * size), density))
        # Non-sequential last record includes a dummy address before the end marker.
        disk = decode_dcm(dcm_pass(b'\x46\x45\x00\x45'))
        self.assertEqual(disk.report['encoded_sectors'], 1)

    def test_pass_counter_wrap_and_historical_anomaly(self):
        for historical in (False, True):
            passes = []
            for ordinal in range(1, 35):
                number = ordinal - int(historical and ordinal > 31)
                flags = (number & 31) | (0x80 if ordinal == 34 else 0)
                passes.append(dcm_pass(b'\xc6\x45', flags=flags, sector=ordinal))
            self.assertEqual(decode_dcm(b''.join(passes)).report['passes'], 34)

    def test_extended_disk_size_is_preserved_before_fda_geometry_validation(self):
        disk = decode_dcm(dcm_pass(b'\xc7' + b'X' * 256 + b'\x45', flags=0xa1, sector=1440))
        self.assertEqual(disk.report['sector_count'], 1440)
        self.assertEqual(read_disk(disk.atr()).density, 3)
        atypical = dcm_pass(b'\xc6\x45', sector=721)
        self.assertEqual(decode_dcm(atypical).report['sector_count'], 721)
        with self.assertRaisesRegex(FormatError, 'Unsupported ATR geometry'):
            read_disk(atypical)

    def test_truncation_invalid_records_and_offsets(self):
        valid = dcm_pass(b'\xc3\x00\x80Q\x45')
        for end in range(len(valid)):
            with self.subTest(end=end), self.assertRaises(FormatError):
                decode_dcm(valid[:end])
        bad = [
            valid + b'\x00', b'xx' + valid[2:],
            dcm_pass(b'\x45', flags=0xe1), dcm_pass(b'\x45', flags=0x82),
            dcm_pass(b'\xc6\x45', sector=0), dcm_pass(b'\xc6\x45', sector=10000),
            dcm_pass(b'\x46\x01\x00\xc6\x45'),  # Backwards/duplicate sector.
            dcm_pass(b'\xc0'), dcm_pass(b'\xc5'),
            dcm_pass(b'\xc1\x80'), dcm_pass(b'\xc4\x80'),
            dcm_pass(b'\xc3\x81'), dcm_pass(b'\xc3\x02ab\x01Q'),
            dcm_pass(b'\xc3\x00\x00Q'),
            dcm_pass(b'\xc2Qabcd\x45', flags=0xa1),
            dcm_pass(b'\xc6\x45', flags=0x01),  # Missing final pass.
            dcm_pass(b'\xc6\x45', flags=0x01, archive_type=0xf9),
        ]
        first = dcm_pass(b'\xc6\x45', flags=1)
        bad += [first + dcm_pass(b'\xc6\x45', sector=2, flags=flags)
                for flags in (0x81, 0x83, 0xa2)]
        bad.append(first + dcm_pass(b'\xc6\x45', sector=2, flags=0x82, archive_type=0xf9))
        for blob in bad:
            with self.subTest(blob=blob.hex()), self.assertRaises(FormatError):
                decode_dcm(blob)

    def test_cli_import_both_pack_modes_and_failed_output_protection(self):
        def invoke(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                result = main([str(arg) for arg in args])
            return result, out.getvalue(), err.getvalue()

        original = dcm_pass(b'\xc3\x00\x80Q\x45')
        expected = b'Q' * 128 + bytes(719 * 128)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, packed, atr = root / 'demo.DC3', root / 'demo.fda', root / 'demo.atr'
            source.write_bytes(original)
            self.assertEqual(invoke('unpack', source)[0], 0)
            self.assertEqual(atr.read_bytes(), make_atr(expected, 0))
            self.assertEqual(invoke('pack', source)[0], 0)
            self.assertEqual(decode(packed.read_bytes()).payload, expected)
            self.assertEqual(invoke('pack', source, '--no-compress', '--force')[0], 0)
            self.assertEqual(decode(packed.read_bytes()).payload, expected)
            result, report, _ = invoke('info', source)
            self.assertEqual((result, json.loads(report)['format']), (0, 'DCM'))
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(invoke('unpack', source, source, '--force')[0], 1)
            source.write_bytes(original[:-1])
            self.assertEqual(invoke('unpack', source, atr, '--force')[0], 1)
            self.assertEqual(atr.read_bytes(), make_atr(expected, 0))
            target = root / 'missing.atr'
            self.assertEqual(invoke('unpack', source, target)[0], 1)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
