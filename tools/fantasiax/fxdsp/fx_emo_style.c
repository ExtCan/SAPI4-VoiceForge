/* fx_emo_style.c - the emotion styles: inserted sounds (emotion/synth.py), the output timeline and
 * its rendering (emotion/plan.py), the twelve designs (emotion/designs.py) and perform
 * (emotion/__init__.py). Random draws happen in exactly the Python order: Python evaluates
 * arguments and list elements left to right, so nested calls are sequenced explicitly here. */
#include "fx_emo.h"

/* ============================================================================ synth (emotion/synth.py) */
typedef struct {
    const emo_line *line;
    const emo_kit *kit;
    int sr, eff, nfft;
    emo_rand *rnd;
    double floor_, voice_rms;
    dvec env_a, env_u, env_i;
} emo_synth;

static void synth_init(emo_synth *S, const emo_line *line, const emo_kit *kit, emo_rand *rnd, int eff) {
    memset(S, 0, sizeof *S);
    S->line = line;
    S->kit = kit;
    S->sr = line->sr;
    S->rnd = rnd;
    S->eff = eff;
    S->floor_ = line->p5;
    S->nfft = S->sr > 16000 ? 1024 : 512;
    double f0;
    dvec va = emo_kit_vowel(kit, "ha", 120, &f0), vu = emo_kit_vowel(kit, "uh", 120, &f0), vi = emo_kit_vowel(kit, "hi", 120, &f0);
    S->env_a = emo_spectral_env(va.v, va.n, S->sr, S->nfft);
    S->env_u = emo_spectral_env(vu.v, vu.n, S->sr, S->nfft);
    S->env_i = emo_spectral_env(vi.v, vi.n, S->sr, S->nfft);
    dv_free(&va); dv_free(&vu); dv_free(&vi);
    S->voice_rms = emo_active_rms(line->x, line->nx, S->sr);
}

static void synth_free(emo_synth *S) { dv_free(&S->env_a); dv_free(&S->env_u); dv_free(&S->env_i); }

static i64 imax(i64 a, i64 b) { return a > b ? a : b; }
static i64 imin(i64 a, i64 b) { return a < b ? a : b; }
static double dmin(double a, double b) { return b < a ? b : a; }
static double dmax(double a, double b) { return b > a ? b : a; }

static dvec breath_noise(emo_synth *S, i64 n, const dvec *env, double brighten_db, double hp) {
    dvec m = dv_from(env->v, env->n);
    if (brighten_db != 0.0) emo_tilt(m.v, S->sr, S->nfft, brighten_db, 800.0);
    for (i64 k = 0; k < m.n; k++) {
        double f = emo_rfftfreq((int)k, S->nfft, S->sr);
        double r = hp / (f > 1.0 ? f : 1.0);
        m.v[k] *= 1.0 / sqrt(1.0 + r * r * r * r);
    }
    dvec y = emo_shaped_noise(n, S->sr, m.v, S->rnd, S->nfft);
    dv_free(&m);
    return y;
}

/* np.interp (numpy's formula: slope * (x - xp[j]) + fp[j], exact at the points) */
static double np_interp(double x, const double *xp, const double *fp, int n) {
    if (x < xp[0]) return fp[0];
    if (x >= xp[n - 1]) return fp[n - 1];
    int lo = 0, hi = n - 1;
    while (hi - lo > 1) { int mid = (lo + hi) / 2; if (xp[mid] <= x) lo = mid; else hi = mid; }
    if (xp[lo] == x) return fp[lo];
    double slope = (fp[hi] - fp[lo]) / (xp[hi] - xp[lo]);
    return slope * (x - xp[lo]) + fp[lo];
}

/* Synth.squeak */
static dvec squeak(emo_synth *S, i64 n, double f0r, double f1r, double level) {
    int sr = S->sr;
    dvec sn1 = emo_smooth_noise(n, sr, 18.0, S->rnd);
    double *f = (double *)fx_calloc((size_t)n + 1, sizeof(double)), *ph = (double *)fx_calloc((size_t)n + 1, sizeof(double));
    double cs = 0.0;
    for (i64 i = 0; i < n; i++) {
        double u = emo_lin01(i, n);
        f[i] = f0r * pow(f1r / f0r, sin(0.5 * FX_PI * u));
        f[i] = f[i] * (1.0 + 0.02 * sn1.v[i]);
        cs += f[i];
        ph[i] = FX_TWO_PI * cs / sr;
    }
    int K = S->nfft / 2 + 1;
    double *fr = (double *)fx_calloc((size_t)K, sizeof(double));
    for (int k = 0; k < K; k++) fr[k] = emo_rfftfreq(k, S->nfft, sr);
    dvec y = dv_zeros(n);
    for (int k = 1; k < 12; k++) {
        double kp = pow((double)k, 0.6);
        for (i64 i = 0; i < n; i++) {
            double hz = k * f[i];
            double amp = hz > 0.45 * sr ? 0.0 : np_interp(hz, fr, S->env_i.v, K) / kp;
            y.v[i] += amp * sin(k * ph[i]);
        }
    }
    dvec bn = breath_noise(S, n, &S->env_i, 4.0, 800.0);
    double sa = 0.0;
    for (i64 i = 0; i < n; i++) sa += fabs(y.v[i]);
    double mabs = sa / (double)(n > 1 ? n : 1);
    for (i64 i = 0; i < n; i++) y.v[i] += 0.5 * bn.v[i] * mabs;
    dvec sn2 = emo_smooth_noise(n, sr, 25.0, S->rnd);
    for (i64 i = 0; i < n; i++) y.v[i] *= dmax(1.0 + 0.35 * sn2.v[i], 0.2);
    double ss = 0.0;
    for (i64 i = 0; i < n; i++) ss += y.v[i] * y.v[i];
    double s = sqrt(ss / (double)(n > 1 ? n : 1)) + 1e-12;
    for (i64 i = 0; i < n; i++) y.v[i] = y.v[i] / s * level * S->voice_rms;
    dv_free(&sn1); dv_free(&sn2); dv_free(&bn);
    free(f); free(ph); free(fr);
    return y;
}

typedef struct { double squeak, sq0, sq1; const dvec *env; int slow; } inhale_args;
static inhale_args IA(void) { inhale_args a = { 0.0, 420.0, 560.0, NULL, 0 }; return a; }

/* Synth.inhale */
static dvec inhale(emo_synth *S, double dur, double level, const inhale_args *o) {
    int sr = S->sr;
    i64 n = imax(16, (i64)(dur * sr));
    const dvec *env = o->env ? o->env : &S->env_u;
    dvec a = breath_noise(S, n, env, 3.0, 300.0);
    dvec b = breath_noise(S, n, env, 7.0, 600.0);
    i64 tail = imin(n, (i64)(0.012 * sr));
    dvec y = dv_zeros(n);
    double *g = (double *)fx_calloc((size_t)n, sizeof(double));
    for (i64 i = 0; i < n; i++) {
        double u = emo_lin01(i, n);
        g[i] = o->slow ? emo_smoothstep(u / 0.7) * (0.8 + 0.2 * u) : emo_smoothstep(u / 0.35) * (0.75 + 0.25 * u);
        if (i >= n - tail) { double q = 1.0 - emo_lin01(i - (n - tail), tail); g[i] *= q * q; }
        y.v[i] = (a.v[i] * (1.0 - u) + b.v[i] * u) * g[i] * level * S->voice_rms;
    }
    if (o->squeak > 0.0) {
        dvec q = squeak(S, n, o->sq0, o->sq1, level * o->squeak);
        for (i64 i = 0; i < n; i++) {
            double u = emo_lin01(i, n);
            double cut = i >= n - tail ? 1.0 - emo_lin01(i - (n - tail), tail) : 1.0;
            y.v[i] += q.v[i] * emo_smoothstep((u - 0.25) / 0.3) * cut;
        }
        dv_free(&q);
    }
    dv_free(&a); dv_free(&b);
    free(g);
    return y;
}

/* Synth.sniff */
static dvec sniff(emo_synth *S, double dur, double level, double wet) {
    int sr = S->sr;
    i64 n = imax(16, (i64)(dur * sr));
    double top = dmin(5200.0, 0.45 * sr);
    emo_peak pk[3] = { { dmin(3400.0, 0.3 * sr), 2600.0, 1.0 }, { dmin(1100.0, 0.1 * sr), 500.0, 0.35 }, { top, 1800.0, 0.6 } };
    dvec mag = emo_band_mag(sr, S->nfft, pk, 3, 0.03, 700.0, 0.0);
    dvec y = emo_shaped_noise(n, sr, mag.v, S->rnd, S->nfft);
    dvec sn = emo_smooth_noise(n, sr, 30.0, S->rnd);
    i64 tail = imin(n, (i64)(0.01 * sr));
    double *g = (double *)fx_calloc((size_t)n, sizeof(double));
    for (i64 i = 0; i < n; i++) {
        double u = emo_lin01(i, n);
        g[i] = emo_smoothstep(u / 0.25) * (0.7 + 0.3 * u) * (1.0 + 0.15 * sn.v[i]);
        if (i >= n - tail) g[i] *= 1.0 - emo_lin01(i - (n - tail), tail);
        y.v[i] = y.v[i] * g[i];
    }
    if (wet > 0.0) {
        double *uu = (double *)fx_calloc((size_t)n, sizeof(double)), *nn = (double *)fx_calloc((size_t)n, sizeof(double));
        er_uniforms(S->rnd, uu, n);
        er_normals(S->rnd, nn, n);
        for (i64 i = 0; i < n; i++) nn[i] = ((uu[i] < 120.0 / sr) ? 1.0 : 0.0) * nn[i];    /* hit * normals */
        emo_bqsec s = { BQ_PEAK, dmin(2500.0, 0.25 * sr), 3.0, 12.0 };
        dvec ck = emo_bq(nn, n, sr, &s, 1);
        for (i64 i = 0; i < n; i++) y.v[i] += wet * (ck.v[i] * 0.6) * g[i];
        dv_free(&ck);
        free(uu); free(nn);
    }
    for (i64 i = 0; i < n; i++) y.v[i] = y.v[i] * level * S->voice_rms;
    dv_free(&mag); dv_free(&sn);
    free(g);
    return y;
}

/* Synth.shaky_exhale */
static dvec shaky_exhale(emo_synth *S, double dur, double level, double rate, double depth, const dvec *env) {
    int sr = S->sr;
    i64 n = imax(16, (i64)(dur * sr));
    if (!env) env = &S->env_a;
    dvec y = breath_noise(S, n, env, 1.5, 250.0);
    dvec sn = emo_smooth_noise(n, sr, 3.0, S->rnd);
    i64 tail = imin(n, (i64)(0.04 * sr));
    double cs = 0.0;
    for (i64 i = 0; i < n; i++) {
        double u = emo_lin01(i, n);
        double g = emo_smoothstep(u / 0.08) * pow(1.0 - 0.7 * u, 1.3);
        double t = (double)i / sr;
        cs += sn.v[i];
        double ph = FX_TWO_PI * rate * t + 2.0 * cs / sr * FX_TWO_PI;
        double chop = pow(0.5 + 0.5 * sin(ph), 1.5);
        g = g * (1.0 - depth + depth * chop);
        if (i >= n - tail) g *= 1.0 - emo_lin01(i - (n - tail), tail);
        y.v[i] = y.v[i] * g * level * S->voice_rms;
    }
    dv_free(&sn);
    return y;
}

/* Synth.snort */
static dvec snort(emo_synth *S, double dur, double level) {
    int sr = S->sr;
    i64 n = imax(16, (i64)(dur * sr));
    emo_peak pk[2] = { { 260.0, 180.0, 0.5 }, { dmin(2800.0, 0.27 * sr), 2400.0, 1.0 } };
    dvec mag = emo_band_mag(sr, S->nfft, pk, 2, 0.05, 150.0, 0.0);
    dvec y = emo_shaped_noise(n, sr, mag.v, S->rnd, S->nfft);
    for (i64 i = 0; i < n; i++) {
        double u = emo_lin01(i, n);
        y.v[i] = y.v[i] * emo_smoothstep(u / 0.15) * exp(-3.5 * u) * level * S->voice_rms;
    }
    dv_free(&mag);
    return y;
}

