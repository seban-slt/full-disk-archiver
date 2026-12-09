#!/usr/bin/env python3
"""ATR/FDA conversion API and command-line interface, with DCM/DC3 import.

Data flows from a validated image to logical sector bytes, then to FDA or ATR.
``density`` is an index into GEOMETRIES, not a byte count or a SIO command.
Pure conversion functions return bytes; only main() and write_output() touch files.

FDA tags, RLE examples and checksum: docs/FORMAT.md.
CLI commands and overwrite policy: docs/TOOLS.md.
ATR layout references: docs/FORMAT.md#format-references.
"""

import argparse
import hashlib
import json
import os
import struct
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from recover_fda import Archive, FormatError, GEOMETRIES, decode
from dcm import decode_dcm


def payload_size(density):
    """Return logical disk bytes for a GEOMETRIES index, excluding any header."""
    if density not in range(len(GEOMETRIES)):
        raise FormatError(f'Unsupported FDA density: {density}')
    count, size = GEOMETRIES[density]
    # DD images still start with three short boot sectors, so count * size
    # would overestimate their payload by 384 bytes.
    return 3 * 128 + (count - 3) * size


def sectors(payload, density):
    """Yield validated logical sectors; the first three are always 128 bytes."""
    expected = payload_size(density)
    if len(payload) != expected:
        raise FormatError(f'Expected {expected} disk bytes, got {len(payload)}')
    count, size = GEOMETRIES[density]
    pos = 0
    for number in range(1, count + 1):
        length = 128 if number <= 3 else size
        yield payload[pos:pos + length]
        pos += length


def encode_sector(data, *, packed=True):
    """Return one tagged FDA record for 128 or 256 source bytes.

    Pack OFF always emits a raw tag. Pack ON uses a zero tag or the highest
    unused marker; runs of four or more become marker/count/value tokens.
    The 254-byte cap matches the Atari 1.1 encoder exactly; see docs/FORMAT.md.
    """
    if len(data) not in (128, 256):
        raise FormatError('FDA sectors must contain 128 or 256 bytes')
    # Test Pack OFF first: even an all-zero sector must then be stored raw.
    if not packed:
        return b'\x01' + data
    if not any(data):
        return b'\x00'
    # Tags 0/1 are reserved. An absent marker needs no escape sequence for literals.
    # Search downward to make the same choice as the Atari encoder for each sector.
    used = set(data)
    marker = next((v for v in range(255, 1, -1) if v not in used), None)
    if marker is None:
        # All 254 candidate values occur in the data. There is no escape form
        # for a literal marker, so this sector must use the raw tag.
        return b'\x01' + data
    # The first M declares this sector's marker; subsequent M bytes introduce
    # runs. No compressed length is stored: decoding stops at the sector size.
    result = bytearray([marker])
    pos = 0
    while pos < len(data):
        end = pos + 1
        # Match FDA 1.1's 254-byte cap. At its limit, the 6502 loop has already
        # counted a look-ahead byte that it will process again in the next run;
        # emitting 255 there was the old duplication bug. See ?scan_run in
        # src/full_disk_archiver.xsm. Here [pos:end] contains only consumed bytes.
        while end < len(data) and end - pos < 254 and data[end] == data[pos]:
            end += 1
        count = end - pos
        # A run token costs three bytes; only four or more repeats save space.
        if count >= 4:
            # M N V means N copies of V. N is the full count, not count minus one.
            result.extend((marker, count, data[pos]))
        else:
            result.extend(data[pos:end])
        pos = end
    # A full 256-byte run becomes M FE V, then two literal V bytes.
    # Keep RLE even if nothing was saved: this is the Atari encoder's policy.
    return bytes(result)


def encode(payload, density, *, packed=True):
    """Return a complete FDA1.0 stream: header, sector records and 16-bit sum."""
    if packed not in (False, True):
        raise FormatError('Packing flag must be 0 or 1')
    records = [encode_sector(s, packed=packed) for s in sectors(payload, density)]
    # Header bytes 6/7 select geometry/Pack; records follow in disk order,
    # without sector numbers. The final <H writes the sum low byte first.
    # The trailer sums uncompressed bytes only, independent of tags and Pack mode.
    return (b'FDA1.0' + bytes((density, int(packed))) + b''.join(records)
            + struct.pack('<H', sum(payload) & 0xffff))


def make_atr(payload, density):
    """Wrap supported logical disk bytes in a canonical 16-byte ATR header."""
    if len(payload) != payload_size(density):
        raise FormatError('Payload size does not match FDA geometry')
    return Archive(payload, {'sector_size': GEOMETRIES[density][1]}).atr()


@dataclass(frozen=True)
class ATRImage:
    """Validated disk bytes and geometry, retaining the original ATR header separately."""

    density: int
    payload: bytes
    header: bytes


