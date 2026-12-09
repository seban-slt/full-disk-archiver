"""Decode Disk Communicator 3.x (.dcm/.dc3) into logical disk sectors.

A stream contains passes; each pass contains numbered sector records. Records
may store literals, runs or changes relative to the preceding encoded sector.
This decoder returns an Archive, shared with the FDA decoder, but uses no FDA RLE.

Implementation reference: Atari800, CompFile_DCMtoATR() and dcm_pass():
https://github.com/atari800/atari800/blob/98cc2dc749867c9c7317a0271ba062a6c797f886/src/compfile.c
Format links and supported image layouts: docs/FORMAT.md#format-references.
"""

import hashlib
from collections import Counter

from recover_fda import Archive, FormatError


def decode_dcm(blob):
    """Return an Archive from a complete DCM stream or raise FormatError.

    Multipart ($F9) files must already be concatenated in order. Omitted
    sectors are zero-filled, but do not replace the previous-sector buffer.
    Single-file ($FA) passes retain that buffer; multipart passes reset it.
    DCM has no checksum, so structural validity cannot establish disk identity.
    """
    pos = 0
    context = 'header'

    def fail(message):
        """Raise a format error with the cursor, pass and sector context."""
        raise FormatError(f'DCM at 0x{pos:x} ({context}): {message}')

    def take(count):
        """Consume exactly count bytes; reject truncation before advancing the cursor."""
        nonlocal pos
        if pos + count > len(blob):
            fail(f'truncated stream (need {count} bytes)')
        result = blob[pos:pos + count]
        pos += count
        return result

    def byte():
        """Read one unsigned byte from the compressed stream."""
        return take(1)[0]

    def word():
        """Read a little-endian 16-bit sector number."""
        return int.from_bytes(take(2), 'little')

    # Pass header: $F9 multipart / $FA single-file, flags, first sector (LE16).
    # Flags: bit 7 = final pass, bits 5-6 = density, bits 0-4 = pass number.
    archive_type, flags = byte(), byte()
    if archive_type not in (0xf9, 0xfa):
        fail('missing $F9/$FA signature')
    first_pass = flags & 0x1f
    # Original Diskcomm starts at 1; some emulator writers start at 0.
    if first_pass not in (0, 1) or (archive_type == 0xf9 and first_pass != 1):
        fail('missing first pass; combine multipart files in order')
    geometry = flags & 0x60
    if geometry not in (0x00, 0x20, 0x40):
        fail('unsupported density bits')
    # DCM's density bits are not FDA geometry indices: $00 is SD, $20 is DD,
    # and $40 is ED. Pre-fill the nominal disk with zeros for omitted sectors.
    sector_size = 256 if geometry == 0x20 else 128
    nominal_count = 1040 if geometry == 0x40 else 720
    output = bytearray(384 + (nominal_count - 3) * sector_size)
    # This buffer holds the last encoded sector, not necessarily sector N-1.
    # Skipped sector numbers remain zero in output without clearing this buffer.
    # Delta records modify it in place; only the finished sector is copied out.
    previous = bytearray(256)
    last_sector = 0
    passes = []
    modes = Counter()

    while True:
        pass_number = flags & 0x1f
        ordinal = len(passes) + 1
        context = f'pass {ordinal}'
        # ordinal counts actual passes; the on-disk number has only five bits.
        expected = {(first_pass + ordinal - 1) & 0x1f}
        # Diskcomm's documented counter anomaly after pass 31.
        # Accept both the normal 1..31,0,1 wrap and the historical 1..31,31,0.
        if first_pass == 1 and ordinal > 31:
            expected.add((ordinal - 1) & 0x1f)
        if pass_number not in expected:
            fail(f'out-of-order or missing pass: got {pass_number}, expected {sorted(expected)}')
        passes.append(pass_number)
        if archive_type == 0xf9:
            # Multipart passes start with a fresh delta base. A single-file
            # $FA pass can refer back to the last record of the preceding pass.
            previous[:] = bytes(256)
        sector = word()
        while True:
            context = f'pass {ordinal}, sector {sector}, record 0x{pos:x}'
            record = byte()
            if record == 0x45:
                # An explicit dummy sector number (often $0045) can precede
                # the end marker. It is not a disk address to validate/write.
                break
            # Sector addresses increase across pass boundaries too. A gap means
            # omitted zero sectors, not missing bytes to read from the archive.
            if not last_sector < sector <= 9999:
                fail(f'invalid or non-increasing sector number {sector}')
            # Record bit 7 means the next sector number is implicit (current + 1).
            # The low seven bits select a coding method; $45 ends the pass.
            mode = record & 0x7f
            if mode == 0x41:
                # $41: replace a prefix, whose bytes are stored in reverse order.
                # The following byte is an inclusive index, hence the +1 for a Python slice.
                # Example: index $02 followed by X Y Z writes Z Y X at offsets
                # 0..2; the remaining suffix stays from the previous sector.
                end = byte() + 1
                if end > sector_size:
                    fail('prefix delta exceeds sector size')
                previous[:end] = take(end)[::-1]
            elif mode == 0x42:
                if sector_size != 128:
                    fail('DOS-sector encoding $42 requires 128-byte sectors')
                # $42: a DOS-style sector, 124 copies of one byte followed by four tail bytes.
                # Read only five stored bytes: V a b c d expands to V*124 + abcd.
                tail = take(5)
                previous[:128] = tail[:1] * 124 + tail[1:]
            elif mode == 0x43:
                # $43 alternates literal spans and repeated-byte spans. Each boundary
                # is an absolute exclusive sector offset, not a length or an FDA run count.
                # For example, 02 a b 06 Z starts with literal 'ab', then four Zs;
                # the next boundary switches back to literal bytes at offset 6.
                offset = 0
                literal = True
                first = True
                while offset < sector_size:
                    end = byte()
                    # Initial zero is an empty literal span. Later zero is
                    # the exclusive end offset 256, including a full DD run.
                    # Thus 00 00 V encodes a DD sector filled with V: skip the
                    # initial literals, then repeat V through offset 256.
                    if end == 0 and not first:
                        if sector_size != 256:
                            fail('RLE end offset 256 in a 128-byte sector')
                        end = 256
                    if not offset <= end <= sector_size:
                        fail('RLE offsets go backwards or exceed sector size')
                    length = end - offset
                    # A literal span consumes length bytes; a repeat span always
                    # consumes its one value byte, even when length is zero.
                    previous[offset:end] = take(length) if literal else bytes((byte(),)) * length
                    offset = end
                    # Equal boundaries allow an empty span, but still switch
                    # modes. No separate literal/repeat tag is stored in the file.
                    literal = not literal
                    first = False
            elif mode == 0x44:
                # $44: retain the prefix and replace everything from this offset onward.
                # Unlike $41, the bytes are forward-ordered and the offset is
                # the first byte to replace. At $7C in SD, exactly four follow.
                start = byte()
                if start >= sector_size:
                    fail('suffix delta starts outside the sector')
                previous[start:sector_size] = take(sector_size - start)
            elif mode == 0x46:
                # This record has no sector payload; leave the delta buffer intact.
                pass  # Repeat the previous encoded sector, not an omitted zero sector.
            elif mode == 0x47:
                # $47: a whole raw sector replaces the previous-sector buffer.
                previous[:sector_size] = take(sector_size)
            else:
                fail(f'unknown sector coding ${record:02X}')
            # DCM DD records use full 256-byte buffers even for boot sectors;
            # copy only their logical first 128 bytes into the ATR-compatible output.
            # Keep all 256 bytes in previous: a later delta may reuse its upper half.
            size = 128 if sector <= 3 else sector_size
            start = (sector - 1) * 128 if sector <= 3 else 384 + (sector - 4) * sector_size
            # Keep explicit sectors beyond the nominal geometry; FDA conversion applies
            # its own supported-geometry check after DCM has preserved their data.
            if start + size > len(output):
                output.extend(bytes(start + size - len(output)))
            output[start:start + size] = previous[:size]
            modes[f'{mode:02X}'] += 1
            last_sector = sector
            # Bit 7 belongs to this record but describes the *next* address.
            # $C7 is raw data followed immediately by another record; $47 is
            # raw data followed by a two-byte address, then the next record.
            sector = sector + 1 if record & 0x80 else word()
        # $45 ends a pass, not necessarily the file. The pass header's bit 7
        # decides whether another header follows; EOF alone is not sufficient.
        if flags & 0x80:
            if pos != len(blob):
                fail(f'{len(blob) - pos} trailing bytes after the final pass')
            break
        if pos == len(blob):
            fail('missing final pass; multipart archives require all parts')
        if byte() != archive_type:
            fail('archive type changed between passes')
        flags = byte()
        if flags & 0x60 != geometry:
            fail('density changed between passes')

    payload = bytes(output)
    count = max(nominal_count, last_sector)
    report = dict(format='DCM', archive_type=f'{archive_type:02X}',
                  sector_count=count, sector_size=sector_size,
                  payload_bytes=len(payload), source_bytes=len(blob),
                  payload_sha256=hashlib.sha256(payload).hexdigest(),
                  checksum_present=False, passes=len(passes), pass_numbers=passes,
                  sector_modes=dict(sorted(modes.items())),
                  encoded_sectors=sum(modes.values()), omitted_sectors=count - sum(modes.values()))
    return Archive(payload, report)
