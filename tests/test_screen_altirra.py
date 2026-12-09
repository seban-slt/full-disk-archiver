#!/usr/bin/env python3
"""Observe Screen OFF and progress markers during Altirra disk operations.

ScreenSession samples both OS shadow registers and actual ANTIC/GTIA state.
It checks visible swap/error prompts and restored files as well as screenshots.
See ../docs/TESTING.md#optional-emulator-tests for local DOS/SDK requirements.
"""

import json
import hashlib
import re
import subprocess
import time

from altirra_bridge import AltirraBridge
from support import ROOT
from dos_disk import create_disk, read_file
from test_altirra import Session, atr
from test_fda_cpu import sample_disk
from fda import encode


class ScreenSession(Session):
    """Extend menu automation with DMA, player graphics and progress observations."""

    def __init__(self, bridge, out):
        super().__init__(bridge, out)
        self.blank_samples = 0
        self.visible_prompts = []
        self.progress_positions = []
        self.progress_screenshots = set()
        self.progress_name = 'idle'
        self.progress_color = None

    def begin_progress(self, name, color):
        """Reset observations for one transfer and set its expected read/write colour."""
        self.blank_samples = 0
        self.progress_positions.clear()
        self.progress_screenshots.clear()
        self.progress_name = name
        self.progress_color = color

    def advance(self, frames=60):
        """Advance emulation, then sample blank-screen progress without stopping the CPU."""
        regs = super().advance(frames)
        # Require both the OS shadow (SDMCTL) and ANTIC DMACTL to be blank.
        # A shadow write alone may not yet have reached the hardware register.
        if self.b.memdump(0x22F, 1) == b'\x00':
            if self.b.antic()['DMACTL'] == '$00':
                self.blank_samples += 1
                if self.blank_samples == 1:
                    self.b.screenshot(str(self.out / f'{self.progress_name}-screen-off.png'))
                gtia = self.b.gtia()
                # Three CPU-written player shapes mark the endpoints and current position;
                # this progress display must not enable player/missile DMA.
                if all(int(gtia[f'GRAFP{i}'][1:], 16) == 0xC0 for i in range(3)):
                    assert gtia['GRACTL'] == '$00', gtia
                    assert int(gtia['COLPM0'][1:], 16) == self.progress_color, gtia
                    assert gtia['COLPM1'] == gtia['COLPM2'] == '$08', gtia
                    assert tuple(int(gtia[f'HPOSP{i}'][1:], 16) for i in (1, 2)) == (64, 192), gtia
                    position = int(gtia['HPOSP0'][1:], 16)
                    assert 64 <= position <= 192, gtia
                    self.progress_positions.append(position)
                    for name, low, high in [('start', 64, 65), ('middle', 120, 136), ('end', 180, 192)]:
                        if low <= position <= high and name not in self.progress_screenshots:
                            self.b.screenshot(str(self.out / f'{self.progress_name}-progress-{name}.png'))
                            self.progress_screenshots.add(name)
        return regs

    def wait(self, allowed):
        """Require every keyboard prompt to restore text DMA and hide progress players."""
        prompt, regs = super().wait(allowed)
        assert self.b.memdump(0x22F, 1) == b'\x21', prompt
        assert self.b.antic()['DMACTL'] == '$21', prompt
        assert all(self.b.gtia()[f'GRAFP{i}'] == '$00' for i in range(3)), prompt
        self.visible_prompts.append(prompt)
        return prompt, regs


