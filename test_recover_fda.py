"""Check strict FDA decoding and explicit legacy repair with synthetic inputs.

Expected records and payloads are supplied independently of the Python encoder.
The repair tests distinguish the two supported legacy bugs from valid streams
and unrelated damage. See docs/FORMAT.md and docs/TOOLS.md#legacy-repair.
"""

import contextlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from recover_fda import FormatError, GEOMETRIES, decode, main


def fixture(first, body, density=0, packed=1):
    """Build an SD-sized archive with one hand-written record and zero-filled remainder.

    first supplies the checksum's uncompressed first sector; body supplies its
    encoded record. density/packed can override header bytes for validation tests.
    """
    count = 720
    return (b'FDA1.0' + bytes([density, packed]) + body + bytes(count - 1)
            + struct.pack('<H', sum(first) & 65535))


class DecodeTests(unittest.TestCase):
    """Check independent token examples, geometry handling and strict rejection."""

    def test_literal_and_zero_sectors(self):
        data = bytes(range(128))
        result = decode(fixture(data, b'\xff' + data))
        self.assertEqual(result.payload, data + bytes(719 * 128))
        self.assertEqual(result.report['sector_modes'],
                         {'zero': 719, 'raw': 0, 'rle': 1})

    def test_runs_and_atr_header(self):
        data = b'A' * 128
        result = decode(fixture(data, bytes([255, 255, 128, 65])))
        self.assertEqual(result.payload[:128], data)
        magic, paragraphs, size = struct.unpack('<HHH', result.atr()[:6])
        self.assertEqual((magic, paragraphs * 16, size), (0x296, 92160, 128))
        self.assertEqual(result.atr()[16:], result.payload)

    def test_unpacked_xex_variant(self):
        data = bytes(range(128))
        result = decode(fixture(data, b'\x01' + data, packed=0))
        self.assertEqual(result.payload[:128], data)

    def test_double_density_boot_sectors_are_short(self):
        blob = b'FDA1.0\x02\x01' + bytes(720) + bytes(2)
        result = decode(blob)
        self.assertEqual(len(result.payload), 3 * 128 + 717 * 256)
        self.assertEqual(int.from_bytes(result.atr()[4:6], 'little'), 256)

    def test_corruption_is_not_silently_accepted(self):
        valid = fixture(b'A' * 128, bytes([255, 255, 128, 65]))
        samples = [valid[:-1], valid + b'\0', valid[:6] + b'\xff' + valid[7:],
                   valid[:-1] + bytes([valid[-1] ^ 1]),
                   fixture(b'A' * 128, bytes([255, 255, 129, 65])),
                   fixture(b'A' * 128, bytes([255, 255, 0, 65]))]
        for sample in samples:
            with self.subTest(sample=sample[:12]), self.assertRaises(FormatError):
                decode(sample)


def legacy_fixture(records, *, extra=0, density=2):
    """Place supplied (decoded_sector, encoded_record) pairs after three zero boot sectors.

    extra models the old raw-sector checksum error. Unspecified sectors are
    zero-filled; neither the fixed nor the legacy encoder generates these records.
    """
    count, size = GEOMETRIES[density]
    assert all(len(data) == size for data, _ in records)
    payload = bytes(384) + b''.join(data for data, _ in records)
    payload += bytes((count - 3 - len(records)) * size)
    blob = b'FDA1.0' + bytes([density, 1]) + bytes(3)
    blob += b''.join(encoded for _, encoded in records) + bytes(count - 3 - len(records))
    blob += struct.pack('<H', (sum(payload) + extra) & 65535)
    return blob, payload


