#!/bin/sh
# Build the native kernel shared library. Kept as a standalone script so the
# toolchain invocation is identical inside and outside `make`.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CC="${CC:-gcc}"
CFLAGS="${CFLAGS:--O3 -std=c11 -Wall -Wextra -ffp-contract=off}"

mkdir -p "$ROOT/build"
$CC $CFLAGS -fPIC -shared \
    "$ROOT/native/kernel.c" \
    -o "$ROOT/build/libcuttable.so" -lm

echo "built $ROOT/build/libcuttable.so"