static void add_into(dvec *out, i64 i, const dvec *y, i64 m) {
    for (i64 q = 0; q < m; q++)
        if (i + q >= 0 && i + q < out->n) out->v[i + q] += y->v[q];
}

/* Synth.sob_inhale */
static dvec sob_inhale(emo_synth *S, int n, double level, double sq, double f0, double f1) {
    int sr = S->sr;
    dvec parts[16];
    double ts[16];
    double t = 0.0;
    for (int k = 0; k < n && k < 16; k++) {
        int last = k == n - 1;
        double d = last ? 0.24 : 0.07 + 0.03 * er_uniform(S->rnd);
        double lv = level * (0.55 + 0.45 * k / (double)(n - 1 > 1 ? n - 1 : 1));
        inhale_args a = IA();
        a.squeak = last ? sq : 0.25 * sq;
        a.sq0 = f0;
        a.sq1 = f1;
        parts[k] = inhale(S, d, lv, &a);
        ts[k] = t;
        t += d + (0.05 + 0.04 * er_uniform(S->rnd));
    }
    dvec out = dv_zeros((i64)(t * sr) + 8);
    for (int k = 0; k < n && k < 16; k++) {
        i64 i = (i64)(ts[k] * sr);
        add_into(&out, i, &parts[k], imin(parts[k].n, out.n - i));
        dv_free(&parts[k]);
    }
    return out;
}

/* Synth.air_pulses */
static dvec air_pulses(emo_synth *S, int n, double rate, double level, double decay) {
    int sr = S->sr;
    const dvec *env = &S->env_a;
    double per = 1.0 / rate;
    i64 total = (i64)((n * per + 0.1) * sr);
    dvec out = dv_zeros(total);
    for (int k = 0; k < n; k++) {
        double d = per * (0.55 + 0.1 * er_uniform(S->rnd));
        i64 m = imax(16, (i64)(d * sr));
        dvec y = breath_noise(S, m, env, 2.5, 350.0);
        double dk = pow(decay, (double)k);
        for (i64 q = 0; q < m; q++) {
            double u = emo_lin01(q, m);
            y.v[q] = y.v[q] * (emo_smoothstep(u / 0.12) * exp(-3.0 * u)) * level * dk * S->voice_rms;
        }
        i64 i = (i64)(k * per * (1.0 + 0.06 * er_normal(S->rnd)) * sr);
        i = imax(0, imin(total - m, i));
        add_into(&out, i, &y, imin(m, total - i));
        dv_free(&y);
    }
    return out;
}

/* Synth.pant */
static dvec pant(emo_synth *S, int n, double level, double rate) {
    int sr = S->sr;
    double per = 1.0 / rate;
    i64 total = (i64)((n * per + 0.1) * sr);
    dvec out = dv_zeros(total);
    for (int k = 0; k < n; k++) {
        double d = per * 0.8;
        i64 m = imax(16, (i64)(d * sr));
        dvec y;
        if (k % 2 == 0) {
            inhale_args a = IA();
            y = inhale(S, d, level * 0.8, &a);
        } else {
            y = breath_noise(S, m, &S->env_a, 1.0, 300.0);
            for (i64 q = 0; q < m; q++) {
                double u = emo_lin01(q, m);
                y.v[q] = y.v[q] * emo_smoothstep(u / 0.15) * exp(-2.5 * u) * level * S->voice_rms;
            }
        }
        i64 i = (i64)(k * per * sr);
        i64 c = imax(0, imin(y.n, total - i));
        add_into(&out, i, &y, c);
        dv_free(&y);
    }
    return out;
}

/* ---------------------------------------------------------------- voiced pulses from the kit */
typedef struct {
    double amp, breath, asp, attack, decay, creak, jitter, curve, tail_breath, formant_st;
    const dvec *h_env;
    int vib, contour;                /* contour 1: cry_bawling's wail */
    double vib_depth, vib_rate;
} pulse_args;

static pulse_args PA(void) {
    pulse_args a;
    memset(&a, 0, sizeof a);
    a.amp = 1.0; a.breath = 0.35; a.asp = 0.03; a.attack = 0.008; a.decay = 2.5; a.curve = 1.0; a.tail_breath = 0.04;
    return a;
}

static double wail_contour(double u) {
    return (u < 0.35 ? 2.0 * sin(FX_PI * dmin(1.0, u / 0.35)) : 0.0) - 7.0 * dmax(0.0, u - 0.35) / 0.65;
}

typedef struct { double f_start, f_end, dur, curve; int contour, sr; i64 n; const double *vn; double vd, vr; } pulse_fn_ctx;

static double pulse_fn(const void *c0, double t, double f) {
    const pulse_fn_ctx *c = (const pulse_fn_ctx *)c0;
    (void)f;
    double u = dmin(1.0, dmax(0.0, t / c->dur)), hz;
    if (c->contour) hz = c->f_start * pow(2.0, wail_contour(u) / 12.0);
    else hz = c->f_start * pow(c->f_end / c->f_start, pow(u, c->curve));
    if (c->vn) {
        i64 i = imin(c->n + 63, (i64)(t * c->sr));
        hz *= pow(2.0, c->vd * (sin(FX_TWO_PI * c->vr * i / c->sr) + 0.4 * c->vn[i]) / 12.0);
    }
    return hz;
}

static int syl_is(const char *s, const char *a, const char *b, const char *c, const char *d) {
    return !strcmp(s, a) || !strcmp(s, b) || (c && !strcmp(s, c)) || (d && !strcmp(s, d));
}

/* Synth.pulse; *na_out = the offset of the voiced onset */
static dvec pulse(emo_synth *S, const char *syl, double f_start, double f_end, double dur, const pulse_args *o, i64 *na_out) {
    int sr = S->sr;
    double f0;
    dvec v = emo_kit_best(S->kit, syl, sqrt(f_start * f_end), &f0);
    i64 L = v.n;
    i64 s0 = (i64)(0.15 * L), s1 = (i64)(0.85 * L);
    dvec src = (s1 - s0 < 8) ? dv_from(v.v, v.n) : dv_from(v.v + s0, s1 - s0);
    dv_free(&v);
    i64 n = imax(16, (i64)(dur * sr));
    double srcdur = (double)src.n / sr;
    dvec vn = { NULL, 0 };
    if (o->vib) vn = emo_smooth_noise(n + 64, sr, o->vib_rate * 0.7, S->rnd);
    pulse_fn_ctx fc = { f_start, f_end, dur, o->curve, o->contour, sr, n, o->vib ? vn.v : NULL, o->vib_depth, o->vib_rate };
    emo_rasp rasp = { o->jitter, 1.5 * o->creak, o->creak, S->eff };
    int use_rasp = o->creak > 0.0 || o->jitter > 0.0;
    double to[2] = { 0.0, dur * sr }, ti[2] = { 0.0, srcdur * 0.999 * sr };
    emo_tmap tm = { to, ti, 2 };
    u64 seed = er_sub_seed(S->rnd);
    dvec y = emo_psola(src.v, src.n, sr, &tm, n, pulse_fn, &fc, pow(2.0, o->formant_st / 12.0), use_rasp ? &rasp : NULL,
                       seed, S->floor_, NULL);
    i64 rel = imin(n, (i64)(0.012 * sr));
    double *g = (double *)fx_calloc((size_t)n, sizeof(double));
    double att = dmax(1.0, o->attack * sr);
    for (i64 i = 0; i < n; i++) {
        double u = emo_lin01(i, n);
        g[i] = emo_smoothstep((double)i / att) * exp(-o->decay * pow(u, 1.6));
        if (i >= n - rel) g[i] *= 1.0 - emo_lin01(i - (n - rel), rel);
    }
    double ss = 0.0;
    for (i64 i = 0; i < src.n; i++) ss += src.v[i] * src.v[i];
    double vs = sqrt(ss / (double)(src.n > 1 ? src.n : 1)) + 1e-12;
    for (i64 i = 0; i < n; i++) y.v[i] = y.v[i] / vs * g[i];
    const dvec *env;
    if (o->h_env) env = o->h_env;
    else if (syl_is(syl, "ha", "ah", "aw", NULL)) env = &S->env_a;
    else if (syl_is(syl, "hi", "ih", "he", "eh")) env = &S->env_i;
    else env = &S->env_u;
    i64 na = (i64)(o->asp * sr), nt = (i64)(o->tail_breath * sr);
    dvec nz = breath_noise(S, na + n + nt, env, 2.0, 300.0);
    dvec out = dv_zeros(na + n + nt);
    double att2 = dmax(1.0, 0.02 * sr);
    for (i64 i = 0; i < na + n + nt; i++) {
        double ge;
        if (i < na) ge = emo_smoothstep(emo_lin01(i, na)) * 0.9;
        else if (i < na + n) {
            i64 q = i - na;
            ge = o->breath * (0.35 + 0.65 * g[q]);
            if (na > 0) ge = ge + 0.9 * (1.0 - emo_smoothstep((double)q / att2));
        } else {
            ge = o->breath * 0.6 * exp(-4.0 * emo_lin01(i - na - n, nt));
        }
        double v1 = (i >= na && i < na + n) ? y.v[i - na] * (1.0 - 0.5 * o->breath) : 0.0;
        out.v[i] = (v1 + nz.v[i] * ge * 0.55) * o->amp * S->voice_rms;
    }
    dv_free(&nz); dv_free(&y); dv_free(&src); dv_free(&vn);
    free(g);
    if (na_out) *na_out = na;
    return out;
}

typedef struct {
    double rate, amp0, amp_decay, breath, dur_frac, drop_st, jitter_t, jitter_f;
    int end_inhale;
    double inhale_dur, inhale_level, squeak, creak, accel, asp, decay, first_long, formant_st;
    const char *const *syls;
    int nsyls;
    const double *fs, *amps;
} bout_args;

static bout_args BA(void) {
    bout_args a;
    memset(&a, 0, sizeof a);
    a.rate = 4.8; a.amp0 = 1.0; a.amp_decay = 0.88; a.breath = 0.35; a.dur_frac = 0.55; a.drop_st = 3.0;
    a.jitter_t = 0.08; a.jitter_f = 0.6; a.end_inhale = 1; a.inhale_dur = 0.32; a.inhale_level = 0.3;
    a.asp = 0.025; a.decay = 2.5;
    return a;
}

/* Synth.bout */
static dvec bout(emo_synth *S, const char *syl, int n, double f_start, double f_end, const bout_args *o) {
    int sr = S->sr;
    int np = 0;
    dvec *parts = (dvec *)fx_calloc((size_t)n + 2, sizeof(dvec));
    double *pt = (double *)fx_calloc((size_t)n + 2, sizeof(double));
    double t = 0.0;
    for (int k = 0; k < n; k++) {
        double u = k / (double)(n - 1 > 1 ? n - 1 : 1);
        double fc = o->fs ? o->fs[k] : f_start * pow(f_end / f_start, u);
        double fk = fc * pow(2.0, o->jitter_f * er_normal(S->rnd) / 12.0);
        double per = (1.0 / o->rate) * (1.0 - o->accel * (u - 0.5));
        per = per * (1.0 + o->jitter_t * er_normal(S->rnd));
        double d = per * o->dur_frac * (1.0 + (k == 0 ? o->first_long : 0.0));
        const char *s = o->syls ? o->syls[k % o->nsyls] : syl;
        double ak = o->amps ? o->amps[k] : o->amp0 * pow(o->amp_decay, (double)k);
        pulse_args pa = PA();
        pa.amp = ak; pa.breath = o->breath; pa.asp = o->asp; pa.creak = o->creak; pa.decay = o->decay;
        pa.formant_st = o->formant_st;
        i64 na;
        parts[np] = pulse(S, s, fk * pow(2.0, o->drop_st / 24.0), fk * pow(2.0, -o->drop_st / 24.0), d, &pa, &na);
        pt[np++] = t - na / (double)sr;
        t += per;
    }
    if (o->end_inhale) {
        t += 0.04;
        double fe = o->fs ? o->fs[n - 1] : f_end;
        inhale_args a = IA();
        a.squeak = o->squeak;
        a.sq0 = fe * 2.2;
        a.sq1 = fe * 2.8;
        parts[np] = inhale(S, o->inhale_dur, o->inhale_level, &a);
        pt[np++] = t;
    }
    double t0 = pt[0], te = pt[0] + parts[0].n / (double)sr;
    for (int q = 1; q < np; q++) {
        if (pt[q] < t0) t0 = pt[q];
        double e = pt[q] + parts[q].n / (double)sr;
        if (e > te) te = e;
    }
    double total = te - t0;
    dvec out = dv_zeros((i64)(total * sr) + 8);
    for (int q = 0; q < np; q++) {
        i64 i = fx_iround((pt[q] - t0) * sr);
        add_into(&out, i, &parts[q], imin(parts[q].n, out.n - i));
        dv_free(&parts[q]);
    }
    free(parts);
    free(pt);
    return out;
}

