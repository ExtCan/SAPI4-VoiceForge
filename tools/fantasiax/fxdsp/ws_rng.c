/* ws_rng.c - numpy's default_rng in C (see ws_rng.h). The algorithms are numpy's (bit_generator.pyx SeedSequence,
 * pcg64.h, distributions.c random_standard_normal, _bounded_integers / distributions.c Lemire bounded
 * integers); numpy is Copyright (c) 2005-2025 NumPy Developers, BSD-3-Clause; PCG64 is by Melissa O'Neill,
 * Apache-2.0 / MIT. */
#include <math.h>
#include "ws_rng.h"
#include "ws_ziggurat.h"

#define WS_ZIG_R 3.6541528853610087963519472518
#define WS_ZIG_INV_R 0.27366123732975827203338247596

/* ---- 128-bit arithmetic on two 64-bit halves */
static ws_u128 mul64(uint64_t a, uint64_t b) {
    uint64_t a0 = (uint32_t)a, a1 = a >> 32, b0 = (uint32_t)b, b1 = b >> 32;
    uint64_t p00 = a0 * b0, p01 = a0 * b1, p10 = a1 * b0, p11 = a1 * b1;
    uint64_t mid = (p00 >> 32) + (uint32_t)p01 + (uint32_t)p10;
    ws_u128 r;
    r.lo = (mid << 32) | (uint32_t)p00;
    r.hi = p11 + (p01 >> 32) + (p10 >> 32) + (mid >> 32);
    return r;
}
static ws_u128 mul128(ws_u128 a, ws_u128 b) {          /* mod 2^128 */
    ws_u128 r = mul64(a.lo, b.lo);
    r.hi += a.lo * b.hi + a.hi * b.lo;
    return r;
}
static ws_u128 add128(ws_u128 a, ws_u128 b) {
    ws_u128 r;
    r.lo = a.lo + b.lo;
    r.hi = a.hi + b.hi + (r.lo < a.lo);
    return r;
}

static const ws_u128 PCG_MULT = { 0x2360ED051FC65DA4ULL, 0x4385DF649FCCF645ULL };

static void step(ws_rng *r) { r->state = add128(mul128(r->state, PCG_MULT), r->inc); }

/* ---- SeedSequence(seed).generate_state(4, uint64) */
static uint32_t hashmix(uint32_t v, uint32_t *hc) {
    v ^= *hc;
    *hc *= 0x931e8875u;
    v *= *hc;
    v ^= v >> 16;
    return v;
}
static uint32_t mix(uint32_t x, uint32_t y) {
    uint32_t r = 0xca01f9ddu * x - 0x4973f715u * y;
    r ^= r >> 16;
    return r;
}

void ws_rng_seed(ws_rng *r, uint64_t seed) {
    uint32_t ent[2], pool[4], words[8], hc = 0x43b0d7e5u, hb = 0x8b51f9ddu;
    int ne = 0, i, s, d;
    uint64_t st[4];
    ws_u128 initstate, initseq;
    do { ent[ne++] = (uint32_t)seed; seed >>= 32; } while (seed && ne < 2);
    for (i = 0; i < 4; i++) pool[i] = hashmix(i < ne ? ent[i] : 0u, &hc);
    for (s = 0; s < 4; s++)
        for (d = 0; d < 4; d++)
            if (s != d) pool[d] = mix(pool[d], hashmix(pool[s], &hc));
    for (i = 0; i < 8; i++) {
        uint32_t v = pool[i % 4] ^ hb;
        hb *= 0x58f38dedu;
        v *= hb;
        v ^= v >> 16;
        words[i] = v;
    }
    for (i = 0; i < 4; i++) st[i] = (uint64_t)words[2 * i] | ((uint64_t)words[2 * i + 1] << 32);
    initstate.hi = st[0]; initstate.lo = st[1];
    initseq.hi = st[2]; initseq.lo = st[3];
    r->inc.hi = (initseq.hi << 1) | (initseq.lo >> 63);
    r->inc.lo = (initseq.lo << 1) | 1u;
    r->state.hi = r->state.lo = 0;
    step(r);
    r->state = add128(r->state, initstate);
    step(r);
    r->has32 = 0;
    r->u32 = 0;
}

uint64_t ws_rng_next64(ws_rng *r) {
    uint64_t x;
    unsigned rot;
    step(r);
    x = r->state.hi ^ r->state.lo;
    rot = (unsigned)(r->state.hi >> 58);
    return (x >> rot) | (x << ((64u - rot) & 63u));
}

uint32_t ws_rng_next32(ws_rng *r) {
    uint64_t v;
    if (r->has32) {
        r->has32 = 0;
        return r->u32;
    }
    v = ws_rng_next64(r);
    r->has32 = 1;
    r->u32 = (uint32_t)(v >> 32);
    return (uint32_t)v;
}

double ws_rng_double(ws_rng *r) { return (double)(ws_rng_next64(r) >> 11) * (1.0 / 9007199254740992.0); }

double ws_rng_normal(ws_rng *r) {
    for (;;) {
        uint64_t x64 = ws_rng_next64(r), rabs;
        int idx = (int)(x64 & 0xff), sign;
        double x;
        x64 >>= 8;
        sign = (int)(x64 & 1);
        rabs = (x64 >> 1) & 0x000fffffffffffffULL;
        x = (double)rabs * ws_wi_double[idx];
        if (sign) x = -x;
        if (rabs < ws_ki_double[idx]) return x;
        if (idx == 0) {
            for (;;) {
                double xx = -WS_ZIG_INV_R * log1p(-ws_rng_double(r));
                double yy = -log1p(-ws_rng_double(r));
                if (yy + yy > xx * xx)
                    return ((rabs >> 8) & 1) ? -(WS_ZIG_R + xx) : WS_ZIG_R + xx;
            }
        } else if ((ws_fi_double[idx - 1] - ws_fi_double[idx]) * ws_rng_double(r) + ws_fi_double[idx] <
                   exp(-0.5 * x * x)) {
            return x;
        }
    }
}

double ws_rng_uniform(ws_rng *r, double lo, double hi) { return lo + (hi - lo) * ws_rng_double(r); }

int64_t ws_rng_integers(ws_rng *r, int64_t lo, int64_t hi) {
    uint32_t rng, excl, left;
    uint64_t m;
    if (hi - lo <= 1) return lo;
    rng = (uint32_t)(hi - 1 - lo);
    if (rng == 0xFFFFFFFFu) return lo + ws_rng_next32(r);
    excl = rng + 1;
    m = (uint64_t)ws_rng_next32(r) * excl;
    left = (uint32_t)m;
    if (left < excl) {
        uint32_t thr = (0xFFFFFFFFu - rng) % excl;
        while (left < thr) {
            m = (uint64_t)ws_rng_next32(r) * excl;
            left = (uint32_t)m;
        }
    }
    return lo + (int64_t)(m >> 32);
}
