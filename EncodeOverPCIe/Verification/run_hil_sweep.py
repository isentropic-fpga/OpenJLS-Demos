#!/usr/bin/env python3
# Copyright (C) 2026 Vitor Mendes Camilo
# SPDX-License-Identifier: GPL-3.0-only
#
# This file is part of OpenJLS-Demos. Available under GPLv3 or a
# commercial license. See LICENSE.md and README.md for details.
#
"""run_hil_sweep.py: byte-exact HIL sweep of the OpenJLS corpus vs CharLS

Per depth N (8..16, from each PGM's maxval, as the client derives it): load
encode_pcie_openjls_b<N>.bit over JTAG with board_reload.sh, encode every depth-N
image on the PCIe card, cmp each against its CharLS golden. Then send each
same-size set of that depth as one stream, with no core reset between its images,
and cmp each image the same way.

Environment (defaults suit the in-tree layout):
  BOARD_DIR        board directory under Hardware/ (default ku3p-pcie)
  PCIE_BDF, PCIE_HELPER, VIVADO, XDMA_DEV   passed to board_reload.sh
  BITSTREAM_DIR, IMAGES_DIR, CHARLS, CLIENT, OUT_DIR
  FULL_IMAGES_DIR  full-size originals (default Images_full beside IMAGES_DIR;
                   empty = skip)
  STREAM_IMAGES_DIR  no-reset sets, <depth>-r<ready>/ (default Images_stream
                   beside IMAGES_DIR; empty = skip)
  HW_MAX_W/H       max image size; larger are skipped (default 65535)

Usage:
  ./run_hil_sweep.py                 # full sweep
  ./run_hil_sweep.py --dry-run       # preflight + depth histogram
  ./run_hil_sweep.py --bitness 8 12  # only these depths
  ./run_hil_sweep.py --limit 5       # at most 5 images per depth and per stream
  ./run_hil_sweep.py --stream-only   # only the no-reset streams
  ./run_hil_sweep.py --no-stream     # only the per-image encodes

A full sweep writes OUT_DIR/results.csv. Any restricted or degraded run
(--bitness, --limit, --no-stream, --stream-only, --no-gate, a missing or
unverified bitstream) writes OUT_DIR/partial/ instead and states why there.
"""
import argparse
import csv
import filecmp
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import provenance

HERE = os.path.dirname(os.path.abspath(__file__))
DEMO = os.path.dirname(HERE)
OJLS = os.path.normpath(os.path.join(DEMO, "..", "ThirdParty", "OpenJLS"))


def env(name, default):
    return os.environ.get(name, default)


BOARD_DIR = os.path.join(DEMO, "Hardware", env("BOARD_DIR", "ku3p-pcie"))
BITSTREAM_DIR = env("BITSTREAM_DIR", os.path.join(BOARD_DIR, "bitstreams"))
IMAGES_DIR = env("IMAGES_DIR", os.path.join(OJLS, "Verification", "Golden model", "Images"))
FULL_IMAGES_DIR = env("FULL_IMAGES_DIR", os.path.join(os.path.dirname(IMAGES_DIR), "Images_full"))
STREAM_IMAGES_DIR = env("STREAM_IMAGES_DIR", os.path.join(os.path.dirname(IMAGES_DIR), "Images_stream"))
CHARLS = env("CHARLS", os.path.join(OJLS, "ThirdParty", "charls", "build", "cli", "charls-cli"))
CLIENT = env("CLIENT", os.path.join(DEMO, "Software", "ojls_pcie"))
XDMA_DEV = env("XDMA_DEV", "/dev/xdma0")
OUT_DIR = env("OUT_DIR", os.path.join(HERE, "out"))
# The client enforces the real OJLS_REG_MAXDIM; this pre-skip only saves
# reloads on down-sized builds.
HW_MAX_W = int(env("HW_MAX_W", "65535"))
HW_MAX_H = int(env("HW_MAX_H", "65535"))

REF_DIR = os.path.join(OJLS, "Verification", "T87 conformance", "Reference Images")
GATE_PGM = os.path.join(REF_DIR, "TEST16.PGM")
GATE_JLS = os.path.join(REF_DIR, "T16E0.JLS")
BOARD_RELOAD = os.path.join(HERE, "board_reload.sh")


class Fail(Exception):
    pass


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(2)


# --- PGM header -------------------------------------------------------------