/* ============================================================================ plan (emotion/plan.py) */
typedef struct { double a, b, L; } emo_pseg;
typedef struct { double t; dvec s; } emo_pins;
typedef struct {
    emo_pseg *seg;
    int nseg, cseg;
    emo_pins *ins;
    int nins, cins;
    double cursor, total;
} emo_plan;

static void plan_add(emo_plan *P, double a, double b, double L) {
    emo_pseg s = { a, b, L };
    EMO_PUSH(P->seg, P->nseg, P->cseg, s);
    P->total += L;
}
static void plan_keep(emo_plan *P, double in_b, double stretch) {
    double a = P->cursor;
    if (in_b > a) {
        plan_add(P, a, in_b, (in_b - a) * stretch);
        P->cursor = in_b;
    }
}
static void plan_hold(emo_plan *P, double in_b, double dur) {
    plan_add(P, P->cursor, in_b, dur);
    P->cursor = in_b;
}
static void plan_gap(emo_plan *P, double dur) { plan_add(P, P->cursor, P->cursor, dur); }

static void plan_free(emo_plan *P) {
    for (int i = 0; i < P->nins; i++) dv_free(&P->ins[i].s);
    free(P->ins);
    free(P->seg);
}

/* Plan.points -> (out, in) seconds, output strictly increasing */
static int plan_points(const emo_plan *P, double **po, double **pi) {
    int n = 0;
    double *a = (double *)fx_calloc((size_t)(2 * P->nseg + 2), sizeof(double)), *b = (double *)fx_calloc((size_t)(2 * P->nseg + 2), sizeof(double));
    double o = 0.0;
    for (int i = 0; i < P->nseg; i++) {
        const emo_pseg *s = &P->seg[i];
        double p[2][2];
        p[0][0] = o; p[0][1] = s->a;
        p[1][0] = o + s->L; p[1][1] = s->b > s->a ? s->b : s->a + 1e-6;
        for (int q = 0; q < 2; q++) {
            if (n && p[q][0] <= a[n - 1] + 1e-9) { b[n - 1] = dmax(b[n - 1], p[q][1]); continue; }
            a[n] = p[q][0];
            b[n] = p[q][1];
            n++;
        }
        o += s->L;
    }
    *po = a;
    *pi = b;
    return n;
}

typedef struct { i64 n; double *semi, *gain, *breath, *creak, *drive; } emo_curves;

static void curves_init(emo_curves *cv, double total_s) {
    cv->n = (i64)(total_s * EMO_CR) + 2;
    cv->semi = (double *)fx_calloc((size_t)cv->n, sizeof(double));
    cv->gain = (double *)fx_calloc((size_t)cv->n, sizeof(double));
    cv->breath = (double *)fx_calloc((size_t)cv->n, sizeof(double));
    cv->creak = (double *)fx_calloc((size_t)cv->n, sizeof(double));
    cv->drive = (double *)fx_calloc((size_t)cv->n, sizeof(double));
    for (i64 i = 0; i < cv->n; i++) cv->gain[i] = 1.0;
}

static void curves_free(emo_curves *cv) { free(cv->semi); free(cv->gain); free(cv->breath); free(cv->creak); free(cv->drive); }

static void cv_span(const emo_curves *cv, double a, double b, i64 *ia, i64 *ib) {
    *ia = imax(0, (i64)(a * EMO_CR));
    *ib = imin(cv->n, (i64)(b * EMO_CR));
}

static void cv_fill(double *arr, const emo_curves *cv, double v) { for (i64 i = 0; i < cv->n; i++) arr[i] = v; }

/* Curves.ramp */
static void cv_ramp(const emo_curves *cv, double *arr, double a, double b, double v0, double v1, double fade) {
    i64 ia, ib;
    cv_span(cv, a, b, &ia, &ib);
    if (ib <= ia) return;
    i64 m = ib - ia;
    i64 k = imin(imax(1, (i64)(fade * EMO_CR)), m / 2);
    for (i64 i = 0; i < m; i++) {
        double val = v0 + (v1 - v0) * emo_lin01(i, m);
        double w = 1.0;
        if (k > 0) {
            if (i < k) w = emo_smoothstep(emo_lin01(i, k));
            if (i >= m - k) w = emo_smoothstep(1.0 - emo_lin01(i - (m - k), k));
        }
        arr[ia + i] = arr[ia + i] * (1.0 - w) + val * w;
    }
}

/* semi_shape: a piecewise-linear semitone shape over [a, b) */
static void semi_shape(emo_curves *cv, double a, double b, const double *xs, const double *ys, int n) {
    i64 ia, ib;
    cv_span(cv, a, b, &ia, &ib);
    if (ib <= ia) return;
    for (i64 i = ia; i < ib; i++) cv->semi[i] += emo_interp_pts(emo_lin01(i - ia, ib - ia), xs, ys, n);
}

static void voice_break(emo_curves *cv, double t, double dur, double jump) {
    double xs[4] = { 0.0, 0.12, 0.85, 1.0 }, ys[4] = { 0.0, jump, jump, 0.0 };
    semi_shape(cv, t, t + dur, xs, ys, 4);
}

static void catch_(emo_curves *cv, double t, double dur) {
    i64 a, b;
    cv_span(cv, t, t + dur, &a, &b);
    if (b <= a) return;
    for (i64 i = a; i < b; i++) {
        double u = emo_lin01(i - a, b - a);
        cv->gain[i] *= 1.0 - emo_smoothstep(u / 0.2) * emo_smoothstep((1.0 - u) / 0.2);
    }
}

static void tremor(emo_curves *cv, double depth_st, double rate, emo_rand *rnd, double amp, double a, int has_b, double b) {
    i64 ia, ib;
    cv_span(cv, a, has_b ? b : cv->n / (double)EMO_CR, &ia, &ib);
    i64 m = ib - ia;
    if (m <= 0) return;
    dvec s1 = emo_smooth_noise(m, EMO_CR, rate, rnd);
    for (i64 i = 0; i < m; i++) cv->semi[ia + i] += depth_st * s1.v[i];
    dv_free(&s1);
    if (amp != 0.0) {
        dvec s2 = emo_smooth_noise(m, EMO_CR, rate * 1.1, rnd);
        for (i64 i = 0; i < m; i++) {
            double g = 1.0 + amp * s2.v[i];
            cv->gain[ia + i] *= g < 0.2 ? 0.2 : g > 2.0 ? 2.0 : g;
        }
        dv_free(&s2);
    }
}

/* ============================================================================ the walk over the line */
typedef struct {
    int k, j, n, last;
    double oa, ob, syl_a, syl_b;
    int npl;
    double rate;
} emo_rec;

typedef struct {
    const emo_line *L;
    const emo_kit *K;
    emo_synth *S;
    int sr;
    double f;
    emo_plan P;
    emo_rand *rng, *jumps;
    emo_rec *nuc;
    int nnuc, cnuc;
    emo_ab *phr;
    int nphr, cphr;
    int K_phrases;
} emo_build;

static double bt(const emo_build *B) { return B->P.total; }

/* Build.gap_with (takes the sound) */
static double gap_with(emo_build *B, dvec sound, double pre, double post) {
    double oa = bt(B);
    double dur = pre + sound.n / (double)B->sr + post;
    plan_gap(&B->P, dur);
    emo_pins ins = { oa + pre, sound };
    EMO_PUSH(B->P.ins, B->P.nins, B->P.cins, ins);
    return oa + pre;
}

typedef struct { double dur, s0, s1, fref, exag; } span_fn_ctx;

static double span_fn(const void *c0, double t, double fi) {
    const span_fn_ctx *c = (const span_fn_ctx *)c0;
    double u = dmin(1.0, dmax(0.0, t / c->dur));
    return emo_intonation(fi, c->fref, c->exag) * pow(2.0, (c->s0 + c->s1 * u) / 12.0);
}

/* Build.span_copy with semi = s0 + s1 * u */
static dvec span_copy(emo_build *B, double a, double b, double s0, double s1, double stretch, double exag) {
    const emo_line *L = B->L;
    int sr = B->sr;
    i64 ia = imax(0, (i64)(a * sr)), ib = imin(L->nx, (i64)(b * sr));
    dvec seg = dv_from(L->x + ia, ib > ia ? ib - ia : 0);
    i64 f = imin(seg.n / 2, (i64)(0.008 * sr));
    if (f > 0) {
        for (i64 i = 0; i < f; i++) seg.v[i] *= emo_lin01(i, f);
        for (i64 i = 0; i < f; i++) seg.v[seg.n - f + i] *= 1.0 - emo_lin01(i, f);
    }
    double dur = (b - a) * stretch;
    span_fn_ctx c = { dur, s0, s1, L->fref, exag };
    double to[2] = { 0.0, dur * sr }, ti[2] = { 0.0, (b - a) * 0.999 * sr };
    emo_tmap tm = { to, ti, 2 };
    dvec y = emo_psola(seg.v, seg.n, sr, &tm, (i64)(dur * sr), span_fn, &c, pow(2.0, 0.0 / 12.0), NULL, 1, L->p5, NULL);
    dv_free(&seg);
    return y;
}

typedef struct {
    int npl;
    double rate, hold;
    int has_stretch, has_stretch_c, has_gb, has_ga;
    double stretch, stretch_c, gb_post, ga_pre, ga_post;
    dvec gb, ga;
} emo_op;

typedef struct emo_design emo_design;
struct emo_design {
    double (*stretch)(emo_design *d, int k);
    void (*nop)(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op);
    void (*pop)(emo_design *d, int k, int last);
    void (*lead)(emo_design *d);
    void (*curves)(emo_design *d, emo_curves *cv);
    double keep_lead, keep_tail;
    emo_build *B;
    emo_synth *S;
    const emo_line *L;
    double f;
    int K, sr;
    dvec v[4];
    int has[4];
    double exag, formant_st, base_semi, drive_db;
    int has_rasp, post;
    emo_rasp rasp;
};

