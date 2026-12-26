/* omni's image coder: the pixels of PNG images, coded with a row-aware context-mixing model and an arithmetic coder, in
 * integers only. omni.unpack uses it for the unpacked data of PNG files (src/omni/imgcoder.py is the Python side). The
 * result depends only on integer + - * / shifts and comparisons, in a fixed order, and on the table SQ22 (omni_imgtab.h,
 * written by gen_imgtab.py with exact decimal arithmetic): no libm, no floating point, no undefined behaviour on any
 * input, so every computer gives the same bytes. A change to anything that affects the coded bytes (the model, the table,
 * the coder) must change OMI_VERSION: archives record it, and a library with another version refuses them.
 *
 * Fixed-point formats: probability Q22 (mixer errors) / Q16 (slots, coder); stretch = ln(p/(1-p)) in Q10, clamped to
 * [-16, 16); mixer weights Q22; learning rate Q20.
 *
 * Interface (all functions are thread safe: no global state):
 *   int      omi_version(void)
 *   int64_t  omi_encode(px, len, stride, bpp, residual, tbits, &out)   bytes written to a malloc'd *out, or -1
 *   int      omi_decode(in, inlen, px, len, stride, bpp, residual, tbits)   0 = ok, -1 = damaged / wrong parameters
 *   void     omi_free(p)
 *   int      omi_unfilter(data, rows, rowbytes, bpp, pixels, types)   PNG rows -> pixels + filter bytes; 0 = ok, -1 = invalid
 *   int      omi_filter(pixels, types, rows, rowbytes, bpp, data)     the exact inverse; 0 = ok, -1 = invalid filter type
 * px: `len` pixel bytes in rows of `stride` bytes, `bpp` bytes per pixel (1..8). residual != 0: code the difference to the
 * LOCO-I predictor instead of the value. tbits (10..24): log2 of the slots per context table; a model needs 64 << tbits
 * bytes; the parameters must be the same for encode and decode.
 *
 * The model: 16 contexts, each hashing the neighbourhood of the pixel byte; the 15 slots of one nibble of one context live in
 * one 64-byte bucket (slot 0 holds a check of the context). */
#define OMI_VERSION 1
#if defined(_WIN32)
#define OMI_API __declspec(dllexport)
#else
#define OMI_API __attribute__((visibility("default")))
#endif
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "omni_imgtab.h"

#define NCTX 16
#define NIN (NCTX + 2) /* the contexts, the expected byte, a bias */
#define LIMIT 60
#define XHALF 16384
#define WMAX (1 << 30)

typedef struct {
    uint16_t p;
    uint8_t n, check;
} Slot;

#if defined(__GNUC__) || defined(__clang__)
#define PREFETCH(p) __builtin_prefetch(p)
#else
#define PREFETCH(p) ((void)0)
#endif

/* Variant of imgcoder.c with the slots of one nibble of one context in ONE 64-byte bucket (16 slots; slot 0 holds a 16-bit
 * check of the context, slots 1..15 the nodes of the nibble's binary tree): 2 cache lines per context and byte instead of 8
 * random accesses. A different model (different collisions), so different compressed bytes. */
typedef struct {
    Slot *t[NCTX];  /* 64-byte aligned views into raw[] */
    void *raw[NCTX];
    uint32_t *seen; /* the byte that followed a neighbourhood last time */
    uint32_t bmask; /* buckets - 1 */
    int32_t w1[256][NIN], w2[64][NIN], w3[3 * 256][NIN], wf[8][4];
    int32_t recip[LIMIT + 1]; /* 65536 / (n + 1.3), rounded */
    int16_t str[65536];       /* stretch of a Q16 probability, Q10 */
} Model;

typedef struct {
    uint32_t x1, x2, x;
    uint8_t *buf;
    size_t len, cap, pos, pad;
    int dec, bad;
} Coder;

static inline int64_t sar64(int64_t v, int n) { return v >= 0 ? v >> n : ~((~v) >> n); } /* floor(v / 2^n) */

static inline int clampx(int64_t x) { return x < -XHALF ? -XHALF : x > XHALF - 1 ? XHALF - 1 : (int)x; }

static inline uint32_t hmix(uint32_t h, uint32_t v)
{
    h = (h ^ (v + 0x7F4A7C15u)) * 0x9E3779B1u;
    return h ^ (h >> 15);
}

static inline int clip(int v) { return v < 0 ? 0 : v > 255 ? 255 : v; }

