# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# board.xdc: XCKU3P PCIe card pins. The GT lanes are placed by the XDMA IP (board.tcl).

set_property CFGBVS GND                               [current_design]
set_property CONFIG_VOLTAGE 1.8                       [current_design]
set_property BITSTREAM.GENERAL.COMPRESS true          [current_design]
set_property BITSTREAM.CONFIG.UNUSEDPIN Pullup        [current_design]
set_property BITSTREAM.CONFIG.OVERTEMPSHUTDOWN Enable [current_design]

set_property -dict {PACKAGE_PIN E18 IOSTANDARD LVDS} [get_ports sys_clk_clk_p]
set_property -dict {PACKAGE_PIN D18 IOSTANDARD LVDS} [get_ports sys_clk_clk_n]

set_property PACKAGE_PIN T7 [get_ports pcie_refclk_clk_p]
set_property PACKAGE_PIN T6 [get_ports pcie_refclk_clk_n]
create_clock -period 10.000 -name pcie_refclk [get_ports pcie_refclk_clk_p]

set_property -dict {PACKAGE_PIN A9 IOSTANDARD LVCMOS33 PULLUP true} [get_ports pcie_perst_n]
set_false_path -from [get_ports pcie_perst_n]
