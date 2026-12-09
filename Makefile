XASM ?= xasm
PYTHON ?= python3
# Py65 is required only for the CPU tests, not for building the XEX.
CPU_PYTHON ?= $(PYTHON)

.PHONY: all test test-python test-corpus test-cpu test-emulator clean clean-corpus
all: build/full_disk_archiver.xex

build/full_disk_archiver.xex: src/full_disk_archiver.xsm src/fda_screen_layout.xsm
	mkdir -p build
	$(XASM) src/full_disk_archiver.xsm -o $@ -l build/full_disk_archiver.lst -t build/full_disk_archiver.lab
	$(PYTHON) tests/check_build.py

test: all test-python test-corpus
	$(MAKE) test-cpu

test-python:
	$(PYTHON) -m unittest -v test_recover_fda test_fda test_dcm test_fda_corpus

test-corpus:
	$(PYTHON) tests/fda_corpus.py

test-cpu: all
	$(CPU_PYTHON) tests/test_fda_cpu.py
	$(CPU_PYTHON) tests/test_screen_output.py
	$(CPU_PYTHON) tests/test_format_mode.py

test-emulator: all
	$(CPU_PYTHON) tests/test_altirra.py
	$(CPU_PYTHON) tests/test_screen_altirra.py
	$(CPU_PYTHON) tests/test_format_altirra.py


clean:
	rm -f build/full_disk_archiver.xex build/full_disk_archiver.lst build/full_disk_archiver.lab

# Remove generated disk images; retain the last corpus manifest and report.
clean-corpus:
	rm -rf build/fda_corpus/synthetic build/fda_corpus/user