static inline uint32_t q(int d) /* a difference in 13 steps */
{
    int a = d < 0 ? -d : d;
    int r = a == 0 ? 0 : a <= 2 ? 1 : a <= 5 ? 2 : a <= 11 ? 3 : a <= 23 ? 4 : a <= 47 ? 5 : 6;
    return (uint32_t)((d < 0 ? -r : r) + 6);
}

static void model_free(Model *m)
{
    if (!m) return;
    for (int i = 0; i < NCTX; i++) free(m->raw[i]);
    free(m->seen);
    free(m);
}

static Model *model_new(int tbits)
{
    Model *m = calloc(1, sizeof(Model));
    if (!m) return NULL;
    m->bmask = (1u << (tbits - 4)) - 1;
    for (int i = 0; i < NCTX; i++) {
        if (!(m->raw[i] = calloc(((size_t)1 << tbits) * sizeof(Slot) + 64, 1))) { model_free(m); return NULL; }
        m->t[i] = (Slot *)(((uintptr_t)m->raw[i] + 63) & ~(uintptr_t)63);
    }
    if (!(m->seen = calloc(1u << 20, sizeof(uint32_t)))) { model_free(m); return NULL; }
    for (int s = 0; s < 3 * 256; s++)
        for (int i = 0; i < NIN; i++) {
            if (s < 256) m->w1[s][i] = (1 << 22) / NCTX;
            if (s < 64) m->w2[s][i] = (1 << 22) / NCTX;
            m->w3[s][i] = (1 << 22) / NCTX;
        }
    for (int s = 0; s < 8; s++)
        for (int i = 0; i < 4; i++) m->wf[s][i] = i < 3 ? 1398101 : 0; /* 2^22 / 3 */
    for (int n = 0; n <= LIMIT; n++) {
        int den = 10 * n + 13;
        m->recip[n] = (655360 + den / 2) / den;
    }
    int pi = 0; /* stretch = the inverse of squash, by walking the table once */
    for (int xi = 0; xi < 2 * XHALF; xi++) {
        int v = (int)((SQ22[xi] + 32) >> 6);
        if (v > 65535) v = 65535;
        for (; pi <= v; pi++) m->str[pi] = (int16_t)(xi - XHALF);
    }
    for (; pi < 65536; pi++) m->str[pi] = XHALF - 1;
    return m;
}

/* ---- binary arithmetic coder: 32-bit carry-less range coder, probabilities of a 1 bit in 16 bits ---- */

static void put_byte(Coder *c, uint8_t b)
{
    if (c->bad) return;
    if (c->len == c->cap) {
        size_t cap = c->cap ? c->cap * 2 : 4096;
        uint8_t *nb = realloc(c->buf, cap);
        if (!nb) { c->bad = 1; return; }
        c->buf = nb;
        c->cap = cap;
    }
    c->buf[c->len++] = b;
}

static inline uint32_t next_byte(Coder *c)
{
    if (c->pos < c->cap) return c->buf[c->pos++];
    c->pad++;
    return 0;
}

static inline int code(Coder *c, int bit, uint32_t p16)
{
    uint32_t xmid = c->x1 + (uint32_t)(((uint64_t)(c->x2 - c->x1) * p16) >> 16);
    if (c->dec) bit = c->x <= xmid;
    if (bit) c->x2 = xmid;
    else c->x1 = xmid + 1;
    while (((c->x1 ^ c->x2) & 0xFF000000u) == 0) {
        if (c->dec) c->x = (c->x << 8) | next_byte(c);
        else put_byte(c, (uint8_t)(c->x2 >> 24));
        c->x1 <<= 8;
        c->x2 = (c->x2 << 8) | 255;
    }
    return bit;
}

static void flush(Coder *c) /* the fewest bytes that, padded with zeros, lie in [x1, x2] */
{
    for (int k = 1; k <= 4; k++) {
        uint64_t mask = k == 4 ? 0 : 0xFFFFFFFFu >> (8 * k);
        uint64_t v = ((uint64_t)c->x1 + mask) & ~mask;
        if (v <= c->x2) {
            for (int j = 0; j < k; j++) put_byte(c, (uint8_t)(v >> (24 - 8 * j)));
            return;
        }
    }
}

/* ---- the model ---- */

