# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# Makefile: ojls_pcie, the host client for the PCIe card

CC      ?= gcc
CFLAGS  ?= -O2 -g
CFLAGS  += -std=c11 -Wall -Wextra -D_POSIX_C_SOURCE=200809L -D_DEFAULT_SOURCE
LDLIBS  += -pthread

ojls_pcie: ojls_pcie.c ojls_regs.h
	$(CC) $(CFLAGS) -o $@ ojls_pcie.c $(LDLIBS)

clean:
	rm -f ojls_pcie

.PHONY: clean