def pgm_geom(path):
    """Return (width, height, maxval) for a binary PGM, tolerant of comments."""
    with open(path, "rb") as f:
        if f.read(2) != b"P5":
            raise Fail("not a binary PGM (P5)")
        toks = []
        tok = b""
        while len(toks) < 3:
            c = f.read(1)
            if not c:
                raise Fail("truncated header")
            if c == b"#":
                f.readline()
                continue
            if c.isspace():
                if tok:
                    toks.append(tok)
                    tok = b""
                continue
            tok += c
    return int(toks[0]), int(toks[1]), int(toks[2])


def bucket_of(maxval):
    """(bitness, bytes_per_pixel) exactly as the client derives them."""
    bits = max(8, maxval.bit_length())
    return bits, (2 if maxval > 255 else 1)


# --- card -------------------------------------------------------------------

def core_mhz():
    """The encoder clock, from the board settings the bitstreams were built with."""
    with open(os.path.join(BOARD_DIR, "board.tcl")) as f:
        m = re.search(r"^set board\(core_mhz\)\s+(\S+)", f.read(), re.M)
    return m.group(1) if m else "?"


def card_probe():
    """(problems, notes) for the card on the bus, before any reload."""
    r = subprocess.run(["lspci", "-D", "-nn"], capture_output=True, text=True)
    bdf = env("PCIE_BDF", "")
    if bdf:
        found = [l for l in r.stdout.splitlines() if l.startswith(bdf)]
        if not found:
            return [f"no PCIe device at PCIE_BDF={bdf}"], []
        return [], [f"card: {found[0]}"]
    found = [l for l in r.stdout.splitlines() if "[10ee:" in l]
    if not found:
        return ["no Xilinx-vendor PCIe device and PCIE_BDF not set\n"
                "    a card running another design needs PCIE_BDF=<domain:bus:dev.fn>"], []
    return [], [f"card: {found[0]}"]


# --- CharLS -----------------------------------------------------------------