/* Codes (or decodes: c->dec) `len` pixel bytes. Encoding reads px; decoding writes it. 0 = done, -1 = out of memory. */
static int run(Coder *c, uint8_t *px, size_t len, size_t stride, int bpp, int residual, int tbits)
{
    Model *m = model_new(tbits);
    int8_t *res = calloc(len ? len : 1, 1);
    if (!m || !res) { free(res); model_free(m); return -1; }
    uint64_t t = 0;
    for (size_t i = 0; i < len; i++) {
        size_t x = i % stride, y = i / stride;
        int cc = (int)(x % (size_t)bpp);
        int left = x >= (size_t)bpp, up = y > 0, right = x + (size_t)bpp < stride;
        int N = up ? px[i - stride] : (left ? px[i - bpp] : 0);
        int W = left ? px[i - bpp] : N;
        int NW = up && left ? px[i - stride - bpp] : N;
        int NE = up && right ? px[i - stride + bpp] : N;
        int WW = x >= 2 * (size_t)bpp ? px[i - 2 * bpp] : W;
        int NN = y > 1 ? px[i - 2 * stride] : N;
        int P = cc ? px[i - 1] : 0;
        int Pw = cc && left ? px[i - 1 - bpp] : P;
        int Pn = cc && up ? px[i - 1 - stride] : P;
        int grad = clip(W + N - NW), grad2 = clip(W + NE - N);
        int pred = NW >= (W > N ? W : N) ? (W < N ? W : N) : NW <= (W < N ? W : N) ? (W > N ? W : N) : W + N - NW;
        int target = 0;
        if (!c->dec) target = residual ? (px[i] - pred) & 255 : px[i];
        int rW = left ? res[i - bpp] : 0, rN = up ? res[i - stride] : 0, rNE = up && right ? res[i - stride + bpp] : 0;
        int rNW = up && left ? res[i - stride - bpp] : 0, rP = cc ? res[i - 1] : 0;
        int rWW = x >= 2 * (size_t)bpp ? res[i - 2 * bpp] : 0, rNN = y > 1 ? res[i - 2 * stride] : 0;
        int activity = abs(W - NW) + abs(N - NW) + abs(NE - N);
        uint32_t base[NCTX];
#define CTX1(k, a) base[k] = hmix(hmix(k + 1u, (uint32_t)cc), (uint32_t)(a))
#define CTX2(k, a, b) base[k] = hmix(hmix(hmix(k + 1u, (uint32_t)cc), (uint32_t)(a)), (uint32_t)(b))
#define CTX4(k, a, b, d, e) base[k] = hmix(hmix(hmix(hmix(hmix(k + 1u, (uint32_t)cc), (uint32_t)(a)), (uint32_t)(b)), (uint32_t)(d)), (uint32_t)(e))
        if (!residual) {
            CTX1(0, 0);
            CTX1(1, W);
            CTX1(2, N);
            CTX2(3, W, N);
            CTX1(4, grad);
            CTX1(5, grad2);
            CTX2(6, N, NE);
            CTX2(7, W, NW);
            CTX2(8, W, WW);
            CTX2(9, N, NN);
            CTX1(10, cc ? clip(W + P - Pw) : 256 + grad);
            CTX4(11, W, N, NW, NE);
            CTX2(12, (P - Pw) & 255, (P - Pn) & 255);
            CTX2(13, (W + N) >> 3, NE >> 2);
            CTX2(14, NE, NN);
            CTX2(15, x, N);
        } else {
            CTX1(0, 0);
            CTX4(1, q(W - NW), q(N - NW), q(NE - N), 0);
            CTX1(2, rW);
            CTX1(3, rN);
            CTX2(4, rW, rN);
            CTX1(5, rP);
            CTX1(6, q(activity));
            CTX2(7, q(W - WW), q(N - NN));
            CTX2(8, rNE, rNW);
            CTX2(9, rP, q(W - NW));
            CTX2(10, W >> 3, N >> 3);
            CTX2(11, W, N);
            CTX2(12, rWW, rNN);
            CTX2(13, rP, rW);
            CTX1(14, pred >> 1);
            CTX4(15, W, N, NW, NE);
        }
        uint32_t key = hmix(hmix(hmix(hmix(hmix(hmix(99u, (uint32_t)cc), (uint32_t)W), (uint32_t)N), (uint32_t)NW), (uint32_t)NE), (uint32_t)NN);
        uint32_t found = m->seen[key >> 12];
        int expected = -1;
        if (found && (found >> 8) == (key & 0xFFFFFF)) expected = (int)(found & 255);
        if (expected >= 0 && residual) expected = (expected - pred) & 255;
        int bucket = activity == 0 ? 0 : activity <= 2 ? 1 : activity <= 6 ? 2 : activity <= 14 ? 3 : activity <= 30 ? 4
                   : activity <= 62 ? 5 : activity <= 126 ? 6 : 7;
        int node = 1, j = 1;
        Slot *bk[NCTX];
        for (int b = 7; b >= 0; b--, t++) {
            if (b == 7 || b == 3) { /* a new nibble: find (or start) one bucket per context */
                uint32_t nib = b == 7 ? 0 : (uint32_t)node;
                uint16_t chk[NCTX];
                for (int k = 0; k < NCTX; k++) {
                    uint32_t h = hmix(base[k], nib);
                    bk[k] = &m->t[k][(size_t)(h & m->bmask) * 16];
                    chk[k] = (uint16_t)(((h * 0x2545F491u) >> 16) | 1u); /* never 0: an empty bucket never matches */
                    PREFETCH(bk[k]);
                }
                for (int k = 0; k < NCTX; k++)
                    if (bk[k][0].p != chk[k]) {
                        bk[k][0].p = chk[k];
                        for (int s = 1; s < 16; s++) {
                            bk[k][s].p = 32768;
                            bk[k][s].n = 0;
                        }
                    }
                j = 1;
            }
            Slot *slot[NCTX];
            int32_t in[NIN];
            for (int k = 0; k < NCTX; k++) {
                Slot *s = &bk[k][j];
                slot[k] = s;
                in[k] = s->n ? m->str[s->p] : 0;
            }
            int es = 0;
            in[NCTX] = 0;
            if (expected >= 0 && (((expected | 256) >> (b + 1)) == node)) {
                int eb = (expected >> b) & 1;
                in[NCTX] = eb ? 2048 : -2048;
                es = 1 + eb;
            }
            in[NCTX + 1] = 512;
            int32_t *w[3] = {m->w1[node], m->w2[cc * 8 + bucket], m->w3[es * 256 + node]};
            int st[4];
            int32_t pr[3];
            for (int s = 0; s < 3; s++) {
                int64_t dot = 0;
                for (int k = 0; k < NIN; k++) dot += (int64_t)w[s][k] * in[k];
                int xs = clampx(sar64(dot + (1 << 21), 22));
                st[s] = xs;
                pr[s] = (int32_t)SQ22[xs + XHALF];
            }
            st[3] = 512;
            int32_t *wf = m->wf[cc & 7];
            int64_t fd = (int64_t)wf[0] * st[0] + (int64_t)wf[1] * st[1] + (int64_t)wf[2] * st[2] + (int64_t)wf[3] * st[3];
            int32_t p22 = (int32_t)SQ22[clampx(sar64(fd + (1 << 21), 22)) + XHALF];
            int32_t p16 = (p22 + 32) >> 6;
            if (p16 < 1) p16 = 1;
            if (p16 > 65535) p16 = 65535;
            int bit = code(c, (target >> b) & 1, (uint32_t)p16);

            int64_t rate = 1573 + (int64_t)(12582912u / (t + 1500)); /* 0.0015 + 12 / (t + 1500), Q20 */
            for (int s = 0; s < 3; s++) {
                int64_t e = (int64_t)((bit << 22) - pr[s]) * rate;
                for (int k = 0; k < NIN; k++) {
                    int64_t nw = (int64_t)w[s][k] + sar64(e * in[k] + ((int64_t)1 << 29), 30);
                    w[s][k] = (int32_t)(nw < -WMAX ? -WMAX : nw > WMAX ? WMAX : nw);
                }
            }
            int64_t ef = (int64_t)((bit << 22) - p22) * rate;
            for (int k = 0; k < 4; k++) {
                int64_t nw = (int64_t)wf[k] + sar64(ef * st[k] + ((int64_t)1 << 30), 31);
                wf[k] = (int32_t)(nw < -WMAX ? -WMAX : nw > WMAX ? WMAX : nw);
            }
            for (int k = 0; k < NCTX; k++) {
                Slot *s = slot[k];
                int64_t d = (int64_t)((bit << 16) - (int)s->p) * m->recip[s->n];
                int v = (int)s->p + (int)(d >= 0 ? d >> 16 : -((-d) >> 16));
                s->p = (uint16_t)(v < 32 ? 32 : v > 65503 ? 65503 : v);
                if (s->n < LIMIT) s->n++;
            }
            node = (node << 1) | bit;
            j = (j << 1) | bit;
        }
        if (c->dec) px[i] = (uint8_t)(residual ? ((node & 255) + pred) & 255 : node & 255);
        m->seen[key >> 12] = ((key & 0xFFFFFF) << 8) | px[i];
        int r = (px[i] - pred) & 255;
        res[i] = (int8_t)(r > 127 ? r - 256 : r);
        if (c->bad || (c->dec && c->pad > 3)) break; /* a valid stream never reads more than 3 bytes past its end */
    }
    free(res);
    model_free(m);
    return 0;
}