/* Build.build */
static void build_run(emo_design *d) {
    emo_build *B = d->B;
    const emo_line *L = B->L;
    emo_plan *P = &B->P;
    plan_keep(P, L->pauses[0].b - d->keep_lead, 1.0);
    if (d->lead) d->lead(d);
    int K = L->nspan;
    emo_nuc *nucs = (emo_nuc *)fx_calloc((size_t)L->nnuc + 1, sizeof(emo_nuc));
    for (int k = 0; k < K; k++) {
        double sa = L->spans[k].a, sb = L->spans[k].b;
        double st = d->stretch ? d->stretch(d, k) : 1.0;
        plan_keep(P, sa, 1.0);
        double pa_out = bt(B);
        int nn = emo_nuclei_in(L, k, nucs);
        double syl_start = bt(B);
        for (int j = 0; j < nn; j++) {
            emo_nuc nu = nucs[j];
            emo_op op;
            memset(&op, 0, sizeof op);
            op.gb_post = 0.04;
            op.ga_pre = 0.02;
            op.ga_post = 0.05;
            if (d->nop) d->nop(d, k, j, nn, &nu, &op);
            double end_in = j == nn - 1 ? sb : emo_cut_point(L, nu.b, nucs[j + 1].a);
            if (op.has_gb) {
                gap_with(B, op.gb, 0.0, op.gb_post);
                syl_start = bt(B);
            }
            double sc = op.has_stretch_c ? op.stretch_c : st;
            plan_keep(P, nu.a, sc);
            double oa = bt(B);
            double Lv = nu.b - nu.a;
            emo_rec rec;
            memset(&rec, 0, sizeof rec);
            rec.k = k; rec.j = j; rec.n = nn; rec.last = j == nn - 1;
            if (op.npl > 0) {
                double D = op.npl / op.rate;
                plan_keep(P, nu.a + 0.2 * Lv, st);
                double rest = dmax(0.04, D - (bt(B) - oa));
                plan_hold(P, nu.a + 0.8 * Lv, rest);
                plan_keep(P, nu.b, st);
                rec.npl = op.npl;
                rec.rate = op.rate;
            } else if (op.hold != 0.0) {
                plan_keep(P, nu.a + 0.15 * Lv, st);
                plan_hold(P, nu.a + 0.85 * Lv, op.hold);
                plan_keep(P, nu.b, st);
            } else {
                plan_keep(P, nu.b, op.has_stretch ? op.stretch : st);
            }
            rec.oa = oa;
            rec.ob = bt(B);
            plan_keep(P, end_in, sc);
            rec.syl_a = syl_start;
            rec.syl_b = bt(B);
            EMO_PUSH(B->nuc, B->nnuc, B->cnuc, rec);
            if (op.has_ga) gap_with(B, op.ga, op.ga_pre, op.ga_post);
            syl_start = bt(B);
        }
        plan_keep(P, sb, st);
        emo_ab ph = { pa_out, bt(B) };
        EMO_PUSH(B->phr, B->nphr, B->cphr, ph);
        double pa = L->pauses[k + 1].a, pb = L->pauses[k + 1].b;
        int last = k == K - 1;
        plan_keep(P, pa + dmin(0.05, 0.4 * (pb - pa)), 1.0);
        if (d->pop) d->pop(d, k, last);
        plan_keep(P, last ? dmin(pb, pa + d->keep_tail) : pb, 1.0);
    }
    free(nucs);
}

/* pulse_curves */
static void pulse_curves(emo_curves *cv, const emo_rec *r, double hi_st, double drop_st, double floor_) {
    const double breath_dip = 1.0, breath_peak = 0.3;
    for (int i = 0; i < r->npl; i++) {
        double t0 = r->oa + i / r->rate;
        i64 a, b;
        cv_span(cv, t0, t0 + 1.0 / r->rate, &a, &b);
        if (b <= a) continue;
        for (i64 q = a; q < b; q++) {
            double u = emo_lin01(q - a, b - a);
            double c = u - 0.14 > 0.0 ? u - 0.14 : 0.0;
            double g = emo_smoothstep(u / 0.14) * exp(-2.6 * c / 0.86);
            g = floor_ + (1.0 - floor_) * g;
            if (i == r->npl - 1) g = dmax(g, emo_smoothstep((u - 0.5) / 0.5));
            cv->gain[q] *= g;
            cv->breath[q] = dmax(cv->breath[q], breath_peak + (breath_dip - breath_peak) * (1.0 - (g - floor_) / (1.0 - floor_)));
            cv->semi[q] += hi_st - drop_st * u;
        }
    }
}

/* ============================================================================ rendering */
#define BREATH_ASP_HZ 1200.0
#define BREATH_WHISPER_HZ 350.0
#define BREATH_PULSE_FLOOR 0.25
#define BREATH_ASP_GAIN 1.3

static dvec pulse_envelope(const emo_glogs *gr, i64 n, int sr, double floor_) {
    dvec env = dv_zeros(n);
    if (!gr || gr->n == 0) {
        for (i64 i = 0; i < n; i++) env.v[i] = 1.0;
        return env;
    }
    double *puff = (double *)fx_calloc((size_t)n + 1, sizeof(double)), *voiced = (double *)fx_calloc((size_t)n + 1, sizeof(double));
    double last = -1.0;
    for (int g = 0; g < gr->n; g++) {
        double t = gr->v[g].t, f = gr->v[g].f;
        double per = 1.0 / dmax(f, 30.0);
        if (t - last < 0.75 * per) continue;
        last = t;
        double c = t - 0.2 * per, h = 0.3 * per;
        i64 a0 = imax(0, (i64)((c - h) * sr)), b0 = imin(n, (i64)((c + h) * sr) + 1);
        for (i64 i = a0; i < b0; i++) {
            double u = ((double)i / sr - c) / h;
            u = u < -1.0 ? -1.0 : u > 1.0 ? 1.0 : u;
            double p = 0.5 * (1.0 + cos(FX_PI * u));
            if (p > puff[i]) puff[i] = p;
        }
        i64 va = imax(0, (i64)((t - 1.5 * per) * sr)), vb = imin(n, (i64)((t + 1.5 * per) * sr));
        for (i64 i = va; i < vb; i++) voiced[i] = 1.0;
    }
    i64 w = imax(1, (i64)(0.005 * sr)), off = (w - 1) / 2;
    double *cs = (double *)fx_calloc((size_t)n + 1, sizeof(double));
    for (i64 i = 0; i < n; i++) cs[i + 1] = cs[i] + voiced[i];
    for (i64 i = 0; i < n; i++) {
        i64 hi = imin(n, i + off + 1), lo = imax(0, i + off + 1 - w);
        double vs = (cs[hi] - cs[lo]) / w;
        env.v[i] = vs * (floor_ + (1.0 - floor_) * puff[i]) + (1.0 - vs);
    }
    free(cs); free(puff); free(voiced);
    return env;
}

static dvec breath_mix(const double *y, i64 n, int sr, const double *b0, const emo_glogs *grains, u64 seed, int eff) {
    double *b = (double *)fx_calloc((size_t)n + 1, sizeof(double));
    for (i64 i = 0; i < n; i++) b[i] = b0[i] < 0.0 ? 0.0 : b0[i] > 1.0 ? 1.0 : b0[i];
    dvec wh = emo_whisper(y, n, sr, seed, eff, 250.0, 400.0);
    dvec w = emo_pre_emphasis(wh.v, n, 0.85);
    dv_free(&wh);
    emo_bqsec hp2[2] = { { BQ_HP, BREATH_WHISPER_HZ, 0.707, 0.0 }, { BQ_HP, BREATH_WHISPER_HZ, 0.707, 0.0 } };
    dvec n_wh = emo_bq(w.v, n, sr, hp2, 2);
    double k = emo_active_rms(y, n, sr) / dmax(emo_active_rms(n_wh.v, n, sr), 1e-9);
    for (i64 i = 0; i < n; i++) n_wh.v[i] = n_wh.v[i] * k;
    double hz = dmin(BREATH_ASP_HZ, 0.4 * sr);
    for (i64 i = 0; i < n; i++) w.v[i] = w.v[i] * k;
    emo_bqsec hpa[2] = { { BQ_HP, hz, 0.707, 0.0 }, { BQ_HP, hz, 0.707, 0.0 } };
    dvec n_asp = emo_bq(w.v, n, sr, hpa, 2);
    dvec puff = pulse_envelope(grains, n, sr, BREATH_PULSE_FLOOR);
    emo_bqsec lp = { BQ_LP, dmin(1500.0, 0.3 * sr), 0.707, 0.0 };
    dvec soft = emo_bq(y, n, sr, &lp, 1);
    dvec out = dv_zeros(n);
    for (i64 i = 0; i < n; i++) {
        double bb = b[i], full = bb * bb * bb;
        double noise = n_asp.v[i] * BREATH_ASP_GAIN * (1.0 - full) + n_wh.v[i] * full;
        noise = noise * (1.0 - (1.0 - bb) * (1.0 - puff.v[i]));
        double voice = (y[i] * (1.0 - bb) + soft.v[i] * bb) * (1.0 - pow(bb, 1.5));
        out.v[i] = voice + noise * bb * 0.9;
    }
    dv_free(&w); dv_free(&n_wh); dv_free(&n_asp); dv_free(&puff); dv_free(&soft);
    free(b);
    return out;
}

typedef struct { const double *sg; i64 last; double fref, exag; } render_fn_ctx;

static double render_fn(const void *c0, double t, double f) {
    const render_fn_ctx *c = (const render_fn_ctx *)c0;
    double p = t * EMO_CR, s;
    i64 q = (i64)p;
    if (q >= c->last) s = c->sg[c->last];
    else if (q < 0) s = c->sg[0];
    else {
        double fr = p - (double)q;
        s = c->sg[q] * (1.0 - fr) + c->sg[q + 1] * fr;
    }
    return emo_intonation(f, c->fref, c->exag) * pow(2.0, s / 12.0);
}

static int any_pos(const double *a, i64 n) {
    for (i64 i = 0; i < n; i++) if (a[i] > 0.0) return 1;
    return 0;
}

/* plan.render */
static dvec render(emo_design *d, u64 seed, int eff, double intensity) {
    const emo_line *L = d->L;
    emo_plan *plan = &d->B->P;
    int sr = L->sr;
    double T = plan->total;
    i64 M = (i64)(T * sr);
    emo_curves cv;
    curves_init(&cv, T);
    for (i64 i = 0; i < cv.n; i++) cv.semi[i] += d->base_semi;
    if (d->curves) d->curves(d, &cv);
    double k = intensity, exag = d->exag;
    if (k != 1.0) {
        for (i64 i = 0; i < cv.n; i++) {
            cv.semi[i] *= k;
            cv.gain[i] = dmax(1.0 + (cv.gain[i] - 1.0) * k, 0.0);
            double v;
            v = cv.breath[i] * k; cv.breath[i] = v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v;
            v = cv.creak[i] * k; cv.creak[i] = v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v;
            v = cv.drive[i] * k; cv.drive[i] = v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v;
        }
        exag = 1.0 + (exag - 1.0) * k;
    }
    render_fn_ctx fc = { cv.semi, cv.n - 1, L->fref, exag };
    double *po, *pi;
    int np = plan_points(plan, &po, &pi);
    for (int i = 0; i < np; i++) { po[i] = po[i] * sr; pi[i] = pi[i] * sr; }
    emo_tmap tm = { po, pi, np };
    double phi = pow(2.0, d->formant_st / 12.0);
    emo_glogs grains;
    memset(&grains, 0, sizeof grains);
    dvec y = emo_psola(L->x, L->nx, sr, &tm, M, render_fn, &fc, phi, NULL, seed, L->p5, &grains);
    if (d->has_rasp && any_pos(cv.creak, cv.n)) {
        emo_rasp r = d->rasp;
        r.eff = eff;
        dvec yc = emo_psola(L->x, L->nx, sr, &tm, M, render_fn, &fc, phi, &r, seed + 1, L->p5, NULL);
        dvec c = emo_to_rate(cv.creak, cv.n, M, sr);
        for (i64 i = 0; i < M; i++) y.v[i] = y.v[i] * (1.0 - c.v[i]) + yc.v[i] * c.v[i];
        dv_free(&yc);
        dv_free(&c);
    }
    if (any_pos(cv.breath, cv.n)) {
        dvec b = emo_to_rate(cv.breath, cv.n, M, sr);
        dvec z = breath_mix(y.v, M, sr, b.v, &grains, seed, eff);
        dv_free(&y);
        dv_free(&b);
        y = z;
    }
    if (any_pos(cv.drive, cv.n)) {
        dvec dd = emo_to_rate(cv.drive, cv.n, M, sr);
        dvec sh = emo_shout(y.v, M, sr, d->drive_db);
        for (i64 i = 0; i < M; i++) y.v[i] = y.v[i] * (1.0 - dd.v[i]) + sh.v[i] * dd.v[i];
        dv_free(&dd);
        dv_free(&sh);
    }
    dvec g = emo_to_rate(cv.gain, cv.n, M, sr);
    for (i64 i = 0; i < M; i++) y.v[i] = y.v[i] * g.v[i];
    dv_free(&g);
    double ins = sqrt(dmax(k, 0.0));
    for (int q = 0; q < plan->nins; q++) {
        const dvec *s = &plan->ins[q].s;
        i64 i = fx_iround(plan->ins[q].t * sr), s0 = 0;
        if (i < 0) { s0 = -i; i = 0; }
        i64 j = imin(M, i + (s->n - s0));
        for (i64 p = i; p < j; p++) y.v[p] += s->v[s0 + p - i] * ins;
    }
    if (d->post == 1) {                 /* cry_tearful: a stuffed-up nose */
        emo_bqsec s[3] = { { BQ_PEAK, 260.0, 1.2, 4.0 }, { BQ_PEAK, dmin(1600.0, 0.15 * sr), 0.9, -5.0 },
                           { BQ_HSHELF, dmin(3500.0, 0.3 * sr), 0.7071067811865476, -6.0 } };
        dvec z = emo_bq(y.v, M, sr, s, 3);
        dv_free(&y);
        y = z;
    }
    free(grains.v);
    free(po);
    free(pi);
    curves_free(&cv);
    return y;
}

