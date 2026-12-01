/*
 * Copyright (C) 2026 Vitor Mendes Camilo
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * This file is part of OpenJLS-Demos. Available under GPLv3 or a
 * commercial license. See LICENSE.md and README.md for details.
 */

/* ojls_pcie.c: host client; encodes PGMs on the PCIe card through the XDMA driver
 *
 * Registers through the mmapped AXI-Lite BAR (/dev/xdma0_user), pixels out on H2C,
 * .jls back on C2H. C2H is opened with O_TRUNC so a read ends at the encoder's TLAST. */

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "ojls_regs.h"

#define BAR_MAP_BYTES   0x10000u
#define REGS_BASE       0x0000u /* openjls_axis_regs                                   */
#define READY_GATE_BASE 0x1000u /* axis_ready_gate: ready when a 16-bit draw is below  */
#define PACKET_GATE     0x2000u /* axis_packet_gate: .jls packets allowed through      */

struct card {
    int                fd_user;
    int                fd_h2c;
    int                fd_c2h;
    volatile uint32_t *bar;
    uint32_t           version;
    uint32_t           bitness;
    uint32_t           out_bytes;
    uint32_t           max_width;
    uint32_t           max_height;
};

static uint32_t rd(const struct card *c, uint32_t off)          { return c->bar[off / 4]; }
static void     wr(const struct card *c, uint32_t off, uint32_t v) { c->bar[off / 4] = v; }

static int64_t now_us(void)
{
    struct timespec ts;

    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000 + ts.tv_nsec / 1000;
}

static int open_dev(const char *dev, const char *suffix, int flags)
{
    char path[256];
    int  fd;

    snprintf(path, sizeof(path), "%s_%s", dev, suffix);
    fd = open(path, flags);
    if (fd < 0)
        fprintf(stderr, "%s: %s\n", path, strerror(errno));
    return fd;
}

static int card_open(struct card *c, const char *dev)
{
    uint32_t id, caps, maxdim;
    void    *map;

    memset(c, 0, sizeof(*c));
    c->fd_user = open_dev(dev, "user", O_RDWR | O_SYNC);
    c->fd_h2c  = open_dev(dev, "h2c_0", O_WRONLY);
    c->fd_c2h  = open_dev(dev, "c2h_0", O_RDONLY | O_TRUNC);
    if (c->fd_user < 0 || c->fd_h2c < 0 || c->fd_c2h < 0)
        return -1;

    map = mmap(NULL, BAR_MAP_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, c->fd_user, 0);
    if (map == MAP_FAILED) {
        fprintf(stderr, "%s_user: mmap: %s\n", dev, strerror(errno));
        return -1;
    }
    c->bar = map;

    id = rd(c, REGS_BASE + OJLS_REG_ID);
    if (id != OJLS_ID_VALUE) {
        fprintf(stderr, "openjls: ID register reads 0x%08x, expected 0x%08x (\"OJLS\"): "
                "is the card loaded with an EncodeOverPCIe bitstream?\n", id, OJLS_ID_VALUE);
        return -1;
    }
    c->version    = rd(c, REGS_BASE + OJLS_REG_VERSION);
    caps          = rd(c, REGS_BASE + OJLS_REG_CAPS);
    maxdim        = rd(c, REGS_BASE + OJLS_REG_MAXDIM);
    c->bitness    = OJLS_CAPS_BITNESS(caps);
    c->out_bytes  = OJLS_CAPS_OUT_BYTES(caps);
    c->max_width  = OJLS_MAXDIM_WIDTH(maxdim);
    c->max_height = OJLS_MAXDIM_HEIGHT(maxdim);
    return 0;
}

static void card_close(struct card *c)
{
    if (c->bar != NULL)
        munmap((void *)c->bar, BAR_MAP_BYTES);
    if (c->fd_c2h >= 0)
        close(c->fd_c2h);
    if (c->fd_h2c >= 0)
        close(c->fd_h2c);
    if (c->fd_user >= 0)
        close(c->fd_user);
}

