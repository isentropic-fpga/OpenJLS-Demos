#!/usr/bin/env bash
# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# board_reload.sh: load a bitstream over JTAG and bring the card back on PCIe
#
# JTAG programming drops the PCIe link, and most slots have no hot-plug: the card is
# removed from the bus first and found again by a rescan. Both need root; with
# PCIE_HELPER set they go through `sudo -n $PCIE_HELPER remove|rescan|load` (a narrow
# sudoers rule), otherwise through `sudo tee` on sysfs.
#
# Usage: board_reload.sh <file.bit> [expected BITNESS]
# Environment: PCIE_BDF (default: the one Xilinx-vendor device, else required),
#              PCIE_HELPER, VIVADO (default vivado), XDMA_DEV (default /dev/xdma0),
#              CLIENT (default ../Software/ojls_pcie)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
bit="$(realpath "${1:?usage: board_reload.sh <file.bit> [bitness]}")"
want="${2:-}"
VIVADO="${VIVADO:-vivado}"
XDMA_DEV="${XDMA_DEV:-/dev/xdma0}"
CLIENT="${CLIENT:-$HERE/../Software/ojls_pcie}"

if [ -z "${PCIE_BDF:-}" ]; then
  PCIE_BDF="$(lspci -D -d 10ee: | awk 'NR == 1 {print $1}')"
  [ -n "$PCIE_BDF" ] || { echo "PCIE_BDF not set and no Xilinx-vendor device found" >&2; exit 1; }
fi
dev="/sys/bus/pci/devices/$PCIE_BDF"

root() {  # remove | rescan | load
  if [ -n "${PCIE_HELPER:-}" ]; then
    sudo -n "$PCIE_HELPER" "$1"
  else
    case "$1" in
      remove) [ ! -e "$dev" ] || echo 1 | sudo tee "$dev/remove" >/dev/null ;;
      rescan) echo 1 | sudo tee /sys/bus/pci/rescan >/dev/null ;;
      load)   grep -q '^xdma ' /proc/modules || sudo modprobe xdma ;;
    esac
  fi
}

root remove

# hw_server outlives Vivado; stop the ones this run started.
before="$(pgrep -x 'hw_server|cs_server' || true)"
tcl="$(mktemp --suffix=.tcl)"
trap 'rm -f "$tcl"' EXIT
cat > "$tcl" <<EOF
open_hw_manager
connect_hw_server
open_hw_target
set d [lindex [get_hw_devices -filter {PART =~ xc*}] 0]
current_hw_device \$d
set_property PROGRAM.FILE {$bit} \$d
program_hw_devices \$d
close_hw_manager
EOF
prog_rc=0
"$VIVADO" -mode batch -nojournal -nolog -source "$tcl" > /tmp/ojls_pcie_program.log 2>&1 || prog_rc=$?
for p in $(pgrep -x 'hw_server|cs_server' || true); do
  grep -qx "$p" <<< "$before" || kill "$p" 2>/dev/null || true
done
if [ "$prog_rc" != 0 ]; then
  echo "JTAG programming failed, log: /tmp/ojls_pcie_program.log" >&2
  tail -5 /tmp/ojls_pcie_program.log >&2
  exit 1
fi

sleep 1
root rescan
root load
[ -e "$dev" ] || { echo "$PCIE_BDF did not come back after the rescan" >&2; exit 1; }
echo "$(lspci -nn -s "${PCIE_BDF#0000:}"), link $(cat "$dev/current_link_speed") x$(cat "$dev/current_link_width")"

for _ in $(seq 1 50); do
  [ -w "${XDMA_DEV}_user" ] && [ -w "${XDMA_DEV}_h2c_0" ] && [ -r "${XDMA_DEV}_c2h_0" ] && break
  sleep 0.2
done
info="$("$CLIENT" -d "$XDMA_DEV" -i)" || { echo "$info" >&2; exit 1; }
echo "$info"
if [ -n "$want" ] && ! grep -q "BITNESS $want," <<< "$info"; then
  echo "card does not report BITNESS $want" >&2
  exit 1
fi
