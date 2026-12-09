#!/usr/bin/env python3
"""Check the format/drive menus and NORMAL restore under DOS in Altirra.

The scenario checks field redraws, IRQ/drive-mask preservation, directory
return and a real DOS file-not-found error. Disk images are disposable.
Setup: ../docs/TESTING.md#optional-emulator-tests; Session: test_altirra.py.
"""

import hashlib
import json
import re
import subprocess
import time

from altirra_bridge import AltirraBridge
from support import ROOT
from dos_disk import create_disk
from test_altirra import Session, atr
from test_fda_cpu import sample_disk
from fda import encode


def main():
    """Run menu/format/error scenarios and save screenshots plus a JSON result."""
    out = ROOT / 'build/format-mode/emulator'
    out.mkdir(parents=True, exist_ok=True)
    boot, archive, target = (out / n for n in ('boot.atr', 'archive.atr', 'target.atr'))
    xex = (ROOT / 'build/full_disk_archiver.xex').read_bytes()
    create_disk(boot, [('AUTORUN.SYS', xex)], boot=True)
    blocks = sample_disk(0)
    create_disk(archive, [('TEST.FDA', encode(b''.join(blocks), 0))])
    # Same geometry and readable sector 1: NORMAL must still take the format path.
    target.write_bytes(atr(sample_disk(0, zeros=True)))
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
                session = Session(b, out)
                labels = session.labels
                session.wait({'MSG_MENU'})
                # VIMIRQ ($0216/7) must survive menu editing and temporary format overrides.
                original_irq = b.memdump(0x216, 2)
                assert b.memdump(labels['TOMS_DRIVE_MASK'], 1) == b'\x01'
                assert b.memdump(labels['TOMS_ENABLED'], 1) == b'\x00'
                b.screenshot(str(out / 'menu-auto.png'))
                for mode, text in [(1, b'NORMAL'), (2, b' TURBO'), (0, b' AUTO ')]:
                    session.key('O')
                    session.wait({'MSG_MENU'})
                    assert b.memdump(labels['FORMAT_MODE'], 1) == bytes([mode])
                    assert b.memdump(labels['FORMAT_VALUE'], 6) == text
                    b.screenshot(str(out / f'menu-{text.decode().strip().lower()}.png'))
                # Reach the drive editor with arrows/RETURN, then use digit keys.
                for _ in range(2):
                    session.key('MINUS')
                    session.wait({'MSG_MENU'})
                assert b.memdump(labels['MENU_SELECTION'], 1) == b'\x07'
                session.key('RETURN')
                session.wait({'MSG_TOMS_DRIVES'})
                for key in ('1', '2', '5', '8'):
                    session.key(key)
                    session.wait({'MSG_TOMS_DRIVES'})
                field = labels['TOMS_DRIVES_VALUE']
                assert b.memdump(labels['TOMS_DRIVE_MASK'], 1) == b'\x92'
                assert b.memdump(field, 8) == bytes(v | 128 for v in b'-2--5--8')
                assert b.memdump(0x216, 2) == original_irq
                b.screenshot(str(out / 'turbo-drive-editor.png'))
                session.key('RETURN')
                session.wait({'MSG_MENU'})
                for enabled in (1, 0):
                    session.key('T')
                    session.wait({'MSG_MENU'})
                    assert b.memdump(labels['TOMS_ENABLED'], 1) == bytes([enabled])
                    assert b.memdump(labels['TOMS_DRIVE_MASK'], 1) == b'\x92'
                    assert b.memdump(field, 8) == b'-2--5--8'
                session.key('V')
                session.wait({'MSG_TOMS_DRIVES'})
                # Empty mask and ignored keys, followed by D2-only selection.
                for key in ('2', '5', '8', '0', '9', 'T'):
                    session.key(key)
                    session.wait({'MSG_TOMS_DRIVES'})
                assert b.memdump(labels['TOMS_DRIVE_MASK'], 1) == b'\x00'
                assert b.memdump(field, 8) == bytes(v | 128 for v in b'--------')
                session.key('2')
                session.wait({'MSG_TOMS_DRIVES'})
                session.key('RETURN')
                session.wait({'MSG_MENU'})
                assert b.memdump(labels['TOMS_DRIVE_MASK'], 1) == b'\x02'
                for _ in range(3):
                    session.key('EQUALS')
                    session.wait({'MSG_MENU'})
                assert b.memdump(labels['MENU_SELECTION'], 1) == b'\x0a'
                session.key('RETURN')
                session.wait({'MSG_CONFIRM_EXIT'})
                session.key('N')
                session.wait({'MSG_MENU'})
                for enabled in (0, 1):
                    session.key('C')
                    session.wait({'MSG_MENU'})
                    assert b.memdump(labels['SCREEN_ENABLED'], 1) == bytes([enabled])
                session.key('O')  # NORMAL
                # Directory overlay must restore all underlying screen fields.
                screen = b.memdump(labels['SCREEN_LAYOUT'], labels['SCREEN_ROWS'] * 32)
                session.key('R')
                session.wait({'MSG_CHOOSE_DRIVE'})
                session.key('1')
                session.wait({'MSG_DIRECTORY_KEYS'})
                session.key('RETURN')
                session.wait({'MSG_MENU'})
                after = b.memdump(labels['SCREEN_LAYOUT'], labels['SCREEN_ROWS'] * 32)
                assert bytes(v & 127 for v in after) == bytes(v & 127 for v in screen)
                session.key('T')  # NORMAL formatting independent of the sector-I/O switch.
                session.wait({'MSG_MENU'})
                irq = b.memdump(0x216, 2)
                b.screenshot(str(out / 'turbo-d2-menu.png'))
                session.filename('F', 'TEST')
                swaps = session.operate('normal-restore', archive, target)
                assert target.read_bytes() == atr(blocks)
                assert b.memdump(0x216, 2) == irq
                assert b.memdump(labels['TOMS_ENABLED'], 1) == b'\x01'
                assert b.memdump(labels['TOMS_DRIVE_MASK'], 1) == b'\x02'
                assert b.memdump(labels['FORMAT_VALUE'], 6) == b'NORMAL'
                # An actual DOS error exercises the relocated numeric-error field.
                session.filename('F', 'MISSING')
                session.wait({'MSG_INSERT_SOURCE'})
                session.mount_disk(archive)
                session.key('SPACE')
                session.wait({'MSG_IO_ERROR'})
                error = b.memdump(labels['LAST_IO_ERROR'], 1)[0]
                assert error == 170, error
                assert bytes(v & 127 for v in b.memdump(labels['MSG_IO_ERROR'] + 20, 3)) == b'170'
                b.screenshot(str(out / 'io-error.png'))
                session.key('SPACE')
                session.wait({'MSG_MENU'})
                report = dict(successful=True, menu_modes=3, last_menu_item=True,
                              drive_editor=True, drive_mask=2, empty_mask=True,
                              drive_mask_preserved_by_global_toggle=True,
                              directory_overlay=True, restored_atr_identical=True,
                              irq_restored=True, toms_setting_preserved=True,
                              numeric_error=error, disk_prompts=swaps,
                              xex_sha256=hashlib.sha256(xex).hexdigest())
                (out / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
                print('Format menu, directory, NORMAL restore and I/O error fields: OK', flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == '__main__':
    main()