static int valid(size_t stride, int bpp, int tbits) { return stride && bpp >= 1 && bpp <= 8 && tbits >= 10 && tbits <= 24; }

OMI_API int64_t omi_encode(const uint8_t *px, size_t len, size_t stride, int bpp, int residual, int tbits, uint8_t **out)
{
    *out = NULL;
    if (!valid(stride, bpp, tbits)) return -1;
    if (!len) return 0;
    Coder c;
    memset(&c, 0, sizeof c);
    c.x2 = 0xFFFFFFFFu;
    if (run(&c, (uint8_t *)px, len, stride, bpp, residual, tbits)) { free(c.buf); return -1; }
    flush(&c);
    if (c.bad) { free(c.buf); return -1; }
    *out = c.buf;
    return (int64_t)c.len;
}

OMI_API int omi_decode(const uint8_t *in, size_t inlen, uint8_t *px, size_t len, size_t stride, int bpp, int residual, int tbits)
{
    if (!valid(stride, bpp, tbits)) return -1;
    if (!len) return inlen ? -1 : 0;
    Coder c;
    memset(&c, 0, sizeof c);
    c.dec = 1;
    c.x2 = 0xFFFFFFFFu;
    c.buf = (uint8_t *)in; /* read only while decoding */
    c.cap = inlen;
    for (int k = 0; k < 4; k++) c.x = (c.x << 8) | next_byte(&c);
    if (run(&c, px, len, stride, bpp, residual, tbits)) return -1;
    /* a valid stream is read to its last byte and needs at most 3 bytes of zero padding at the end */
    return c.pos == inlen && c.pad <= 3 ? 0 : -1;
}