/* ============================================================================ the twelve designs */
static int lvl(int k, int K) { return K <= 1 ? 1 : (int)fx_iround(2.0 * k / (K - 1)); }

static void gw(emo_design *d, dvec s, double pre, double post) { gap_with(d->B, s, pre, post); }

/* ---------------------------------------------------------------- laughter */
static void lb_lead(emo_design *d) {
    bout_args a = BA();
    a.rate = 4.8; a.breath = 0.4; a.inhale_dur = 0.26;
    gw(d, bout(d->S, "ha", 5, 2.1 * d->f, 1.5 * d->f, &a), 0.0, 0.12);
}
static void lb_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)d; (void)nu;
    if (k == 0 && j == n - 1) { op->npl = 3; op->rate = 5.0; }
}
static void lb_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        bout_args a = BA();
        a.rate = 4.6; a.breath = 0.4; a.inhale_dur = 0.34; a.squeak = 0.25;
        gw(d, bout(d->S, "ha", 7, 2.3 * f, 1.3 * f, &a), 0.1, 0.15);
        a = BA();
        a.rate = 4.0; a.amp0 = 0.5; a.breath = 0.5; a.end_inhale = 0;
        gw(d, bout(d->S, "ha", 2, 1.5 * f, 1.3 * f, &a), 0.0, 0.05);
        gw(d, shaky_exhale(d->S, 0.55, 0.22, 6.0, 0.4, NULL), 0.0, 0.1);
    } else if (k == 0) {
        bout_args a = BA();
        a.rate = 5.0; a.breath = 0.4; a.inhale_dur = 0.24;
        gw(d, bout(d->S, "ha", 4, 2.0 * f, 1.5 * f, &a), 0.03, 0.1);
    } else {
        bout_args a = BA();
        a.rate = 5.0; a.breath = 0.45; a.end_inhale = 0;
        gw(d, bout(d->S, "ha", 2, 1.8 * f, 1.6 * f, &a), 0.03, 0.06);
    }
}
static void lb_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.12);
    for (int i = 0; i < d->B->nnuc; i++)
        if (d->B->nuc[i].npl) pulse_curves(cv, &d->B->nuc[i], 4.0, 3.0, 0.3);
}
static void laugh_between(emo_design *d) {
    d->nop = lb_nop; d->pop = lb_pop; d->lead = lb_lead; d->curves = lb_curves;
    build_run(d);
    d->exag = 1.25; d->formant_st = 0.6; d->base_semi = 2.0;
}

static void lt_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)d;
    if (nu->b - nu->a < 0.045) return;
    if (j == n - 1) { op->npl = 3; op->rate = 5.2; return; }
    if ((j + k) % 2 == 0) { op->npl = 2; op->rate = 5.4; }
}
static void lt_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        bout_args a = BA();
        a.rate = 5.0; a.breath = 0.45; a.inhale_dur = 0.3; a.squeak = 0.2;
        gw(d, bout(d->S, "ha", 6, 2.4 * f, 1.5 * f, &a), 0.06, 0.12);
    } else if (k == 0) {
        bout_args a = BA();
        a.rate = 6.0; a.amp0 = 0.7; a.breath = 0.45; a.dur_frac = 0.5; a.inhale_dur = 0.2;
        gw(d, bout(d->S, "he", 3, 2.4 * f, 2.1 * f, &a), 0.03, 0.08);
    } else {
        inhale_args a = IA();
        gw(d, inhale(d->S, 0.18, 0.25, &a), 0.03, 0.05);
    }
}
static void lt_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.25);
    for (int i = 0; i < d->B->nnuc; i++)
        if (d->B->nuc[i].npl) pulse_curves(cv, &d->B->nuc[i], 5.0, 3.5, 0.25);
}
static void laugh_through(emo_design *d) {
    d->nop = lt_nop; d->pop = lt_pop; d->curves = lt_curves;
    build_run(d);
    d->exag = 1.3; d->formant_st = 0.8; d->base_semi = 4.0;
}

static const char *const BELLY_SYLS[8] = { "uh", "ha", "ha", "ha", "ha", "ha", "ha", "ha" };
static void lbe_lead(emo_design *d) {
    double f = d->f, fs[8], amps[8];
    int n = 8;
    for (int i = 0; i < n; i++) fs[i] = f * (1.25 + 0.55 * sin(FX_PI * (i + 0.5) / n));
    for (int i = 0; i < n; i++) amps[i] = 0.45 + 0.55 * sin(FX_PI * (i + 0.7) / (n + 1));
    bout_args a = BA();
    a.rate = 4.0; a.breath = 0.35; a.fs = fs; a.amps = amps; a.dur_frac = 0.6; a.inhale_dur = 0.36; a.squeak = 0.15;
    a.syls = BELLY_SYLS; a.nsyls = 8;
    gw(d, bout(d->S, "ha", n, 0.0, 0.0, &a), 0.0, 0.1);
}
static void lbe_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)d; (void)nu;
    if (j == n - 1 && k % 2 == 0) { op->npl = 2; op->rate = 4.2; }
}
static void lbe_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        int n = 9;
        double fs[9], amps[9];
        for (int i = 0; i < n; i++) fs[i] = f * (1.6 + 0.5 * sin(FX_PI * (i + 1) / (n + 1)) - 0.04 * i);
        for (int i = 0; i < n; i++) amps[i] = 0.7 + 0.3 * sin(FX_PI * (i + 1) / (n + 1));
        bout_args a = BA();
        a.rate = 4.3; a.breath = 0.38; a.fs = fs; a.amps = amps; a.inhale_dur = 0.45; a.squeak = 0.5;
        gw(d, bout(d->S, "ha", n, 0.0, 0.0, &a), 0.08, 0.08);
        a = BA();
        a.rate = 4.0; a.amp0 = 0.7; a.breath = 0.42; a.inhale_dur = 0.3; a.squeak = 0.2;
        gw(d, bout(d->S, "ha", 5, 1.7 * f, 1.2 * f, &a), 0.0, 0.08);
        pulse_args p = PA();
        p.amp = 0.55; p.breath = 0.6; p.decay = 1.6; p.asp = 0.06;
        gw(d, pulse(d->S, "ah", 1.35 * f, 1.0 * f, 0.55, &p, NULL), 0.0, 0.1);
    } else if (k == 0) {
        bout_args a = BA();
        a.rate = 4.2; a.breath = 0.35; a.inhale_dur = 0.38; a.squeak = 0.2;
        gw(d, bout(d->S, "ha", 6, 1.9 * f, 1.3 * f, &a), 0.03, 0.1);
    } else {
        bout_args a = BA();
        a.rate = 4.2; a.breath = 0.4; a.end_inhale = 0;
        gw(d, bout(d->S, "ha", 3, 1.7 * f, 1.4 * f, &a), 0.03, 0.06);
    }
}
static void lbe_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.18);
    for (int i = 0; i < d->B->nnuc; i++)
        if (d->B->nuc[i].npl) pulse_curves(cv, &d->B->nuc[i], 3.0, 3.0, 0.3);
    tremor(cv, 0.25, 5.0, d->B->rng, 0.0, 0.0, 0, 0.0);
}
static void laugh_belly(emo_design *d) {
    d->nop = lbe_nop; d->pop = lbe_pop; d->lead = lbe_lead; d->curves = lbe_curves;
    build_run(d);
    d->exag = 1.2; d->formant_st = 0.3; d->base_semi = 3.0;
}

/* ---------------------------------------------------------------- hysterical */
static int hl_lvl_of(emo_design *d, int k, int j, int n) {
    return d->K > 1 ? lvl(k, d->K) : (int)fx_iround(2.0 * j / (double)(n - 1 > 1 ? n - 1 : 1));
}
static double hl_stretch(emo_design *d, int k) {
    static const double s[3] = { 1.0, 0.97, 0.9 };
    return s[lvl(k, d->K)];
}
static void hl_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    int lv = hl_lvl_of(d, k, j, n);
    if (lv == 1 && (j == 1 || j == n - 1)) { op->npl = 2; op->rate = 5.8; return; }
    if (lv == 2 && nu->b - nu->a >= 0.04) {
        op->npl = j == n - 1 ? 3 : 2;
        op->rate = 6.2;
        op->has_stretch_c = 1;
        op->stretch_c = 0.85;
    }
}
static const char *const HL_SYLS[5] = { "ha", "hi", "ha", "hi", "hi" };
static void hl_pop(emo_design *d, int k, int last) {
    double f = d->f;
    emo_synth *S = d->S;
    if (last) {
        int n = 10;
        double fs[10];
        for (int i = 0; i < n; i++) fs[i] = f * (3.0 - 0.09 * i);
        bout_args a = BA();
        a.rate = 5.6; a.breath = 0.5; a.fs = fs; a.amp0 = 1.0; a.amp_decay = 0.93; a.syls = HL_SYLS; a.nsyls = 5;
        a.inhale_dur = 0.34; a.squeak = 0.9;
        gw(d, bout(S, "hi", n, 0.0, 0.0, &a), 0.04, 0.06);
        a = BA();
        a.rate = 6.6; a.breath = 0.55; a.amp0 = 0.8; a.dur_frac = 0.5; a.inhale_dur = 0.3; a.squeak = 1.0;
        gw(d, bout(S, "hi", 6, 2.9 * f, 2.3 * f, &a), 0.0, 0.08);
        a = BA();
        a.rate = 5.0; a.breath = 0.6; a.amp0 = 0.45; a.end_inhale = 0;
        gw(d, bout(S, "he", 3, 2.0 * f, 1.8 * f, &a), 0.0, 0.05);
        gw(d, shaky_exhale(S, 0.6, 0.25, 7.0, 0.5, NULL), 0.0, 0.1);
    } else if (k == 0) {
        dvec p[4];
        p[0] = snort(S, 0.09, 0.35);
        p[1] = dv_zeros((i64)(0.17 * d->sr));
        p[2] = snort(S, 0.08, 0.3);
        p[3] = dv_zeros((i64)(0.12 * d->sr));
        dvec sn = dv_concat(p, 4);
        for (int i = 0; i < 4; i++) dv_free(&p[i]);
        gw(d, sn, 0.03, 0.05);
    } else {
        bout_args a = BA();
        a.rate = 6.5; a.breath = 0.45; a.dur_frac = 0.5; a.amp0 = 0.75; a.inhale_dur = 0.2; a.squeak = 0.4;
        gw(d, bout(S, "hi", 4, 2.7 * f, 2.4 * f, &a), 0.03, 0.06);
    }
}
static void hl_curves(emo_design *d, emo_curves *cv) {
    emo_build *B = d->B;
    int K = d->K;
    if (K > 1) {
        static const double SEMI[3] = { 1.0, 3.0, 6.0 }, BR[3] = { 0.08, 0.25, 0.45 };
        for (int k = 0; k < B->nphr; k++) {
            double a = B->phr[k].a, b = B->phr[k].b;
            int lv = lvl(k, K);
            cv_ramp(cv, cv->semi, a - 0.05, b + 0.05, SEMI[lv], SEMI[lv] + 1.0, 0.08);
            cv_ramp(cv, cv->breath, a - 0.05, b + 0.05, BR[lv], BR[lv], 0.08);
        }
    } else {
        double a = B->phr[0].a, b = B->phr[0].b;
        cv_ramp(cv, cv->semi, a - 0.05, b + 0.05, 1.0, 7.0, 0.08);
        cv_ramp(cv, cv->breath, a - 0.05, b + 0.05, 0.08, 0.45, 0.08);
    }
    for (int i = 0; i < B->nnuc; i++) {
        const emo_rec *r = &B->nuc[i];
        if (r->npl) pulse_curves(cv, r, 4.0 + 1.5 * hl_lvl_of(d, r->k, r->j, r->n), 3.0, 0.25);
    }
    tremor(cv, 0.2, 7.0, B->rng, 0.05, B->phr[0].a, 0, 0.0);
}
static void hyst_losing_it(emo_design *d) {
    d->stretch = hl_stretch; d->nop = hl_nop; d->pop = hl_pop; d->curves = hl_curves;
    build_run(d);
    d->exag = 1.3; d->formant_st = 0.7; d->base_semi = 0.0;
}

