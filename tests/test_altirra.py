#!/usr/bin/env python3
"""Run FDA under locally supplied BiboDOS in a disposable Altirra instance.

Unlike the CPU harness, these tests boot DOS and exercise its CIO/SIO paths.
Session drives menu prompts, swaps temporary ATRs and waits for disk writeback.
Generic accelerated SIO is used, not a physical turbo-drive timing model.
Setup and invocation: ../docs/TESTING.md#optional-emulator-tests.
"""

import argparse
import json
import hashlib
import re
import struct
import subprocess
import time

from altirra_bridge import AltirraBridge
from support import ROOT, read_labels
from dos_disk import create_disk, read_file
from test_fda_cpu import sample_disk
from recover_fda import decode
from fda import encode


def atr(sectors):
    """Build a logical ATR for the SD/DD sector lists used by these scenarios."""
    payload = b''.join(sectors)
    header = bytearray(16)
    struct.pack_into('<HHH', header, 0, 0x296, len(payload)//16,
                     len(sectors[-1]))
    return bytes(header) + payload


class Session:
    """Drive FDA through keyboard prompts and manage disposable disk-image swaps."""

    def __init__(self, bridge, out):
        self.b, self.out, self.labels = bridge, out, read_labels()
        self.events = []

    def advance(self, frames=60):
        """Advance emulated frames and return the resulting CPU register snapshot."""
        self.b.frame(frames)
        return self.b.regs()

    def wait(self, allowed):
        """Wait for an allowed keyboard prompt, saving a screenshot on mismatch/timeout."""
        for _ in range(1200):
            regs = self.advance()
            pc = int(regs['PC'][1:], 16)
            # Recognize prompts from the keyboard-loop PC and active message pointer,
            # not screenshot text or a fixed delay that might miss a slow operation.
            if self.labels['WAIT_KEY?POLL_KEYBOARD'] <= pc < self.labels['WAIT_KEY?RESTORE_Y']:
                msg = int.from_bytes(self.b.memdump(self.labels['MESSAGE_LMS'], 2), 'little')
                name = next((k for k, v in self.labels.items()
                             if v == msg and k.startswith('MSG_')), hex(msg))
                if name in allowed:
                    return name, regs
                self.b.screenshot(str(self.out / 'unexpected.png'))
                raise AssertionError(f'Unexpected prompt {name}: {regs}')
        self.b.screenshot(str(self.out / 'timeout.png'))
        raise AssertionError(f'No keyboard prompt: {regs}')

    def key(self, key):
        """Send one emulator key name and allow the menu to process it."""
        self.b.key(key)
        self.advance(10)

    def flush_disk(self):
        # Headless MOUNT unloads without an explicit flush. Auto-flush uses
        # wall time, not emulated frames: retain each image for its 2s timer.
        """Wait for host-time writeback before replacing the currently mounted ATR."""
        time.sleep(2.6)
        self.advance(2)

    def filename(self, command, name):
        """Choose an operation and enter a base filename without its FDA extension."""
        self.key(command)
        self.wait({'MSG_FILENAME'})
        for char in name:
            self.key(char)
        self.key('RETURN')

    def mount_disk(self, path):
        """Mount an ATR as D1; emulator drive indices start at zero."""
        self.b.mount(0, str(path))

    def operate(self, operation, source, destination):
        """Answer source/destination swap prompts until completion; return the swap count."""
        swaps = 0
        while True:
            prompt, _ = self.wait({'MSG_INSERT_SOURCE', 'MSG_INSERT_DESTINATION', 'MSG_FINISHED'})
            if prompt == 'MSG_FINISHED':
                break
            disk = source if prompt == 'MSG_INSERT_SOURCE' else destination
            self.events.append({'operation': operation, 'prompt': prompt,
                                'disk': disk.name})
            self.flush_disk()
            self.mount_disk(disk)
            self.key('SPACE')
            swaps += 1
            assert swaps < 100, 'Disk swap loop'
        self.b.screenshot(str(self.out / f'{operation}.png'))
        self.key('SPACE')
        self.wait({'MSG_MENU'})
        # Let the emulator's automatic writeback reach the disposable ATR.
        self.flush_disk()
        print(f'{operation}: completed, {swaps} disk insertions', flush=True)
        return swaps


