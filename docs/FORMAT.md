# FDA1.0 file format

FDA stores disk geometry and sector data. Program version 1.1 uses the same
**FDA1.0** file format. Byte values below are hexadecimal; sector numbers start at 1.

## File layout

| Offset | Bytes | Meaning |
|---|---:|---|
| `$00` | 6 | ASCII `FDA1.0`: `46 44 41 31 2E 30` |
| `$06` | 1 | Geometry code |
| `$07` | 1 | Pack: `$00` OFF, `$01` ON |
| `$08` | variable | Sector records, in order |
| After the last sector | 2 | Sum of all uncompressed data bytes modulo 65536, low byte first |

| Code | Menu name | Sectors | Sector size | Total data bytes |
|---:|---|---:|---:|---:|
| `$00` | Single | 720 | 128 | 92,160 |
| `$01` | Medium | 1040 | 128 | 133,120 |
| `$02` | Double | 720 | 256 | 183,936 |
| `$03` | 360 | 1440 | 256 | 368,256 |
| `$04` | 720 | 2880 | 256 | 736,896 |

The first three sectors always contain **128 bytes**, including in 256-byte
geometries. FDA has no ATR header or ATR metadata.

## Sector records

Each sector starts with one tag byte:

| Tag | Following bytes |
|---|---|
| `$00` | None: the entire sector is zero-filled. |
| `$01` | Exactly one sector of raw data. |
| `$02`–`$FF` | RLE data, using this tag as the sector's marker `M`. |

There is no stored sector number, compressed length or end marker. The decoder
stops a record after producing the required 128 or 256 output bytes. The next
byte begins the next sector. With Pack OFF, the encoder emits `$01` and raw data
for every sector, including zero-filled sectors.

## RLE encoding

With Pack ON, a zero sector is stored as `$00`. Otherwise, the encoder picks the
highest unused byte in `$02`–`$FF` as `M`. If none is available, it uses raw mode.
Because `M` is absent from the source data, literal bytes need no escaping.

Inside an RLE record:

- A byte other than `M` is a literal.
- `M N V` means exactly `N` copies of byte `V`.
- Runs of 1–3 bytes stay literal; runs of at least 4 use a three-byte token.
- FDA 1.1 splits runs at **254 bytes**. Decoders also accept a count of 255,
  provided the run fits in the remaining sector space. Counts 0–3 are invalid.

For example, 4 copies of `$AA`, 3 of `$BB` and 121 of `$CC` form a 128-byte sector:

```text
FF | FF 04 AA | BB BB BB | FF 79 CC
 M     4 x AA   literals   121 x CC
```

The complete record is 10 bytes. A 256-byte sector filled with `$41` becomes:

```text
FF | FF FE 41 | 41 41
 M    254 x 41  literals
```

The count and value fields are data, even when equal to `M`. `$00` is not a
special count meaning 256. The checksum covers the original disk bytes only;
sector tags, run counts and the header do not contribute.

The encoder uses RLE whenever a marker is available, even if it saves no space.
The Python encoder produces the same sector records as FDA 1.1 on Atari.

## Validation and legacy archives

FDA 1.1 checks the signature, geometry and Pack flag before writing the disk.
Decoding rejects invalid run counts, sector overflow, truncated data and checksum
mismatches. The Python decoder also requires the stream to end immediately after
the checksum.

The original Pack ON encoder could duplicate a byte after a 255-byte run and
count raw-sector data twice in the checksum. These bugs are fixed in 1.1;
old affected files require the explicit [legacy repair mode](TOOLS.md#legacy-repair).

## Format references

- FDA: this document describes the format implemented in
  [fda.py](../fda.py) and [recover_fda.py](../recover_fda.py).
- ATR: [SIO2PC header description and sector layouts](https://github.com/jhallen/atari-tools#atr-header-format),
  including the original header description attributed to Nick Kennedy.
  [Atari800's SIO implementation](https://github.com/atari800/atari800/blob/98cc2dc749867c9c7317a0271ba062a6c797f886/src/sio.c)
  distinguishes logical, physical and padded boot-sector layouts; FDA tools
  accept only the logical layout described above.
- DCM/DC3: [Atari800's decoder](https://github.com/atari800/atari800/blob/98cc2dc749867c9c7317a0271ba062a6c797f886/src/compfile.c),
  especially `dcm_pass()` and `CompFile_DCMtoATR()`, provides an implementation
  reference. [dcm.py](../dcm.py) explains this project's record handling and checks.
