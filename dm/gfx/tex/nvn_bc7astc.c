// BC7 → ASTC 4x4 LDR on the CPU, for GPUs without BC (nvn_bc2astc.h kind 7). BC7 is 8 bits per texel like ASTC 4x4, so a BC7 texture stored this way takes the memory it
// takes with BC instead of the four times more of RGBA8 (Persona 3 Reload keeps most of its large textures in BC7: 1.4 GB decompressed at the first menu against about 350 MB).
// Each block is decoded with bcdec, then re-encoded as one single-partition ASTC block: the endpoints are fitted on the colours' principal axis and refined by least squares.
//   opaque (alpha 255 everywhere):  RGB, 8-bit endpoints, 3-bit weights (eight levels), block mode 0x53
//   one alpha for the whole block:  RGBA, 8-bit endpoints, 2-bit weights (the BC1 layout L1b of bc2astc_body.inc)
//   alpha varying in the block:     colour and alpha planes, endpoints in 48 levels, 2-bit weights (the BC2 / BC3 layout L3)
//   one colour:                     void-extent block (exact)
// BC7's partitions have no counterpart here, so blocks with two or three colour lines lose some colour; smooth gradients keep eight levels where opaque.
// DM_NO_BC_BC7=rgba8 keeps BC7 decompressed (the A/B reference). Checked against the GPU's own ASTC decoder by dm/gfx/tests/t_bc7astc_hw.m.
#include "nvn_bc2astc.h"
#include "bc2astc_core.h"
#define BCDEC_BC4BC5_PRECISE   // as nvn_bcdec.c declares it
#include "../../third_party/bcdec/bcdec.h"   // declarations only: nvn_bcdec.c holds the implementation
#include <dispatch/dispatch.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static const int w8[8] = { 0, 9, 18, 27, 37, 46, 55, 64 };   // QUANT_8 weights as the decoder unquantizes them (of 64)
static const int w4[4] = { 0, 21, 43, 64 };                  // QUANT_4

static int clamp8(double v) { return v < 0 ? 0 : v > 255 ? 255 : (int)lrint(v); }

// The weight index of each texel for endpoints e0 / e1 over nc channels; returns the squared error
static long assign(const int px[16][4], int nc, const int *e0, const int *e1, const int *wt, int nw, int *idx) {
    long tot = 0;
    for (int i = 0; i < 16; i++) {
        long bd = 1L << 40; int bk = 0;
        for (int k = 0; k < nw; k++) {
            long d = 0;
            for (int c = 0; c < nc; c++) { int v = bca_lerp(e0[c], e1[c], wt[k]) - px[i][c]; d += (long)v * v; }
            if (d < bd) { bd = d; bk = k; }
        }
        idx[i] = bk; tot += bd;
    }
    return tot;
}
// Least-squares 8-bit endpoints of each channel for fixed weights
static void refit8(const int px[16][4], int nc, const int *idx, const int *wt, int *e0, int *e1) {
    double saa = 0, sab = 0, sbb = 0;
    for (int i = 0; i < 16; i++) { double b = wt[idx[i]] / 64.0, a = 1 - b; saa += a * a; sab += a * b; sbb += b * b; }
    double det = saa * sbb - sab * sab;
    for (int c = 0; c < nc; c++) {
        double sac = 0, sbc = 0, sum = 0;
        for (int i = 0; i < 16; i++) { double b = wt[idx[i]] / 64.0, a = 1 - b; sac += a * px[i][c]; sbc += b * px[i][c]; sum += px[i][c]; }
        if (fabs(det) < 1e-9) { e0[c] = e1[c] = clamp8(sum / 16); continue; }
        e0[c] = clamp8((sac * sbb - sbc * sab) / det); e1[c] = clamp8((saa * sbc - sab * sac) / det);
    }
}
// Endpoints on the principal axis of the first nc channels, then two rounds of assignment and refit (kept only while the error falls). idx receives the weight indices
static long fit_line(const int px[16][4], int nc, const int *wt, int nw, int *e0, int *e1, int *idx) {
    double m[4] = {0}, cv[4][4] = {{0}};
    for (int i = 0; i < 16; i++) for (int c = 0; c < nc; c++) m[c] += px[i][c] / 16.0;
    for (int i = 0; i < 16; i++) for (int a = 0; a < nc; a++) for (int b = 0; b < nc; b++) cv[a][b] += (px[i][a] - m[a]) * (px[i][b] - m[b]);
    double ax[4] = {1, 1, 1, 1};
    for (int it = 0; it < 8; it++) {   // power iteration
        double n[4] = {0}, len = 0;
        for (int a = 0; a < nc; a++) for (int b = 0; b < nc; b++) n[a] += cv[a][b] * ax[b];
        for (int a = 0; a < nc; a++) len += n[a] * n[a];
        if (len < 1e-12) break;
        len = sqrt(len); for (int a = 0; a < nc; a++) ax[a] = n[a] / len;
    }
    double lo = 1e30, hi = -1e30;
    for (int i = 0; i < 16; i++) { double t = 0; for (int c = 0; c < nc; c++) t += (px[i][c] - m[c]) * ax[c]; lo = t < lo ? t : lo; hi = t > hi ? t : hi; }
    for (int c = 0; c < nc; c++) { e0[c] = clamp8(m[c] + ax[c] * lo); e1[c] = clamp8(m[c] + ax[c] * hi); }
    long err = assign(px, nc, e0, e1, wt, nw, idx);
    for (int r = 0; r < 2; r++) {
        int f0[4], f1[4], fi[16];
        refit8(px, nc, idx, wt, f0, f1);
        long e = assign(px, nc, f0, f1, wt, nw, fi);
        if (e >= err) break;
        err = e; memcpy(e0, f0, sizeof f0); memcpy(e1, f1, sizeof f1); memcpy(idx, fi, sizeof fi);
    }
    return err;
}

