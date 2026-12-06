/* fx_emo.h - the emotion styles (voiceforge/fx/emotion), internals of the whole-utterance engine.
 *
 * Laughter and the new styles of Hysterical, Crying and Deranged perform a whole line: they read
 * its pitch, pauses and syllable nuclei, insert laughs, sobs and breaths made from the voice's own
 * vowels (the kit), stretch and hold the speech and resynthesise it on new melody curves. The
 * output is longer than the input; a position map (emo_posmap) moves events and bookmarks.
 *
 * Every function mirrors its Python twin (named in the comments) with the same operation order.
 * Decisions (thresholds, indices, grain positions) come from exact IEEE operations in the same
 * order, from the CRT's own pow/exp/log/sin (Python's math module calls the same functions) and
 * from the counter RNG; signal values may differ in the last bits (FFT, IIR vs. FFT filters).
 */
#ifndef FX_EMO_H
#define FX_EMO_H

#include "fx_internal.h"

#define EMO_CR 1000                     /* control rate of the curves (points per second) */

/* ---------------------------------------------------------------- vectors */
typedef struct { double *v; i64 n; } dvec;
dvec dv_zeros(i64 n);
dvec dv_from(const double *p, i64 n);
dvec dv_concat(const dvec *parts, int k);   /* np.concatenate */
void dv_free(dvec *a);
void *emo_grow(void *p, int *cap, int need, size_t sz);
#define EMO_PUSH(arr, n, cap, val) do { (arr) = emo_grow((arr), &(cap), (n) + 1, sizeof(*(arr))); (arr)[(n)++] = (val); } while (0)

/* ---------------------------------------------------------------- random (core.Rand) */
typedef struct { u64 seed, strm, i; } emo_rand;
void er_init(emo_rand *r, u64 seed, int eff, int sub);
double er_uniform(emo_rand *r);
double er_normal(emo_rand *r);
void er_uniforms(emo_rand *r, double *out, i64 n);
void er_normals(emo_rand *r, double *out, i64 n);
u64 er_sub_seed(emo_rand *r);

/* ---------------------------------------------------------------- exact helpers (core.py) */
double emo_lin01(i64 i, i64 m);             /* lin01(m)[i] */
double emo_smoothstep(double u);
double emo_median(const double *v, i64 n);
double emo_percentile(const double *v, i64 n, double q);
double emo_interp_pts(double u, const double *xs, const double *ys, int n);
double emo_seqsum(const double *v, i64 n);
dvec emo_to_rate(const double *curve, i64 nc, i64 n, int sr);
int emo_frame_hop(int sr);
dvec emo_frame_energy(const double *x, i64 n, int sr);
dvec emo_box(const double *v, i64 n, int nb);
dvec emo_smooth_noise(i64 n, double fs, double rate_hz, emo_rand *rnd);
dvec emo_spectral_env(const double *seg, i64 n, int sr, int nfft);
dvec emo_shaped_noise(i64 n, int sr, const double *mag, emo_rand *rnd, int nfft);
typedef struct { double fc, bw, g; } emo_peak;
dvec emo_band_mag(int sr, int nfft, const emo_peak *pk, int npk, double floor, double hp, double lp);
void emo_tilt(double *mag, int sr, int nfft, double db_per_oct, double f0);
typedef struct { int kind; double f, q, g; } emo_bqsec;
dvec emo_bq(const double *x, i64 n, int sr, const emo_bqsec *s, int ns);
void emo_soft_limit(double *y, i64 n, double ceiling);
double emo_active_rms(const double *y, i64 n, int sr);
dvec emo_whisper(const double *y, i64 n, int sr, u64 seed, int eff, double lowcut, double smooth);
dvec emo_pre_emphasis(const double *w, i64 n, double a);
dvec emo_shout(const double *y, i64 n, int sr, double drive_db);
void emo_finish(double *y, i64 n, int sr, double ref_rms);
double emo_rfftfreq(int k, int nfft, int sr);

