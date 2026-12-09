"""Test FDA encoding, supported ATR layouts and command-line file handling.

The literal byte examples come from docs/FORMAT.md rather than another encoder.
Round trips cover all geometries, while CLI cases check that errors preserve
input files and existing outputs. Run with ``make test-python``.
"""

import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

from fda import (FormatError, GEOMETRIES, atr_to_fda, encode, encode_sector,
                 fda_to_atr, main, make_atr, payload_size, read_atr)
from recover_fda import decode



class EncoderTests(unittest.TestCase):
    """Verify exact token bytes, marker selection and whole-disk round trips."""

    def test_documented_sector_bytes(self):
        # Fixed expected bytes catch matching bugs in an encoder/decoder round trip.
        cases = (
            (bytes(128), '00'),
            (b'A' * 128, 'ff ff 80 41'),
            (b'\xff' * 128, 'fe fe 80 ff'),
            (b'\xaa' * 4 + b'\xbb' * 3 + b'\xcc' * 121,
             'ff ff 04 aa bb bb bb ff 79 cc'),
            (b'A' * 255 + b'B', 'ff ff fe 41 41 42'),
            (b'A' * 256, 'ff ff fe 41 41 41'),
        )
        for data, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(encode_sector(data), bytes.fromhex(expected))

    def test_markers_raw_fallback_and_pack_off(self):
        for data in (bytes(range(256)), bytes(range(2, 256)) + b'\x02\x03'):
            self.assertEqual(encode_sector(data), b'\x01' + data)
        data = bytes(v for v in range(256) if v != 2) + b'\x00'
        self.assertEqual(encode_sector(data), b'\x02' + data)
        self.assertEqual(encode_sector(bytes(range(128))), b'\xff' + bytes(range(128)))
        self.assertEqual(encode_sector(bytes(128), packed=False), b'\x01' + bytes(128))

    def test_all_geometries_round_trip_and_checksum(self):
        for density, (count, size) in enumerate(GEOMETRIES):
            chunks = [bytes((i + j) & 255 for j in range(128 if i < 3 else size))
                      for i in range(count)]
            payload = b''.join(chunks)
            atr = make_atr(payload, density)
            self.assertEqual(read_atr(atr).density, density)
            self.assertEqual(len(payload), 384 + (count - 3) * size)
            for packed in (False, True):
                with self.subTest(density=density, packed=packed):
                    blob = atr_to_fda(atr, packed=packed)
                    self.assertEqual(blob[:8], b'FDA1.0' + bytes((density, packed)))
                    self.assertEqual(blob[-2:], struct.pack('<H', sum(payload) & 65535))
                    self.assertEqual(fda_to_atr(blob), atr)
                    if not packed:
                        self.assertEqual(len(blob), 10 + count + len(payload))

    def test_reject_invalid_encoder_inputs(self):
        for length in (0, 127, 129, 255, 257):
            with self.assertRaises(FormatError):
                encode_sector(bytes(length))
        with self.assertRaises(FormatError):
            encode(bytes(128), 0)
        with self.assertRaises(FormatError):
            encode(bytes(payload_size(0)), 5)
        with self.assertRaises(FormatError):
            encode(bytes(payload_size(0)), 0, packed=2)


class ATRTests(unittest.TestCase):
    """Separate supported logical sector layouts from ATR container metadata."""

    def test_reject_bad_headers_sizes_and_ambiguous_layouts(self):
        valid = make_atr(bytes(payload_size(0)), 0)
        long_boot = bytearray(16 + 720 * 256)
        struct.pack_into('<HHH', long_boot, 0, 0x296, (len(long_boot) - 16) // 16, 256)
        wrong_sector_size = bytearray(valid)
        struct.pack_into('<H', wrong_sector_size, 4, 512)
        wrong_high_length = bytearray(valid)
        wrong_high_length[6] = 1
        for blob in (valid[:15], b'xx' + valid[2:], valid[:-1], valid + b'\x00',
                     wrong_sector_size, wrong_high_length, long_boot):
            with self.subTest(size=len(blob)), self.assertRaises(FormatError):
                read_atr(blob)

    def test_header_metadata_is_separate_from_disk_data(self):
        atr = bytearray(make_atr(bytes(payload_size(0)), 0))
        atr[15] = 1
        disk = read_atr(atr)
        restored = fda_to_atr(atr_to_fda(atr))
        self.assertEqual(restored[16:], atr[16:])
        self.assertEqual(restored[8:16], bytes(8))
        self.assertEqual(disk.header[15], 1)


class CLITests(unittest.TestCase):
    """Check CLI status/output as well as preservation of files on failure."""

    def invoke(self, *args):
        """Invoke main() directly and return (status, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = main([str(a) for a in args])
        return result, out.getvalue(), err.getvalue()

    def test_conversion_info_and_overwrite_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, packed, restored = root / 'disk.atr', root / 'disk.fda', root / 'back.atr'
            original = make_atr(bytes(payload_size(0)), 0)
            source.write_bytes(original)
            self.assertEqual(self.invoke('pack', source)[0], 0)
            self.assertEqual(len(packed.read_bytes()), 730)
            self.assertEqual(self.invoke('pack', source)[0], 0)  # Identical is harmless.
            result, text, _ = self.invoke('info', packed)
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(text)['sector_modes']['zero'], 720)
            result, text, _ = self.invoke('info', source)
            self.assertEqual((result, json.loads(text)['format']), (0, 'ATR'))
            self.assertEqual(self.invoke('unpack', packed, restored)[0], 0)
            self.assertEqual(restored.read_bytes(), original)
            packed.write_bytes(b'keep me')
            self.assertEqual(self.invoke('pack', source)[0], 1)
            self.assertEqual(packed.read_bytes(), b'keep me')
            self.assertEqual(self.invoke('pack', source, '--force', '--no-compress')[0], 0)
            self.assertFalse(decode(packed.read_bytes()).report['packed'])
            self.assertEqual(self.invoke('pack', source, source, '--force')[0], 1)
            alias = root / 'source-alias.atr'
            alias.hardlink_to(source)
            self.assertEqual(self.invoke('pack', source, alias, '--force')[0], 1)
            self.assertEqual(source.read_bytes(), original)

    def test_bad_input_does_not_publish_or_replace_an_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, target = root / 'bad.fda', root / 'out.atr'
            valid = encode(bytes(payload_size(0)), 0)
            source.write_bytes(valid[:-1] + b'\x01')
            self.assertEqual(self.invoke('unpack', source, target)[0], 1)
            self.assertFalse(target.exists())
            target.write_bytes(b'keep me')
            self.assertEqual(self.invoke('unpack', source, target, '--force')[0], 1)
            self.assertEqual(target.read_bytes(), b'keep me')


if __name__ == '__main__':
    unittest.main()
