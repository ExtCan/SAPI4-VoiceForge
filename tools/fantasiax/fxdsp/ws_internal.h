/* ws_internal.h - shared internals of the Wave Synth in C (wsdsp.h; not part of the public API).
 *
 * Every function mirrors the numpy reference in voiceforge/wavesynth, and its comment names the Python
 * function. Floating-point expressions keep the reference's operation order, so both round alike
 * (build with /fp:precise, never /fp:fast). Randomness comes from ws_rng (numpy's default_rng, bit for
 * bit), drawn in the reference's order.
 */
#ifndef WS_INTERNAL_H
#define WS_INTERNAL_H

#include <setjmp.h>
#include "fx_internal.h"
#include "wsdsp.h"
#include "ws_rng.h"

#define WS_PI     3.141592653589793      /* np.pi */
#define WS_TWO_PI 6.283185307179586      /* 2 * np.pi */
#define WS_MAX_NOTES 16
#define WS_MAX_PHONE_NAME 16

/* ---------------------------------------------------------------- memory (ws_np.c)
 * Every array of one render comes from an arena. When memory runs out, ws_alloc jumps back to the
 * setjmp in the API function, which frees the arena and fails cleanly (inside MS Agent nothing may
 * abort the program). */
typedef struct {
    void **p;
    int n, cap;
    jmp_buf jb;
} ws_arena;
void *ws_alloc(ws_arena *m, size_t count, size_t size);   /* zeroed */
double *ws_arr(ws_arena *m, i64 n);                        /* n zeros */
double *ws_dup(ws_arena *m, const double *a, i64 n);
void ws_release(ws_arena *m, void *p);                     /* free one array early (peak memory) */
void ws_arena_free(ws_arena *m);

/* ---------------------------------------------------------------- numpy (ws_np.c) */
double ws_psum(const double *a, i64 n);                    /* np.sum: numpy's pairwise summation */
double ws_mean_sq(const double *a, i64 n);                 /* np.mean(a ** 2) */
double ws_rms(const double *a, i64 n);                     /* float(np.sqrt(np.mean(a ** 2))) */
double ws_median(ws_arena *m, const double *a, i64 n);     /* np.median */
double ws_max_abs(const double *a, i64 n);                 /* np.max(np.abs(a)) */
double ws_rint(double x);                                  /* np.round / round(): half to even */
double ws_mod1(double x);                                  /* x % 1.0 (Python's sign convention) */
double ws_clip(double x, double lo, double hi);            /* np.clip */
/* np.interp(x, xp, fp, left, right), numpy's search with a guess included */
void ws_interp(const double *x, i64 nx, const double *xp, const double *fp, i64 nxp, double left, double right,
               double *out);
double ws_interp1(double x, const double *xp, const double *fp, i64 nxp, double left, double right, i64 *guess);

/* ---------------------------------------------------------------- settings (ws_api.c) */
enum { WS_FILTERS = 0, WS_OSCILLATORS = 1, WS_VOCODER = 2 };
enum { WS_SRC_GLOTTAL, WS_SRC_IMPULSE, WS_SRC_SAW, WS_SRC_SQUARE, WS_SRC_PULSE, WS_SRC_TRIANGLE, WS_SRC_SINE,
       WS_SRC_NONE };
enum { WS_NZ_WHITE, WS_NZ_LFSR, WS_NZ_LFSR_SHORT };
enum { WS_WAVE_SQUARE, WS_WAVE_PULSE, WS_WAVE_TRIANGLE, WS_WAVE_SINE };
enum { WS_LFO_PITCH, WS_LFO_VOLUME, WS_LFO_FORMANTS, WS_LFO_FILTER, WS_LFO_DUTY, WS_LFO_OTHER };
enum { WS_SH_SINE, WS_SH_TRIANGLE, WS_SH_SQUARE, WS_SH_SAW, WS_SH_RANDOM, WS_SH_SMOOTH };
enum { WS_FLT_LOWPASS, WS_FLT_HIGHPASS, WS_FLT_BANDPASS, WS_FLT_NOTCH };

