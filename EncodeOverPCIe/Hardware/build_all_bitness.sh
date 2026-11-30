#!/usr/bin/env bash
# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
# build_all_bitness.sh: <board>/bitstreams/encode_pcie_openjls_b<N>.bit per BITNESS
#
# Depths build concurrently, JOBS at a time (default: MemAvailable / 8 GB, max 3), each
# with THREADS Vivado threads (default 20 / JOBS). A build peaks near 8 GB in synthesis.
#
# Usage: [BOARD_DIR=ku3p-pcie] [JOBS=n] [THREADS=n] [VIVADO=vivado] ./build_all_bitness.sh [N ...]
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
BOARD_DIR="${BOARD_DIR:-ku3p-pcie}"
export BOARD_DIR
BOARD="$HERE/$BOARD_DIR"
BUILD="$BOARD/build"
VIVADO="${VIVADO:-vivado}"
mkdir -p "$BOARD/bitstreams" "$BUILD/logs"

DEPTHS=("$@"); [ $# -gt 0 ] || DEPTHS=(8 9 10 11 12 13 14 15 16)
if [ -z "${JOBS:-}" ]; then
  JOBS=$(( $(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo) / 8 ))
  [ "$JOBS" -gt 3 ] && JOBS=3
  [ "$JOBS" -lt 1 ] && JOBS=1
fi
THREADS="${THREADS:-$(( 20 / JOBS ))}"

build_one() {
  local b=$1 dir="$BUILD/b$b" log="$BUILD/logs/b$b.log"
  rm -rf "$dir"; mkdir -p "$dir"
  python3 "$HERE/../Verification/provenance.py" begin "$b" || return 1
  # cd: each Vivado needs its own .Xil directory.
  ( cd "$dir" && "$VIVADO" -mode batch -nojournal -log vivado.log -source "$HERE/build.tcl" \
      -tclargs --board "$BOARD_DIR" --bitstream --bitness "$b" --threads "$THREADS" \
      --build-dir "build/b$b/proj" ) > "$log" 2>&1 || return 1
  cp "$dir"/proj/encode_pcie.runs/impl_1/encode_pcie_wrapper.bit "$BOARD/bitstreams/encode_pcie_openjls_b$b.bit" \
    || return 1
  python3 "$HERE/../Verification/provenance.py" stamp "$b" >> "$log" || return 1
  rm -rf "$dir"
}

echo "${#DEPTHS[@]} depths, $JOBS at a time, $THREADS threads each"
rm -f "$BUILD"/rc-b*
for b in "${DEPTHS[@]}"; do
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do wait -n; done
  { build_one "$b"; echo $? > "$BUILD/rc-b$b"; } &
  # Staggered, so the synthesis memory peaks do not coincide.
  sleep "${STAGGER:-120}"
done
wait

rc=0
for b in "${DEPTHS[@]}"; do
  if [ "$(cat "$BUILD/rc-b$b" 2>/dev/null)" = 0 ]; then
    echo "  b$b ok, $(grep -o 'WNS = [-0-9.]* ns, WHS = [-0-9.]* ns' "$BUILD/logs/b$b.log" | tail -1)"
  else
    echo "  b$b FAILED: see $BUILD/logs/b$b.log, project kept in $BUILD/b$b"; rc=1
  fi
done
exit $rc
