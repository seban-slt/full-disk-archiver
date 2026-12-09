# Disk-image fixtures

`make test-corpus` reads ATR, DCM and DC3 files recursively from this directory.
Input files stay unchanged; outputs go to `build/fda_corpus/`.

`public/` contains the supplied test set. Other files here are ignored by Git
and can be used for local tests. Add only redistributable images to `public/`.
See [test setup](../../../docs/TESTING.md).
