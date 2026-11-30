# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# board.tcl: XCKU3P PCIe card; the board-specific settings build.tcl reads

set board(part)        xcku3p-ffvb676-1-e
# PCIe lanes 0-3 of the edge connector are GTY quad 225; the refclk is MGTREFCLK1_225.
set board(pcie_quad)   GTY_Quad_225
set board(pcie_width)  X4
# On-board 100 MHz oscillator; the encoder clock is made from it.
set board(sysclk_mhz)  100
set board(core_mhz)    325
set board(xdc)         [file join [file dirname [file normalize [info script]]] board.xdc]
