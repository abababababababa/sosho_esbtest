/*
 * Copyright (c) 2026 The ZMK Contributors
 * SPDX-License-Identifier: MIT
 *
 * Per-set ESB address derivation from a provisioned set ID.
 * Local addition on top of badjeff/zmk-feature-split-esb; see UPSTREAM.md.
 *
 * The set ID (16 random bytes, injected at manufacturing time over the
 * USB CDC shell) is stored in Zephyr Settings under "esb/set_id".  At
 * boot the ESB base addresses and prefixes are derived from it with
 * SHA-256, so every manufactured set (host + left + right) uses its own
 * ESB addresses while sharing one common firmware image.
 *
 * SHA-256 is implemented locally: BT / NRF_SECURITY are disabled in this
 * configuration, so no crypto library is available to link against.
 */

#include "set_id.h"
#include "app_esb.h"

#include <errno.h>
#include <string.h>

#include <zephyr/kernel.h>
#include <zephyr/settings/settings.h>
#include <zephyr/sys/util.h>

#include <zephyr/logging/log.h>
LOG_MODULE_REGISTER(zmk_split_esb_set_id, CONFIG_ZMK_SPLIT_ESB_LOG_LEVEL);

#define SET_ID_LEN 16
#define SET_ID_RECORD_VERSION 1
#define SET_ID_SETTINGS_KEY "esb/set_id"
#define SET_ID_DOMAIN "zmk-esb-set-id-v1"

struct set_id_record {
    char magic[4]; /* "ESID" */
    uint8_t version;
    uint8_t reserved;
    uint8_t id[SET_ID_LEN];
    uint16_t crc; /* CRC-16/CCITT over all preceding bytes, little-endian */
} __packed;

static uint8_t stored_id[SET_ID_LEN];
static bool stored_valid;
static uint8_t applied_id[SET_ID_LEN];
static bool applied_valid;

/* ------------------------------------------------------------------ */
/* CRC-16/CCITT (poly 0x1021, init 0xFFFF)                             */
/* ------------------------------------------------------------------ */

static uint16_t crc16_ccitt(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xFFFF;

    for (size_t i = 0; i < len; i++) {
        crc ^= (uint16_t)data[i] << 8;
        for (int bit = 0; bit < 8; bit++) {
            crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021)
                                 : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

/* ------------------------------------------------------------------ */
/* SHA-256 (FIPS 180-4), minimal single-shot implementation            */
/* ------------------------------------------------------------------ */

struct sha256_ctx {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t buf[64];
    size_t buflen;
};

static const uint32_t sha256_k[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1,
    0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
    0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
    0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a,
    0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

#define ROTR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha256_transform(struct sha256_ctx *ctx, const uint8_t block[64])
{
    uint32_t w[64];

    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)block[i * 4] << 24) | ((uint32_t)block[i * 4 + 1] << 16) |
               ((uint32_t)block[i * 4 + 2] << 8) | (uint32_t)block[i * 4 + 3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ROTR(w[i - 15], 7) ^ ROTR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ROTR(w[i - 2], 17) ^ ROTR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }

    uint32_t a = ctx->state[0], b = ctx->state[1], c = ctx->state[2],
             d = ctx->state[3], e = ctx->state[4], f = ctx->state[5],
             g = ctx->state[6], h = ctx->state[7];

    for (int i = 0; i < 64; i++) {
        uint32_t s1 = ROTR(e, 6) ^ ROTR(e, 11) ^ ROTR(e, 25);
        uint32_t ch = (e & f) ^ (~e & g);
        uint32_t t1 = h + s1 + ch + sha256_k[i] + w[i];
        uint32_t s0 = ROTR(a, 2) ^ ROTR(a, 13) ^ ROTR(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = s0 + maj;

        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }

    ctx->state[0] += a; ctx->state[1] += b; ctx->state[2] += c;
    ctx->state[3] += d; ctx->state[4] += e; ctx->state[5] += f;
    ctx->state[6] += g; ctx->state[7] += h;
}

static void sha256_init(struct sha256_ctx *ctx)
{
    ctx->state[0] = 0x6a09e667; ctx->state[1] = 0xbb67ae85;
    ctx->state[2] = 0x3c6ef372; ctx->state[3] = 0xa54ff53a;
    ctx->state[4] = 0x510e527f; ctx->state[5] = 0x9b05688c;
    ctx->state[6] = 0x1f83d9ab; ctx->state[7] = 0x5be0cd19;
    ctx->bitlen = 0;
    ctx->buflen = 0;
}

static void sha256_update(struct sha256_ctx *ctx, const uint8_t *data, size_t len)
{
    ctx->bitlen += (uint64_t)len * 8;
    while (len > 0) {
        size_t take = MIN(len, sizeof(ctx->buf) - ctx->buflen);
        memcpy(ctx->buf + ctx->buflen, data, take);
        ctx->buflen += take;
        data += take;
        len -= take;
        if (ctx->buflen == sizeof(ctx->buf)) {
            sha256_transform(ctx, ctx->buf);
            ctx->buflen = 0;
        }
    }
}

static void sha256_final(struct sha256_ctx *ctx, uint8_t out[32])
{
    uint64_t bitlen = ctx->bitlen;
    uint8_t pad = 0x80;
    uint8_t zero = 0x00;

    /* Append padding without disturbing the recorded message length. */
    ctx->bitlen = 0;
    sha256_update(ctx, &pad, 1);
    while (ctx->buflen != 56) {
        sha256_update(ctx, &zero, 1);
    }
    uint8_t lenbuf[8];
    for (int i = 0; i < 8; i++) {
        lenbuf[i] = (uint8_t)(bitlen >> (56 - i * 8));
    }
    sha256_update(ctx, lenbuf, sizeof(lenbuf));

    for (int i = 0; i < 8; i++) {
        out[i * 4] = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4 + 1] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4 + 2] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4 + 3] = (uint8_t)(ctx->state[i]);
    }
}

