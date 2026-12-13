/* ws_rng.h - numpy's default_rng in C: SeedSequence + PCG64, and the draws the Wave Synth makes (standard_normal,
 * uniform, integers). Bit for bit the same numbers as numpy 2.x, so the C Wave Synth makes the same noise as
 * voiceforge.wavesynth (tests/test_wavesynth_native.py checks it). Portable C: no 128-bit integer type needed. */
#ifndef WS_RNG_H
#define WS_RNG_H
#include <stdint.h>

typedef struct { uint64_t hi, lo; } ws_u128;

typedef struct {
    ws_u128 state, inc;
    int has32;                  /* half of the last 64-bit draw kept for the next 32-bit draw (as numpy) */
    uint32_t u32;
} ws_rng;

/* numpy.random.default_rng(seed) */
void ws_rng_seed(ws_rng *r, uint64_t seed);
uint64_t ws_rng_next64(ws_rng *r);
uint32_t ws_rng_next32(ws_rng *r);
/* [0, 1) with 53 bits */
double ws_rng_double(ws_rng *r);
/* Generator.standard_normal() */
double ws_rng_normal(ws_rng *r);
/* Generator.uniform(lo, hi) */
double ws_rng_uniform(ws_rng *r, double lo, double hi);
/* Generator.integers(lo, hi): lo <= x < hi, for hi - lo <= 2^32 */
int64_t ws_rng_integers(ws_rng *r, int64_t lo, int64_t hi);

#endif