def charls_encode(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        r = subprocess.run([CHARLS, "encode", src, dst],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600)
    except subprocess.TimeoutExpired:
        raise Fail("charls encode timed out after 600 s")
    if r.returncode != 0:
        raise Fail(f"charls encode failed: {r.stderr.decode(errors='replace').strip()}")


_CHARLS_ID = None


def golden_dir():
    """Per CharLS binary, so a rebuilt CharLS never reuses old goldens."""
    global _CHARLS_ID
    if _CHARLS_ID is None:
        _CHARLS_ID = provenance.sha256_file(CHARLS)[:12]
    return os.path.join(OUT_DIR, "golden", _CHARLS_ID)


def golden_for(path):
    """CharLS golden keyed by PGM content, not mtime."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    stem = os.path.splitext(os.path.basename(path))[0]
    g = os.path.join(golden_dir(), f"{stem}-{h.hexdigest()[:16]}.jls")
    if not os.path.exists(g):
        charls_encode(path, g + ".tmp")
        os.replace(g + ".tmp", g)
    return g


def charls_gate():
    """Refuse to trust CharLS unless it reproduces the official T16E0.JLS."""
    if not (os.path.exists(GATE_PGM) and os.path.exists(GATE_JLS)):
        die("CharLS trust-gate vectors missing. Fetch them first:\n"
            f"    '{OJLS}/Verification/T87 conformance/fetch_reference_images.sh'")
    out = os.path.join(OUT_DIR, "gate", "TEST16_charls.jls")
    charls_encode(GATE_PGM, out)
    if not filecmp.cmp(out, GATE_JLS, shallow=False):
        die("CharLS does NOT reproduce the official T16E0.JLS byte-exact — "
            "the golden generator is untrustworthy, aborting.")
    print("CharLS gate: reproduces official T16E0.JLS byte-exact OK")


# --- main -------------------------------------------------------------------

def available_bitstreams():
    found = {}
    for n in range(8, 17):
        p = os.path.join(BITSTREAM_DIR, f"encode_pcie_openjls_b{n}.bit")
        if os.path.exists(p):
            found[n] = p
    return found


def corpus_dirs():
    """IMAGES_DIR, plus FULL_IMAGES_DIR when set and present."""
    dirs = [IMAGES_DIR]
    if FULL_IMAGES_DIR and os.path.isdir(FULL_IMAGES_DIR):
        dirs.append(FULL_IMAGES_DIR)
    return dirs


def corpus_pgms():
    for d in corpus_dirs():
        for name in sorted(os.listdir(d)):
            if name.lower().endswith(".pgm"):
                yield name, os.path.join(d, name)


def enumerate_corpus():
    """Map bitness -> list of (path, w, h, bytes_per_pixel, in_bytes)."""
    buckets = {}
    sub8 = []
    for name, path in corpus_pgms():
        try:
            w, h, mx = pgm_geom(path)
        except Fail as e:
            print(f"  warn: skipping {name}: {e}", file=sys.stderr)
            continue
        if mx.bit_length() < 8:
            sub8.append(name)
            continue
        bits, bpp = bucket_of(mx)
        buckets.setdefault(bits, []).append((path, w, h, bpp, w * h * bpp))
    return buckets, sub8


def stream_sets():
    """Map bitness -> [(set name, ready %, PGMs in stream order)], highest ready first."""
    sets = {}
    if not (STREAM_IMAGES_DIR and os.path.isdir(STREAM_IMAGES_DIR)):
        return sets
    for name in os.listdir(STREAM_IMAGES_DIR):
        d = os.path.join(STREAM_IMAGES_DIR, name)
        depth, sep, ready = name.partition("-r")
        if sep and depth.isdigit() and ready.isdigit() and os.path.isdir(d):
            pgms = sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".pgm"))
            sets.setdefault(int(depth), []).append((name, int(ready), pgms))
    return {n: sorted(v, key=lambda t: -t[1]) for n, v in sets.items()}


def corpus_problems():
    """The corpus must come from the submodule's current prepare_images.sh."""
    prep = os.path.join(OJLS, "Verification", "Golden model", "prepare_images.sh")
    idsh = os.path.join(OJLS, "Verification", "Golden model", "corpus_id.sh")
    if not os.path.exists(idsh):
        return [f"{idsh} missing\n    update the OpenJLS submodule"]
    want = subprocess.run([idsh], capture_output=True, text=True, check=True).stdout.strip()
    try:
        with open(os.path.join(IMAGES_DIR, ".corpus_id")) as f:
            have = f.read().strip()
    except OSError:
        have = "none"
    if have == want:
        return []
    return [f"corpus in {IMAGES_DIR} has recipe ID {have}, the current recipe is {want}\n"
            f"    prepare it again: '{prep}'"]


def preflight(args):
    problems = []
    if STREAM_IMAGES_DIR and not args.no_stream and not stream_sets():
        problems.append(
            f"no stream sets in {STREAM_IMAGES_DIR}\n"
            f"    prepare them: '{OJLS}/Verification/Golden model/prepare_images.sh', or --no-stream")
    has_pgm = os.path.isdir(IMAGES_DIR) and any(
        n.lower().endswith(".pgm") for n in os.listdir(IMAGES_DIR))
    if not has_pgm:
        problems.append(
            f"no corpus PGMs in {IMAGES_DIR}\n"
            f"    prepare it: '{OJLS}/Verification/Golden model/prepare_images.sh'")
    if has_pgm:
        problems += corpus_problems()
    if not os.path.exists(CHARLS):
        problems.append(
            f"charls-cli not built at {CHARLS}\n"
            f"    build it: '{OJLS}/ThirdParty/fetch_third_party.sh' charls")
    if not (os.path.exists(GATE_PGM) and os.path.exists(GATE_JLS)):
        problems.append(
            f"CharLS trust-gate vectors missing (T16E0.JLS and its source PGM)\n"
            f"    fetch them: '{OJLS}/Verification/T87 conformance/fetch_reference_images.sh'")
    if not (os.path.exists(CLIENT) and os.access(CLIENT, os.X_OK)):
        problems.append(
            f"ojls_pcie not built at {CLIENT}\n"
            f"    build it: make -C '{os.path.join(DEMO, 'Software')}'")
    if not available_bitstreams():
        problems.append(
            f"no bitstreams in {BITSTREAM_DIR}\n"
            f"    build them: '{os.path.join(DEMO, 'Hardware', 'build_all_bitness.sh')}'")
    stale = provenance.stale_ip_files()
    if stale:
        problems.append("IP repo differs from Sources/ (" + ", ".join(stale) + "); the bitstreams "
                        "cannot match the RTL\n    repackage: ThirdParty/OpenJLS/Scripts/package_ip.tcl")

    # On --dry-run, card findings are warnings.
    card_problems, notes = card_probe()
    for n in notes:
        print(n)
    if args.dry_run:
        for p in card_problems:
            print("warn: " + p, file=sys.stderr)
    else:
        problems += card_problems

    if problems:
        die("preflight failed:\n  - " + "\n  - ".join(problems))


def reload_board(bitness):
    """Load the depth's bitstream over JTAG; returns the version the core reports."""
    bit = os.path.join(BITSTREAM_DIR, f"encode_pcie_openjls_b{bitness}.bit")
    out = run([BOARD_RELOAD, bit, str(bitness)], f"reload card to BITNESS {bitness}", timeout=300)
    for line in out.strip().splitlines():
        print("  " + line)
    m = re.search(r"^openjls: v(\d+\.\d+\.\d+)", out, re.M)
    return m.group(1) if m else "?"


def run(cmd, what, timeout=30):
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Fail(f"{what} timed out after {timeout} s")
    if r.returncode != 0:
        raise Fail(f"{what} failed (rc={r.returncode}): {r.stdout.decode(errors='replace').strip()}")
    return r.stdout.decode(errors="replace")


def encode_one(args, path):
    stem = os.path.splitext(os.path.basename(path))[0]
    out_jls = os.path.join(OUT_DIR, "encoded", stem + ".jls")
    os.makedirs(os.path.dirname(out_jls), exist_ok=True)
    if os.path.exists(out_jls):
        os.remove(out_jls)
    cmd = [CLIENT, "-d", XDMA_DEV, path, out_jls]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
    except subprocess.TimeoutExpired:
        raise Fail("client timed out after 120 s")
    if r.returncode != 0:
        lines = r.stdout.decode(errors="replace").strip().splitlines()
        raise Fail("client: " + (" | ".join(lines) if lines else "failed"))
    return out_jls, golden_for(path)


def run_stream(args, n, set_name, ready, pgms):
    """Encode one set as a single stream; returns its result rows."""
    enc_dir = os.path.join(OUT_DIR, "encoded", "stream", set_name)
    shutil.rmtree(enc_dir, ignore_errors=True)
    os.makedirs(enc_dir)

    with ThreadPoolExecutor(20) as pool:
        goldens = list(pool.map(golden_for, pgms))

    why = ""
    try:
        r = subprocess.run([CLIENT, "-d", XDMA_DEV, "-r", str(ready), "-s", enc_dir] + pgms,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    except subprocess.TimeoutExpired:
        r = None
        why = "client timed out after 300 s"
        print(f"  {set_name}: {why}")
    if r is not None and r.returncode != 0:
        why = " | ".join(r.stdout.decode(errors="replace").strip().splitlines()) or "client failed"
        print(f"  {set_name}: {why}")

    rows = []
    for path, gold in zip(pgms, goldens):
        stem = os.path.splitext(os.path.basename(path))[0]
        name = f"stream{set_name}-{stem}"
        out = os.path.join(enc_dir, stem + ".jls")
        w, h, mx = pgm_geom(path)
        in_b = w * h * bucket_of(mx)[1]
        if not os.path.exists(out):
            rows.append((n, name, f"error:{why or 'no output'}", in_b, 0))
        elif filecmp.cmp(out, gold, shallow=False):
            rows.append((n, name, "pass", in_b, os.path.getsize(out)))
        else:
            print(f"  MISMATCH {name}: hw {os.path.getsize(out)} B != golden {os.path.getsize(gold)} B")
            rows.append((n, name, "mismatch", in_b, os.path.getsize(out)))
    return rows


def report_table(f, results):
    rows = {}
    for n, _, status, in_b, jls_b in results:
        r = rows.setdefault(n, [0, 0, 0, 0, 0, 0])
        r[0] += 1
        r[1 if status == "pass" else 2 if status.startswith("skip") else 3] += 1
        r[4] += in_b
        r[5] += jls_b
    rows = dict(sorted(rows.items()))
    rows["**Total**"] = [sum(c) for c in zip(*rows.values())]
    f.write("| Depth | Images | Pass | Skip | Fail | Input (B) | JLS checked (B) | Ratio |\n"
            "|--:|--:|--:|--:|--:|--:|--:|--:|\n")
    for n, (imgs, ok, skip, fail, in_b, jls_b) in rows.items():
        ratio = f"{in_b / jls_b:.2f}:1" if jls_b else "-"
        f.write(f"| {n} | {imgs} | {ok} | {skip} | {fail} | {in_b} | {jls_b} | {ratio} |\n")


def version_text(versions):
    """One version if every depth agrees, else each depth's."""
    vs = sorted(set(versions.values()))
    if len(vs) == 1:
        return "v" + vs[0]
    return ", ".join(f"b{n} v{v}" for n, v in sorted(versions.items())) or "v?"


def write_report(out_dir, results, prov, partial, versions):
    path = os.path.join(out_dir, "report.md")
    single = [r for r in results if not r[1].startswith("stream")]
    streamed = [r for r in results if r[1].startswith("stream")]
    with open(path, "w") as f:
        f.write("# Hardware-in-the-loop results\n\n"
                "Each image encoded on the XCKU3P PCIe card and byte-compared against CharLS; "
                "per-image results are in results.csv.\n\n"
                f"OpenJLS {version_text(versions)} (version register), core clock {core_mhz()} MHz.\n\n")
        if partial:
            f.write("**Partial run, not a release result:** " + "; ".join(partial) + ".\n\n")
        f.write("| Depth | OpenJLS commit | Sources hash | Build hash |\n|--:|--|--|--|\n")
        for n, rec in sorted(prov.items()):
            f.write(f"| {n} | {rec.get('openjls_commit', '?')} | {rec.get('sources_hash', '?')} "
                    f"| {rec.get('build_hash', '?')} |\n")
        f.write("\n")
        if single:
            f.write("## One image per reset\n\n")
            report_table(f, single)
        if streamed:
            f.write(("\n" if single else "") + "## No-reset streams\n\n"
                    "Same-size images back to back, one core reset per set. Each set's output "
                    "is throttled in the FPGA to its ready level, the r<N> in its name.\n\n")
            report_table(f, streamed)
    return path


def write_results(out_dir, results, prov, partial, versions):
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, "results.csv")
    with open(csv_path, "w", newline="") as f:
        wtr = csv.writer(f)
        wtr.writerow(["bitness", "image", "status", "in_bytes", "jls_bytes"])
        wtr.writerows(results)
    return csv_path, write_report(out_dir, results, prov, partial, versions)


def main():
    ap = argparse.ArgumentParser(description="HIL bitness sweep for EncodeOverPCIe")
    ap.add_argument("--dry-run", action="store_true",
                    help="preflight + bucket histogram only; encodes nothing. Card "
                         "findings are reported as warnings")
    ap.add_argument("--bitness", nargs="+", type=int, metavar="N",
                    help="restrict to these depths (default: all available)")
    ap.add_argument("--limit", type=int, default=0,
                    help="at most N images per bucket and per stream (0 = all)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--no-stream", action="store_true", help="skip the no-reset streams")
    mode.add_argument("--stream-only", action="store_true", help="only the no-reset streams")
    ap.add_argument("--no-gate", action="store_true",
                    help="skip the CharLS T16E0.JLS trust gate")
    ap.add_argument("--allow-unverified", action="store_true",
                    help="run bitstreams whose provenance does not match the tree (partial run)")
    args = ap.parse_args()

    preflight(args)

    bitstreams = available_bitstreams()
    buckets, sub8 = enumerate_corpus()
    if args.stream_only:
        buckets = {}
    streams = {} if args.no_stream else stream_sets()

    depths = sorted(set(bitstreams) & (set(buckets) | set(streams)))
    if args.bitness:
        depths = [d for d in depths if d in args.bitness]

    # -- report the plan
    print(f"\ncorpus: {', '.join(corpus_dirs())}")
    print(f"bitstreams: {sorted(bitstreams)}")
    print("bucket histogram (precision: image count):")
    for n in range(8, 17):
        imgs = buckets.get(n, [])
        sets = streams.get(n, [])
        if not imgs and not sets:
            continue
        have = "bitstream" if n in bitstreams else "NO BITSTREAM"
        run_it = "run" if n in depths else "skip"
        in_sets = " + ".join(f"{name}: {len(p)}" for name, _, p in sets) or "no streams"
        print(f"  b{n:<2}: {len(imgs):4d} images, {in_sets}   [{have}, {run_it}]")
    if sub8:
        print(f"  sub-8-bit (no bitstream, skipped): {len(sub8)}")
    missing = sorted((set(buckets) | set(streams)) - set(bitstreams))
    if missing:
        print(f"  note: precisions with images but no bitstream: {missing}")
    if not depths:
        die("nothing to run: no precision has both a bitstream and images")

    partial = []
    if args.bitness:
        partial.append("--bitness " + " ".join(map(str, args.bitness)))
    if args.limit:
        partial.append(f"--limit {args.limit}")
    if args.no_stream:
        partial.append("--no-stream")
    if args.stream_only:
        partial.append("--stream-only")
    if args.no_gate:
        partial.append("--no-gate")
    if missing:
        partial.append("no bitstream for depth " + " ".join(map(str, missing)))
    requested = bool(partial)

    prov, bad = {}, []
    for n in depths:
        rec, p = provenance.check(n)
        prov[n] = rec or {}
        bad += p
    if bad:
        msg = "bitstream provenance does not match the tree:\n  - " + "\n  - ".join(bad)
        if not (args.allow_unverified or args.dry_run):
            die(msg + "\n    rebuild, or pass --allow-unverified for a partial run")
        print("warn: " + msg, file=sys.stderr)
        partial.append("bitstream provenance unverified")
    for n in depths:
        rec = prov[n]
        print(f"  b{n}: OpenJLS {rec.get('openjls_commit', '?')}, sources {rec.get('sources_hash', '?')}")

    if not args.no_gate:
        charls_gate()

    if args.dry_run:
        print("\n--dry-run: probed the board, encoded nothing. Plan above.")
        return

    # -- live sweep
    out_dir = os.path.join(OUT_DIR, "partial") if partial else OUT_DIR
    os.makedirs(out_dir, exist_ok=True)
    if partial:
        print(f"partial run ({'; '.join(partial)}): results go to {out_dir}")
    results = []           # (bitness, image, status, in_bytes, jls_bytes)
    totals = {}            # bitness -> [passed, failed, skipped]
    versions = {}          # bitness -> IP version the server read from the core

    for n in depths:
        imgs = sorted(buckets.get(n, []), key=lambda t: t[4])   # small first
        if args.limit:
            imgs = imgs[:args.limit]
        print(f"\n===== BITNESS {n}: {len(imgs)} images =====")
        try:
            versions[n] = reload_board(n)
            print(f"  core reports OpenJLS v{versions[n]}")
        except Fail as e:
            partial.append(f"stopped at depth {n}: card reload failed")
            write_results(os.path.join(OUT_DIR, "partial"), results, prov, partial, versions)
            die(f"BITNESS {n}: card reload failed: {e}")
        tally = [0, 0, 0]
        for path, w, h, bpp, in_bytes in imgs:
            name = os.path.basename(path)
            if w > HW_MAX_W or h > HW_MAX_H:
                print(f"  skip {name}: {w}x{h} exceeds hardware max {HW_MAX_W}x{HW_MAX_H}")
                results.append((n, name, "skip-hw-dims", in_bytes, 0))
                tally[2] += 1
                continue
            try:
                out_jls, golden = encode_one(args, path)
            except Fail as e:
                print(f"  FAIL {name}: {e}")
                results.append((n, name, f"error:{e}", in_bytes, 0))
                tally[1] += 1
                continue
            jls_bytes = os.path.getsize(out_jls)
            if filecmp.cmp(out_jls, golden, shallow=False):
                results.append((n, name, "pass", in_bytes, jls_bytes))
                tally[0] += 1
            else:
                print(f"  MISMATCH {name}: hw {jls_bytes} B != golden {os.path.getsize(golden)} B")
                results.append((n, name, "mismatch", in_bytes, jls_bytes))
                tally[1] += 1
        for set_name, ready, pgms in streams.get(n, []):
            rows = run_stream(args, n, set_name, ready, pgms[:args.limit] if args.limit else pgms)
            results += rows
            ok = sum(1 for r in rows if r[2] == "pass")
            tally[0] += ok
            tally[1] += len(rows) - ok
            print(f"  stream {set_name}: {ok}/{len(rows)} byte-exact")
        totals[n] = tally
        print(f"  b{n}: {tally[0]} pass, {tally[1]} fail, {tally[2]} skip")

    csv_path, report_path = write_results(out_dir, results, prov, partial, versions)

    # -- summary
    print("\n==================== summary ====================")
    tot_pass = tot_fail = tot_skip = 0
    for n in depths:
        p, fl, sk = totals[n]
        tot_pass += p; tot_fail += fl; tot_skip += sk
        flag = "OK" if fl == 0 else "FAIL"
        print(f"  b{n:<2}: {p:4d} pass  {fl:4d} fail  {sk:4d} skip   [{flag}]")
    print(f"  all: {tot_pass} pass, {tot_fail} fail, {tot_skip} skip")
    print(f"  results: {csv_path}, {report_path}")
    if partial:
        print(f"  PARTIAL: {'; '.join(partial)}")
    # A requested partial run can pass; an unrequested one cannot.
    sys.exit(1 if tot_fail or (partial and not requested) else 0)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
