# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# design_encode_pcie.tcl: board-independent block design; build.tcl calls create_design
#
# XDMA in AXI-Stream mode. H2C pixels go to the encoder, its .jls comes back on C2H, and the
# XDMA AXI-Lite BAR reaches the register banks:
#   0x0000 openjls_axis_regs   0x1000 axis_ready_gate   0x2000 axis_packet_gate
# The encoder runs on its own clock (MMCM from the board oscillator), across AXIS clock
# converters from the XDMA user clock.

proc create_design {name sysclk_mhz core_mhz pcie_quad pcie_width} {
  create_bd_design $name

  # Ports
  set sys_clk [create_bd_intf_port -mode Slave -vlnv xilinx.com:interface:diff_clock_rtl:1.0 sys_clk]
  set_property CONFIG.FREQ_HZ [expr {int($sysclk_mhz * 1000000)}] $sys_clk
  set pcie_refclk [create_bd_intf_port -mode Slave -vlnv xilinx.com:interface:diff_clock_rtl:1.0 pcie_refclk]
  set_property CONFIG.FREQ_HZ 100000000 $pcie_refclk
  create_bd_intf_port -mode Master -vlnv xilinx.com:interface:pcie_7x_mgt_rtl:1.0 pcie_mgt
  set perst [create_bd_port -dir I -type rst pcie_perst_n]
  set_property CONFIG.POLARITY ACTIVE_LOW $perst

  # PCIe
  set refbuf [create_bd_cell -type ip -vlnv xilinx.com:ip:util_ds_buf refclk_buf]
  set_property CONFIG.C_BUF_TYPE IBUFDSGTE $refbuf

  set xdma [create_bd_cell -type ip -vlnv xilinx.com:ip:xdma xdma_0]
  set_property -dict [list \
    CONFIG.mode_selection {Advanced} \
    CONFIG.pl_link_cap_max_link_width $pcie_width \
    CONFIG.pl_link_cap_max_link_speed {8.0_GT/s} \
    CONFIG.axi_data_width {128_bit} \
    CONFIG.axisten_freq {250} \
    CONFIG.xdma_axi_intf_mm {AXI_Stream} \
    CONFIG.xdma_rnum_chnl {1} \
    CONFIG.xdma_wnum_chnl {1} \
    CONFIG.axilite_master_en {true} \
    CONFIG.axilite_master_size {64} \
    CONFIG.axilite_master_scale {Kilobytes} \
    CONFIG.pf0_device_id {9034} \
  ] $xdma
  # The quad is only settable once GT selection is on.
  set_property CONFIG.en_gt_selection {true} $xdma
  set_property CONFIG.select_quad $pcie_quad $xdma
  # 64-bit prefetchable BARs: they fit the window a host sized for most cards, and a root
  # port without hot-plug may have no non-prefetchable window at all. No register here
  # has read side effects.
  set_property -dict [list \
    CONFIG.axil_master_64bit_en {true} \
    CONFIG.axil_master_prefetchable {true} \
    CONFIG.xdma_pcie_64bit_en {true} \
    CONFIG.xdma_pcie_prefetchable {true} \
  ] $xdma

  # Encoder clock and reset
  set clkw [create_bd_cell -type ip -vlnv xilinx.com:ip:clk_wiz core_clk]
  set_property -dict [list \
    CONFIG.PRIM_SOURCE {Differential_clock_capable_pin} \
    CONFIG.PRIM_IN_FREQ $sysclk_mhz \
    CONFIG.CLKOUT1_REQUESTED_OUT_FREQ $core_mhz \
    CONFIG.USE_RESET {false} \
  ] $clkw
  set rst [create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset core_rst]

  # Datapath
  set regs [create_bd_cell -type ip -vlnv isentropic:openjls:openjls_axis_regs:1.6 openjls_axis_regs_0]
  set_property -dict [list \
    CONFIG.BITNESS {8} \
    CONFIG.MAX_IMAGE_WIDTH {65535} \
    CONFIG.MAX_IMAGE_HEIGHT {65535} \
  ] $regs
  create_bd_cell -type module -reference axis_ready_gate axis_ready_gate_0
  create_bd_cell -type module -reference axis_packet_gate axis_packet_gate_0

  set h2c_cc [create_bd_cell -type ip -vlnv xilinx.com:ip:axis_clock_converter h2c_cc]
  set h2c_dw [create_bd_cell -type ip -vlnv xilinx.com:ip:axis_dwidth_converter h2c_dw]
  set_property CONFIG.M_TDATA_NUM_BYTES {1} $h2c_dw
  set c2h_dw [create_bd_cell -type ip -vlnv xilinx.com:ip:axis_dwidth_converter c2h_dw]
  set_property CONFIG.M_TDATA_NUM_BYTES {16} $c2h_dw
  set c2h_cc [create_bd_cell -type ip -vlnv xilinx.com:ip:axis_clock_converter c2h_cc]

  set smc [create_bd_cell -type ip -vlnv xilinx.com:ip:smartconnect axi_smc]
  set_property -dict [list CONFIG.NUM_SI {1} CONFIG.NUM_MI {3} CONFIG.NUM_CLKS {2}] $smc

  # Interfaces
  connect_bd_intf_net [get_bd_intf_ports pcie_refclk] [get_bd_intf_pins refclk_buf/CLK_IN_D]
  connect_bd_intf_net [get_bd_intf_ports pcie_mgt] [get_bd_intf_pins xdma_0/pcie_mgt]
  connect_bd_intf_net [get_bd_intf_ports sys_clk] [get_bd_intf_pins core_clk/CLK_IN1_D]

  connect_bd_intf_net [get_bd_intf_pins xdma_0/M_AXIS_H2C_0] [get_bd_intf_pins h2c_cc/S_AXIS]
  connect_bd_intf_net [get_bd_intf_pins h2c_cc/M_AXIS] [get_bd_intf_pins h2c_dw/S_AXIS]
  connect_bd_intf_net [get_bd_intf_pins h2c_dw/M_AXIS] [get_bd_intf_pins openjls_axis_regs_0/s_axis_pixel]
  connect_bd_intf_net [get_bd_intf_pins openjls_axis_regs_0/m_axis_jls] [get_bd_intf_pins axis_ready_gate_0/s_axis]
  connect_bd_intf_net [get_bd_intf_pins axis_ready_gate_0/m_axis] [get_bd_intf_pins axis_packet_gate_0/s_axis]
  connect_bd_intf_net [get_bd_intf_pins axis_packet_gate_0/m_axis] [get_bd_intf_pins c2h_dw/S_AXIS]
  connect_bd_intf_net [get_bd_intf_pins c2h_dw/M_AXIS] [get_bd_intf_pins c2h_cc/S_AXIS]
  connect_bd_intf_net [get_bd_intf_pins c2h_cc/M_AXIS] [get_bd_intf_pins xdma_0/S_AXIS_C2H_0]

  connect_bd_intf_net [get_bd_intf_pins xdma_0/M_AXI_LITE] [get_bd_intf_pins axi_smc/S00_AXI]
  connect_bd_intf_net [get_bd_intf_pins axi_smc/M00_AXI] [get_bd_intf_pins openjls_axis_regs_0/s_axi_ctrl]
  connect_bd_intf_net [get_bd_intf_pins axi_smc/M01_AXI] [get_bd_intf_pins axis_ready_gate_0/s_axi_ctrl]
  connect_bd_intf_net [get_bd_intf_pins axi_smc/M02_AXI] [get_bd_intf_pins axis_packet_gate_0/s_axi_ctrl]

  # Clocks and resets
  connect_bd_net [get_bd_pins refclk_buf/IBUF_OUT] [get_bd_pins xdma_0/sys_clk_gt]
  connect_bd_net [get_bd_pins refclk_buf/IBUF_DS_ODIV2] [get_bd_pins xdma_0/sys_clk]
  connect_bd_net [get_bd_ports pcie_perst_n] [get_bd_pins xdma_0/sys_rst_n]

  connect_bd_net [get_bd_pins xdma_0/axi_aclk] \
    [get_bd_pins h2c_cc/s_axis_aclk] [get_bd_pins c2h_cc/m_axis_aclk] [get_bd_pins axi_smc/aclk]
  connect_bd_net [get_bd_pins xdma_0/axi_aresetn] \
    [get_bd_pins h2c_cc/s_axis_aresetn] [get_bd_pins c2h_cc/m_axis_aresetn] \
    [get_bd_pins axi_smc/aresetn] [get_bd_pins core_rst/ext_reset_in]

  connect_bd_net [get_bd_pins core_clk/clk_out1] [get_bd_pins core_rst/slowest_sync_clk] \
    [get_bd_pins axi_smc/aclk1] \
    [get_bd_pins h2c_cc/m_axis_aclk] [get_bd_pins h2c_dw/aclk] \
    [get_bd_pins openjls_axis_regs_0/aclk] [get_bd_pins axis_ready_gate_0/aclk] \
    [get_bd_pins axis_packet_gate_0/aclk] [get_bd_pins c2h_dw/aclk] [get_bd_pins c2h_cc/s_axis_aclk]
  connect_bd_net [get_bd_pins core_clk/locked] [get_bd_pins core_rst/dcm_locked]
  connect_bd_net [get_bd_pins core_rst/peripheral_aresetn] \
    [get_bd_pins h2c_cc/m_axis_aresetn] [get_bd_pins h2c_dw/aresetn] \
    [get_bd_pins openjls_axis_regs_0/aresetn] [get_bd_pins axis_ready_gate_0/aresetn] \
    [get_bd_pins axis_packet_gate_0/aresetn] [get_bd_pins c2h_dw/aresetn] [get_bd_pins c2h_cc/s_axis_aresetn]

  # Address map on the AXI-Lite BAR
  set space [get_bd_addr_spaces xdma_0/M_AXI_LITE]
  assign_bd_address -offset 0x0000 -range 4K -target_address_space $space [get_bd_addr_segs openjls_axis_regs_0/s_axi_ctrl/*]
  assign_bd_address -offset 0x1000 -range 4K -target_address_space $space [get_bd_addr_segs axis_ready_gate_0/s_axi_ctrl/*]
  assign_bd_address -offset 0x2000 -range 4K -target_address_space $space [get_bd_addr_segs axis_packet_gate_0/s_axi_ctrl/*]
}