/* ------------------------------------------------------------------ */
/* Address derivation                                                  */
/* ------------------------------------------------------------------ */

/*
 * Deterministically map a derived byte away from values that resemble
 * the ESB preamble / are otherwise poor address bytes (0x00, 0xFF,
 * 0x55, 0xAA), away from the previous byte (no identical runs), and
 * away from bytes already used in the same field (distinct prefixes).
 */
static uint8_t sanitize_byte(uint8_t byte, const uint8_t *used, size_t used_len)
{
    for (int i = 0; i < 256; i++) {
        uint8_t cand = (uint8_t)(byte + i * 0x3D);
        if (cand == 0x00 || cand == 0xFF || cand == 0x55 || cand == 0xAA) {
            continue;
        }
        bool clash = false;
        for (size_t j = 0; j < used_len; j++) {
            if (used[j] == cand) {
                clash = true;
                break;
            }
        }
        if (!clash) {
            return cand;
        }
    }
    return byte; /* unreachable: at most 4 + used_len values are excluded */
}

static void derive_addresses(const uint8_t id[SET_ID_LEN],
                             struct esb_simple_addr *addr,
                             uint8_t fingerprint[4])
{
    struct sha256_ctx ctx;
    uint8_t hash[32];

    sha256_init(&ctx);
    sha256_update(&ctx, (const uint8_t *)SET_ID_DOMAIN, strlen(SET_ID_DOMAIN));
    sha256_update(&ctx, id, SET_ID_LEN);
    sha256_final(&ctx, hash);

    for (int i = 0; i < 4; i++) {
        addr->base_0[i] = sanitize_byte(hash[i], addr->base_0, i);
    }
    for (int i = 0; i < 4; i++) {
        addr->base_1[i] = sanitize_byte(hash[4 + i], addr->base_1, i);
    }
    for (int i = 0; i < 8; i++) {
        addr->prefix[i] = sanitize_byte(hash[8 + i], addr->prefix, i);
    }
    memcpy(fingerprint, &hash[16], 4);
}

