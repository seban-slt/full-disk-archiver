"""Check the assembled FDA memory layout and XASM source conventions.

Run automatically by make after the XEX and label table have been written.
Assertions guard against overlap, IRQ page-crossing penalties and accidental
source-format changes. This is a build check, not an Atari runtime test.
"""

from support import ROOT, read_labels, segments


labels = read_labels()
assert labels['ZERO_PAGE_END'] <= 0x100, 'Workspace extends beyond zero page'
assert labels['CODE_END'] <= labels['FONT_BUFFER'], 'Code/data overlaps the character set'
# The text screen is a fixed number of 32-byte rows; messages follow it.
assert labels['MSG_MENU'] - labels['SCREEN_LAYOUT'] == 32 * labels['SCREEN_ROWS']
# Keep all eight IRQ lookup reads at four cycles, even with the biased base.
assert (labels['TOMS_DRIVE_BITS'] - 0x31) >> 8 == (labels['TOMS_DRIVE_BITS'] + 7) >> 8, \
    'TOMS bit lookup crosses a page; adjust table placement to retain IRQ timing'
for addr, data in segments(ROOT / 'build/full_disk_archiver.xex'):
    assert addr + len(data) <= 0x10000
# XASM sources use ASCII/LF and real tabs with mnemonics at column 32.
for path in (ROOT / 'src').glob('*.xsm'):
    if not path.is_file():
        continue
    data = path.read_bytes()
    assert b'\r' not in data and b'\x9b' not in data, path
    assert all(value in (9, 10) or 32 <= value < 127 for value in data), path
    for line in data.decode('ascii').splitlines():
        if not line or line.startswith(';') or '\t' not in line:
            continue
        expanded = line.expandtabs(8)
        prefix = expanded[:32]
        assert not prefix.strip() or ' ' not in prefix.strip(), (path, line)
        assert len(expanded) > 32 and expanded[32] != ' ', (path, line)
print(f'Build OK: code/data ends at ${labels["CODE_END"]:04X}; '
      f'{labels["FONT_BUFFER"]-labels["CODE_END"]} bytes before font.')
