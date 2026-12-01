/* fx_internal.h - shared internals of the fxdsp library (not part of the public API).
 *
 * Every algorithm here mirrors the numpy reference in voiceforge/fx; comments name the Python
 * function it reproduces. Floating-point expressions keep the reference's operation order so
 * both implementations round alike (build with /fp:precise, never /fp:fast).
 */
#ifndef FX_INTERNAL_H
#define FX_INTERNAL_H

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fxdsp.h"
#include "fx_params.h"

#define FX_TWO_PI 6.283185307179586   /* 2.0 * math.pi */
#define FX_PI     3.141592653589793   /* math.pi */

typedef long long i64;
typedef unsigned long long u64;

/* ---------------------------------------------------------------- utilities (fx_core.c) */
void fx_set_error(const char *fmt, ...);
i64 fx_iround(double x);                          /* floor(x + 0.5) (pitch.iround) */
void *fx_calloc(size_t n, size_t sz);              /* calloc that never returns NULL silently */
int fx_pow2_at_least(i64 n);

/* growable double buffer */
typedef struct { double *v; int n, cap; } fx_buf;
void fx_buf_reserve(fx_buf *b, int cap);
void fx_buf_push(fx_buf *b, double v);
void fx_buf_free(fx_buf *b);

/* ring of doubles indexed by absolute sample position */
typedef struct { double *v; i64 mask; } fx_ring;
void fx_ring_init(fx_ring *r, i64 min_cap);
void fx_ring_free(fx_ring *r);
#define FX_RING(r, i) ((r).v[(i64)(i) & (r).mask])

/* ---------------------------------------------------------------- random (rng.py) */
u64 fx_rng_u64(u64 seed, u64 stream, u64 idx);
double fx_uniform(u64 seed, u64 stream, u64 idx);
double fx_gauss(u64 seed, u64 stream, u64 idx);
u64 fx_stream(int eff, int purpose, int voice);

/* ---------------------------------------------------------------- JSON */
enum { FJ_NULL, FJ_BOOL, FJ_NUM, FJ_STR, FJ_ARR, FJ_OBJ };
typedef struct fx_json {
    int type;
    double num;                 /* FJ_NUM, FJ_BOOL (0/1) */
    char *str;                  /* FJ_STR (UTF-8) */
    int n;                      /* FJ_ARR / FJ_OBJ item count */
    struct fx_json *items;
    char **keys;                /* FJ_OBJ */
} fx_json;
int fx_json_parse(const char *s, fx_json *out, char *err, int errsz);
void fx_json_free(fx_json *j);
const fx_json *fx_json_get(const fx_json *obj, const char *key);

/* ---------------------------------------------------------------- FFT */
void fx_fft(double *re, double *im, int n, int inverse);   /* in place, radix 2, unnormalised */

/* ---------------------------------------------------------------- biquads (stages.biquad) */
enum { BQ_LP = 1, BQ_HP, BQ_BP, BQ_PEAK, BQ_LSHELF, BQ_HSHELF };
typedef struct { double b0, b1, b2, a1, a2, z1, z2; } fx_bq;
void fx_bq_design(fx_bq *q, int kind, double f, double Q, double gain_db, int sr);
static inline double fx_bq_run(fx_bq *q, double x) {
    double y = q->b0 * x + q->z1;
    q->z1 = q->b1 * x - q->a1 * y + q->z2;
    q->z2 = q->b2 * x - q->a2 * y;
    return y;
}

/* ---------------------------------------------------------------- events + triggers (events.py) */
typedef struct { i64 pos; int type; int vowel; } fx_event;
typedef struct { fx_event *v; int n, cap; } fx_events;
void fx_events_add(fx_events *e, int type, i64 pos, const char *utf8);
void fx_events_clear(fx_events *e);
int fx_is_vowel(const char *utf8);