static void apply_addresses(const uint8_t id[SET_ID_LEN])
{
    struct esb_simple_addr addr;
    uint8_t fingerprint[4];

    derive_addresses(id, &addr, fingerprint);
    memcpy(esb_base_addr_0, addr.base_0, sizeof(addr.base_0));
    memcpy(esb_base_addr_1, addr.base_1, sizeof(addr.base_1));
    memcpy(esb_addr_prefix, addr.prefix,
           MIN((size_t)esb_addr_prefix_len, sizeof(addr.prefix)));

    memcpy(applied_id, id, SET_ID_LEN);
    applied_valid = true;

    LOG_INF("set ID applied, fingerprint %02x%02x%02x%02x",
            fingerprint[0], fingerprint[1], fingerprint[2], fingerprint[3]);
    LOG_INF("ESB base0 %02x%02x%02x%02x base1 %02x%02x%02x%02x",
            addr.base_0[0], addr.base_0[1], addr.base_0[2], addr.base_0[3],
            addr.base_1[0], addr.base_1[1], addr.base_1[2], addr.base_1[3]);
}

/* ------------------------------------------------------------------ */
/* Settings storage                                                    */
/* ------------------------------------------------------------------ */

static bool record_valid(const struct set_id_record *rec)
{
    if (memcmp(rec->magic, "ESID", 4) != 0 ||
        rec->version != SET_ID_RECORD_VERSION) {
        return false;
    }
    uint16_t crc = crc16_ccitt((const uint8_t *)rec,
                               offsetof(struct set_id_record, crc));
    return crc == rec->crc;
}

static int set_id_h_set(const char *name, size_t len,
                        settings_read_cb read_cb, void *cb_arg)
{
    if (strcmp(name, "set_id") != 0) {
        return -ENOENT;
    }

    struct set_id_record rec;
    if (len != sizeof(rec)) {
        LOG_WRN("set ID record has unexpected length %u, ignoring",
                (unsigned int)len);
        return 0;
    }
    ssize_t read = read_cb(cb_arg, &rec, sizeof(rec));
    if (read != (ssize_t)sizeof(rec) || !record_valid(&rec)) {
        LOG_WRN("stored set ID is invalid, ignoring");
        return 0;
    }

    memcpy(stored_id, rec.id, SET_ID_LEN);
    stored_valid = true;
    return 0;
}

SETTINGS_STATIC_HANDLER_DEFINE(zmk_split_esb_set_id, "esb", NULL,
                               set_id_h_set, NULL, NULL);

bool zmk_split_esb_set_id_provisioned(void)
{
    return stored_valid;
}

int zmk_split_esb_set_id_load_and_apply(void)
{
    int err = settings_subsys_init();
    if (err) {
        LOG_ERR("settings_subsys_init failed: %d", err);
        return err;
    }

    err = settings_load_subtree("esb");
    if (err) {
        LOG_ERR("settings_load_subtree(esb) failed: %d", err);
        return err;
    }

    if (!stored_valid) {
        LOG_WRN("no set ID provisioned");
        return -ENOENT;
    }

    apply_addresses(stored_id);
    return 0;
}

static int store_set_id(const uint8_t id[SET_ID_LEN])
{
    struct set_id_record rec = {
        .magic = {'E', 'S', 'I', 'D'},
        .version = SET_ID_RECORD_VERSION,
        .reserved = 0,
    };
    memcpy(rec.id, id, SET_ID_LEN);
    rec.crc = crc16_ccitt((const uint8_t *)&rec,
                          offsetof(struct set_id_record, crc));

    int err = settings_subsys_init();
    if (err) {
        return err;
    }
    err = settings_save_one(SET_ID_SETTINGS_KEY, &rec, sizeof(rec));
    if (err) {
        return err;
    }

    memcpy(stored_id, id, SET_ID_LEN);
    stored_valid = true;
    return 0;
}

static int clear_set_id(void)
{
    int err = settings_subsys_init();
    if (err) {
        return err;
    }
    err = settings_delete(SET_ID_SETTINGS_KEY);
    if (err) {
        return err;
    }

    memset(stored_id, 0, sizeof(stored_id));
    stored_valid = false;
    return 0;
}

/* ------------------------------------------------------------------ */
/* Shell commands (USB CDC)                                            */
/* ------------------------------------------------------------------ */

#if IS_ENABLED(CONFIG_SHELL)

#include <zephyr/shell/shell.h>

static int hex_value(char c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    return -1;
}

static void print_hex(const struct shell *sh, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        shell_fprintf(sh, SHELL_NORMAL, "%02x", data[i]);
    }
}

