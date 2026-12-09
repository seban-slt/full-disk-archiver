# Python tools

Run these commands from the repository directory. Only Python 3 and its standard
library are required.

## Conversion

```sh
python3 fda.py pack disk.atr archive.fda
python3 fda.py unpack archive.fda restored.atr
python3 fda.py pack disk.atr raw.fda --no-compress
python3 fda.py unpack demo.dc3 demo.atr
python3 fda.py pack demo.dcm demo.fda
python3 fda.py info archive.fda
```

Omit the output path to use the input name with `.fda` or `.atr` appended in place
of its extension. An existing identical output is left alone; replacing a
different file requires `--force`. Input and output must be different files.
Invalid input does not overwrite an existing output.

`info` validates ATR, FDA or DCM/DC3 and prints JSON. `pack` imports ATR or DCM/DC3;
`unpack` converts FDA or DCM/DC3 to ATR. There is no DCM encoder. Multipart DCM
input must contain all parts concatenated in order.

The five supported disk geometries are listed in [FORMAT.md](FORMAT.md).
ATR input must have a valid 16-byte header and three 128-byte boot sectors.
Padded/full-size boot-sector layouts and other geometries are rejected.
FDA preserves sector data and geometry, but not ATR header metadata such as
write protection. Restored ATRs receive a canonical header.

## Batch decoding

```sh
python3 recover_fda.py first.fda second.fda --output restored
```

Each validated archive produces an ATR. `manifest.json` records checksums,
sector details and any errors. Different existing output files are not replaced.

## Legacy repair

For files affected by the original Pack ON compressor's 255-byte-run and
raw-sector-checksum bugs:

```sh
python3 recover_fda.py damaged.fda --repair-legacy --output restored
```

This mode verifies the expected duplicate bytes, sector boundaries, legacy
checksum and exact re-encoding before saving an ATR. It does not repair arbitrary
corruption, Pack OFF files or mixtures of encoder variants. Use normal decoding
for valid FDA files. Inputs remain unchanged.

The manifest's `legacy_recovery` entry describes any repairs. Its
`legacy_checksum_ok` field verifies the old checksum rule; the regular
`checksum_ok` field still refers to the standard sum. This 16-bit sum cannot
prove that the recovered disk is identical to a lost original.
