# EncodeOverPCIe

Stream raw images to a PCIe FPGA card, encode them to JPEG-LS **entirely in hardware**,
and read the `.jls` files back. The card has no CPU and no DDR: the host writes pixels
straight into the OpenJLS core through an XDMA stream and reads the encoded stream back
the same way.

![Host PC running ojls_pcie talks to the xdma driver, which exchanges image data and the compressed stream with an XCKU3P PCIe card. On the card, the XDMA IP sends pixels over AXI4-Stream through clock and width converters into the OpenJLS core at 325 MHz; the encoded stream returns through the ready and packet gates and the converters to XDMA. XDMA's AXI4-Lite BAR configures the core and the gates.](../Docs/Images/EncodeOverPCIe_arch.png)

```
host ── PCIe ── XDMA (AXI-Stream: 1 H2C + 1 C2H, AXI-Lite BAR)
                 ├─ BAR → SmartConnect → openjls_axis_regs (0x0000)
                 │                     → axis_ready_gate   (0x1000)
                 │                     → axis_packet_gate  (0x2000)
                 ├─ H2C  → clock conv → width conv → OpenJLS core
                 └─ C2H  ← clock conv ← width conv ← packet gate ← ready gate ← core
```

The reference board is an **XCKU3P PCIe card** (`xcku3p-ffvb676-1-e`, PCIe lanes in GTY
quad 225). The core runs at **325 MHz** on its own clock, made from the board's 100 MHz
oscillator; the XDMA side runs at 250 MHz. Everything board-specific is in
[`Hardware/ku3p-pcie/`](Hardware/ku3p-pcie/): to use another board, copy that directory
and edit its two files (see [Porting](#porting-to-another-board)).

No bitstreams are shipped: build them with Vivado (about 7 minutes per depth).

## What you need

**Hardware**

* An FPGA card with PCIe and a JTAG cable. The design is x4 Gen3; narrower links work.
* A free PCIe slot. Most slots have no hot-plug, so the reload script removes the card
  from the bus before JTAG programming and rescans after.

**Host**: Linux, with:

| Tool | For |
|---|---|
| `gcc`, `make`, kernel headers | the client and the XDMA driver |
| Vivado 2025.2 (Kintex UltraScale+ installed) | building the bitstreams and JTAG programming |
| `python3`, `lspci` | the verification sweep |
| root, once per step that needs it | loading the driver, removing and rescanning the card |

## Step 0: Get the repo

The core and the verification corpus are in a submodule, so clone recursively:

```sh
git clone --recursive https://github.com/isentropic-fpga/OpenJLS-Demos
cd OpenJLS-Demos/EncodeOverPCIe
```

Paths below are relative to `EncodeOverPCIe/`.

## Step 1: Build the XDMA driver

The host side is AMD's reference XDMA driver. Its Makefile still uses `EXTRA_CFLAGS`,
which kernels since 6.x ignore, so patch that one word before building:

```sh
git clone https://github.com/Xilinx/dma_ip_drivers
cd dma_ip_drivers/XDMA/linux-kernel/xdma
sed -i 's/EXTRA_CFLAGS/ccflags-y/' Makefile
make
sudo insmod xdma.ko      # or install it: sudo make install && sudo modprobe xdma
```

The driver creates `/dev/xdma0_user` (the register BAR), `/dev/xdma0_h2c_0` and
`/dev/xdma0_c2h_0`, owned by root. To run the client as your user, add a udev rule:

```sh
echo 'KERNEL=="xdma[0-9]*", GROUP="'"$(id -gn)"'", MODE="0660"' | sudo tee /etc/udev/rules.d/60-xdma.rules
sudo udevadm control --reload
```

## Step 2: Build the client and the bitstreams

```sh
make -C Software
Hardware/build_all_bitness.sh          # b8..b16 into Hardware/ku3p-pcie/bitstreams/
```

`build_all_bitness.sh 8` builds one depth. Builds run three at a time by default, sized
by free memory (`JOBS=`, `THREADS=`); each needs about 6 GB at its peak. A build fails,
rather than staging a bitstream, if post-route timing is not met.

## Step 3: Load a bitstream

`<N>` **must match the pixel depth of the images you send** (maxval 255 → 8,
4095 → 12, 65535 → 16):

```sh
Verification/board_reload.sh Hardware/ku3p-pcie/bitstreams/encode_pcie_openjls_b8.bit 8
```

```
0e:00.0 Serial controller [0700]: Xilinx Corporation Device [10ee:9034], link 8.0 GT/s PCIe x1
openjls: v1.6.0 on /dev/xdma0: BITNESS 8, 8 bytes/beat out, max 65535x65535
```

The link width is whatever the slot trains to: the reference results ran at Gen3 x1.

It asks for sudo for the remove and rescan. To run it unattended, give a small root-owned
script a narrow sudoers rule and name it in `PCIE_HELPER`; the script takes `remove`,
`rescan` or `load`. If the card is not the only Xilinx-vendor PCIe device, or still runs
another design, set `PCIE_BDF` (e.g. `0000:0e:00.0`).

## Step 4: Encode an image

```sh
python3 -c 'w,h=640,480;open("image.pgm","wb").write(b"P5\n%d %d\n255\n"%(w,h)+bytes((x^y)&255 for y in range(h) for x in range(w)))'
Software/ojls_pcie image.pgm
```

```
image.pgm: 640x480, 8 bpp, 307200 bytes raw
image.jls: 47525 bytes (6.46:1)
1 encode in 1.05 ms, 292.6 MB/s of pixels
```

`-n 100` repeats the encode for a throughput figure, `-s OUTDIR a.pgm b.pgm ...` sends
same-size images as one stream with no core reset between them, `-r PCT` throttles the
encoder's output to that ready level, and `-i` prints the core's version and limits.

## Verify it: byte-exact vs CharLS

The sweep encodes the OpenJLS golden corpus on the card, one depth at a time, and
byte-compares every result against CharLS. Build the corpus and CharLS once, from the
repo root:

```sh
cd ..
ThirdParty/OpenJLS/ThirdParty/fetch_third_party.sh charls
"ThirdParty/OpenJLS/Verification/T87 conformance/fetch_reference_images.sh"
"ThirdParty/OpenJLS/Verification/Golden model/prepare_images.sh"   # ~1.2 GB
```

Then:

```sh
cd EncodeOverPCIe/Verification
./run_hil_sweep.py --dry-run               # preflight: corpus, CharLS, bitstreams, card
./run_hil_sweep.py --bitness 8 --limit 5   # smoke test
./run_hil_sweep.py                         # every depth
```

The sweep reloads the card over JTAG once per depth (`board_reload.sh`, so set
`PCIE_HELPER` for an unattended run). Results: [`Verification/out/report.md`](Verification/out/report.md)
and `results.csv`. Details: [`Verification/README.md`](Verification/README.md).

## Results

The full sweep passes 11659/11659 images byte-exact at every depth, 8 to 16, at 325 MHz:
5659 one per reset and 6000 in no-reset streams, at 100 % and 3 % output ready. The
per-image results match the PYNQ-Z2 rig's byte for byte. On a 7216 × 5412 16-bit
image, `ojls_pcie -n 10` reaches 642 MB/s of pixels, about one pixel per clock: the core,
not the Gen3 x1 link, is the limit. Report: [`Verification/out/report.md`](Verification/out/report.md).

## Porting to another board

`Hardware/build.tcl` and `Hardware/design_encode_pcie.tcl` are board-independent. A board
directory holds:

* `board.tcl`: the part, the GT quad of PCIe lane 0, the link width, the oscillator
  frequency and the core clock.
* `board.xdc`: the oscillator pins (`sys_clk_clk_p/n`), the PCIe reference clock pins
  (`pcie_refclk_clk_p/n`), PERST# (`pcie_perst_n`) and the configuration settings. The GT
  lanes are placed by the XDMA IP from the quad in `board.tcl`.

Build with `BOARD_DIR=<dir> Hardware/build_all_bitness.sh`. To find the fastest core clock
for a new part, push it until timing fails and read the estimate:

```sh
vivado -mode batch -source Hardware/build.tcl \
  -tclargs --board <dir> --bitstream --bitness 16 --core-mhz 400 --explore
```

It prints `Estimated core Fmax` from the worst path inside the core's clock. The
reference board uses 95 % of the lower of b8's and b16's estimates, rounded down to a
frequency the MMCM makes exactly.

## Design notes

* **Packet gate.** The XDMA driver ends a C2H read at TLAST only when the device is
  opened with `O_TRUNC`, and stops the engine from software after that. Without the gate,
  the next image's first bytes could land in the descriptors left over from the previous
  read. `axis_packet_gate` holds the encoded stream until the host allows the next image:
  the client allows one image per read, and only after the previous read has returned.
* **Ready gate.** `axis_ready_gate` is a test aid: it throttles the encoder's output so
  the HIL can check the core under back-pressure. It runs at full rate by default, so a
  plain encode is never throttled.
* **64-bit prefetchable BARs.** A root port without hot-plug may only have a
  prefetchable window, sized at boot for whatever card was there. No register on the
  BAR has read side effects.
* **One H2C write per image.** The core counts W × H pixels and ignores TLAST, so the
  writes form one stream; each write gets the driver's own timeout.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `/dev/xdma0_user: No such file or directory` | driver not loaded, or the card runs another design | Step 1, then step 3 |
| `ID register reads 0x...` | the card runs another design | Step 3 |
| `xdma: ... Failed to detect XDMA config BAR` in `dmesg` | the BARs did not get addresses | `dmesg` shows `can't assign; no space`: reboot with the design loaded (a warm reboot keeps a JTAG-loaded design), or boot with `pci=realloc` |
| `card does not report BITNESS N` | depth mismatch | Load `encode_pcie_openjls_bN.bit` |
| `N-bit image, but the card is built for BITNESS M` | depth mismatch | Same |
| `did not come back after the rescan` | the link did not retrain | Retrain the root port's link (`setpci ... CAP_EXP+10.w`), or reboot |
| A JTAG error in `/tmp/ojls_pcie_program.log` | cable not seen | Replug the cable; check `hw_server` sees the target |