def main():
    """Verify write/read progress, malformed-input cleanup and display state on DOS return."""
    out = ROOT / 'build/progress-colors/emulator'
    out.mkdir(parents=True, exist_ok=True)
    boot, archive, target = (out / n for n in ('boot.atr', 'archive.atr', 'target.atr'))
    blocks = sample_disk(0)
    create_disk(boot, [('AUTORUN.SYS', (ROOT / 'build/full_disk_archiver.xex').read_bytes())], boot=True)
    # Invalid count crosses the second sector after the first write with DMA off.
    bad = b'FDA1.0\x00\x01\x00\xff\xff\x81A'
    create_disk(archive, [('TEST.FDA', encode(b''.join(blocks), 0)), ('BAD.FDA', bad)])
    target.write_bytes(atr(sample_disk(2, zeros=True)))
    capture = out / 'readback.atr'
    create_disk(capture, [])
    with (out / 'server.log').open('w+') as log:
        process = subprocess.Popen(['AltirraBridgeServer', '--settings=none', '--no-basic',
                                    '--machine=800XL', '--memory=64K', '--pacing=unlimited'],
                                   stdout=log, stderr=log)
        try:
            for _ in range(200):
                log.seek(0)
                match = re.search(r'token-file: (\S+)', log.read())
                if match:
                    break
                if process.poll() is not None:
                    raise RuntimeError('Emulator exited before opening bridge')
                time.sleep(.05)
            else:
                raise RuntimeError('Bridge startup timeout')
            with AltirraBridge.from_token_file(match[1]) as b:
                b._sock.settimeout(20)
                b.config('video', 'pal')
                b.config('diskemu', 'generic')
                b.boot(str(boot))
                session = ScreenSession(b, out)
                session.wait({'MSG_MENU'})
                saved_colors = b.memdump(0x2C0, 3)
                saved_priority = b.memdump(0x26F, 1)
                # The loader itself blanks DMA; count transfer samples only.
                session.begin_progress('write', 0x26)
                session.key('C')
                session.wait({'MSG_MENU'})
                assert b.memdump(session.labels['SCREEN_ENABLED'], 1) == b'\x00'
                session.filename('F', 'TEST')
                swaps = session.operate('restore-off', archive, target)
                assert session.blank_samples > 0
                assert target.read_bytes() == atr(blocks)
                positions = session.progress_positions.copy()
                assert len(set(positions)) >= 5, positions
                assert positions == sorted(positions), positions
                assert session.progress_screenshots == {'start', 'middle', 'end'}
                assert b.memdump(session.labels['PROGRESS_POSITION'], 1) == b'\xc0'
                assert b.memdump(0x2C0, 3) == saved_colors
                assert b.memdump(0x26F, 1) == saved_priority
                good_samples = session.blank_samples
                # Read the restored disk into a new archive. Full-buffer and
                # final-flush swaps must hide/reinstate the green markers.
                session.begin_progress('read', 0xCA)
                session.filename('K', 'READ')
                read_swaps = session.operate('pack-off', target, capture)
                assert read_file(capture, 'READ.FDA') == encode(b''.join(blocks), 0)
                read_positions = session.progress_positions.copy()
                assert len(set(read_positions)) >= 5, read_positions
                assert read_positions == sorted(read_positions), read_positions
                assert session.progress_screenshots == {'start', 'middle', 'end'}
                assert b.memdump(session.labels['PROGRESS_POSITION'], 1) == b'\xc0'
                assert b.memdump(0x2C0, 3) == saved_colors
                assert b.memdump(0x26F, 1) == saved_priority
                read_samples = session.blank_samples
                session.begin_progress('write-error', 0x26)
                session.filename('F', 'BAD')
                for _ in range(10):
                    prompt, _ = session.wait({'MSG_INSERT_SOURCE', 'MSG_INSERT_DESTINATION', 'MSG_BAD_SECTOR'})
                    if prompt == 'MSG_BAD_SECTOR':
                        break
                    session.flush_disk()
                    session.mount_disk(archive if prompt == 'MSG_INSERT_SOURCE' else target)
                    session.key('SPACE')
                else:
                    raise AssertionError('Malformed sector was not rejected')
                b.screenshot(str(out / 'visible-error.png'))
                session.key('SPACE')
                session.wait({'MSG_MENU'})
                assert b.memdump(session.labels['SCREEN_ENABLED'], 1) == b'\x00'
                assert b.memdump(0x2C0, 3) == saved_colors
                assert b.memdump(0x26F, 1) == saved_priority
                session.mount_disk(boot)
                session.key('B')
                session.wait({'MSG_CONFIRM_EXIT'})
                session.key('Y')
                session.advance(600)
                screen = int.from_bytes(b.memdump(0x58, 2), 'little')
                text = ''.join(chr((v & 127) + 32 if (v & 127) < 64 else v & 127)
                               for v in b.memdump(screen, 960))
                assert 'B I B O D O S' in text
                assert all(b.gtia()[f'GRAFP{i}'] == '$00' for i in range(3))
                report = dict(successful=True, restore_payload_identical=True,
                              blank_transfer_samples=good_samples, disk_prompts=swaps,
                              visible_error=True, visible_prompts=session.visible_prompts,
                              progress_positions=positions, no_player_dma=True,
                              write_color='$26', read_color='$CA',
                              read_archive_identical=True, read_disk_prompts=read_swaps,
                              read_progress_positions=read_positions,
                              read_blank_transfer_samples=read_samples,
                              colors_restored=True, return_to_dos=True,
                              xex_sha256=hashlib.sha256((ROOT / 'build/full_disk_archiver.xex').read_bytes()).hexdigest())
                (out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
                print('Screen OFF: red writes and green reads without DMA; swap/end/error prompts visible; ATR/FDA identical.', flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == '__main__':
    main()