enum { MATCH_WORD = 1, MATCH_SYLLABLE = 2, MATCH_AUTO = 3 };
typedef struct {
    const fx_events *ev;
    int match;
    double interval, jitter, min_gap;
    u64 seed, stream;
    int ev_i, seen_any, seen_syl;
    double next_clock;
    i64 clock_k, count;
    double last_time;
    i64 last_index;
} fx_sched;
void fx_sched_init(fx_sched *s, const fx_events *ev, int match, double interval, double jitter, u64 seed,
                   u64 stream, double min_gap, double clock_start);
/* TriggerCursor.advance: returns 1 and the newest trigger (time, index) when any fired so far */
int fx_sched_advance(fx_sched *s, double t, double *time, i64 *index);

/* ---------------------------------------------------------------- stages */
typedef struct fx_ctx { int sr; u64 seed; const fx_events *ev; } fx_ctx;

typedef struct fx_stage fx_stage;
struct fx_stage {
    const char *name;
    int latency;
    i64 n_in, n_out;
    int fault;
    void (*push)(fx_stage *st, const double *in, int n, fx_buf *out);
    void (*destroy)(fx_stage *st);
};

/* fx_stages.c */
fx_stage *fx_stage_biquad(const fx_bq *secs, int n, double gain);
typedef struct { double amp, f, ph; } fx_sine;
fx_stage *fx_stage_moddelay(int ntaps, const double *base, const double *wet, const int *ncomp,
                            const fx_sine *comps, double dry, const fx_ctx *cx);
enum { AM_TREMOLO = 1, AM_HYST, AM_CRY, AM_GURGLE };
fx_stage *fx_stage_ampmod(int mode, double p1, double p2, int eff, const fx_ctx *cx);
enum { SH_DRIVE = 1, SH_CRUSH, SH_RING };
fx_stage *fx_stage_shape(int mode, double p1, double p2, double p3, const fx_ctx *cx);
fx_stage *fx_stage_echo(double delay_ms, double fb, double damp, double mix, const fx_ctx *cx);
fx_stage *fx_stage_reverb(double room, double damping, double mix, double predelay_ms, const fx_ctx *cx);
fx_stage *fx_stage_dynamics(double thr, double ratio, double att_ms, double rel_ms, double makeup, const fx_ctx *cx);
enum { NS_NONE = 0, NS_HYST, NS_CRY };
fx_stage *fx_stage_noise(int eff, const fx_bq *secs, int nsec, double a, double b, double c, double d, int sched,
                         double s1, double s2, double crackle_p, double crackle_amp, const fx_ctx *cx);
fx_stage *fx_stage_whisper(int eff, double amount, double lowcut, double smooth, const fx_ctx *cx);
fx_stage *fx_stage_bubbles(int eff, double amount, const fx_ctx *cx);
int fx_follower_hop(int sr);

/* fx_pitch.c */
enum { MOD_SHIFT = 1, MOD_VIBRATO, MOD_AUTOTUNE, MOD_MONOTONE, MOD_SING, MOD_BOING, MOD_DERANGED, MOD_HYST, MOD_CRY };
typedef struct fx_modspec {
    int type;
    int eff;
    double p[12];
    const double *notes;        /* MOD_SING: n x 3 (midi, start, length), owned by the stage */
    int nnotes;
    double bpm;
} fx_modspec;
typedef struct { double jitter, shimmer, creak; int eff; int on; } fx_raspspec;
typedef struct {
    fx_modspec mods[16];
    int nmods;
    double vcents[3], vgain[3];
    int nvoices;
    int harmony;
    double phi;
    fx_raspspec rasp;
    char label[96];
} fx_psolaspec;
fx_stage *fx_stage_psola(const fx_psolaspec *ps, const fx_ctx *cx);
int fx_psola_latency(int sr, double phi);
double fx_hyst_burst(u64 seed, int eff, i64 k, double intensity, int sr);
int fx_cry_sob(u64 seed, int eff, i64 k, double intensity);
void fx_hyst_sched(fx_sched *s, const fx_events *ev, int sr, u64 seed, int eff);
void fx_cry_sched(fx_sched *s, const fx_events *ev, int sr, u64 seed, int eff, double sob_rate);
double fx_cubic_ring(const fx_ring *r, double pos);

#endif