/* Dimensions, then a core reset (CTRL.APPLY), the ready level (which also drops any beat
 * the ready gate holds) and the packet gate closed. */
static int card_configure(const struct card *c, uint16_t width, uint16_t height, uint32_t ready_pct)
{
    const int64_t  deadline = now_us() + 100000;
    const uint32_t thresh   = ready_pct * 65536u / 100u;

    wr(c, PACKET_GATE, 0);
    wr(c, REGS_BASE + OJLS_REG_WIDTH, width);
    wr(c, REGS_BASE + OJLS_REG_HEIGHT, height);
    if (rd(c, REGS_BASE + OJLS_REG_WIDTH) != width || rd(c, REGS_BASE + OJLS_REG_HEIGHT) != height) {
        fprintf(stderr, "openjls: %ux%u is outside the core's range\n", width, height);
        return -1;
    }
    wr(c, REGS_BASE + OJLS_REG_CTRL, OJLS_CTRL_APPLY);
    while ((rd(c, REGS_BASE + OJLS_REG_STATUS) & OJLS_STATUS_BUSY) != 0) {
        if (now_us() > deadline) {
            fprintf(stderr, "openjls: STATUS.BUSY stuck after APPLY\n");
            return -1;
        }
    }
    wr(c, READY_GATE_BASE, thresh);
    if (rd(c, READY_GATE_BASE) != thresh) {
        fprintf(stderr, "ready gate reads 0x%x, wrote 0x%x\n", rd(c, READY_GATE_BASE), thresh);
        return -1;
    }
    return 0;
}

/* Skip whitespace and '#' comments, then parse one unsigned decimal. */
static int pgm_token(FILE *f, unsigned long *out)
{
    int c;

    for (;;) {
        c = fgetc(f);
        if (c == '#') {
            do {
                c = fgetc(f);
            } while (c != '\n' && c != EOF);
        } else if (!isspace(c)) {
            break;
        }
    }
    if (c == EOF || !isdigit(c))
        return -1;

    *out = 0;
    do {
        *out = *out * 10 + (unsigned long)(c - '0');
        c = fgetc(f);
    } while (isdigit(c));
    return 0;
}

struct image {
    uint16_t width;
    uint16_t height;
    uint8_t  bitness;
    uint32_t bytes;   /* pixel bytes on the stream                 */
    uint8_t *pixels;  /* LE, 1 or 2 bytes/pixel, row-major         */
};

static int pgm_load(const char *path, struct image *img)
{
    FILE         *f = fopen(path, "rb");
    unsigned long w, h, maxval;
    size_t        npix;

    if (f == NULL) {
        fprintf(stderr, "%s: %s\n", path, strerror(errno));
        return -1;
    }
    if (fgetc(f) != 'P' || fgetc(f) != '5') {
        fprintf(stderr, "%s: not a binary PGM (P5)\n", path);
        fclose(f);
        return -1;
    }
    if (pgm_token(f, &w) != 0 || pgm_token(f, &h) != 0 || pgm_token(f, &maxval) != 0 ||
        w == 0 || h == 0 || w > 65535 || h > 65535 || maxval == 0 || maxval > 65535) {
        fprintf(stderr, "%s: malformed PGM header\n", path);
        fclose(f);
        return -1;
    }

    img->width   = (uint16_t)w;
    img->height  = (uint16_t)h;
    img->bitness = 8; /* hardware minimum: low maxvals still encode as 8-bit */
    while (((1ul << img->bitness) - 1) < maxval)
        img->bitness++;

    npix        = (size_t)w * h;
    img->bytes  = (uint32_t)(npix * ((maxval > 255) ? 2 : 1));
    img->pixels = malloc(img->bytes);
    if (img->pixels == NULL || fread(img->pixels, 1, img->bytes, f) != img->bytes) {
        fprintf(stderr, "%s: truncated pixel data\n", path);
        free(img->pixels);
        fclose(f);
        return -1;
    }
    fclose(f);

    /* PGM is big-endian, the pixel stream little-endian. */
    if (maxval > 255) {
        for (size_t i = 0; i < npix; i++) {
            const uint8_t hi = img->pixels[2 * i];

            img->pixels[2 * i]     = img->pixels[2 * i + 1];
            img->pixels[2 * i + 1] = hi;
        }
    }
    return 0;
}