/* ---------------------------------------------------------------- PSOLA (emotion/psola.py) */
typedef struct { double jitter, shimmer, creak; int eff; } emo_rasp;
typedef struct { double t, f_in, f_eff, f; } emo_glog;
typedef struct { emo_glog *v; int n, cap; } emo_glogs;
typedef struct { const double *to, *ti; int n; } emo_tmap;
double emo_tmap_at(const emo_tmap *m, double s);
typedef double (*emo_fn)(const void *ctx, double t, double f);
double emo_intonation(double f, double fref, double exag);
dvec emo_psola(const double *x, i64 N, int sr, const emo_tmap *tm, i64 M, emo_fn fn, const void *fctx, double phi,
               const emo_rasp *rasp, u64 seed, double floor, emo_glogs *log);
dvec emo_pitch_track(const double *x, i64 n, int sr);      /* pitch.pitch_track: f0 (Hz, 0 = unvoiced) per 5 ms */

/* ---------------------------------------------------------------- line (emotion/line.py) */
typedef struct { double a, p, b, lv; } emo_nuc;
typedef struct { double a, b; } emo_ab;
typedef struct {
    int sr, pad, h, ok;
    i64 n_in, nx;
    double pad_s, end_s;
    double *x;                  /* the padded line */
    const char *text;           /* NULL: no text (Python None) */
    double *f0; i64 nf0;
    double fref, p5, top;
    double *edb; i64 ne;
    emo_ab *pauses; int npause;
    emo_ab *spans; int nspan;
    emo_nuc *nuc; int nnuc;
} emo_line;
void emo_line_init(emo_line *L, const double *x, i64 n, int sr, const char *text);
void emo_line_free(emo_line *L);
int emo_nuclei_in(const emo_line *L, int k, emo_nuc *out);
double emo_cut_point(const emo_line *L, double a, double b);
int emo_punctuation_shares(const char *utf8, double *out, int max);

/* ---------------------------------------------------------------- kit (emotion/kit.py) */
typedef struct { char syl[5]; int pitch; double f0; int16_t *v; i64 n; } emo_kentry;
typedef struct emo_kit { int sr, n, cap; emo_kentry *e; } emo_kit;
emo_kit *emo_kit_new(int sr);
emo_kit *emo_kit_load(const char *path, char *err, int errsz);
void emo_kit_free(emo_kit *k);
void emo_kit_add(emo_kit *k, const char *syl, int pitch, const double *v, i64 n, double f0);
dvec emo_kit_vowel(const emo_kit *k, const char *syl, int pitch, double *f0);
dvec emo_kit_best(const emo_kit *k, const char *syl, double target_f0, double *f0);
emo_kit *emo_kit_from_line(const emo_line *L);

/* ---------------------------------------------------------------- position map (emotion.PosMap) */
typedef struct { double a, b, oa, ob; } emo_seg4;
typedef struct { emo_seg4 *s; int n, cap; i64 n_in, n_out; } emo_posmap;
void emo_map_identity(emo_posmap *m, i64 n);
void emo_map_free(emo_posmap *m);
double emo_map_at(const emo_posmap *m, double p);
double emo_map_right(const emo_posmap *m, double p);
i64 emo_map_pos(const emo_posmap *m, i64 p);
void emo_map_then(emo_posmap *m, const emo_posmap *other);    /* m = m.then(other) */

/* ---------------------------------------------------------------- perform (emotion.perform) */
enum { EMO_LAUGHTER, EMO_HYSTERICAL, EMO_CRYING, EMO_DERANGED };
int emo_effect_id(const char *name);                /* -1: not an emotion effect */
/* style 0..2 (the new styles; 3 = classic is not an utterance style). *y is malloc'd (m samples). */
i64 emo_perform(const double *x, i64 n, int sr, int effect, int style, double intensity, const char *text,
                const emo_kit *kit, u64 seed, int eff, double **y, emo_posmap *map);

#endif
