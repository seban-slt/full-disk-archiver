# Full Disk Archiver 1.1

A whole-disk archiver for Atari XL/XE by **Seban / Code3^Sight** (1993, 2026).
Save a disk to an FDA file with optional RLE compression, or restore it to a disk.

**[Download FDA11.XEX](https://github.com/seban-slt/full-disk-archiver/releases/download/v1.1/FDA11.XEX)**
· [Release package](https://github.com/seban-slt/full-disk-archiver/releases/tag/v1.1)

![FDA 1.1](docs/images/fda-1.1.png)

## Running on Atari

Use an XL/XE with **64 KB RAM**, BASIC disabled, and your own DOS.
Load `FDA11.XEX` from DOS. The tested setup uses PAL and BiboDOS 5.4RF.
The release package does not include DOS.

| Key | Action |
|---|---|
| K | Read a disk into an FDA file |
| F | Restore an FDA file to a disk |
| S / D | Select source / destination drive |
| R | Browse the directory |
| P | Toggle compression |
| T | Toggle TOMS turbo |
| V | Select turbo drives: 1–8 toggle, RETURN finishes |
| C | Toggle screen output during transfers |
| O | Select AUTO / NORMAL / TURBO formatting |
| B | Return to DOS |

Enter archive names without `.FDA`. For a single-drive operation, follow the
swap prompts. **Restoring an archive overwrites the destination disk.**

With Screen OFF, the progress marker is red while writing and green while
reading. Prompts and errors temporarily restore the screen.

TOMS turbo starts OFF with D1 selected. For a TOMS720 on D2 and a standard
SIO server on D1, press `V`, `1`, `2`, RETURN, then `T`: DriVes should show
`-2------` and Toms should be ON. This uses the TOMS/Top Drive protocol.

| Format | Behaviour |
|---|---|
| AUTO | Formats when needed; uses turbo formatting only with Toms ON and the destination selected in DriVes. |
| NORMAL | Always formats using the normal command. |
| TURBO | Always formats using the turbo command; requires a compatible drive. |

NORMAL and TURBO formatting are independent of Toms and DriVes. Those settings
still control subsequent sector transfers.

## Building

Install XASM, GNU Make and Python 3, then run `make`.
The output is `build/full_disk_archiver.xex`. Tested with XASM 3.3.0.

## Python tools

The converters use only the Python 3 standard library:

```sh
python3 fda.py pack disk.atr archive.fda
python3 fda.py unpack archive.fda restored.atr
python3 fda.py info archive.fda
```

DCM/DC3 import is also supported. See [tool usage](docs/TOOLS.md).

## Documentation

- [FDA1.0 file format and RLE](docs/FORMAT.md)
- [Tests and compatibility](docs/TESTING.md)
- [Changelog](CHANGELOG.md)

## License

FDA, its tools, tests and documentation are released under [MIT](LICENSE).
Test disk images retain their own authorship and terms; see
[third-party materials](THIRD_PARTY.md).