/* Worst case for incompressible input, page-aligned. */
static size_t slot_bytes(uint32_t image_bytes)
{
    const uint64_t worst = (uint64_t)image_bytes + image_bytes / 4 + 4096;

    return (size_t)((worst + 4095) & ~(uint64_t)4095);
}

struct c2h_job {
    const struct card *card;
    uint8_t           *out;
    size_t             slot;
    uint32_t           count;
    uint32_t          *lens;
    uint32_t           closed;
    int                err;
};

/* One read per image; the packet gate lets the next image out only after the previous
 * read has returned. */
static void *c2h_reader(void *arg)
{
    struct c2h_job *j = arg;

    for (j->closed = 0; j->closed < j->count; j->closed++) {
        ssize_t n;

        wr(j->card, PACKET_GATE, 1);
        n = read(j->card->fd_c2h, j->out + (size_t)j->closed * j->slot, j->slot);
        if (n < 0) {
            j->err = errno;
            fprintf(stderr, "c2h read, image %u: %s\n", j->closed, strerror(errno));
            break;
        }
        if ((size_t)n >= j->slot) {
            j->err = EOVERFLOW;
            fprintf(stderr, "c2h read, image %u: no TLAST within %zu bytes\n", j->closed, j->slot);
            break;
        }
        j->lens[j->closed] = (uint32_t)n;
    }
    return NULL;
}

