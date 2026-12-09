"""Test corpus reporting without weakening production decoder validation.

Known corrupt inputs are identified by their complete bytes and exact error,
not by filename. Small synthetic fixtures keep these tests independent of the
supplied disk images. See tests/fda_corpus.py and docs/TESTING.md.
"""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / 'tests'))
import fda_corpus
from recover_fda import FormatError


class CorpusTests(unittest.TestCase):
    """Ensure rejection exceptions match both file content and the precise failure."""

    valid = b'\xfa\x81\x01\x00\xc6\x45'
    # Only this exact malformed record is allowed as a rejection fixture.
    corrupt = b'\xfa\x81\x01\x00\xc0'
    error = 'DCM at 0x5 (pass 1, sector 1, record 0x4): unknown sector coding $C0'

    def run_corpus(self, files):
        """Run only the supplied tiny images in a temporary directory and collect reports."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs, output = root / 'input', root / 'output'
            inputs.mkdir()
            for name, blob in files.items():
                (inputs / name).write_bytes(blob)
            with patch.object(fda_corpus, 'PROFILES', ()), \
                    contextlib.redirect_stdout(io.StringIO()):
                status = fda_corpus.run(output, inputs)
            report = json.loads((output / 'manifest.json').read_text())
            markdown = (output / 'REPORT.md').read_text()
            artifacts = [p.name for p in output.rglob('*.atr')]
            return status, report, markdown, artifacts

    def expectation(self):
        """Temporarily whitelist one exact malformed stream and its decoder error."""
        return patch.object(fda_corpus, 'EXPECTED_DCM_REJECTIONS', {
            fda_corpus.digest(self.corrupt): {
                'file': 'original.dc3', 'error': self.error,
            },
        })

    def test_known_rejection_and_valid_round_trip_are_reported_separately(self):
        with self.expectation():
            status, report, markdown, artifacts = self.run_corpus({
                'renamed.DC3': self.corrupt, 'valid.dcm': self.valid,
            })
        self.assertEqual(status, 0)
        self.assertTrue(report['successful'])
        self.assertEqual((report['round_trips'], report['expected_rejections'],
                          report['failed']), (1, 1, 0))
        self.assertIn('Expected rejection', markdown)
        self.assertEqual(len(artifacts), 2)
        self.assertTrue(all(name.startswith('valid-') for name in artifacts))
        # Normal decoding is never relaxed by the corpus expectation.
        with self.assertRaises(FormatError):
            fda_corpus.decode_dcm(self.corrupt)

    def test_different_bytes_with_same_filename_and_error_still_fail(self):
        with self.expectation():
            status, report, _, _ = self.run_corpus({
                'original.dc3': self.corrupt + b'\x00', 'valid.dcm': self.valid,
            })
        self.assertEqual(status, 1)
        self.assertEqual((report['round_trips'], report['expected_rejections'],
                          report['failed']), (1, 0, 1))

    def test_different_error_for_known_bytes_still_fails(self):
        with self.expectation(), patch.object(fda_corpus, 'decode_dcm',
                                              side_effect=FormatError('new failure')):
            status, report, _, _ = self.run_corpus({'original.dc3': self.corrupt})
        self.assertEqual(status, 1)
        self.assertEqual(report['records'][0]['error'], 'new failure')

    def test_unexpected_acceptance_of_known_corrupt_bytes_fails(self):
        with self.expectation(), patch.object(fda_corpus, 'decode_dcm', return_value=object()):
            status, report, _, artifacts = self.run_corpus({'original.dc3': self.corrupt})
        self.assertEqual(status, 1)
        self.assertIn('unexpectedly decoded', report['records'][0]['error'])
        self.assertFalse(artifacts)

    def test_io_failure_is_not_an_expected_format_rejection(self):
        with self.expectation(), patch.object(fda_corpus, 'decode_dcm',
                                              side_effect=OSError(self.error)):
            status, report, _, _ = self.run_corpus({'original.dc3': self.corrupt})
        self.assertEqual(status, 1)
        self.assertEqual(report['expected_rejections'], 0)


if __name__ == '__main__':
    unittest.main()