static dvec gig_fit(emo_design *d, int n, double amp, double hi) {
    bout_args a = BA();
    a.rate = 7.2; a.breath = 0.4; a.dur_frac = 0.45; a.drop_st = 2.0; a.amp0 = amp; a.end_inhale = 0; a.accel = 0.2;
    return bout(d->S, "hi", n, hi * d->f, (hi - 0.4) * d->f, &a);
}
static double hg_stretch(emo_design *d, int k) { (void)d; (void)k; return 0.9; }
static void hg_lead(emo_design *d) {
    gw(d, gig_fit(d, 4, 0.75, 3.0), 0.0, 0.03);
    inhale_args a = IA();
    a.squeak = 0.3; a.sq0 = 3.2 * d->f; a.sq1 = 3.6 * d->f;
    gw(d, inhale(d->S, 0.15, 0.3, &a), 0.0, 0.06);
}
static void hg_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)nu;
    if (j == 1 && n > 2) { op->has_ga = 1; op->ga = gig_fit(d, 3, 0.6, 3.1); op->ga_post = 0.04; return; }
    if (k == d->K - 1 && j == n - 2) { op->has_ga = 1; op->ga = gig_fit(d, 2, 0.55, 3.2); op->ga_post = 0.03; }
}
static void hg_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        bout_args a = BA();
        a.rate = 7.0; a.breath = 0.45; a.dur_frac = 0.45; a.drop_st = 2.0; a.accel = 0.25; a.inhale_dur = 0.24; a.squeak = 0.6;
        gw(d, bout(d->S, "hi", 8, 3.3 * f, 2.4 * f, &a), 0.04, 0.06);
        a = BA();
        a.rate = 6.0; a.breath = 0.5; a.amp0 = 0.45; a.dur_frac = 0.45; a.end_inhale = 0;
        gw(d, bout(d->S, "hi", 3, 2.7 * f, 2.5 * f, &a), 0.0, 0.08);
    } else if (k == 0) {
        gw(d, gig_fit(d, 5, 0.75, 3.1), 0.03, 0.02);
        inhale_args a = IA();
        a.squeak = 0.5; a.sq0 = 3.0 * f; a.sq1 = 3.5 * f;
        gw(d, inhale(d->S, 0.2, 0.3, &a), 0.0, 0.06);
    } else {
        gw(d, gig_fit(d, 3, 0.65, 3.0), 0.03, 0.05);
    }
}
static void hg_curves(emo_design *d, emo_curves *cv) {
    static const double xs[3] = { 0.0, 0.6, 1.0 }, ys[3] = { -0.5, 1.5, 2.5 };
    cv_fill(cv->breath, cv, 0.22);
    for (int i = 0; i < d->B->nnuc; i++) semi_shape(cv, d->B->nuc[i].oa, d->B->nuc[i].ob, xs, ys, 3);
    tremor(cv, 0.25, 8.0, d->B->rng, 0.08, 0.0, 0, 0.0);
}
static void hyst_giggle_fit(emo_design *d) {
    d->stretch = hg_stretch; d->nop = hg_nop; d->pop = hg_pop; d->lead = hg_lead; d->curves = hg_curves;
    build_run(d);
    d->exag = 1.4; d->formant_st = 1.0; d->base_semi = 4.5;
}

static dvec wheeze(emo_design *d, double dur, double lv) {
    inhale_args a = IA();
    a.squeak = 1.2; a.sq0 = 4.2 * d->f; a.sq1 = 4.9 * d->f; a.env = &d->S->env_i;
    return inhale(d->S, dur, lv, &a);
}
static double hw_stretch(emo_design *d, int k) { (void)d; (void)k; return 0.95; }
static void hw_lead(emo_design *d) {
    gw(d, air_pulses(d->S, 4, 5.2, 0.5, 0.9), 0.0, 0.0);
    gw(d, wheeze(d, 0.26, 0.35), 0.0, 0.08);
}
static void hw_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)nu;
    if (j == 1 && n > 2) { op->has_ga = 1; op->ga = wheeze(d, 0.18, 0.3); op->ga_post = 0.03; return; }
    if (k == d->K - 1 && j == n - 2) {
        dvec p[2];
        p[0] = air_pulses(d->S, 2, 6.0, 0.45, 0.9);
        p[1] = wheeze(d, 0.16, 0.3);
        op->has_ga = 1;
        op->ga = dv_concat(p, 2);
        dv_free(&p[0]); dv_free(&p[1]);
        op->ga_post = 0.03;
    }
}
static void hw_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        gw(d, air_pulses(d->S, 7, 5.6, 0.55, 0.93), 0.05, 0.0);
        gw(d, wheeze(d, 0.3, 0.4), 0.0, 0.05);
        gw(d, air_pulses(d->S, 5, 5.0, 0.45, 0.9), 0.0, 0.0);
        gw(d, wheeze(d, 0.26, 0.35), 0.0, 0.1);
        pulse_args p = PA();
        p.amp = 0.5; p.breath = 0.65; p.decay = 1.5; p.asp = 0.08;
        gw(d, pulse(d->S, "ho", 1.9 * f, 1.3 * f, 0.5, &p, NULL), 0.0, 0.1);
    } else if (k == 0) {
        gw(d, air_pulses(d->S, 5, 5.5, 0.5, 0.9), 0.03, 0.0);
        gw(d, wheeze(d, 0.25, 0.35), 0.0, 0.06);
    } else {
        gw(d, wheeze(d, 0.2, 0.3), 0.03, 0.05);
    }
}
static void hw_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.35);
    cv_fill(cv->drive, cv, 0.35);
    tremor(cv, 0.35, 9.0, d->B->rng, 0.15, 0.0, 0, 0.0);
}
static void hyst_wheezing(emo_design *d) {
    d->stretch = hw_stretch; d->nop = hw_nop; d->pop = hw_pop; d->lead = hw_lead; d->curves = hw_curves;
    build_run(d);
    d->exag = 0.8; d->formant_st = 0.9; d->base_semi = 5.0; d->drive_db = 8.0;
}

/* ---------------------------------------------------------------- crying */
static dvec sobs_a(emo_design *d, int n, double amp) {
    bout_args a = BA();
    a.rate = 3.2; a.breath = 0.6; a.dur_frac = 0.55; a.drop_st = -1.5; a.amp0 = amp; a.amp_decay = 0.85; a.creak = 0.35;
    a.end_inhale = 0; a.decay = 3.5; a.asp = 0.04;
    return bout(d->S, "uh", n, 2.0 * d->f, 1.7 * d->f, &a);
}
static double cs_stretch(emo_design *d, int k) { (void)d; (void)k; return 1.15; }
static void cs_lead(emo_design *d) {
    double f = d->f;
    gw(d, sob_inhale(d->S, 3, 0.4, 0.8, 3.6 * f, 4.4 * f), 0.0, 0.05);
    gw(d, shaky_exhale(d->S, 0.4, 0.22, 8.0, 0.7, NULL), 0.0, 0.08);
}
static void cs_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)nu;
    if (j == n - 1) op->hold = k == d->K - 1 ? 0.65 : 0.5;
}
static void cs_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        gw(d, sobs_a(d, 4, 0.85), 0.05, 0.02);
        gw(d, sob_inhale(d->S, 4, 0.42, 0.9, 3.6 * f, 4.6 * f), 0.0, 0.05);
        gw(d, shaky_exhale(d->S, 1.0, 0.3, 7.5, 0.8, NULL), 0.0, 0.15);
        gw(d, sniff(d->S, 0.18, 0.28, 0.7), 0.0, 0.1);
    } else if (k == 0) {
        gw(d, sobs_a(d, 3, 0.8), 0.03, 0.02);
        gw(d, sob_inhale(d->S, 3, 0.38, 0.7, 3.4 * f, 4.2 * f), 0.0, 0.1);
    } else {
        gw(d, sniff(d->S, 0.2, 0.3, 0.6), 0.03, 0.08);
        inhale_args a = IA();
        a.squeak = 0.3; a.sq0 = 3.3 * f; a.sq1 = 3.8 * f;
        gw(d, inhale(d->S, 0.3, 0.3, &a), 0.0, 0.08);
    }
}
static void cs_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.3);
    tremor(cv, 0.45, 6.0, d->B->rng, 0.2, 0.0, 0, 0.0);
    for (int i = 0; i < d->B->nnuc; i++) {
        const emo_rec *r = &d->B->nuc[i];
        if (r->j == 1) voice_break(cv, r->oa + 0.02, 0.13, 7.0);
        if (r->j == 2 && r->n > 3) {
            catch_(cv, r->oa - 0.01, 0.05);
            voice_break(cv, r->oa + 0.05, 0.1, 4.0);
        }
        if (r->last) {
            double a = r->oa, b = r->ob;
            static const double xs[3] = { 0.0, 0.3, 1.0 }, ys[3] = { 1.5, 2.5, -4.0 };
            semi_shape(cv, a, b, xs, ys, 3);
            cv_ramp(cv, cv->gain, a, b, 1.0, 0.55, 0.04);
            cv_ramp(cv, cv->breath, a, b, 0.35, 0.7, 0.04);
            cv_ramp(cv, cv->creak, a + 0.3 * (b - a), b, 0.15, 0.4, 0.05);
        }
    }
}
static void cry_sobbing(emo_design *d) {
    d->stretch = cs_stretch; d->nop = cs_nop; d->pop = cs_pop; d->lead = cs_lead; d->curves = cs_curves;
    build_run(d);
    d->exag = 1.15; d->formant_st = 0.0; d->base_semi = 3.0;
    d->has_rasp = 1;
    d->rasp.jitter = 0.02; d->rasp.shimmer = 2.0; d->rasp.creak = 0.7; d->rasp.eff = 0;
}

static dvec slow_inhale_wobble(emo_design *d, double dur, double level, double depth, double rate) {
    inhale_args a = IA();
    a.slow = 1;
    dvec y = inhale(d->S, dur, level, &a);
    dvec sn = emo_smooth_noise(y.n, d->sr, rate, d->B->rng);
    for (i64 i = 0; i < y.n; i++) {
        double g = 1.0 + depth * sn.v[i];
        y.v[i] *= g < 0.2 ? 0.2 : g > 2.0 ? 2.0 : g;
    }
    dv_free(&sn);
    return y;
}
static double ct_stretch(emo_design *d, int k) { (void)d; (void)k; return 1.25; }
static void ct_lead(emo_design *d) { gw(d, slow_inhale_wobble(d, 0.5, 0.25, 0.5, 9.0), 0.0, 0.12); }
static void ct_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)d; (void)k; (void)nu;
    if (j == n - 1) op->hold = 0.35;
}
static void ct_pop(emo_design *d, int k, int last) {
    if (last) {
        gw(d, shaky_exhale(d->S, 1.2, 0.26, 7.0, 0.55, NULL), 0.25, 0.25);
        gw(d, sniff(d->S, 0.18, 0.24, 0.9), 0.0, 0.1);
    } else if (k == 0) {
        gw(d, sniff(d->S, 0.17, 0.26, 0.8), 0.15, 0.12);
        gw(d, sniff(d->S, 0.13, 0.2, 0.8), 0.0, 0.25);
        gw(d, slow_inhale_wobble(d, 0.42, 0.22, 0.6, 10.0), 0.0, 0.1);
    } else {
        gw(d, sniff(d->S, 0.16, 0.24, 0.8), 0.1, 0.15);
    }
}
static void ct_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.45);
    cv_fill(cv->gain, cv, 0.8);
    tremor(cv, 0.3, 5.5, d->B->rng, 0.15, 0.0, 0, 0.0);
    for (int i = 0; i < d->B->nnuc; i++) {
        const emo_rec *r = &d->B->nuc[i];
        if (r->j == 2 && r->n > 3) catch_(cv, r->oa - 0.005, 0.035);
        if (r->last) {
            double a = r->syl_a, b = r->syl_b;
            static const double xs[2] = { 0.0, 1.0 }, ys[2] = { 0.5, -3.5 };
            semi_shape(cv, a, b, xs, ys, 2);
            cv_ramp(cv, cv->gain, a, b, 0.8, 0.35, 0.05);
            cv_ramp(cv, cv->breath, a, b, 0.45, 0.8, 0.05);
        }
    }
}
static void cry_tearful(emo_design *d) {
    d->stretch = ct_stretch; d->nop = ct_nop; d->pop = ct_pop; d->lead = ct_lead; d->curves = ct_curves;
    build_run(d);
    d->exag = 0.85; d->formant_st = 0.0; d->base_semi = 1.5; d->post = 1;
}