static int write_full(int fd, const uint8_t *p, size_t len)
{
    while (len > 0) {
        ssize_t n = write(fd, p, len);

        if (n < 0) {
            if (errno == EINTR)
                continue;
            fprintf(stderr, "h2c write: %s\n", strerror(errno));
            return -1;
        }
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

/* `count` same-size images through the core after one reset. Fills lens[] for the images
 * that closed; returns how many did, or -1 if none could start. *elapsed_us times the DMA. */
static int encode_frames(const struct card *c, const struct image *img, const uint8_t *pixels,
                         uint32_t count, uint32_t ready_pct, uint8_t *out, size_t slot,
                         uint32_t *lens, int64_t *elapsed_us)
{
    struct c2h_job job = { .card = c, .out = out, .slot = slot, .count = count, .lens = lens };
    pthread_t      reader;
    int            wr_rc = 0;
    int64_t        t0;

    if (card_configure(c, img->width, img->height, ready_pct) != 0)
        return -1;

    t0 = now_us();
    if (pthread_create(&reader, NULL, c2h_reader, &job) != 0)
        return -1;
    /* The core counts W x H and ignores TLAST, so one write per image is the same stream. */
    for (uint32_t i = 0; i < count && wr_rc == 0; i++)
        wr_rc = write_full(c->fd_h2c, pixels + (size_t)i * img->bytes, img->bytes);
    pthread_join(reader, NULL);
    *elapsed_us = now_us() - t0;

    if (wr_rc != 0 || job.err != 0)
        card_configure(c, img->width, img->height, 100); /* drop the half-encoded image */
    return (int)job.closed;
}

static int write_file(const char *path, const uint8_t *data, uint32_t len)
{
    FILE *f = fopen(path, "wb");
    int   ok;

    if (f == NULL) {
        fprintf(stderr, "%s: %s\n", path, strerror(errno));
        return -1;
    }
    ok = fwrite(data, 1, len, f) == len;
    if (fclose(f) != 0 || !ok) {
        fprintf(stderr, "%s: write failed\n", path);
        return -1;
    }
    return 0;
}

static int check_image(const struct card *c, const struct image *img, const char *path)
{
    if (img->bitness != c->bitness) {
        fprintf(stderr, "%s: %u-bit image, but the card is built for BITNESS %u\n",
                path, img->bitness, c->bitness);
        return -1;
    }
    if (img->width < OJLS_MIN_WIDTH || img->width > c->max_width ||
        img->height < OJLS_MIN_HEIGHT || img->height > c->max_height) {
        fprintf(stderr, "%s: %ux%u is outside %u..%u x %u..%u\n", path, img->width, img->height,
                OJLS_MIN_WIDTH, c->max_width, OJLS_MIN_HEIGHT, c->max_height);
        return -1;
    }
    return 0;
}

static int run_stream(const struct card *c, const char *dir, uint32_t ready_pct,
                      char **paths, uint32_t count)
{
    struct image first = { 0 };
    uint8_t     *pixels = NULL, *out = NULL;
    uint32_t    *lens = NULL;
    uint64_t     out_total = 0;
    size_t       slot;
    int64_t      us = 0;
    int          closed, rc = 1;

    for (uint32_t i = 0; i < count; i++) {
        struct image img;

        if (pgm_load(paths[i], &img) != 0)
            goto out;
        if (i == 0) {
            first  = img;
            pixels = malloc((size_t)img.bytes * count);
            if (pixels == NULL || check_image(c, &img, paths[i]) != 0) {
                free(img.pixels);
                goto out;
            }
        } else if (img.width != first.width || img.height != first.height ||
                   img.bitness != first.bitness || img.bytes != first.bytes) {
            fprintf(stderr, "%s: not the size and depth of %s\n", paths[i], paths[0]);
            free(img.pixels);
            goto out;
        }
        memcpy(pixels + (size_t)i * first.bytes, img.pixels, first.bytes);
        free(img.pixels);
    }

    slot = slot_bytes(first.bytes);
    lens = calloc(count, sizeof(*lens));
    if (lens == NULL || posix_memalign((void **)&out, 4096, slot * count) != 0)
        goto out;

    closed = encode_frames(c, &first, pixels, count, ready_pct, out, slot, lens, &us);
    if (closed < 0)
        goto out;

    for (int i = 0; i < closed; i++) {
        const char *base = strrchr(paths[i], '/');
        const char *dot;
        char        path[4096];

        base = (base != NULL) ? base + 1 : paths[i];
        dot  = strrchr(base, '.');
        snprintf(path, sizeof(path), "%s/%.*s.jls", dir,
                 (int)((dot != NULL) ? (size_t)(dot - base) : strlen(base)), base);
        if (write_file(path, out + (size_t)i * slot, lens[i]) != 0)
            goto out;
        out_total += lens[i];
    }
    printf("%d/%u images, %" PRIu64 " -> %" PRIu64 " bytes in %.2f ms, %.1f MB/s of pixels\n",
           closed, count, (uint64_t)first.bytes * count, out_total, us / 1e3,
           (us > 0) ? (double)first.bytes * closed / us : 0.0);
    if ((uint32_t)closed != count) {
        fprintf(stderr, "stream failed after %d of %u images\n", closed, count);
        goto out;
    }
    rc = 0;

out:
    free(out);
    free(lens);
    free(pixels);
    return rc;
}

static int run_single(const struct card *c, const char *in_path, const char *out_path,
                      uint32_t ready_pct, int repeat)
{
    struct image img;
    uint8_t     *out = NULL;
    uint32_t     len = 0;
    size_t       slot;
    int64_t      us, total = 0;
    int          rc = 1;

    if (pgm_load(in_path, &img) != 0)
        return 1;
    printf("%s: %ux%u, %u bpp, %u bytes raw\n", in_path, img.width, img.height, img.bitness, img.bytes);
    if (check_image(c, &img, in_path) != 0)
        goto out;

    slot = slot_bytes(img.bytes);
    if (posix_memalign((void **)&out, 4096, slot) != 0) {
        out = NULL;
        goto out;
    }
    for (int i = 0; i < repeat; i++) {
        if (encode_frames(c, &img, img.pixels, 1, ready_pct, out, slot, &len, &us) != 1) {
            fprintf(stderr, "%s: encode failed\n", in_path);
            goto out;
        }
        total += us;
    }
    if (write_file(out_path, out, len) != 0)
        goto out;
    printf("%s: %u bytes (%.2f:1)\n", out_path, len, (len > 0) ? (double)img.bytes / len : 0.0);
    printf("%d encode%s in %.2f ms, %.1f MB/s of pixels\n", repeat, (repeat == 1) ? "" : "s",
           total / 1e3, (total > 0) ? (double)img.bytes * repeat / total : 0.0);
    rc = 0;

out:
    free(out);
    free(img.pixels);
    return rc;
}

static void usage(const char *argv0)
{
    fprintf(stderr,
            "Usage: %s [options] INPUT.pgm [OUTPUT.jls]\n"
            "       %s [options] -s OUTDIR INPUT.pgm...\n"
            "       %s [options] -i\n"
            "  -d DEV      XDMA device prefix (default /dev/xdma0)\n"
            "  -i          print the core's version, BITNESS and limits, then exit\n"
            "  -n COUNT    encode the image COUNT times (throughput test, default 1)\n"
            "  -s OUTDIR   stream same-size images, in order, with no core reset between\n"
            "              them; writes OUTDIR/<stem>.jls for each image that closes\n"
            "  -r PCT      encoder output ready level, 1..100 (default 100)\n"
            "Default OUTPUT is INPUT with a .jls suffix.\n",
            argv0, argv0, argv0);
}

int main(int argc, char **argv)
{
    const char *dev = "/dev/xdma0", *stream_dir = NULL, *in_path = NULL, *out_path = NULL;
    int         info = 0, repeat = 1, ready_pct = 100, first_file = 0, rc;
    char        out_buf[4096];
    struct card card;

    for (int i = 1; i < argc && first_file == 0; i++) {
        if (strcmp(argv[i], "-d") == 0 && i + 1 < argc)
            dev = argv[++i];
        else if (strcmp(argv[i], "-i") == 0)
            info = 1;
        else if (strcmp(argv[i], "-n") == 0 && i + 1 < argc)
            repeat = atoi(argv[++i]);
        else if (strcmp(argv[i], "-s") == 0 && i + 1 < argc)
            stream_dir = argv[++i];
        else if (strcmp(argv[i], "-r") == 0 && i + 1 < argc)
            ready_pct = atoi(argv[++i]);
        else if (argv[i][0] == '-') {
            usage(argv[0]);
            return (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) ? 0 : 1;
        } else
            first_file = i;
    }
    if (ready_pct < 1 || ready_pct > 100 || repeat < 1 ||
        (!info && first_file == 0) || (stream_dir == NULL && first_file != 0 && argc - first_file > 2)) {
        usage(argv[0]);
        return 1;
    }

    if (card_open(&card, dev) != 0) {
        card_close(&card);
        return 1;
    }
    printf("openjls: v%u.%u.%u on %s: BITNESS %u, %u bytes/beat out, max %ux%u\n",
           (card.version >> 16) & 0xFF, (card.version >> 8) & 0xFF, card.version & 0xFF, dev,
           card.bitness, card.out_bytes, card.max_width, card.max_height);
    if (info) {
        card_close(&card);
        return 0;
    }

    if (stream_dir != NULL) {
        rc = run_stream(&card, stream_dir, (uint32_t)ready_pct, argv + first_file,
                        (uint32_t)(argc - first_file));
    } else {
        in_path = argv[first_file];
        if (first_file + 1 < argc) {
            out_path = argv[first_file + 1];
        } else {
            const char  *dot  = strrchr(in_path, '.');
            const size_t stem = (dot != NULL) ? (size_t)(dot - in_path) : strlen(in_path);

            snprintf(out_buf, sizeof(out_buf), "%.*s.jls", (int)stem, in_path);
            out_path = out_buf;
        }
        rc = run_single(&card, in_path, out_path, (uint32_t)ready_pct, repeat);
    }
    card_close(&card);
    return rc;
}
