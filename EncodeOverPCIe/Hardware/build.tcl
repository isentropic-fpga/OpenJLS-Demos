# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# build.tcl: recreate the EncodeOverPCIe project for one board, optionally the bitstream
#
# Usage: vivado -mode batch -source build.tcl
#          [-tclargs [--board DIR] [--bitstream] [--bitness N] [--threads N] [--build-dir PATH]
#                    [--core-mhz F --explore]]
#
# --board names a directory beside this script holding board.tcl and board.xdc
# (default ku3p-pcie). --build-dir is relative to the board directory (default build).
# --core-mhz overrides board(core_mhz); with --explore a timing failure only reports the
# estimated Fmax. Both are for finding the clock, not for staging a bitstream.

set hw_dir [file dirname [file normalize [info script]]]
set openjls_dir [file normalize [file join $hw_dir .. .. ThirdParty OpenJLS]]

if {![info exists argv]} { set argv {} }
proc arg_value {name default} {
  global argv
  set i [lsearch $argv $name]
  if {$i < 0} { return $default }
  return [lindex $argv [expr {$i + 1}]]
}

set board_dir [file join $hw_dir [arg_value --board ku3p-pcie]]
if {![file exists [file join $board_dir board.tcl]]} {
  error "no board.tcl in $board_dir"
}
source [file join $board_dir board.tcl]

set board(core_mhz) [arg_value --core-mhz $board(core_mhz)]
set explore [expr {[lsearch $argv --explore] >= 0}]

set bitness [arg_value --bitness 8]
if {![string is integer -strict $bitness] || $bitness < 8 || $bitness > 16} {
  error "--bitness must be an integer in 8..16 (got '$bitness')"
}
set threads [arg_value --threads 8]
if {![string is integer -strict $threads] || $threads < 1} {
  error "--threads must be a positive integer (got '$threads')"
}
set_param general.maxThreads $threads
set proj_dir [file normalize [file join $board_dir [arg_value --build-dir build]]]

create_project encode_pcie $proj_dir -part $board(part) -force
set_property target_language VHDL [current_project]

set ip_repo [file join $openjls_dir Sources Xilinx ip_repo]
if {![file isdirectory $ip_repo]} {
  error "Packaged IP repo not found at $ip_repo — run\
         \"git submodule update --init --recursive\" from the repo root."
}
set_property ip_repo_paths $ip_repo [current_project]
update_ip_catalog -rebuild

# The block design references these modules, so they must be in the project first.
add_files -norecurse [glob [file join $hw_dir rtl *.vhd]]
update_compile_order -fileset sources_1

source [file join $hw_dir design_encode_pcie.tcl]
create_design encode_pcie $board(sysclk_mhz) $board(core_mhz) $board(pcie_quad) $board(pcie_width)

# s_axis_pixel is 8 bits wide at BITNESS 8 and 16 above; the H2C downsizer follows.
set pixel_bytes [expr {$bitness <= 8 ? 1 : 2}]
set_property CONFIG.BITNESS $bitness [get_bd_cells openjls_axis_regs_0]
set_property CONFIG.M_TDATA_NUM_BYTES $pixel_bytes [get_bd_cells h2c_dw]
validate_bd_design
save_bd_design
puts "openjls: BITNESS=$bitness, pixel stream [expr {8 * $pixel_bytes}]-bit, core $board(core_mhz) MHz"

set bd_file [get_files encode_pcie.bd]
# One synthesis run instead of an out-of-context run per IP: less memory per build.
set_property synth_checkpoint_mode None $bd_file
generate_target all $bd_file
set wrapper [make_wrapper -files $bd_file -top]
add_files -norecurse $wrapper
set_property top encode_pcie_wrapper [get_filesets sources_1]
add_files -fileset constrs_1 -norecurse $board(xdc)
update_compile_order -fileset sources_1

if {[lsearch $argv --bitstream] >= 0} {
  # A near miss is mostly placement noise: retry other placer directives, keep the clock.
  set directives [expr {$explore ? "Default" : "Default ExtraTimingOpt ExtraNetDelay_high Explore"}]
  foreach directive $directives {
    if {$directive ne "Default"} {
      reset_runs impl_1
      set_property STEPS.PLACE_DESIGN.ARGS.DIRECTIVE $directive [get_runs impl_1]
    }
    launch_runs impl_1 -to_step write_bitstream -jobs 1
    wait_on_run impl_1
    if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} {
      error "Implementation failed — open the project in $proj_dir to inspect."
    }
    # Vivado writes the .bit despite violated timing, so gate on it here.
    set wns [get_property STATS.WNS [get_runs impl_1]]
    set whs [get_property STATS.WHS [get_runs impl_1]]
    if {$wns eq "" || $whs eq ""} {
      error "Could not read post-route WNS/WHS for impl_1 — cannot certify timing."
    }
    puts "Placer directive $directive: post-route slack setup $wns ns, hold $whs ns"
    if {$wns >= 0 && $whs >= 0} { break }
  }
  if {$explore} {
    # Only paths inside the encoder clock: the XDMA's own 250 MHz domain is fixed.
    open_run impl_1
    set clk [get_clocks -of_objects [get_pins -hier -filter {NAME =~ */core_clk/clk_out1}]]
    set path [get_timing_paths -from $clk -to $clk -max_paths 1 -setup]
    set slack [get_property SLACK $path]
    set period [get_property PERIOD $clk]
    puts [format "Estimated core Fmax: %.1f MHz (target %s MHz, period %.3f ns, core WNS %s ns, run WNS %s ns)" \
            [expr {1000.0 / ($period - $slack)}] $board(core_mhz) $period $slack $wns]
    puts "Worst core path: [get_property STARTPOINT_PIN $path] -> [get_property ENDPOINT_PIN $path],\
          [get_property LOGIC_LEVELS $path] levels"
    return
  }
  if {$wns < 0 || $whs < 0} {
    error "Timing NOT met: WNS = ${wns} ns, WHS = ${whs} ns. Lower board(core_mhz) in\
           [file join $board_dir board.tcl] or fix the failing path."
  }
  puts "Timing met: post-route WNS = ${wns} ns, WHS = ${whs} ns"
  puts "Bitstream: [glob [file join $proj_dir encode_pcie.runs impl_1 *.bit]]"
}