static dvec sobs_c(emo_design *d, int n, double amp) {
    bout_args a = BA();
    a.rate = 3.6; a.breath = 0.5; a.dur_frac = 0.55; a.drop_st = -1.0; a.amp0 = amp; a.amp_decay = 0.88; a.creak = 0.25;
    a.end_inhale = 0; a.decay = 3.0;
    return bout(d->S, "uh", n, 2.4 * d->f, 2.0 * d->f, &a);
}
static int strongest(emo_design *d, int k) {
    emo_nuc *ns = (emo_nuc *)fx_calloc((size_t)d->L->nnuc + 1, sizeof(emo_nuc));
    int m = emo_nuclei_in(d->L, k, ns), best = 0, have = 0;
    double bv = 0.0;
    for (int i = 0; i < m; i++) {
        double v = (ns[i].b - ns[i].a) * pow(10.0, ns[i].lv / 20.0);
        if (!have || v > bv) { best = i; bv = v; have = 1; }
    }
    free(ns);
    return best;
}
static dvec gasp(emo_design *d) {
    inhale_args a = IA();
    a.squeak = 1.0; a.sq0 = 3.8 * d->f; a.sq1 = 4.8 * d->f;
    return inhale(d->S, 0.4, 0.42, &a);
}
static double cb_stretch(emo_design *d, int k) { (void)d; (void)k; return 1.1; }
static void cb_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)nu;
    if (j == strongest(d, k)) { op->hold = (0 < k && k < d->K - 1) ? 0.7 : 0.95; return; }
    if (j == n - 1) op->hold = 0.45;
}
static void cb_lead(emo_design *d) { gw(d, gasp(d), 0.0, 0.06); }
static void cb_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (!last) {
        gw(d, sobs_c(d, k == 0 ? 3 : 2, 0.9), 0.03, 0.0);
        gw(d, gasp(d), 0.04, 0.08);
    } else {
        gw(d, sobs_c(d, 4, 0.9), 0.04, 0.0);
        gw(d, gasp(d), 0.04, 0.05);
        pulse_args p = PA();
        p.amp = 1.0; p.breath = 0.35; p.decay = 1.2; p.asp = 0.05; p.contour = 1; p.vib = 1; p.vib_depth = 0.6;
        p.vib_rate = 5.5; p.creak = 0.15;
        gw(d, pulse(d->S, "aw", 2.6 * f, 1.5 * f, 1.3, &p, NULL), 0.0, 0.08);
        gw(d, sob_inhale(d->S, 3, 0.4, 1.0, 3.8 * f, 4.6 * f), 0.0, 0.1);
    }
}
static void cb_curves(emo_design *d, emo_curves *cv) {
    cv_fill(cv->breath, cv, 0.25);
    cv_fill(cv->drive, cv, 0.3);
    dvec sn = emo_smooth_noise(cv->n, EMO_CR, 4.0, d->B->rng);
    for (i64 i = 0; i < cv->n; i++) {
        double t = (double)i / EMO_CR;
        cv->semi[i] += 0.55 * sin(FX_TWO_PI * 5.5 * t) + 0.35 * sn.v[i];
    }
    dv_free(&sn);
    for (int i = 0; i < d->B->nnuc; i++) {
        const emo_rec *r = &d->B->nuc[i];
        double a = r->oa, b = r->ob;
        if (b - a > 0.5) {
            static const double xs[4] = { 0.0, 0.25, 0.45, 1.0 }, ys[4] = { 0.0, 4.0, 5.0, -5.0 };
            semi_shape(cv, a, b, xs, ys, 4);
            voice_break(cv, a + 0.42 * (b - a), 0.16, 6.0);
            cv_ramp(cv, cv->gain, a, b, 1.15, 0.7, 0.05);
            cv_ramp(cv, cv->drive, a, b, 0.5, 0.2, 0.05);
        } else if (r->last) {
            static const double xs[2] = { 0.0, 1.0 }, ys[2] = { 1.0, -4.0 };
            semi_shape(cv, a, b, xs, ys, 2);
            cv_ramp(cv, cv->breath, a, b, 0.3, 0.6, 0.04);
        }
    }
}
static void cry_bawling(emo_design *d) {
    d->stretch = cb_stretch; d->nop = cb_nop; d->pop = cb_pop; d->lead = cb_lead; d->curves = cb_curves;
    build_run(d);
    d->exag = 1.3; d->formant_st = 0.3; d->base_semi = 6.0; d->drive_db = 7.0;
}

/* ---------------------------------------------------------------- deranged */
enum { SH_RISE, SH_FALL, SH_ARCH, SH_DIP, SH_HIGH, SH_LOW, SH_ZIG };
static const int SHAPE_N[7] = { 2, 2, 3, 3, 2, 2, 4 };
static const double SHAPE_X[7][4] = { { 0.0, 1.0 }, { 0.0, 1.0 }, { 0.0, 0.5, 1.0 }, { 0.0, 0.5, 1.0 }, { 0.0, 1.0 }, { 0.0, 1.0 },
                                      { 0.0, 0.33, 0.66, 1.0 } };
static const double SHAPE_Y[7][4] = { { -1.0, 9.0 }, { 8.0, -5.0 }, { -2.0, 9.0, -3.0 }, { 5.0, -5.0, 6.0 }, { 10.0, 11.0 },
                                      { -4.0, -5.0 }, { 6.0, -4.0, 7.0, -3.0 } };
static const int UNHINGED_ORDER[18] = { SH_RISE, SH_LOW, SH_ARCH, SH_HIGH, SH_FALL, SH_ZIG, SH_DIP, SH_RISE, SH_FALL, SH_HIGH,
                                        SH_LOW, SH_ARCH, SH_ZIG, SH_RISE, SH_DIP, SH_FALL, SH_HIGH, SH_ARCH };
static const double UNHINGED_STRETCH[18] = { 0.7, 1.0, 2.6, 0.6, 1.0, 1.8, 0.65, 1.2, 0.6, 2.2, 0.7, 1.9, 0.6, 1.0, 2.4, 0.8, 1.0, 1.5 };

static void du_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)k; (void)j; (void)n;
    int gi = d->B->nnuc;
    double s = UNHINGED_STRETCH[gi % 18];
    if (s >= 2.0) op->hold = (nu->b - nu->a) * s;
    else {
        op->has_stretch = 1;
        op->stretch = s;
        op->has_stretch_c = 1;
        op->stretch_c = s < 1.0 ? 0.8 : 1.0;
    }
    if (gi == 0) {
        dvec p[4] = { d->v[0], d->v[2], d->v[1], d->v[2] };
        op->has_gb = 1;
        op->gb = dv_concat(p, 4);
        op->gb_post = 0.0;
    }
}
static const char *const CACKLE_SYLS[6] = { "he", "he", "ha", "he", "ha", "ha" };
static void du_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        int n = 12;
        double fs[12], amp = 0.9;
        for (int i = 0; i < n; i++)
            fs[i] = f * (1.3 + 1.3 * sin(FX_PI * dmin(1.0, (i + 1) / (0.7 * n)) / 2.0) - (0.5 * dmax(0.0, i - 0.7 * n) / (0.3 * n)));
        bout_args a = BA();
        a.rate = 6.6; a.breath = 0.3; a.fs = fs; a.amp0 = amp; a.amp_decay = 0.97; a.dur_frac = 0.5; a.drop_st = 1.5;
        a.creak = 0.35; a.accel = 0.35; a.syls = CACKLE_SYLS; a.nsyls = 6; a.inhale_dur = 0.22; a.squeak = 0.4;
        gw(d, bout(d->S, "he", n, 0.0, 0.0, &a), 0.1, 0.05);
        a = BA();
        a.rate = 3.5; a.amp0 = 0.6; a.breath = 0.3; a.creak = 0.3; a.end_inhale = 0;
        gw(d, bout(d->S, "ha", 2, 1.6 * f, 1.3 * f, &a), 0.0, 0.1);
    } else if (k == 0) {
        bout_args a = BA();
        a.rate = 8.0; a.breath = 0.25; a.dur_frac = 0.5; a.creak = 0.5; a.amp0 = 0.7; a.end_inhale = 0;
        gw(d, bout(d->S, "he", 3, 1.5 * f, 1.4 * f, &a), 0.03, 0.08);
    } else {
        inhale_args a = IA();
        a.env = &d->S->env_i;
        gw(d, inhale(d->S, 0.2, 0.45, &a), 0.03, 0.05);
    }
}
static void du_curves(emo_design *d, emo_curves *cv) {
    emo_build *B = d->B;
    for (int i = 0; i < B->nnuc; i++) {
        int sh = UNHINGED_ORDER[i % 18];
        semi_shape(cv, B->nuc[i].syl_a, B->nuc[i].syl_b, SHAPE_X[sh], SHAPE_Y[sh], SHAPE_N[sh]);
    }
    if (B->nnuc) {
        const emo_rec *w = &B->nuc[B->nnuc - 1 < 4 ? B->nnuc - 1 : 4];
        cv_ramp(cv, cv->breath, w->syl_a, w->syl_b, 1.0, 1.0, 0.02);
        cv_ramp(cv, cv->gain, w->syl_a, w->syl_b, 0.6, 0.6, 0.02);
        int want = d->K - 1 < 1 ? d->K - 1 : 1, li = -1;
        for (int i = 0; i < B->nnuc; i++) if (B->nuc[i].k == want) li = i;
        if (li >= 0) {
            double a = B->nuc[li].syl_a, b = B->nuc[li].syl_b;
            cv_ramp(cv, cv->drive, a, b, 1.0, 1.0, 0.02);
            cv_ramp(cv, cv->gain, a, b, 1.5, 1.5, 0.02);
        }
    }
    tremor(cv, 0.3, 7.0, B->rng, 0.0, 0.0, 0, 0.0);
}
static void der_unhinged(emo_design *d) {
    const emo_line *L = d->L;
    emo_nuc first = L->nuc[0];
    double stut_a = dmax(L->spans[0].a - 0.01, first.a - 0.06);
    double stut_b = first.a + 0.6 * (first.b - first.a);
    d->v[0] = span_copy(d->B, stut_a, stut_b, 4.0, 3.0, 1.0, 1.0);
    d->v[1] = span_copy(d->B, stut_a, stut_b, 9.0, -2.0, 1.0, 1.0);
    d->v[2] = dv_zeros((i64)(0.07 * d->sr));
    d->has[0] = d->has[1] = d->has[2] = 1;
    d->nop = du_nop; d->pop = du_pop; d->curves = du_curves;
    build_run(d);
    d->exag = 1.5; d->formant_st = 0.0; d->base_semi = 1.0; d->drive_db = 12.0;
}

