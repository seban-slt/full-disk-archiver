#!/usr/bin/env python3
"""Strict FDA1.0 decoder and batch CLI, with optional legacy archive repair.

Usage: python3 recover_fda.py archive.fda --output recovered

Archive.payload contains sector bytes without an ATR header; Archive.report
contains validation details. decode() performs no file I/O. The CLI writes an
ATR only after the whole input, sector boundaries and checksum are validated.

--repair-legacy verifies the original Pack ON encoder model: duplicated bytes
after 255-byte runs and a checksum that counts raw sectors twice. It neither
fills missing data nor repairs arbitrary corruption. A matching 16-bit sum
is not proof of original disk identity.

Layout and RLE: docs/FORMAT.md. Repair usage and report fields: docs/TOOLS.md.
"""

import argparse
import hashlib
import json
import struct
from dataclasses import dataclass
from pathlib import Path


class FormatError(ValueError):
    """Malformed or unsupported image data; shared by the FDA, ATR and DCM readers."""

    pass


# FDA geometry-byte order: SD, ED, DD, double-sided DD, and 720 KB.
# Each pair is (sector count, normal sector size); boot sectors stay 128 bytes.
GEOMETRIES = ((720, 128), (1040, 128), (720, 256), (1440, 256), (2880, 256))


@dataclass
class Archive:
    """Decoded logical disk bytes plus format-specific validation metadata.

    payload excludes container headers and always uses three short boot
    sectors. report must include sector_size for atr() to construct its header.
    """

    payload: bytes
    report: dict

    def atr(self):
        """Return a canonical ATR: zeroed metadata, size in 16-byte paragraphs, payload."""
        paragraphs = len(self.payload) // 16
        header = bytearray(16)
        # ATR fields: signature at 0, size-low at 2, sector size at 4, size-high at 6.
        # The remaining bytes stay zero because FDA has no ATR container metadata.
        struct.pack_into('<HHH', header, 0, 0x0296, paragraphs & 0xffff,
                         self.report['sector_size'])
        struct.pack_into('<H', header, 6, paragraphs >> 16)
        return bytes(header) + self.payload


def _legacy_sector(data):
    """Re-encode a recovered sector to check the original encoder's choices.

    The capped run includes the byte still pointed at by Y. The old loop
    processes that byte again, including when it was the sector's last byte.
    Used only as a witness for explicit legacy recovery, not normal packing.
    """
    if not any(data):
        return b'\x00'
    used = set(data)
    marker = next((v for v in range(255, 1, -1) if v not in used), None)
    if marker is None:
        return b'\x01' + bytes(data)
    result = bytearray([marker])
    pos = 0
    while pos < len(data):
        end = pos + 1
        while end < len(data) and end - pos < 255 and data[end] == data[pos]:
            end += 1
        count = end - pos
        if count >= 4:
            result.extend((marker, count, data[pos]))
        else:
            result.extend(data[pos:end])
        # Deliberately reproduce the bug: the last byte of a capped run is
        # encoded a second time. For 255 A bytes followed by B, the record is
        # M | M FF A | A B. The extra A is what legacy decoding must consume.
        pos = end - 1 if count == 255 else end
    return bytes(result)