class LegacyRecoveryTests(unittest.TestCase):
    """Accept only the supported legacy model, retaining strict output safety."""

    def test_duplicate_at_start_end_and_whole_sector(self):
        records = [
            (b'A' * 255 + b'B', bytes.fromhex('ff ff ff 41 41 42')),
            (b'B' + b'A' * 255, bytes.fromhex('ff 42 ff ff 41 41')),
            (b'A' * 256, bytes.fromhex('ff ff ff 41 41 41')),
            (b'\xff' * 255 + b'\x00', bytes.fromhex('fe fe ff ff ff 00')),
            (bytes(255) + b'\x01', bytes.fromhex('ff ff ff 00 00 01')),
        ]
        for density in (2, 3, 4):
            with self.subTest(density=density):
                blob, payload = legacy_fixture(records, density=density)
                with self.assertRaises(FormatError):
                    decode(blob)
                restored = decode(blob, repair_legacy=True)
                self.assertEqual(restored.payload, payload)
                report = restored.report['legacy_recovery']
                self.assertEqual(report['removed_duplicate_bytes'], 5)
                self.assertEqual([r['sector'] for r in report['repairs']], [4, 5, 6, 7, 8])
                self.assertTrue(report['reencoded_identically'])
                self.assertTrue(restored.report['checksum_ok'])

    def test_checksum_only_and_combined_damage(self):
        raw = bytes(range(256))
        for has_run in (False, True):
            records = [(raw, b'\x01' + raw)]
            if has_run:
                records.insert(0, (b'A' * 255 + b'B', bytes.fromhex('ff ff ff 41 41 42')))
            blob, payload = legacy_fixture(records, extra=sum(raw))
            with self.subTest(has_run=has_run):
                with self.assertRaises(FormatError):
                    decode(blob)
                restored = decode(blob, repair_legacy=True)
                self.assertEqual(restored.payload, payload)
                self.assertFalse(restored.report['checksum_ok'])
                report = restored.report['legacy_recovery']
                self.assertTrue(report['legacy_checksum_ok'])
                self.assertEqual(report['double_counted_sectors'], [5 if has_run else 4])
                self.assertEqual(report['checksum_extra'], '7f80')

    def test_valid_short_sector_requires_no_changes(self):
        blob = fixture(b'A' * 128, bytes.fromhex('ff ff 80 41'))
        result = decode(blob, repair_legacy=True)
        self.assertEqual(result.payload, decode(blob).payload)
        self.assertEqual(result.report['legacy_recovery']['repairs'], [])
        self.assertEqual(result.report['legacy_recovery']['double_counted_sectors'], [])

    def test_standard_255_run_and_fixed_encoder_are_not_legacy(self):
        # Both are valid standard streams, with no extra byte to remove.
        for encoded in (bytes.fromhex('ff ff ff 41 42'),
                        bytes.fromhex('ff ff fe 41 41 42')):
            blob, payload = legacy_fixture([(b'A' * 255 + b'B', encoded)])
            self.assertEqual(decode(blob).payload, payload)
            with self.assertRaises(FormatError):
                decode(blob, repair_legacy=True)

    def test_legacy_requires_its_raw_checksum_and_marker_policy(self):
        raw = bytes(range(256))
        normal, _ = legacy_fixture([(raw, b'\x01' + raw)])
        alternate_marker, _ = legacy_fixture([(b'A' * 256, bytes.fromhex('fe fe ff 41 41 41'))])
        unnecessary_raw, _ = legacy_fixture([(b'A' * 256, b'\x01' + b'A' * 256)],
                                             extra=256 * 65)
        for blob in (normal, alternate_marker, unnecessary_raw):
            with self.subTest(blob=blob[8:16]), self.assertRaises(FormatError):
                decode(blob, repair_legacy=True)

    def test_unknown_corruption_is_not_repaired(self):
        valid, _ = legacy_fixture([(b'A' * 255 + b'B', bytes.fromhex('ff ff ff 41 41 42'))])
        # The extra byte is part of the old encoding, not an arbitrary repair guess.
        duplicate = 15  # header + 3 boot tags + marker/run/count/value
        samples = [valid[:duplicate] + b'C' + valid[duplicate + 1:],
                   valid[:duplicate] + valid[duplicate + 1:],
                   valid[:-1], valid + b'\x00', valid[:6] + b'\xff' + valid[7:],
                   valid[:-1] + bytes([valid[-1] ^ 1]),
                   valid[:7] + b'\x00' + valid[8:]]
        for blob in samples:
            with self.subTest(length=len(blob)), self.assertRaises(FormatError):
                decode(blob, repair_legacy=True)

    def test_cli_requires_opt_in_and_preserves_existing_output_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'disk.fda', root / 'results'
            blob, payload = legacy_fixture([(b'A' * 255 + b'B', bytes.fromhex('ff ff ff 41 41 42'))])
            source.write_bytes(blob)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(source), '--output', str(output)]), 1)
                self.assertFalse((output / 'disk.atr').exists())
                self.assertEqual(main([str(source), '--output', str(output), '--repair-legacy']), 0)
                recovered = (output / 'disk.atr').read_bytes()
                self.assertEqual(recovered[16:], payload)
                report = json.loads((output / 'manifest.json').read_text())[0]
                self.assertEqual(report['legacy_recovery']['removed_duplicate_bytes'], 1)
                self.assertEqual(source.read_bytes(), blob)
                source.write_bytes(blob[:-1])
                self.assertEqual(main([str(source), '--output', str(output), '--repair-legacy']), 1)
                self.assertEqual((output / 'disk.atr').read_bytes(), recovered)


if __name__ == '__main__':
    unittest.main()