static double dc_stretch(emo_design *d, int k) { return k == d->K - 1 ? 1.0 : 1.35; }
static dvec slow_inhale_u(emo_design *d, double dur, double level) {
    inhale_args a = IA();
    a.slow = 1;
    a.env = &d->S->env_u;
    return inhale(d->S, dur, level, &a);
}
static void dc_lead(emo_design *d) { gw(d, slow_inhale_u(d, 0.6, 0.3), 0.0, 0.15); }
static void dc_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)nu;
    if (k == d->K - 1 && j == n - 1) { op->has_stretch = 1; op->stretch = 1.0; op->has_stretch_c = 1; op->stretch_c = 1.0; return; }
    if (j == n - 1) op->hold = 0.45;
}
static void dc_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        bout_args a = BA();
        a.rate = 4.5; a.breath = 0.35; a.amp0 = 0.55; a.amp_decay = 0.9; a.creak = 0.6; a.dur_frac = 0.55; a.end_inhale = 0;
        dvec chuckle = bout(d->S, "he", 4, 0.95 * f, 0.85 * f, &a);
        gw(d, chuckle, 0.45, 0.05);
        gw(d, shaky_exhale(d->S, 0.7, 0.2, 3.0, 0.2, &d->S->env_u), 0.0, 0.1);
    } else if (k == 0) {
        gw(d, shaky_exhale(d->S, 0.7, 0.3, 3.0, 0.2, &d->S->env_u), 0.1, 0.05);
        gw(d, slow_inhale_u(d, 0.6, 0.28), 0.0, 0.12);
    } else {
        gw(d, slow_inhale_u(d, 0.5, 0.26), 0.15, 0.12);
    }
}
static void dc_curves(emo_design *d, emo_curves *cv) {
    emo_build *B = d->B;
    int K = d->K;
    cv_fill(cv->creak, cv, 0.65);
    for (int i = 0; i < B->nnuc; i++) {
        const emo_rec *r = &B->nuc[i];
        if (r->k < K - 1 && i % 2 == 1) {
            cv_ramp(cv, cv->breath, r->syl_a, r->syl_b, 0.9, 0.9, 0.03);
            cv_ramp(cv, cv->gain, r->syl_a, r->syl_b, 0.75, 0.75, 0.03);
        }
    }
    int *p2 = (int *)fx_calloc((size_t)B->nnuc + 1, sizeof(int)), n2 = 0;
    for (int i = 0; i < B->nnuc; i++) if (B->nuc[i].k == K - 1) p2[n2++] = i;
    int nshout = n2 >= 3 ? 2 : 1;
    for (int i = 0; i < n2 - nshout; i++) {
        const emo_rec *r = &B->nuc[p2[i]];
        double xs[3] = { 0.0, 0.5, 1.0 }, ys[3] = { 0.0, i % 2 == 0 ? 6.0 : -2.0, i % 2 == 0 ? 2.0 : 0.0 };
        semi_shape(cv, r->syl_a, r->syl_b, xs, ys, 3);
        cv_ramp(cv, cv->creak, r->syl_a, r->syl_b, 0.3, 0.3, 0.03);
        cv_ramp(cv, cv->breath, r->syl_a, r->syl_b, 0.6, 0.6, 0.03);
        cv_ramp(cv, cv->gain, r->syl_a, r->syl_b, 0.8, 0.8, 0.03);
    }
    if (n2) {
        double a = B->nuc[p2[n2 - nshout]].syl_a, b = B->nuc[p2[n2 - 1]].syl_b;
        cv_ramp(cv, cv->semi, a, b, 12.0, 9.0, 0.015);
        cv_ramp(cv, cv->drive, a, b, 1.0, 1.0, 0.015);
        cv_ramp(cv, cv->gain, a, b, 2.0, 1.6, 0.015);
        cv_ramp(cv, cv->creak, a, b, 0.2, 0.2, 0.015);
        cv_ramp(cv, cv->breath, a, b, 0.0, 0.0, 0.015);
    }
    free(p2);
}
static void der_creepy(emo_design *d) {
    d->stretch = dc_stretch; d->nop = dc_nop; d->pop = dc_pop; d->lead = dc_lead; d->curves = dc_curves;
    build_run(d);
    d->exag = 0.7; d->formant_st = -0.8; d->base_semi = -3.0; d->drive_db = 14.0;
    d->has_rasp = 1;
    d->rasp.jitter = 0.03; d->rasp.shimmer = 2.5; d->rasp.creak = 0.85; d->rasp.eff = 0;
}

static double dm_stretch(emo_design *d, int k) { (void)d; (void)k; return 0.78; }
static dvec gig_manic(emo_design *d, int n, double amp) {
    bout_args a = BA();
    a.rate = 7.5; a.breath = 0.35; a.dur_frac = 0.45; a.drop_st = 2.0; a.amp0 = amp; a.end_inhale = 0;
    return bout(d->S, "hi", n, 3.0 * d->f, 2.8 * d->f, &a);
}
static void dm_nop(emo_design *d, int k, int j, int n, const emo_nuc *nu, emo_op *op) {
    (void)n; (void)nu;
    if ((k == 0 && j == 2) || (0 < k && k < d->K - 1 && j == 1)) {
        op->has_ga = 1;
        op->ga = gig_manic(d, 2, 0.6);
        op->ga_post = 0.02;
    }
}
static void dm_pop(emo_design *d, int k, int last) {
    double f = d->f;
    if (last) {
        if (d->has[1]) {
            gw(d, dv_from(d->v[1].v, d->v[1].n), 0.03, 0.02);
            gw(d, dv_from(d->v[2].v, d->v[2].n), 0.0, 0.03);
        }
        bout_args a = BA();
        a.rate = 7.5; a.breath = 0.4; a.dur_frac = 0.45; a.drop_st = 2.0; a.amp0 = 0.8; a.end_inhale = 0; a.accel = 0.3;
        gw(d, bout(d->S, "hi", 5, 3.2 * f, 2.6 * f, &a), 0.0, 0.0);
    } else if (k == 0) {
        if (d->has[0]) gw(d, dv_from(d->v[0].v, d->v[0].n), 0.04, 0.03);
        gw(d, pant(d->S, 4, 0.32, 5.5), 0.0, 0.03);
    } else {
        gw(d, pant(d->S, 2, 0.3, 5.5), 0.0, 0.02);
    }
}
static void dm_curves(emo_design *d, emo_curves *cv) {
    emo_build *B = d->B;
    cv_fill(cv->breath, cv, 0.12);
    for (int i = 0; i < B->nnuc; i++) {
        double j0 = -4.0 + 9.0 * er_uniform(B->jumps);
        double j1 = j0 + (-4.0 + 8.0 * er_uniform(B->jumps));
        double xs[4] = { 0.0, 0.15, 0.85, 1.0 }, ys[4] = { j0, j0, j1, j1 };
        semi_shape(cv, B->nuc[i].syl_a, B->nuc[i].syl_b, xs, ys, 4);
    }
    tremor(cv, 0.2, 9.0, B->rng, 0.1, 0.0, 0, 0.0);
}
static double manic_from(emo_design *d, const emo_nuc *p, int m) {
    return m >= 3 ? emo_cut_point(d->L, p[m - 3].b, p[m - 2].a) : p[m - 1].a - 0.1;
}
static void der_manic(emo_design *d) {
    const emo_line *L = d->L;
    int K = d->K;
    emo_nuc *p0 = (emo_nuc *)fx_calloc((size_t)L->nnuc + 1, sizeof(emo_nuc)), *pl = (emo_nuc *)fx_calloc((size_t)L->nnuc + 1, sizeof(emo_nuc));
    int m0 = emo_nuclei_in(L, 0, p0), ml = emo_nuclei_in(L, K - 1, pl);
    if (m0) {
        double a = manic_from(d, p0, m0);
        d->v[0] = span_copy(d->B, a, L->spans[0].b, 7.0, 2.0, 0.8, 1.4);
        d->has[0] = 1;
    }
    if (ml) {
        double a = manic_from(d, pl, ml);
        d->v[1] = span_copy(d->B, a, L->spans[K - 1].b, 6.0, -3.0, 0.75, 1.4);
        d->v[2] = span_copy(d->B, a, L->spans[K - 1].b, 11.0, -5.0, 0.85, 1.4);
        d->has[1] = d->has[2] = 1;
    }
    free(p0);
    free(pl);
    d->stretch = dm_stretch; d->nop = dm_nop; d->pop = dm_pop; d->curves = dm_curves;
    d->keep_tail = 0.05;
    build_run(d);
    d->exag = 1.5; d->formant_st = 0.6; d->base_semi = 4.0;
}

typedef void (*emo_design_fn)(emo_design *d);
static const emo_design_fn DESIGNS[4][3] = {
    { laugh_between, laugh_through, laugh_belly },
    { hyst_losing_it, hyst_giggle_fit, hyst_wheezing },
    { cry_sobbing, cry_tearful, cry_bawling },
    { der_unhinged, der_creepy, der_manic },
};

int emo_effect_id(const char *name) {
    if (!name) return -1;
    if (!strcmp(name, "laughter")) return EMO_LAUGHTER;
    if (!strcmp(name, "hysterical")) return EMO_HYSTERICAL;
    if (!strcmp(name, "crying")) return EMO_CRYING;
    if (!strcmp(name, "deranged")) return EMO_DERANGED;
    return -1;
}

/* ============================================================================ perform */
static void plan_map(const emo_plan *P, const emo_line *L, i64 n_out, emo_posmap *m) {
    int sr = L->sr;
    memset(m, 0, sizeof *m);
    m->n_in = L->n_in;
    m->n_out = n_out;
    double o = 0.0;
    for (int i = 0; i < P->nseg; i++) {
        const emo_pseg *s = &P->seg[i];
        emo_seg4 g = { (s->a - L->pad_s) * sr, (s->b - L->pad_s) * sr, dmin(o * sr, (double)n_out), dmin((o + s->L) * sr, (double)n_out) };
        EMO_PUSH(m->s, m->n, m->cap, g);
        o += s->L;
    }
    if (m->n && m->s[m->n - 1].b < (double)L->n_in) {
        double end = m->s[m->n - 1].ob;
        emo_seg4 g = { m->s[m->n - 1].b, (double)L->n_in, end, end };
        EMO_PUSH(m->s, m->n, m->cap, g);
    }
}

static i64 identity_out(const double *x, i64 n, double **y, emo_posmap *map) {
    *y = (double *)fx_calloc((size_t)(n > 0 ? n : 1), sizeof(double));
    if (n > 0) memcpy(*y, x, (size_t)n * sizeof(double));
    emo_map_identity(map, n);
    return n;
}

i64 emo_perform(const double *x, i64 n, int sr, int effect, int style, double intensity, const char *text,
                const emo_kit *kit, u64 seed, int eff, double **y, emo_posmap *map) {
    if (n == 0 || effect < 0 || effect > 3 || style < 0 || style > 2) return identity_out(x, n, y, map);
    emo_line line;
    emo_line_init(&line, x, n, sr, text);
    if (!line.ok) {
        emo_line_free(&line);
        return identity_out(x, n, y, map);
    }
    emo_kit *own = NULL;
    const emo_kit *k = kit;
    if (!(kit && kit->n && kit->sr == sr)) k = own = emo_kit_from_line(&line);
    if (!k->n) {
        emo_kit_free(own);
        emo_line_free(&line);
        return identity_out(x, n, y, map);
    }
    seed &= 0xFFFFFFFFULL;
    emo_rand rs, rb, rj;
    er_init(&rs, seed, eff, 2);
    er_init(&rb, seed, eff, 1);
    er_init(&rj, seed, eff, 3);
    emo_synth S;
    synth_init(&S, &line, k, &rs, eff);
    emo_build B;
    memset(&B, 0, sizeof B);
    B.L = &line;
    B.K = k;
    B.S = &S;
    B.sr = sr;
    B.f = line.fref;
    B.P.cursor = line.pad_s;
    B.rng = &rb;
    B.jumps = &rj;
    B.K_phrases = line.nspan;
    emo_design d;
    memset(&d, 0, sizeof d);
    d.keep_lead = 0.12;
    d.keep_tail = 0.2;
    d.B = &B;
    d.S = &S;
    d.L = &line;
    d.f = B.f;
    d.K = B.K_phrases;
    d.sr = sr;
    d.exag = 1.0;
    d.drive_db = 9.0;
    DESIGNS[effect][style](&d);
    dvec out = render(&d, seed, eff, intensity / 100.0);
    emo_finish(out.v, out.n, sr, emo_active_rms(x, n, sr));
    plan_map(&B.P, &line, out.n, map);
    *y = out.v;
    i64 m = out.n;
    for (int i = 0; i < 4; i++) if (d.has[i]) dv_free(&d.v[i]);
    plan_free(&B.P);
    free(B.nuc);
    free(B.phr);
    synth_free(&S);
    emo_kit_free(own);
    emo_line_free(&line);
    return m;
}
