"""Create/read disposable DOS 2 style double-density ATRs for emulator tests.

This small fixture builder expects nonempty 8.3-named files that fit on one
720-sector DD disk; it is not a general filesystem implementation or validator.
BiboDOS boot files must be provided locally: ../docs/TESTING.md.
DOS directory/VTOC/sector-chain layout reference:
https://github.com/jhallen/atari-tools#filesystem-format
"""

import struct

from support import ROOT

DOS_FIXTURES = ROOT / 'tests/fixtures/bibodos'


def offset(number):
    """Map a one-based sector number to its byte offset in a logical DD ATR."""
    return 16 + (number-1)*128 if number <= 3 else 16+384+(number-4)*256


def create_disk(path, files, boot=False, drive_mask=None):
    """Write a disposable DD ATR containing (8.3_name, bytes) file pairs.

    boot=True prepends the locally supplied DOS files and boot sectors.
    drive_mask optionally patches that specific BiboDOS boot configuration.
    The compact fixture builder assumes valid names and enough free sectors.
    """
    if drive_mask is not None and (not boot or not 1 <= drive_mask <= 255):
        raise ValueError('drive_mask requires a boot disk and a nonzero byte')
    disk = bytearray(16 + 384 + 717*256)
    struct.pack_into('<HHH', disk, 0, 0x296, (len(disk)-16)//16, 256)
    # Reserve sector 0 (not on disk), boot 1-3, VTOC 360, directory 361-368
    # and sector 720, which has no allocation bit in this DOS layout.
    used = set(range(4)) | set(range(360, 369)) | {720}
    if boot:
        boot_sectors = bytearray((DOS_FIXTURES / 'boot-sectors.bin').read_bytes())
        assert len(boot_sectors) == 384, 'Expected three 128-byte boot sectors'
        if drive_mask is not None:
            # BiboDOS 5.4RF loads these sectors at $0700. Its $0720 mask
            # allocates per-drive buffers at boot; bit 0 enables D1, etc.
            assert boot_sectors[0x20] == 1, 'Unexpected original BiboDOS drive mask'
            boot_sectors[0x20] = drive_mask
        disk[16:400] = boot_sectors
        files = [('BDOS.SYS', (DOS_FIXTURES / 'BDOS.SYS').read_bytes()),
                 ('BDUP.SYS', (DOS_FIXTURES / 'BDUP.SYS').read_bytes())] + files
    free = iter(n for n in range(4, 720) if n not in used)
    for index, (name, data) in enumerate(files):
        # A DD data sector has 253 payload bytes followed by a three-byte chain trailer.
        chunks = [data[i:i+253] for i in range(0, len(data), 253)]
        chain = [next(free) for _ in chunks]
        used.update(chain)
        for i, (sector, chunk) in enumerate(zip(chain, chunks)):
            start = offset(sector)
            disk[start:start+len(chunk)] = chunk
            following = chain[i+1] if i+1 < len(chain) else 0
            # Trailer: six-bit file index + two high next-sector bits, next-sector low,
            # then valid payload length. A zero next-sector number terminates the file.
            disk[start+253:start+256] = bytes(
                [index*4 | following >> 8, following & 255, len(chunk)])
        # Directory sectors use eight 16-byte entries, even on a DD disk.
        # Each entry stores flags, sector count, first sector, then an 8+3 name.
        start = offset(361 + index//8) + (index % 8)*16
        stem, _, ext = name.partition('.')
        entry = struct.pack('<BHH', 0x42, len(chain), chain[0])
        entry += (stem.ljust(8) + ext.ljust(3)).encode('ascii')
        disk[start:start+16] = entry
    vtoc = offset(360)
    struct.pack_into('<BHH', disk, vtoc, 2, 707,
                     sum(n not in used for n in range(720)))
    # VTOC bits are MSB-first: one means free, zero means allocated/reserved.
    for sector in range(720):
        if sector not in used:
            disk[vtoc+10+sector//8] |= 0x80 >> (sector % 8)
    path.write_bytes(disk)


def read_file(path, name):
    """Follow a file chain in a generated test ATR and return its exact data bytes."""
    disk = path.read_bytes()
    stem, _, ext = name.partition('.')
    key = (stem.ljust(8) + ext.ljust(3)).encode('ascii')
    for index in range(64):
        start = offset(361+index//8) + (index % 8)*16
        entry = disk[start:start+16]
        if entry[0] & 0x40 and entry[5:] == key:
            sector = int.from_bytes(entry[3:5], 'little')
            result = bytearray()
            seen = set()
            while sector:
                assert sector not in seen
                seen.add(sector)
                start = offset(sector)
                data = disk[start:start+256]
                result.extend(data[:data[255]])
                sector = ((data[253] & 3) << 8) | data[254]
            return bytes(result)
    raise FileNotFoundError(name)