static int cmd_esb_show(const struct shell *sh, size_t argc, char **argv)
{
    ARG_UNUSED(argc);
    ARG_UNUSED(argv);

    if (stored_valid) {
        struct esb_simple_addr addr;
        uint8_t fingerprint[4];
        derive_addresses(stored_id, &addr, fingerprint);
        shell_print(sh, "provisioned: yes");
        shell_fprintf(sh, SHELL_NORMAL, "fingerprint: ");
        print_hex(sh, fingerprint, sizeof(fingerprint));
        shell_print(sh, "");
        shell_fprintf(sh, SHELL_NORMAL, "derived base0: ");
        print_hex(sh, addr.base_0, sizeof(addr.base_0));
        shell_print(sh, "");
        shell_fprintf(sh, SHELL_NORMAL, "derived base1: ");
        print_hex(sh, addr.base_1, sizeof(addr.base_1));
        shell_print(sh, "");
        shell_fprintf(sh, SHELL_NORMAL, "derived prefix: ");
        print_hex(sh, addr.prefix, MIN((size_t)esb_addr_prefix_len,
                                       sizeof(addr.prefix)));
        shell_print(sh, "");
    } else {
        shell_print(sh, "provisioned: no");
    }

    shell_fprintf(sh, SHELL_NORMAL, "applied base0: ");
    print_hex(sh, esb_base_addr_0, 4);
    shell_print(sh, "");
    shell_fprintf(sh, SHELL_NORMAL, "applied base1: ");
    print_hex(sh, esb_base_addr_1, 4);
    shell_print(sh, "");
    shell_fprintf(sh, SHELL_NORMAL, "applied prefix: ");
    print_hex(sh, esb_addr_prefix, esb_addr_prefix_len);
    shell_print(sh, "");

    if (stored_valid && (!applied_valid ||
                         memcmp(stored_id, applied_id, SET_ID_LEN) != 0)) {
        shell_print(sh, "stored set ID differs from applied; reboot to apply");
    }
    if (!stored_valid && applied_valid) {
        shell_print(sh, "set ID cleared; reboot to fall back to DTS addresses");
    }
    return 0;
}

static int cmd_esb_set_id(const struct shell *sh, size_t argc, char **argv)
{
    if (argc != 2 || strlen(argv[1]) != SET_ID_LEN * 2) {
        shell_error(sh, "usage: esb set-id <32 hex chars>");
        return -EINVAL;
    }

    uint8_t id[SET_ID_LEN];
    for (int i = 0; i < SET_ID_LEN; i++) {
        int hi = hex_value(argv[1][i * 2]);
        int lo = hex_value(argv[1][i * 2 + 1]);
        if (hi < 0 || lo < 0) {
            shell_error(sh, "set ID must be hexadecimal");
            return -EINVAL;
        }
        id[i] = (uint8_t)((hi << 4) | lo);
    }

    int err = store_set_id(id);
    if (err) {
        shell_error(sh, "failed to store set ID: %d", err);
        return err;
    }

    struct esb_simple_addr addr;
    uint8_t fingerprint[4];
    derive_addresses(id, &addr, fingerprint);
    shell_fprintf(sh, SHELL_NORMAL, "set ID stored, fingerprint: ");
    print_hex(sh, fingerprint, sizeof(fingerprint));
    shell_print(sh, "");
    shell_print(sh, "reboot to apply");
    return 0;
}

static int cmd_esb_clear_id(const struct shell *sh, size_t argc, char **argv)
{
    ARG_UNUSED(argc);
    ARG_UNUSED(argv);

    int err = clear_set_id();
    if (err) {
        shell_error(sh, "failed to clear set ID: %d", err);
        return err;
    }
    shell_print(sh, "set ID cleared; reboot to apply");
    return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(
    esb_cmds,
    SHELL_CMD(show, NULL, "Show set ID state and ESB addresses", cmd_esb_show),
    SHELL_CMD_ARG(set-id, NULL, "Store set ID: esb set-id <32 hex chars>",
                  cmd_esb_set_id, 2, 0),
    SHELL_CMD(clear-id, NULL, "Clear stored set ID", cmd_esb_clear_id),
    SHELL_SUBCMD_SET_END);

SHELL_CMD_REGISTER(esb, &esb_cmds, "ESB set ID commands", NULL);

#endif /* CONFIG_SHELL */
