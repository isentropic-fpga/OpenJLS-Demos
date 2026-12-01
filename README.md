<picture>
  <source media="(prefers-color-scheme: dark)" srcset="Docs/Images/openjls-demos-wordmark-dark.svg">
  <img alt="OpenJLS-Demos" src="Docs/Images/openjls-demos-wordmark.svg" width="548">
</picture>

Demo projects for [OpenJLS](https://github.com/isentropic-fpga/OpenJLS), the
open-source JPEG-LS (ITU-T T.87) hardware encoder. Each demo has its own
directory and reproduction guide; the core is a shared submodule pinned at the
verified commit.

Core specs, benchmarks and licensing: **[isentropic.com.br/openjls](https://isentropic.com.br/openjls)**

## Encode over Ethernet

[`EncodeOverEthernet/`](EncodeOverEthernet/README.md) — a host sends raw
images over TCP; the board encodes them to JPEG-LS **entirely in the fabric**
and sends the `.jls` files back. The board's CPU never touches a pixel: it only
moves bytes between the socket and an AXI DMA.

![A host PC sends raw image data over Ethernet to a PYNQ-Z2 board. On the board, a small C program hands the pixels to the OpenJLS encoder in the FPGA fabric and sends the compressed JPEG-LS stream back over the same link.](Docs/Images/EncodeOverEthernet_arch.png)

The PYNQ-Z2 (Zynq-7020) build ships prebuilt — a bitstream per pixel depth,
the device-tree overlay and the DMA kernel module — so no FPGA toolchain is
needed. The board software uses only generic Linux interfaces (UIO,
u-dma-buf), so porting to another board is a block-design and device-tree job.

### Outcome

On a PYNQ-Z2, the whole OpenJLS golden corpus — **5659 images at every pixel
depth 8–16**, including the full-size originals too large to simulate — encodes
**byte-exact against the CharLS reference encoder**.

This sweep is the hardware-in-the-loop row of the core's
[verification report](https://isentropic-fpga.github.io/OpenJLS/), next to its
OSVVM, golden-model and post-synthesis suites.
[`EncodeOverEthernet/README.md`](EncodeOverEthernet/README.md) reproduces it
from a clean clone.

## Encode over PCIe

[`EncodeOverPCIe/`](EncodeOverPCIe/README.md) — the same encode on a PCIe FPGA card
with no CPU and no DDR: the host writes pixels into the OpenJLS core through an XDMA
stream and reads the `.jls` back. The reference board is an XCKU3P PCIe card, with the
core at **325 MHz**; everything board-specific is in one directory.

![A host PC sends raw image data over PCIe to an FPGA card. On the card, the XDMA engine streams the pixels straight into the OpenJLS encoder and streams the compressed JPEG-LS back over the same link; no CPU or DDR on the card is involved.](Docs/Images/EncodeOverPCIe_arch.png)

### Outcome

On the XCKU3P card, the whole golden corpus (**5659 images at every depth 8–16**) plus
6000 images in no-reset streams encodes **byte-exact against CharLS**: 11659/11659, the
same per-image results as the PYNQ-Z2. A 7216 × 5412 16-bit image encodes at
642 MB/s of pixels (about one pixel per clock). Results:
[`EncodeOverPCIe/Verification/out/report.md`](EncodeOverPCIe/Verification/out/report.md).

## Repository layout

| Path | What |
|---|---|
| [`EncodeOverEthernet/`](EncodeOverEthernet/README.md) | The demo above: software, PYNQ-Z2 hardware build, verification. Other boards go beside `Hardware/pynq-z2/`. |
| [`EncodeOverPCIe/`](EncodeOverPCIe/README.md) | The PCIe demo: XDMA design, board files under `Hardware/ku3p-pcie/`, host client, verification. |
| `ThirdParty/OpenJLS` | The encoder core (submodule); owns the image corpus and the CharLS reference the verification uses. |

## About

OpenJLS and these demos are maintained by
[Isentropic](https://isentropic.com.br), an FPGA engineering company.
Licensing, technical questions or collaboration:
[isentropic.com.br/contact](https://isentropic.com.br/contact) or
contact@isentropic.com.br
