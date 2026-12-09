# Tests and compatibility

## Automated tests

Install XASM, GNU Make and Python 3. CPU tests additionally require Py65:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
make test CPU_PYTHON=.venv/bin/python
```

Individual targets:

| Command | Coverage |
|---|---|
| `make` | Build, memory layout, IRQ lookup placement and source formatting |
| `make test-python` | Converters, validation, legacy repair and rejection handling |
| `make test-corpus` | ATR/DCM/DC3 and generated images, Pack ON/OFF round trips |
| `make test-cpu CPU_PYTHON=.venv/bin/python` | Actual 6502 codec and disk loops, screen/progress, formatting and turbo drive mask |

The CPU suite runs 46,688 sector-codec cases and covers all five geometries,
buffer boundaries, disk swaps and I/O errors. Its CIO/SIO calls are simulated.
PyPy with Py65 can speed up these tests.

The image corpus includes 25 generated cases and 37 supplied images. Two known
damaged GRIM files must be rejected with their expected errors; other failures
are reported normally. Reports and generated images go to `build/fda_corpus/`.
Use `make clean-corpus` to remove generated images while retaining the last report.

Local ATR/DCM/DC3 files can be added under `tests/fixtures/atr/`. Only the selected
files under `public/` are tracked. See the [fixture inventory](../tests/fixtures/atr/public/CONTENTS.md).

## Optional emulator tests

`make test-emulator` requires `AltirraBridgeServer` on PATH, its matching
`altirra_bridge` Python SDK, Py65, and these locally supplied BiboDOS 5.4RF files
in `tests/fixtures/bibodos/`:

| File | Expected SHA-256 |
|---|---|
| `BDOS.SYS` | `688eaa41beca49cd4da1ed21ad0a67ccc457e84d55e5eef51c2bd00660d3225f` |
| `BDUP.SYS` | `bb4f38a8d509079c8013bc1e72e15ccd82d830023c061d40a598e7ec1a14f3ca` |
| `boot-sectors.bin` | `c422c2bb7816d7fbde88dc6bd329c4cdf217831b6cfef5a96b0bc191b88e7a07` |

The boot file contains three consecutive 128-byte boot sectors, without an ATR
header. These standalone DOS files are not included and are not needed by `make test`.

```sh
make test-emulator CPU_PYTHON=/path/to/python-with-altirra-bridge-and-py65
```

These tests start and stop their own emulator, create temporary disk images
under `build/`, and check transfers, prompts, screen state and return to DOS.
They use PAL, 800XL/64K, BASIC off, AltirraOS and generic accelerated SIO.
They do not test physical-drive turbo timing.

## Compatibility

An earlier build passed byte-for-byte SD, ED and DD round-trip tests on a
PAL Atari computer connected to a TOMS720 drive on D2, with turbo enabled.
The current drive-selection menu was tested
in the CPU harness and emulator. Other DOSes, real TOMS 1050 / 1050 Turbo drives,
NTSC and physical 360/720 KB operations have not been verified for this release.
