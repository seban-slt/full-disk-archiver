# Third-party materials

The MIT license covers FDA and this project's own tools, tests and documentation.
It does not cover third-party software in disk images or external dependencies.

The 37 images in `tests/fixtures/atr/public/` were supplied and selected for
publication by Sebastian Igielski. Their bytes, file names and embedded credits
are unchanged. Original download locations and a complete author list were not
retained. See the [fixture inventory](tests/fixtures/atr/public/CONTENTS.md)
for file sizes and SHA-256 hashes. These images are not relicensed under MIT.

SoftSynth (Christian Nieber, 1985), found in `soft_synth_disk1.atr`, is listed as
public-domain software in [ATARI magazin, November/December 1989, disk PD 28](https://www.atarimania.com/mags/pdf/Atari-Magazin-89-11-12.pdf#page=26).
This records the program's historical distribution status; it does not establish
the licensing of every additional file in the supplied SoftSynth disk images.

`grzyb_gfx_collection.atr` includes a configured [BiboDOS 5.1N](https://atari.fox-1.nl/atari-400-800-xl-xe/400-800-xl-xe-tools/bibodos-5-1n/)
kernel by E. Reuss / Compy-Shop (1987), stored as `MSDOS.SYS`; it does not include
`BDUP.SYS`. ABBUC lists BiboDOS in its [PD library as disk 0764](https://abbuc.de/mitglieder/hardware-ressort/hardwareinfos/).

The release package does not include standalone DOS files or Atari/drive ROMs.
Altirra, XASM and Py65 are external dependencies. Optional emulator tests require
locally supplied BiboDOS 5.4RF files; see
[test setup](docs/TESTING.md#optional-emulator-tests).