def decode(blob, *, repair_legacy=False):
    """Validate FDA bytes and return an Archive; never read or write files.

    Sector lengths come from the geometry, not from compressed record sizes.
    By default every record and the ordinary checksum must be valid.
    repair_legacy=True instead verifies the exact original Pack ON model;
    it is not a fallback for arbitrary FormatError exceptions.
    """
    if len(blob) < 10 or blob[:6] != b'FDA1.0':
        raise FormatError('Missing FDA1.0 header')
    density, packed = blob[6:8]
    if density >= len(GEOMETRIES) or packed not in (0, 1):
        raise FormatError('Unknown density or packing flag')
    if repair_legacy and not packed:
        raise FormatError('Legacy repair requires Pack ON from the original 1993 encoder')
    sector_count, sector_size = GEOMETRIES[density]
    pos = 8
    output = bytearray()
    records = []
    # Track the legacy raw-sector contribution separately from the normal sum.
    raw_checksum_extra = 0
    repairs = []
    raw_sectors = []

    def get():
        """Read a sector-stream byte without consuming the two-byte checksum trailer."""
        nonlocal pos
        if pos >= len(blob) - 2:
            raise FormatError(f'Unexpected end of sector data at 0x{pos:x}')
        value = blob[pos]
        pos += 1
        return value

    for sector in range(1, sector_count + 1):
        size = 128 if sector <= 3 else sector_size
        # pos/start refer to compressed input; len(block) counts decoded bytes.
        # Keeping these separate is essential: a one-byte zero record and a
        # long literal record both produce exactly one logical sector.
        start = pos
        marker = get()
        block = bytearray()
        if marker == 0:
            # No value or length follows this tag; geometry supplies the length.
            block.extend(bytes(size))
            mode = 'zero'
        elif marker == 1 or not packed:
            # Pack OFF still consumes one tag per sector; the remaining
            # bytes are raw data. Untagged streams are a different format.
            block.extend(get() for _ in range(size))
            mode = 'raw'
            if packed:
                # The old Pack ON path counted these bytes once while looking
                # for a free marker, then again when falling back to a raw copy.
                # Retain the extra sum for legacy validation without altering data.
                raw_checksum_extra += sum(block)
                raw_sectors.append(sector)
        else:
            mode = 'rle'
            # The sector tag itself is M, not a byte to emit. There is no end
            # token: after size decoded bytes, the next input byte is a new tag.
            while len(block) < size:
                value = get()
                if value == marker:
                    # Once M is seen, the next two bytes are always count/value.
                    # They are not parsed as markers, even if either equals M:
                    # with M=$FF, FF FF 41 is a valid run of 255 copies of $41.
                    count, value = get(), get()
                    # Original decoder treats a zero count as 256 iterations.
                    # The encoder never emits zero or counts below four.
                    if count < 4:
                        raise FormatError(f'Invalid encoder run count {count}, '
                                          f'sector {sector}, offset 0x{pos-2:x}')
                    block.extend([value] * count)
                    if repair_legacy and count == 255:
                        if len(block) > size:
                            raise FormatError(f'Legacy run exceeds sector {sector}')
                        # The run already produced all its real bytes. Discard
                        # exactly the duplicate predicted by the old encoder,
                        # even when the run has just filled the sector. Otherwise
                        # that byte would be mistaken for the next sector's tag.
                        duplicate_offset = pos
                        if get() != value:
                            raise FormatError(f'Missing legacy duplicate in sector {sector} '
                                              f'at 0x{duplicate_offset:x}')
                        repairs.append({'sector': sector, 'offset': duplicate_offset,
                                        'value': value, 'kind': 'duplicated_run_byte'})
                else:
                    block.append(value)
                # Never clip an oversized run: doing so would hide corruption
                # and could make the remaining input look like valid records.
                if len(block) > size:
                    raise FormatError(f'RLE overflow in sector {sector} '
                                      f'at 0x{start:x}: {len(block)} > {size}')
        # Repair is accepted only if the legacy model reproduces the exact input
        # record, including marker choice; plausible output bytes alone are insufficient.
        if repair_legacy and _legacy_sector(block) != blob[start:pos]:
            raise FormatError(f'Sector {sector} at 0x{start:x} does not match '
                              'the original 1993 encoder on re-encoding')
        output.extend(block)
        records.append({'sector': sector, 'offset': start, 'end': pos,
                        'mode': mode, 'marker': marker,
                        'checksum': sum(block) & 0xffff})

    # Every sector must end before the fixed checksum trailer, with no extra data.
    if pos != len(blob) - 2:
        raise FormatError(f'{len(blob)-2-pos} unexpected bytes before checksum')
    expected = int.from_bytes(blob[pos:pos+2], 'little')
    actual = sum(output) & 0xffff
    # Normal and legacy checksum rules are distinct; repair never disables checking.
    # Mask after addition to reproduce the Atari's 16-bit wraparound. Only
    # decoded data contributes; tags, run counts and removed duplicates do not.
    checked = (actual + raw_checksum_extra) & 0xffff if repair_legacy else actual
    if checked != expected:
        extra = raw_checksum_extra & 0xffff
        hint = ('; matches known double-counting bug in packed raw sectors'
                if (actual + extra) & 0xffff == expected else '')
        if repair_legacy:
            raise FormatError(f'Legacy checksum mismatch: {checked:04x} != {expected:04x}')
        raise FormatError(f'Checksum mismatch: {actual:04x} != {expected:04x}{hint}')

    report = {
        'density': density, 'packed': bool(packed),
        'sector_count': sector_count, 'sector_size': sector_size,
        'payload_bytes': len(output), 'archive_bytes': len(blob),
        'stored_checksum': f'{expected:04x}', 'computed_checksum': f'{actual:04x}',
        'checksum_ok': actual == expected, 'fully_consumed': True,
        'input_sha256': hashlib.sha256(blob).hexdigest(),
        'payload_sha256': hashlib.sha256(output).hexdigest(),
        'sector_modes': {k: sum(r['mode'] == k for r in records)
                         for k in ('zero', 'raw', 'rle')},
        'sectors': records,
    }
    if repair_legacy:
        report['legacy_recovery'] = {
            'encoder_model': 'original-1993-pack-on',
            'removed_duplicate_bytes': len(repairs),
            'repairs': repairs,
            'double_counted_sectors': raw_sectors,
            'checksum_extra': f'{raw_checksum_extra & 0xffff:04x}',
            'computed_legacy_checksum': f'{checked:04x}',
            'legacy_checksum_ok': True,
            'reencoded_identically': True,
        }
    return Archive(bytes(output), report)


def main(argv=None):
    """Decode each input independently, write ATRs/reports and return a failure status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', type=Path, nargs='+')
    parser.add_argument('--output', type=Path, default=Path('recovered'))
    parser.add_argument('--repair-legacy', action='store_true',
                        help='Verify and reverse only the known original Pack ON encoder bugs')
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    reports = []
    failed = False
    for source in args.files:
        try:
            archive = decode(source.read_bytes(), repair_legacy=args.repair_legacy)
            target = args.output / (source.stem + '.atr')
            atr = archive.atr()
            if target.exists() and target.read_bytes() != atr:
                raise FormatError(f'Refusing to overwrite different file {target}')
            target.write_bytes(atr)
            report = dict(archive.report, source=str(source), atr=str(target),
                          atr_sha256=hashlib.sha256(atr).hexdigest())
            reports.append(report)
            if args.repair_legacy:
                # A legacy checksum may pass even when the ordinary checksum_ok is false.
                recovery = report['legacy_recovery']
                print(f'{source.name}: {report["sector_count"]} sectors, legacy model verified, '
                      f'{recovery["removed_duplicate_bytes"]} duplicate bytes removed, '
                      f'{len(recovery["double_counted_sectors"])} double-counted sectors '
                      f'-> {target}')
            else:
                print(f'{source.name}: {report["sector_count"]} sectors, '
                      f'checksum ${report["computed_checksum"]} OK -> {target}')
        except (FormatError, OSError) as exc:
            reports.append({'source': str(source), 'error': str(exc)})
            failed = True
            print(f'{source.name}: ERROR: {exc}')
    (args.output / 'manifest.json').write_text(
        json.dumps(reports, indent=2) + '\n', encoding='utf-8')
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
