CC ?= gcc
CFLAGS = -O3 -std=c11 -Wall -Wextra -ffp-contract=off
BUILD = build
LIB = $(BUILD)/libcuttable.so

.PHONY: all clean test bench

all: $(LIB)

$(LIB): native/kernel.c native/kernel.h native/build.sh | $(BUILD)
	sh native/build.sh

$(BUILD):
	mkdir -p $(BUILD)

test: all
	python3 -m unittest discover -s tests -v

bench: all
	python3 tests/benchmark.py

clean:
	rm -rf $(BUILD)
