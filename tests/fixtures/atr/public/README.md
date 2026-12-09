# Supplied test images

These images are read by `make test-corpus`. See [CONTENTS.md](CONTENTS.md) for
file sizes, hashes and attribution, and [THIRD_PARTY.md](../../../../THIRD_PARTY.md)
for license scope.

`dcm/grim1.dc3` and `dcm/grim2.dc3` are malformed input fixtures. Their hashes
and expected decoder errors are recorded in `tests/corpus_expected_rejections.json`.
An unexpected error or unexpected successful decode fails the tests.