static void enc_block(const uint8_t *bc7, uint32_t out[4]) {
    uint8_t rgba[64]; bcdec_bc7(bc7, rgba, 16);
    int px[16][4];
    for (int i = 0; i < 16; i++) for (int c = 0; c < 4; c++) px[i][c] = rgba[i * 4 + c];
    out[0] = out[1] = out[2] = out[3] = 0;
    int same = 1, auni = 1;
    for (int i = 1; i < 16; i++) { for (int c = 0; c < 4; c++) if (px[i][c] != px[0][c]) same = 0; if (px[i][3] != px[0][3]) auni = 0; }
    if (same) {
        out[0] = 0xFFFFFDFCu; out[1] = 0xFFFFFFFFu;
        out[2] = (uint32_t)(px[0][0] * 257) | ((uint32_t)(px[0][1] * 257) << 16);
        out[3] = (uint32_t)(px[0][2] * 257) | ((uint32_t)(px[0][3] * 257) << 16);
        return;
    }
    u32 tmp[4] = {0, 0, 0, 0};
    if (auni) {
        int opaque = px[0][3] == 255, nw = opaque ? 8 : 4, e0[4], e1[4], idx[16];
        const int *wt = opaque ? w8 : w4;
        fit_line(px, 3, wt, nw, e0, e1, idx);
        e0[3] = e1[3] = px[0][3];
        if (e1[0] + e1[1] + e1[2] < e0[0] + e0[1] + e0[2]) {   // the decoder would blue-contract: swap the endpoints, invert the weights
            for (int c = 0; c < 4; c++) { int t = e0[c]; e0[c] = e1[c]; e1[c] = t; }
            for (int i = 0; i < 16; i++) idx[i] = nw - 1 - idx[i];
        }
        u32 *o = (u32 *)out;
        bca_putl(o, 0, 128, 11, opaque ? 0x53u : 0x42u); bca_putl(o, 13, 128, 4, opaque ? 8u : 12u);
        u32 pos = 17;
        for (int c = 0; c < (opaque ? 3 : 4); c++) { bca_putl(o, pos, 128, 8, (u32)e0[c]); pos += 8; bca_putl(o, pos, 128, 8, (u32)e1[c]); pos += 8; }
        int wb = opaque ? 3 : 2;
        for (int i = 0; i < 16; i++) bca_putl(tmp, (u32)(wb * i), 128, (u32)wb, (u32)idx[i]);
        bca_rev(o, tmp, (u32)(16 * wb));
        return;
    }
    // Colour and alpha planes (layout L3): 2-bit weights each, endpoints quantized to 48 levels
    int e0[4], e1[4], ci[16]; s32 cw[16], vals[16], q0[4], q1[4], al[16], aw[16]; u32 wc[16], wa[16];
    fit_line(px, 3, w4, 4, e0, e1, ci);
    for (int i = 0; i < 16; i++) { wc[i] = (u32)ci[i]; cw[i] = w4[ci[i]]; al[i] = px[i][3]; }
    for (int c = 0; c < 3; c++) { for (int i = 0; i < 16; i++) vals[i] = px[i][c]; bca_fit48(vals, cw, &q0[c], &q1[c]); }
    {
        s32 lo = 255, hi = 0;
        for (int i = 0; i < 16; i++) { lo = al[i] < lo ? al[i] : lo; hi = al[i] > hi ? al[i] : hi; }
        s32 a0 = bca_near48(lo), a1 = bca_near48(hi);
        for (int it = 0; it < 3; it++) {
            for (int i = 0; i < 16; i++) {
                s32 bk = 0, bd = 1 << 20;
                for (s32 k = 0; k < 4; k++) { s32 d = bca_lerp((s32)bca_unq48[a0], (s32)bca_unq48[a1], w4[k]) - al[i]; d = d < 0 ? -d : d; if (d < bd) { bd = d; bk = k; } }
                wa[i] = (u32)bk; aw[i] = w4[bk];
            }
            if (it < 2) bca_fit48(al, aw, &a0, &a1);
        }
        q0[3] = a0; q1[3] = a1;
    }
    s32 s0 = (s32)bca_unq48[q0[0]] + (s32)bca_unq48[q0[1]] + (s32)bca_unq48[q0[2]], s1 = (s32)bca_unq48[q1[0]] + (s32)bca_unq48[q1[1]] + (s32)bca_unq48[q1[2]];
    if (s1 < s0) {
        for (int c = 0; c < 4; c++) { s32 t = q0[c]; q0[c] = q1[c]; q1[c] = t; }
        for (int i = 0; i < 16; i++) { wc[i] = 3u - wc[i]; wa[i] = 3u - wa[i]; }
    }
    u32 ev[8], *o = (u32 *)out;
    for (int c = 0; c < 4; c++) { ev[2 * c] = bca_raw48[q0[c]]; ev[2 * c + 1] = bca_raw48[q1[c]]; }
    bca_putl(o, 0, 128, 11, 0x442u); bca_putl(o, 13, 128, 4, 12u);
    bca_ise_trit(o, 17, ev, 8, 4);
    for (int i = 0; i < 16; i++) { bca_putl(tmp, (u32)(4 * i), 128, 2, wc[i]); bca_putl(tmp, (u32)(4 * i + 2), 128, 2, wa[i]); }
    bca_rev(o, tmp, 64);
    bca_putl(o, 128u - 64u - 2u, 128, 2, 3u);
}

