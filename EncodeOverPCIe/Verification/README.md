# Hardware-in-the-loop verification

> Set up the driver, the client and the bitstreams with the [demo README](../README.md)
> (through step 2) first, or run `./run_hil_sweep.py --dry-run` to see what is missing.

Encodes the OpenJLS golden corpus on the XCKU3P PCIe card, one pixel depth at a time,
and byte-compares every `.jls` against CharLS, the same reference the core's
golden-model simulation uses. A pass means the silicon matches CharLS exactly at
`BITNESS` 8..16, at the board's core clock (325 MHz), including the full-size
originals too large to simulate.

The corpus, CharLS and the T.87 reference images belong to the `ThirdParty/OpenJLS`
submodule; this harness only drives the card and compares.

## How it works

Each image's depth comes from its PGM maxval (255→8, 4095→12, 65535→16), as in the
client. First, CharLS must reproduce the official T.87 file `T16E0.JLS` byte-exact.
Then, per depth `N`:

1. `board_reload.sh` removes the card from the PCI bus, loads
   `encode_pcie_openjls_b<N>.bit` over JTAG, rescans, and checks that the core reports
   `BITNESS N`;
2. every image of depth `N` goes through `ojls_pcie`;
3. each result is `cmp`'d against its CharLS golden;
4. each set of `Images_stream/<N>-r*/` goes as one stream: one core reset, then every
   image back to back, the same flow as the golden model's no-reset sweep. Each image is
   `cmp`'d against its own CharLS golden.

The `r<N>` in a set's name is its ready level: `axis_ready_gate`, between the encoder
and the C2H stream, gives the encoder ready on a pseudo-random N% of cycles. Low ready
keeps the core's output backed up, which image boundaries need to reach the byte
stuffer's merge window.

## Files

| File | What |
|---|---|
| `run_hil_sweep.py` | preflight, CharLS check, per-depth reload + encode + compare, report |
| `board_reload.sh` | JTAG load + PCIe remove/rescan + depth check |
| `provenance.py` | ties each bitstream to the RTL and build inputs it came from |

## Running

```sh
./run_hil_sweep.py --dry-run                 # preflight + depth histogram
./run_hil_sweep.py                           # full sweep
./run_hil_sweep.py --bitness 8 12 --limit 5  # smoke test
./run_hil_sweep.py --stream-only             # only the no-reset streams
./run_hil_sweep.py --no-stream               # only the per-image encodes
```

Exit status is non-zero on any mismatch or error. The sweep writes `out/results.csv`
(per image: depth, name, status, bytes in and out; stream images are named
`stream<set>-<image>`) and `out/report.md`. Both are committed; the encoded outputs and
cached goldens are not.

Reloads need root for the PCI remove and rescan. For an unattended sweep, set
`PCIE_HELPER` to a root-owned script allowed by a narrow sudoers rule (see
`board_reload.sh`). `PCIE_BDF` names the card when it is not the only Xilinx-vendor
device, and is required while it still runs a non-XDMA design.

### Provenance and partial runs

The build script stamps each bitstream with a `.prov.json` sidecar: the hash of the core
sources (as in the core's `SOURCES_HASH`), the hash of the build inputs (packaged
`openjls_axis_regs` IP, demo RTL, Tcl, board files), both commits and the bitstream's
SHA-256. The build inputs are hashed byte for byte, so keep build results such as slack
out of them. Before it loads anything, the sweep checks every bitstream against the
current tree and stops on a mismatch; `--allow-unverified` runs it anyway.

Any of `--bitness`, `--limit`, `--no-stream`, `--stream-only`, `--no-gate`,
`--allow-unverified`, a missing bitstream or a reload failure makes the run partial: its
results go to `out/partial/` with the reason at the top of the report. `out/report.md`
only changes on a full, verified sweep.

Configuration is by environment variable, documented in the header of
`run_hil_sweep.py`.