def read_atr(blob):
    """Return an ATRImage after checking signature, size and supported geometry.

    Only logical boot sectors are accepted. Header bytes 8..15 are retained
    for reporting, but they cannot be represented in an FDA archive.
    Raise FormatError for malformed, unsupported or padded layouts.
    """
    if len(blob) < 16 or blob[:2] != b'\x96\x02':
        raise FormatError('Missing 16-byte ATR header / $0296 signature')
    # ATR offsets 2/4/6 hold size-low, sector size and size-high, little-endian.
    # Image size is measured in 16-byte paragraphs, excluding the header.
    low, sector_size, high = struct.unpack_from('<HHH', blob, 2)
    declared = (low | high << 16) * 16
    payload = blob[16:]
    if len(payload) != declared:
        raise FormatError(f'ATR declares {declared} data bytes, has {len(payload)}')
    # Require both the nominal sector size and exact logical payload length.
    # This rejects DD layouts with padded boot sectors instead of silently
    # treating padding as the beginning of sector 4.
    for density, (_, size) in enumerate(GEOMETRIES):
        if size == sector_size and len(payload) == payload_size(density):
            return ATRImage(density, payload, blob[:16])
    raise FormatError(
        f'Unsupported ATR geometry/layout: {len(payload)} bytes, '
        f'{sector_size}-byte sectors; FDA supports 720/1040 x 128 or '
        '720/1440/2880 x 256 with three 128-byte boot sectors')


def atr_to_fda(blob, *, packed=True):
    """Validate an ATR and return FDA bytes, with optional Pack OFF encoding."""
    disk = read_atr(blob)
    return encode(disk.payload, disk.density, packed=packed)


def read_disk(blob):
    """Detect ATR or DCM/DC3 by signature and require an FDA-supported geometry."""
    if blob[:1] in (b'\xf9', b'\xfa'):
        blob = decode_dcm(blob).atr()
    return read_atr(blob)


def fda_to_atr(blob):
    """Validate the complete FDA stream and return an ATR with a canonical header."""
    return decode(blob).atr()


def write_output(path, data, *, force=False):
    """Write completed bytes; return True if written, False if already identical.

    Different existing contents require force=True. A temporary sibling avoids
    truncating an old output on failure. An exclusive hard link prevents a
    concurrent overwrite without force; os.replace installs forced output.
    The parent directory must exist. Filesystem failures propagate as OSError.
    """
    path = Path(path)
    if path.exists() and not force:
        if path.read_bytes() == data:
            return False
        raise FileExistsError(f'Refusing to overwrite {path}; use --force')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.fda-', delete=False) as f:
            temporary = Path(f.name)
            f.write(data)
        if force:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    """Run the CLI; return 0 on success or 1 for an I/O/format error."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name, help_text in (('pack', 'ATR/DCM/DC3 -> FDA'), ('unpack', 'FDA/DCM/DC3 -> ATR')):
        command = commands.add_parser(name, help=help_text)
        command.add_argument('input', type=Path)
        command.add_argument('output', type=Path, nargs='?', help='Default: change file extension')
        command.add_argument('--force', action='store_true', help='Replace an existing output')
        if name == 'pack':
            command.add_argument('--no-compress', action='store_true', help='Use Atari Pack OFF')
    info = commands.add_parser('info', help='Validate ATR/FDA/DCM/DC3 and print JSON information')
    info.add_argument('input', type=Path)
    args = parser.parse_args(argv)
    try:
        blob = args.input.read_bytes()
        # Inspection uses the same strict readers as conversion, then emits metadata.
        if args.command == 'info':
            if blob.startswith(b'\x96\x02'):
                disk = read_atr(blob)
                count, size = GEOMETRIES[disk.density]
                report = dict(format='ATR', density=disk.density, sector_count=count,
                              sector_size=size, payload_bytes=len(disk.payload),
                              payload_sha256=hashlib.sha256(disk.payload).hexdigest(),
                              header_metadata_hex=disk.header[8:].hex())
            elif blob[:1] in (b'\xf9', b'\xfa'):
                report = decode_dcm(blob).report
            else:
                report = dict(decode(blob).report, format='FDA1.0')
                report.pop('sectors')
            print(json.dumps(report, indent=2))
            return 0
        # Check identity as well as spelling: a hard link may alias the input file.
        output = args.output or args.input.with_suffix('.fda' if args.command == 'pack' else '.atr')
        if output.resolve() == args.input.resolve() or (
                output.exists() and output.samefile(args.input)):
            raise FormatError('Input and output must be different files')
        if args.command == 'pack':
            disk = read_disk(blob)
            result = encode(disk.payload, disk.density, packed=not args.no_compress)
            if any(disk.header[8:]):
                print('Note: ATR header metadata is not stored in FDA; '
                      'sector contents are preserved.', file=sys.stderr)
        else:
            result = decode_dcm(blob).atr() if blob[:1] in (b'\xf9', b'\xfa') else fda_to_atr(blob)
        written = write_output(output, result, force=args.force)
        print(f'{args.input} -> {output}: {len(blob)} -> {len(result)} bytes'
              + ('' if written else ' (already identical)'))
        return 0
    except (OSError, FormatError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