typedef struct {
    int on;                        /* the dict is there and its depth is not 0 */
    int target, shape;
    double rate, depth, phase;
} ws_lfo;

/* the engine settings (voiceforge.wavesynth.voice.to_engine), with the engine's own defaults for what is
 * missing (voice.get(key, default) in engine.py) */
typedef struct {
    int mode, rate, bits;
    double pitch, intonation, formant_scale, speed, breath, hiss;
    int formants, source;
    double duty;
    int noise, wave;
    double frame_hz;
    double formant_amps[3];
    int short_noise;
    double chord[WS_MAX_NOTES];
    int nchord, bands;
    double jitter;                 /* 0 = off */
    int semitones;                 /* -1: not given (each caller's default) */
    double glide_time;             /* 0 = off */
    double vibrato, vibrato_rate;  /* vibrato 0 = off */
    int has_vibrato_delay;
    double vibrato_delay;
    int arp_on;
    double arp_notes[WS_MAX_NOTES];
    int narp;
    double arp_rate;
    double shaky, creak, growl;    /* 0 = off */
    int trem_on;
    double trem_depth, trem_rate;
    ws_lfo lfo[2];                 /* 'lfo', 'lfo2' */
    int filt_on, filt_mode;
    double cutoff, resonance;
    double ring, ring_depth;       /* ring 0 = off */
    double comb, comb_fb;          /* comb 0 = off */
    int chorus_on;
    double chorus_mix, chorus_depth;
    int flanger_on;
    double fl_rate, fl_fb, fl_mix;
    int echo_on;
    double echo_delay, echo_fb, echo_mix;
    int glitch_on;
    double glitch_amount;
    double voicing, voice_gain;
    double bandwidths[5];
    double decay_bw[3];
    double carrier_noise, noise_level, preemph, band_lo, band_hi, q;
    int passes;
    double env_hi, env_lo, pass_hiss;
} ws_settings;

int ws_parse_settings(const char *json, ws_settings *s);   /* 1 = ok, else fx_set_error */

/* ---------------------------------------------------------------- the line (ws_score.c) */
typedef struct {
    int rate;
    int nph;
    char (*names)[WS_MAX_PHONE_NAME + 1];   /* "" = a pause */
    i64 *start, *end;
    double *amp;
    i64 nf0;
    double *f0_t, *f0_hz;
} ws_line;

/* Timeline.from_render + PhoneLine.from_timeline for segment records (wsdsp.h); 1 = ok */
int ws_line_from_segments(ws_arena *m, const unsigned char *recs, const int *nout, int count, int rate,
                          ws_line *out);

/* ---------------------------------------------------------------- the score (ws_score.c) */
typedef struct {
    i64 n;
    int fs;
    double *F[3], *BW[3], *AV, *AH, *AF, *NC, *NB, *f0;
    int nph;
    i64 *sa, *sb;                  /* the phones' spans at fs */
    char *kind;                    /* each phone's kind ('Q' = pause or silence) */
} ws_score;

void ws_score_line(ws_arena *m, const ws_line *line, int fs, double speed, ws_score *sc);   /* score.score */
void ws_box(ws_arena *m, double *x, i64 n, i64 w);                                            /* dsp.box, in place */

/* ---------------------------------------------------------------- the synthesizer (ws_engine.c) */
/* render_settings: 16-bit samples at s->rate; *n_out gets the count */
int16_t *ws_render_pcm(ws_arena *m, const ws_line *line, const ws_settings *s, unsigned seed, i64 *n_out);
/* voiceforge.wavio.resample of 16-bit samples, rounded back to 16 bits (half to even) and clipped */
int16_t *ws_resample(ws_arena *m, const int16_t *x, i64 n, int rate_in, int rate_out, i64 *n_out);

#endif