def main(exit_only=False):
    """Boot DOS/FDA, optionally run full round trips, then verify return to DOS."""
    out = ROOT / 'build/emulator'
    out.mkdir(parents=True, exist_ok=True)
    boot = out / 'boot.atr'
    create_disk(boot, [('AUTORUN.SYS', (ROOT/'build/full_disk_archiver.xex').read_bytes())], boot=True)
    log = (out / 'server.log').open('w+')
    server = subprocess.Popen(
        ['AltirraBridgeServer', '--settings=none', '--no-basic',
         '--machine=800XL', '--memory=64K', '--pacing=unlimited'],
        stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            log.seek(0)
            match = re.search(r'token-file: (\S+)', log.read())
            if match:
                break
            time.sleep(.05)
        else:
            raise RuntimeError('Bridge did not start')
        with AltirraBridge.from_token_file(match[1]) as bridge:
            bridge._sock.settimeout(10)
            bridge.config('video', 'pal')
            bridge.config('diskemu', 'generic')
            bridge.boot(str(boot))
            session = Session(bridge, out)
            _, initial_regs = session.wait({'MSG_MENU'})
            bridge.screenshot(str(out / 'startup.png'))
            results = []
            cases = [] if exit_only else [(2, True, 'PACKED'), (0, False, 'RAW')]
            for density, packed, name in cases:
                sectors = sample_disk(density)
                source = out / f'{name.lower()}-source.atr'
                archive_disk = out / f'{name.lower()}-archive.atr'
                restored = out / f'{name.lower()}-restored.atr'
                source.write_bytes(atr(sectors))
                create_disk(archive_disk, [])
                # A different geometry forces the program's format path.
                restored.write_bytes(atr(sample_disk(0 if density == 2 else 2, zeros=True)))
                if not packed:
                    session.key('P')
                    session.wait({'MSG_MENU'})
                session.filename('K', name)
                pack_swaps = session.operate(f'{name.lower()}-pack', source, archive_disk)
                blob = read_file(archive_disk, name+'.FDA')
                assert blob == encode(b''.join(sectors), density, packed=packed), \
                    'Atari and Python encoders differ'
                decoded = decode(blob)
                assert decoded.payload == b''.join(sectors)
                assert decoded.report['packed'] == packed
                session.filename('F', name)
                restore_swaps = session.operate(f'{name.lower()}-restore', archive_disk, restored)
                assert restored.read_bytes() == atr(sectors), 'Restored ATR differs'
                _, regs = session.wait({'MSG_MENU'})
                assert regs['S'] == initial_regs['S'], 'Menu stack leaked'
                results.append({'density': density, 'packed': packed,
                                'archive_bytes': len(blob), 'pack_insertions': pack_swaps,
                                'restore_insertions': restore_swaps,
                                'payload_sha256': hashlib.sha256(decoded.payload).hexdigest()})
            bridge.mount(0, str(boot))
            session.key('B')
            session.wait({'MSG_CONFIRM_EXIT'})
            session.key('Y')
            session.advance(600)
            bridge.screenshot(str(out / 'back-to-dos.png'))
            # SAVMSC points to DOS screen memory, which contains ANTIC codes, not ASCII.
            screen = int.from_bytes(bridge.memdump(0x58, 2), 'little')
            text = ''.join(chr((v & 127)+32 if (v & 127) < 64 else v & 127)
                           for v in bridge.memdump(screen, 960))
            assert 'B I B O D O S' in text, 'DOS menu did not return'
            (out / 'result.json').write_text(json.dumps(
                {'config': bridge.config(), 'cases': results,
                 'xex_sha256': hashlib.sha256((ROOT/'build/full_disk_archiver.xex').read_bytes()).hexdigest(),
                 'return_to_dos': True, 'events': session.events,
                 'registers': bridge.regs()}, indent=2)+'\n')
            print('Altirra + BDOS: ' + ('exit test' if exit_only else 'round trips and exit')
                  + ' passed', flush=True)
    finally:
        server.terminate()
        try:
            server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
        log.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exit-only', action='store_true', help='Only boot and return to DOS')
    main(parser.parse_args().exit_only)