OMI_API void omi_free(void *p) { free(p); }

/* PNG rows (one filter byte + rowbytes each) to pixels and the filter bytes. 0 = done, -1 = not valid filtering. */
OMI_API int omi_unfilter(const uint8_t *data, size_t rows, size_t rowbytes, int bpp, uint8_t *pixels, uint8_t *types)
{
    for (size_t r = 0; r < rows; r++) {
        const uint8_t *in = data + r * (rowbytes + 1);
        uint8_t *out = pixels + r * rowbytes;
        const uint8_t *up = r ? out - rowbytes : NULL;
        int type = *in++;
        if (type > 4) return -1;
        types[r] = (uint8_t)type;
        for (size_t x = 0; x < rowbytes; x++) {
            int a = x >= (size_t)bpp ? out[x - bpp] : 0;
            int b = up ? up[x] : 0;
            int d = up && x >= (size_t)bpp ? up[x - bpp] : 0;
            int guess = 0;
            if (type == 1) guess = a;
            else if (type == 2) guess = b;
            else if (type == 3) guess = (a + b) >> 1;
            else if (type == 4) {
                int p = a + b - d, pa = abs(p - a), pb = abs(p - b), pc = abs(p - d);
                guess = pa <= pb && pa <= pc ? a : pb <= pc ? b : d;
            }
            out[x] = (uint8_t)(in[x] + guess);
        }
    }
    return 0;
}

/* The exact inverse of omi_unfilter: pixels + one filter type per row -> the filtered rows of the PNG (one filter byte +
 * rowbytes each). 0 = done, -1 = a filter type above 4. */
OMI_API int omi_filter(const uint8_t *pixels, const uint8_t *types, size_t rows, size_t rowbytes, int bpp, uint8_t *data)
{
    for (size_t r = 0; r < rows; r++) {
        const uint8_t *cur = pixels + r * rowbytes;
        const uint8_t *up = r ? cur - rowbytes : NULL;
        uint8_t *out = data + r * (rowbytes + 1);
        int type = types[r];
        if (type > 4) return -1;
        *out++ = (uint8_t)type;
        for (size_t x = 0; x < rowbytes; x++) {
            int a = x >= (size_t)bpp ? cur[x - bpp] : 0;
            int b = up ? up[x] : 0;
            int d = up && x >= (size_t)bpp ? up[x - bpp] : 0;
            int guess = 0;
            if (type == 1) guess = a;
            else if (type == 2) guess = b;
            else if (type == 3) guess = (a + b) >> 1;
            else if (type == 4) {
                int p = a + b - d, pa = abs(p - a), pb = abs(p - b), pc = abs(p - d);
                guess = pa <= pb && pa <= pc ? a : pb <= pc ? b : d;
            }
            out[x] = (uint8_t)(cur[x] - guess);
        }
    }
    return 0;
}

OMI_API int omi_version(void) { return OMI_VERSION; }
