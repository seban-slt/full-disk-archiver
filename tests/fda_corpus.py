#!/usr/bin/env python3
"""Generate/import disk images and verify FDA Pack ON/OFF round trips.

Synthetic profiles and supplied ATR/DCM/DC3 files share the same conversion
checks. Inputs stay untouched; generated images and JSON/Markdown reports go
to build/fda_corpus/. Known damaged DCMs are explicit rejection cases.
Run with ``make test-corpus``; see ../docs/TESTING.md and ../docs/FORMAT.md.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from fda import encode, make_atr, read_atr, write_output
from recover_fda import FormatError, GEOMETRIES, decode
from dcm import decode_dcm

PROFILES = ('zeros', 'runs', 'markers', 'literals', 'noise')
DENSITIES = ('sd', 'ed', 'dd', 'dsdd', '720k')
EXPECTED_DCM_REJECTIONS = json.loads(
    (ROOT / 'tests/corpus_expected_rejections.json').read_text())


def synthetic_payload(density, profile):
    """Generate a complete logical disk for one geometry index and named profile."""
    count, size = GEOMETRIES[density]
    result = bytearray()
    for index in range(count):
        length = 128 if index < 3 else size
        if profile == 'zeros':
            data = bytes(length)
        elif profile == 'runs':
            run = min(length, (1, 2, 3, 4, 127, 128, 129, 253, 254, 255, 256)[index % 11])
            start = (index // 11) % (length - run + 1)
            data = bytes(17 + (i & 1) for i in range(length))
            data = data[:start] + b'A' * run + data[start + run:]
        elif profile == 'markers':
            if length == 128:
                data = b'\xff' * length if index % 2 else bytes(range(128, 256))
            elif index % 3 == 0:
                data = bytes(range(256))  # No unused marker.
            elif index % 3 == 1:
                data = bytes(range(2, 256)) + b'\x02\x03'  # 0 and 1 cannot be markers.
            else:
                missing = 2 + index % 254
                data = bytes(v for v in range(256) if v != missing) + b'\x00'
        elif profile == 'literals':
            data = (b'\x00\x01\xfe\xff' * (length // 4) if index % 2
                    else bytes(range(length)))
        # A per-sector digest is deterministic across runs and independent of PRNG state.
        elif profile == 'noise':
            seed = f'FDA-corpus-v1:{density}:{index}'.encode('ascii')
            data = hashlib.shake_256(seed).digest(length)
        else:
            raise ValueError(profile)
        result.extend(data)
    return bytes(result)


def digest(data):
    """Return a SHA-256 hex string for identity checks and report fields."""
    return hashlib.sha256(data).hexdigest()


def decode_corpus_dcm(blob):
    """Return None only for a known byte stream rejected at its documented error.

    Keep this policy in the test runner: the production decoder still raises
    FormatError for these files. An accepted corrupt stream is a regression.
    """
    expected = EXPECTED_DCM_REJECTIONS.get(digest(blob))
    try:
        disk = decode_dcm(blob)
    except FormatError as exc:
        if expected is not None and str(exc) == expected['error']:
            return None
        raise
    if expected is not None:
        raise FormatError('Known corrupt DCM unexpectedly decoded successfully')
    return disk


def run(output, atr_dir):
    """Test generated and supplied images; write reports and return 0/1 status.

    Every valid image is encoded with and without compression, then decoded.
    Sector bytes and geometry must survive; ATR metadata is reported separately.
    Continue after an individual input fails so the report covers all cases.
    """
    output.mkdir(parents=True, exist_ok=True)
    specs = [(f'synthetic/{name}-{profile}', 'synthetic', (density, profile))
             for density, name in enumerate(DENSITIES) for profile in PROFILES]
    for p in sorted(atr_dir.rglob('*')):
        if p.is_file() and p.suffix.lower() in ('.atr', '.dcm', '.dc3'):
            relative = p.relative_to(atr_dir)
            # Include a path hash so equal stems in different formats do not collide.
            unique = digest(str(relative).encode('utf-8'))[:8]
            name = (Path('user') / relative.parent / f'{p.stem}-{unique}').as_posix()
            specs.append((name, 'user', p))
    records = []
    for name, kind, source in specs:
        record = dict(case=name, kind=kind, source=str(source) if kind != 'synthetic' else None)
        try:
            if kind == 'synthetic':
                density, profile = source
                payload = synthetic_payload(density, profile)
                atr = make_atr(payload, density)
            else:
                original = source.read_bytes()
                record.update(source_bytes=len(original), source_sha256=digest(original))
                if source.suffix.lower() in ('.dcm', '.dc3'):
                    record.update(input_format='DCM')
                    imported = decode_corpus_dcm(original)
                    if imported is None:
                        expected = EXPECTED_DCM_REJECTIONS[record['source_sha256']]
                        record.update(successful=True, outcome='expected_rejection',
                                      error=expected['error'], expectation=expected)
                        records.append(record)
                        print(f"{name}: EXPECTED REJECTION: {expected['error']}", flush=True)
                        continue
                    atr = imported.atr()
                    record.update(dcm=imported.report)
                else:
                    atr = original
                    record.update(input_format='ATR')
                disk = read_atr(atr)
                payload, density = disk.payload, disk.density
            # Round-trip both modes before writing any artifacts for this case.
            packed = encode(payload, density)
            raw = encode(payload, density, packed=False)
            decoded = decode(packed)
            unpacked = decode(raw)
            if decoded.payload != payload or unpacked.payload != payload:
                raise FormatError('Round trip changed sector contents')
            # ATR header metadata is intentionally not an FDA round-trip invariant.
            restored_atr = decoded.atr()
            if read_atr(restored_atr).density != density:
                raise FormatError('Round trip changed geometry')
            target = output / name
            target.parent.mkdir(parents=True, exist_ok=True)
            for suffix, data in (('.atr', atr), ('.packed.fda', packed),
                                 ('.raw.fda', raw), ('.restored.atr', restored_atr)):
                write_output(Path(str(target) + suffix), data)
            record.update(successful=True, outcome='round_trip', density=density,
                          sector_count=GEOMETRIES[density][0], sector_size=GEOMETRIES[density][1],
                          payload_bytes=len(payload), atr_bytes=len(atr),
                          packed_bytes=len(packed), raw_bytes=len(raw),
                          packed_to_payload_ratio=round(len(packed) / len(payload), 6),
                          sector_modes=decoded.report['sector_modes'],
                          payload_sha256=digest(payload), atr_sha256=digest(atr),
                          packed_sha256=digest(packed), raw_sha256=digest(raw),
                          atr_identical=restored_atr == atr)
            print(f'{name}: {len(payload)} -> {len(packed)} bytes, both round trips OK', flush=True)
        except (OSError, FormatError) as exc:
            record.update(successful=False, outcome='error', error=str(exc))
            print(f'{name}: ERROR: {exc}', flush=True)
        records.append(record)
    failed = sum(not r['successful'] for r in records)
    round_trips = sum(r['outcome'] == 'round_trip' for r in records)
    rejections = sum(r['outcome'] == 'expected_rejection' for r in records)
    report = dict(corpus_version=2, successful=not failed, cases=len(records),
                  round_trips=round_trips, expected_rejections=rejections,
                  failed=failed, pack_modes_per_case=2, records=records)
    write_output(output / 'manifest.json', (json.dumps(report, indent=2) + '\n').encode(), force=True)
    rows = ['# FDA corpus results', '',
            'Round trips compare sector bytes and geometry. `atr_identical` in JSON',
            'also compares the ATR header, whose metadata FDA does not preserve.', '',
            f'Pack ON/OFF round trips: **{round_trips}**; expected rejections: '
            f'**{rejections}**; failures: **{failed}**.', '',
            '| Case | Input | Disk bytes | FDA Pack ON | FDA Pack OFF | ON / data | Result |',
            '|---|---|---:|---:|---:|---:|---|']
    for r in records:
        name = r['case'].replace('|', '\\|').replace('\n', ' ')
        input_format = r.get('input_format', r['kind'])
        if r['outcome'] == 'round_trip':
            rows.append(f"| {name} | {input_format} | {r['payload_bytes']} | {r['packed_bytes']} | "
                        f"{r['raw_bytes']} | {r['packed_to_payload_ratio']:.2%} | OK |")
        else:
            error = r['error'].replace('|', '\\|').replace('\n', ' ')
            if r['outcome'] == 'expected_rejection':
                error = 'Expected rejection: ' + error
            rows.append(f'| {name} | {input_format} | — | — | — | — | {error} |')
    write_output(output / 'REPORT.md', ('\n'.join(rows) + '\n').encode(), force=True)
    print(f'{round_trips} round trips, {rejections} expected rejections, '
          f'{failed} failures; report: {output / "REPORT.md"}')
    return int(bool(failed))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'build/fda_corpus')
    parser.add_argument('--atr-dir', type=Path, default=ROOT / 'tests/fixtures/atr')
    args = parser.parse_args()
    raise SystemExit(run(args.output, args.atr_dir))