int nvn_bc7_astc_on(void) {
    static int v = -1;
    if (v < 0) { const char *e = getenv("DM_NO_BC_BC7"); v = !(e && (!strcmp(e, "rgba8") || !strcmp(e, "0"))); }
    return v;
}
void nvn_bc7astc_block(const uint8_t *bc7, uint8_t *astc) { uint32_t o[4]; enc_block(bc7, o); memcpy(astc, o, 16); }
typedef struct { const uint8_t *src; size_t pitch; uint32_t bw; uint8_t *dst; size_t dpitch; } bc7_rows;
static void bc7_encode_row(void *ctx, size_t by) {
    bc7_rows *r = (bc7_rows *)ctx;
    for (uint32_t bx = 0; bx < r->bw; bx++)
        nvn_bc7astc_block(r->src + by * r->pitch + bx * 16, r->dst + by * r->dpitch + (size_t)bx * 16);
}
void nvn_bc7astc(const uint8_t *src, size_t pitch, uint32_t w, uint32_t h, uint8_t *dst, size_t dpitch) {
    uint32_t bw = (w + 3) / 4, bh = (h + 3) / 4;
    bc7_rows rows = { src, pitch, bw, dst, dpitch };
    if ((size_t)bw * bh < 1024) { for (uint32_t by = 0; by < bh; by++) bc7_encode_row(&rows, by); return; }
    dispatch_apply_f(bh, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), &rows, bc7_encode_row);
}
