/* ws_engine.c - the Wave Synth's synthesizer (voiceforge/wavesynth/engine.py and dsp.py): a score in,
 * 16-bit sound out. Each function names its Python twin; the random draws come in the same order from the
 * same two generators (rng = default_rng(seed), trng = default_rng(seed + 1000)). */
#include "ws_internal.h"

typedef struct {
    ws_arena *m;
    const ws_settings *s;
    ws_rng *rng, *trng;
} ws_ctx;

/* ============================================================================ dsp.py */
static double *lfo_wave(ws_arena *m, int shape, double rate, i64 n, int fs, ws_rng *rng, double phase) {
    double *w = ws_arr(m, n);
    i64 i;
    if (shape == WS_SH_RANDOM || shape == WS_SH_SMOOTH) {
        i64 kmax = 0, nv;
        double *vals;
        for (i = 0; i < n; i++) {
            i64 k = (i64)floor(rate * ((double)i / (double)fs) + phase);
            if (i == 0 || k > kmax) kmax = k;
        }
        nv = n ? kmax + 2 : 1;
        if (nv < 1) nv = 1;
        vals = ws_arr(m, nv);
        for (i = 0; i < nv; i++) vals[i] = ws_rng_uniform(rng, -1.0, 1.0);
        for (i = 0; i < n; i++) {
            double x = rate * ((double)i / (double)fs) + phase;
            i64 k = (i64)floor(x), k1;
            if (k < 0) k += nv;                    /* numpy's negative indices */
            k1 = k + 1 < nv ? k + 1 : k + 1 - nv;
            if (shape == WS_SH_RANDOM) {
                w[i] = vals[k];
            } else {
                double frac = ws_mod1(x), ww = 0.5 - 0.5 * cos(WS_PI * frac);
                w[i] = vals[k] * (1 - ww) + vals[k1] * ww;
            }
        }
        ws_release(m, vals);
        return w;
    }
    for (i = 0; i < n; i++) {
        double ph = ws_mod1(rate * ((double)i / (double)fs) + phase);
        if (shape == WS_SH_SINE) w[i] = sin(WS_TWO_PI * ph);
        else if (shape == WS_SH_TRIANGLE) w[i] = 1.0 - 4.0 * fabs(ph - 0.5);
        else if (shape == WS_SH_SQUARE) w[i] = ph < 0.5 ? 1.0 : -1.0;
        else w[i] = 2.0 * ph - 1.0;
    }
    return w;
}

static double *held_random(ws_arena *m, i64 n, int fs, double seconds, ws_rng *rng) {
    i64 h = (i64)(seconds * fs), nv, i;
    double *v, *out;
    if (h < 1) h = 1;
    nv = n / h + 2;
    v = ws_arr(m, nv);
    for (i = 0; i < nv; i++) v[i] = ws_rng_uniform(rng, -1.0, 1.0);
    out = ws_arr(m, n);
    for (i = 0; i < n; i++) out[i] = v[i / h];
    ws_release(m, v);
    return out;
}

/* dsp.follow, in place */
static void follow(double *x, i64 n, int fs, double seconds) {
    double r = exp(-1.0 / (seconds * fs)), y = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        double v = x[i];
        y = v + r * (y - v);
        x[i] = y;
    }
}

/* dsp.resonator_coefs for one sample */
static void coefs(double F, double BW, int fs, double *A, double *B, double *C) {
    double lim = 0.45 * fs;
    if (F > lim) F = lim;
    if (BW < 20.0) BW = 20.0;
    *C = -exp(-2 * WS_PI * BW / fs);
    *B = 2 * exp(-WS_PI * BW / fs) * cos(2 * WS_PI * F / fs);
    *A = 1 - *B - *C;
}

/* dsp.peak_gain: |A / (1 - B z^-1 - C z^-2)| at the centre, numpy's complex arithmetic */
static double peak_gain(double A, double B, double C, double F, int fs) {
    double lim = 0.45 * fs, w, cr, ci, br, bi, c1r, c1i, c2r, c2i, dr, di, rat, scl, outr, outi;
    if (F > lim) F = lim;
    w = 2 * WS_PI * F / fs;
    cr = cos(w);
    ci = -sin(w);
    br = B * cr;                                   /* B * z1 */
    bi = B * ci;
    c1r = C * cr;                                  /* C * z1 * z1 */
    c1i = C * ci;
    c2r = c1r * cr - c1i * ci;
    c2i = c1r * ci + c1i * cr;
    dr = (1 - br) - c2r;
    di = (0 - bi) - c2i;
    if (fabs(dr) >= fabs(di)) {                    /* numpy's complex division (Smith) */
        if (dr == 0 && di == 0) return INFINITY;
        rat = di / dr;
        scl = 1.0 / (dr + di * rat);
        outr = (A + 0 * rat) * scl;
        outi = (0 - A * rat) * scl;
    } else {
        rat = dr / di;
        scl = 1.0 / (di + dr * rat);
        outr = (A * rat + 0) * scl;
        outi = (0 * rat - A) * scl;
    }
    return hypot(outr, outi);
}

/* dsp.run_resonator with per-sample coefficients (A, B, C arrays) or fixed ones, in place */
static void resonate(double *x, i64 n, const double *A, const double *B, const double *C) {
    double y1 = 0.0, y2 = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        double v = A[i] * x[i] + B[i] * y1 + C[i] * y2;
        y2 = y1;
        y1 = v;
        x[i] = v;
    }
}

static void resonate1(double *x, i64 n, double A, double B, double C) {
    double y1 = 0.0, y2 = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        double v = A * x[i] + B * y1 + C * y2;
        y2 = y1;
        y1 = v;
        x[i] = v;
    }
}

static double polyblep(double t, double dt) {
    double y = 0.0, x;
    if (t < dt) {
        x = t / dt;
        y = x + x - x * x - 1;
    }
    if (t > 1 - dt) {
        x = (t - 1) / dt;
        y = x * x + x + x + 1;
    }
    return y;
}

/* dsp.source_wave: duty is an array (one per sample) or NULL for duty0 */
static double *source_wave(ws_arena *m, int kind, const double *f0, i64 n, int fs, const double *duty, double duty0) {
    double *out = ws_arr(m, n), *ph = ws_arr(m, n), *dt = ws_arr(m, n), acc = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        dt[i] = ws_clip(f0[i] / fs, 1e-6, 0.5);
        acc += dt[i];                              /* np.cumsum */
        ph[i] = ws_mod1(acc);
    }
    if (kind == WS_SRC_GLOTTAL) {                  /* Rosenberg pulse, then the lips (a difference) */
        double tp = 0.42, tn = 0.16, prev = 0.0;
        for (i = 0; i < n; i++) {
            double p = ph[i], g;
            if (p < tp) g = 0.5 * (1 - cos(WS_PI * p / tp));
            else if (p < tp + tn) g = cos(WS_PI * (p - tp) / (2 * tn));
            else g = 0.0;
            out[i] = (g - prev) * 8.0;
            prev = g;
        }
    } else if (kind == WS_SRC_IMPULSE) {           /* one click per period, softened */
        double A, B, C, prev = 0.0;
        for (i = 1; i < n; i++)
            if (ph[i] - ph[i - 1] < 0) out[i] = 1.0;
        coefs(0.0, 100.0, fs, &A, &B, &C);
        resonate1(out, n, A, B, C);
        for (i = 0; i < n; i++) {
            double y = out[i];
            out[i] = (y - prev) * 6.0;
            prev = y;
        }
    } else if (kind == WS_SRC_SAW) {
        for (i = 0; i < n; i++) out[i] = (2 * ph[i] - 1 - polyblep(ph[i], dt[i])) * 0.6;
    } else if (kind == WS_SRC_SQUARE) {
        for (i = 0; i < n; i++) {
            double sq = (ph[i] < 0.5 ? 1.0 : -1.0) + polyblep(ph[i], dt[i]) - polyblep(ws_mod1(ph[i] + 0.5), dt[i]);
            out[i] = sq * 0.45;
        }
    } else if (kind == WS_SRC_PULSE) {
        for (i = 0; i < n; i++) {
            double d = duty ? duty[i] : duty0;
            out[i] = ((ph[i] < d ? 1.0 : 0.0) - d) * 0.8;
        }
    } else if (kind == WS_SRC_TRIANGLE) {
        for (i = 0; i < n; i++) out[i] = (1 - 4 * fabs(ph[i] - 0.5)) * 0.8;
    } else if (kind == WS_SRC_SINE) {
        for (i = 0; i < n; i++) out[i] = sin(2 * WS_PI * ph[i]);
    }                                              /* 'none': zeros */
    ws_release(m, ph);
    ws_release(m, dt);
    return out;
}

/* dsp.noise */
static double *noise(ws_arena *m, int kind, i64 n, int fs, ws_rng *rng) {
    double *out = ws_arr(m, n);
    i64 i;
    if (kind == WS_NZ_WHITE) {
        for (i = 0; i < n; i++) out[i] = ws_rng_normal(rng) * 0.5;
    } else {
        int tap = kind == WS_NZ_LFSR_SHORT ? 6 : 1;
        unsigned reg = 1;
        double clock = 0.9 * fs, acc = 0.0, bit = 1.0;
        for (i = 0; i < n; i++) {
            acc += clock / fs;
            while (acc >= 1.0) {
                unsigned fb;
                acc -= 1.0;
                fb = (reg ^ (reg >> tap)) & 1u;
                reg = (reg >> 1) | (fb << 14);
                bit = (reg & 1u) ? 1.0 : -1.0;
            }
            out[i] = bit * 0.5;
        }
    }
    return out;
}

/* dsp.svf, in place */
static void svf(ws_arena *m, double *x, i64 n, int fs, const double *cutoff, double resonance, int mode) {
    double k = 1.0 / (resonance > 0.5 ? resonance : 0.5), ic1 = 0.0, ic2 = 0.0;
    i64 i;
    (void)m;
    for (i = 0; i < n; i++) {
        double fc = ws_clip(cutoff[i], 20.0, 0.45 * fs), g = tan(WS_PI * fc / fs);
        double a1 = 1.0 / (1.0 + g * (g + k)), a2 = g * a1, a3 = g * a2;
        double xi = x[i], v3 = xi - ic2, v1 = a1 * ic1 + a2 * v3, v2 = ic2 + a2 * ic1 + a3 * v3, lo, bd, hi;
        ic1 = 2.0 * v1 - ic1;
        ic2 = 2.0 * v2 - ic2;
        lo = v2;
        bd = v1;
        if (mode == WS_FLT_LOWPASS) {
            x[i] = lo;
        } else if (mode == WS_FLT_BANDPASS) {
            x[i] = bd * k;                         /* unity gain at the centre */
        } else {
            hi = xi - k * bd - lo;
            x[i] = mode == WS_FLT_HIGHPASS ? hi : lo + hi;
        }
    }
}

/* dsp.delayed: y read delay samples back (fractional, linear), zero before the start: np.interp */
static double delayed_at(const double *y, const double *grid, i64 n, double idx, i64 *guess) {
    return ws_interp1(idx, grid, y, n, 0.0, 0.0, guess);
}

/* dsp.level, in place */
static void level(ws_arena *m, double *y, i64 n, double db) {
    double mx = n ? ws_max_abs(y, n) : 1, thr = 1e-4 * mx, rms = 1.0, g;
    i64 i, k = 0;
    double *live = ws_arr(m, n);
    for (i = 0; i < n; i++)
        if (fabs(y[i]) > thr) live[k++] = y[i];
    if (k) rms = sqrt(ws_mean_sq(live, k));
    ws_release(m, live);
    g = pow(10.0, db / 20.0) / (rms > 1e-9 ? rms : 1e-9);
    for (i = 0; i < n; i++) y[i] = y[i] * g;
}

/* dsp.soft_limit, in place */
static void soft_limit(double *y, i64 n) {
    double ceiling = 0.95, knee = 0.7, room = ceiling - knee;
    i64 i;
    for (i = 0; i < n; i++) {
        double a = fabs(y[i]);
        if (a > knee) {
            double sg = y[i] > 0 ? 1.0 : (y[i] < 0 ? -1.0 : 0.0);
            y[i] = sg * (knee + room * tanh((a - knee) / room));
        }
    }
}

/* dsp.dc_block, in place */
static void dc_block(double *y, i64 n, int fs) {
    double r = exp(-2 * WS_PI * 20.0 / fs), x1 = 0.0, y1 = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        double x = y[i];
        y1 = x - x1 + r * y1;
        x1 = x;
        y[i] = y1;
    }
}

/* ============================================================================ modulation */
/* engine.lfos: the sum of the LFOs aimed at target, each times its depth (NULL: none) */
static double *lfos(ws_arena *m, const ws_settings *s, int target, i64 n, int fs, ws_rng *rng) {
    double *out = NULL;
    int j;
    i64 i;
    for (j = 0; j < 2; j++) {
        const ws_lfo *d = &s->lfo[j];
        double *w;
        if (!d->on || d->target != target) continue;
        w = lfo_wave(m, d->shape, d->rate, n, fs, rng, d->phase);
        for (i = 0; i < n; i++) w[i] = w[i] * d->depth;
        if (!out) {
            out = w;
        } else {
            for (i = 0; i < n; i++) out[i] = out[i] + w[i];
            ws_release(m, w);
        }
    }
    return out;
}

/* engine.voiced_ramp */
static double *voiced_ramp(ws_arena *m, const double *av, i64 n, int fs, double delay, double fade) {
    double *out = ws_arr(m, n);
    i64 i = 0, d = (i64)(delay * fs), f = (i64)(fade * fs);
    if (f < 1) f = 1;
    while (i < n) {
        i64 j, k;
        if (!(av[i] > 0.25)) {
            i++;
            continue;
        }
        j = i;
        while (j < n && av[j] > 0.25) j++;
        for (k = 0; k < j - i; k++) out[i + k] = ws_clip((double)(k - d) / (double)f, 0.0, 1.0);
        i = j;
    }
    return out;
}

static int cmp_i64(const void *a, const void *b) {
    i64 x = *(const i64 *)a, y = *(const i64 *)b;
    return x < y ? -1 : x > y ? 1 : 0;
}

/* engine.creak_region */
static double *creak_region(ws_arena *m, const ws_score *sc, int fs) {
    i64 n = sc->n, nends = 0, i, prev = 0, L = (i64)(0.35 * fs), R = (i64)(0.12 * fs), last_v = -1, e_i;
    double *env = ws_arr(m, n);
    i64 *ends = (i64 *)ws_alloc(m, (size_t)sc->nph + 2, sizeof(i64)), *vi;
    i64 nvi = 0;
    if (R < 1) R = 1;
    for (i = 0; i < sc->nph; i++)
        if (sc->kind[i] == 'Q' && sc->sa[i] > 0) ends[nends++] = sc->sa[i];
    vi = (i64 *)ws_alloc(m, (size_t)(n ? n : 1), sizeof(i64));
    for (i = 0; i < n; i++)
        if (sc->AV[i] > 0.3) vi[nvi++] = i;
    if (nvi) last_v = vi[nvi - 1];
    if (nvi) ends[nends++] = last_v + 1;
    qsort(ends, (size_t)nends, sizeof(i64), cmp_i64);
    {                                              /* sorted(set(ends)) */
        i64 w = 0;
        for (i = 0; i < nends; i++)
            if (w == 0 || ends[i] != ends[w - 1]) ends[w++] = ends[i];
        nends = w;
    }
    {
        i64 lo = 0;                                /* vi is sorted: the window [prev, e) moves forward */
        for (e_i = 0; e_i < nends; e_i++) {
            i64 e = ends[e_i], a0, hi, cnt, a;
            while (lo < nvi && vi[lo] < prev) lo++;
            hi = lo;
            while (hi < nvi && vi[hi] < e) hi++;
            cnt = hi - lo;
            if (cnt > 0) {
                a0 = cnt > L ? hi - L : lo;       /* idx[-L:] */
                a = vi[a0];
                for (i = a; i < e && i < n; i++) {
                    double r = ws_clip((double)(i - a) / (double)R, 0.0, 1.0);
                    if (r > env[i]) env[i] = r;
                }
            }
            prev = e;
        }
    }
    for (i = 0; i < n; i++) env[i] = env[i] * (sc->AV[i] > 0.3 ? 1.0 : 0.0);
    ws_release(m, vi);
    ws_release(m, ends);
    return env;
}

/* engine.tremor: two uneven wobbles about rate times a second */
static void tremor(ws_arena *m, i64 n, int fs, ws_rng *rng, double rate, double **pa, double **pb) {
    double *drift = lfo_wave(m, WS_SH_SMOOTH, 1.3, n, fs, rng, 0.0);
    double *size = lfo_wave(m, WS_SH_SMOOTH, 1.9, n, fs, rng, 0.0);
    double *a = pa ? ws_arr(m, n) : NULL, *b = pb ? ws_arr(m, n) : NULL, c = 2 * WS_PI * rate;
    i64 i;
    for (i = 0; i < n; i++) {
        double t = (double)i / (double)fs, sz = 0.65 + 0.35 * size[i], ph = c * t + 1.6 * drift[i];
        if (a) a[i] = sin(ph) * sz;
        if (b) b[i] = sin(ph + 0.9) * sz;
    }
    ws_release(m, drift);
    ws_release(m, size);
    if (pa) *pa = a;
    if (pb) *pb = b;
}

/* dsp.quantize_semitones, in place */
static void quantize_semitones(double *f0, i64 n) {
    i64 i;
    for (i = 0; i < n; i++) {
        double st = ws_rint(12 * log2((f0[i] > 1 ? f0[i] : 1) / 440.0));
        f0[i] = 440.0 * pow(2, st / 12.0);
    }
}

/* engine.shape_pitch */
static double *shape_pitch(ws_arena *m, const double *f0, i64 n, int fs, double pitch, double intonation,
                           double vibrato, double vib_rate, int semitones) {
    double *st = ws_arr(m, n), mean, c;
    i64 i;
    for (i = 0; i < n; i++) st[i] = 12 * log2((f0[i] > 30 ? f0[i] : 30) / 100.0);
    mean = ws_median(m, st, n);
    c = 12 * log2(pitch / 100.0);
    for (i = 0; i < n; i++) {
        double s = (st[i] - mean) * intonation + c;
        st[i] = 100.0 * pow(2, s / 12.0);
    }
    if (vibrato != 0.0) {
        double cv = 2 * WS_PI * vib_rate;
        for (i = 0; i < n; i++) st[i] = st[i] * pow(2, vibrato / 1200.0 * sin(cv * ((double)i / (double)fs)));
    }
    if (semitones) quantize_semitones(st, n);
    return st;
}

/* engine.pitch_track: the reader's intonation scaled, then vibrato, whole notes or gliding, arpeggio, the
 * pitch LFOs, a shaky voice and creak */
static double *pitch_track(ws_ctx *cx, const ws_score *sc, const ws_settings *s, int fs, ws_rng *trng,
                           int semitones_default) {
    ws_arena *m = cx->m;
    i64 n = sc->n, i;
    int semis = s->semitones >= 0 ? s->semitones : semitones_default, any = 0;
    double old_vib = s->has_vibrato_delay ? 0.0 : s->vibrato;
    double *f0 = shape_pitch(m, sc->f0, n, fs, s->pitch, s->intonation, old_vib, s->vibrato_rate, semis);
    double *cents;
    if (semis && s->glide_time != 0.0) {           /* whole notes, sliding from one to the next */
        double r = exp(-1.0 / (s->glide_time * fs)), y;
        for (i = 0; i < n; i++) f0[i] = log2(f0[i]);
        y = n ? f0[0] : 0.0;
        for (i = 0; i < n; i++) {
            double v = f0[i];
            y = v + r * (y - v);
            f0[i] = y;
        }
        for (i = 0; i < n; i++) f0[i] = pow(2.0, f0[i]);
    }
    cents = ws_arr(m, n);
    if (s->has_vibrato_delay && s->vibrato != 0.0) {   /* a singer's vibrato: it starts after a moment */
        double *ramp = voiced_ramp(m, sc->AV, n, fs, s->vibrato_delay, 0.2), c = 2 * WS_PI * s->vibrato_rate;
        for (i = 0; i < n; i++) cents[i] += s->vibrato * ramp[i] * sin(c * ((double)i / (double)fs));
        ws_release(m, ramp);
    }
    if (s->arp_on) {                               /* the chip chord */
        int nn = s->narp;
        for (i = 0; i < n; i++) {
            i64 k = (i64)((double)i * s->arp_rate / fs);
            k %= nn;
            if (k < 0) k += nn;                    /* numpy's % (a negative rate) */
            cents[i] += 100.0 * s->arp_notes[k];
        }
    }
    {
        double *lp = lfos(m, s, WS_LFO_PITCH, n, fs, trng);
        if (lp) {
            for (i = 0; i < n; i++) cents[i] += lp[i];
            ws_release(m, lp);
        }
    }
    if (s->shaky != 0.0) {                         /* a quavering voice: a tremor, and rough periods */
        double a = s->shaky, *tp, *hr;
        ws_rng r2;
        ws_rng_seed(&r2, (uint64_t)ws_rng_integers(trng, 0, (int64_t)1 << 30));
        tremor(m, n, fs, &r2, 5.5, &tp, NULL);
        hr = held_random(m, n, fs, 1.0 / (60.0 >= s->pitch ? 60.0 : s->pitch), trng);
        for (i = 0; i < n; i++) cents[i] += a * 90.0 * tp[i] + a * 40.0 * hr[i];
        ws_release(m, tp);
        ws_release(m, hr);
    }
    for (i = 0; i < n && !any; i++) any = cents[i] != 0.0;
    if (any)
        for (i = 0; i < n; i++) f0[i] = f0[i] * pow(2.0, cents[i] / 1200.0);
    ws_release(m, cents);
    if (s->creak != 0.0) {                         /* vocal fry at the ends of phrases */
        double *e = creak_region(m, sc, fs), *hr = held_random(m, n, fs, 1.0 / 48.0, trng);
        for (i = 0; i < n; i++) {
            double ei = e[i] * s->creak, low = 48.0 * pow(2.0, 300.0 * hr[i] / 1200.0);
            f0[i] = exp(log(f0[i]) * (1 - ei) + log(low) * ei);
        }
        ws_release(m, e);
        ws_release(m, hr);
    }
    return f0;
}

/* engine.period_index */
static i64 *period_index(ws_arena *m, const double *f0, i64 n, int fs, i64 *kmax) {
    i64 *k = (i64 *)ws_alloc(m, (size_t)(n ? n : 1), sizeof(i64)), i;
    double ph = 0.0;
    *kmax = 0;
    for (i = 0; i < n; i++) {
        ph += ws_clip(f0[i] / fs, 1e-6, 0.5);
        k[i] = (i64)floor(ph);
        if (i == 0 || k[i] > *kmax) *kmax = k[i];
    }
    return k;
}

/* ============================================================================ the vowels */
/* engine.formant_filters: a buzz and a hiss through a chain of resonators */
static double *formant_filters(ws_ctx *cx, const ws_score *sc, const ws_settings *s, ws_rng *rng) {
    ws_arena *m = cx->m;
    int fs = sc->fs, k;
    i64 n = sc->n, i;
    double fscale = s->formant_scale, *f0, *duty = NULL, *src, *nz, *asp, *av, *y, *lf, *fsc = NULL, vr;
    ws_rng *trng = cx->trng;
    f0 = pitch_track(cx, sc, s, fs, trng, 0);
    if (s->jitter != 0.0) {                        /* drift: the pitch wanders a little at random */
        double *g = ws_arr(m, n);
        for (i = 0; i < n; i++) g[i] = ws_rng_normal(rng);
        ws_box(m, g, n, (i64)(0.02 * fs));
        for (i = 0; i < n; i++) f0[i] = f0[i] * (1 + s->jitter * g[i] * 3);
        ws_release(m, g);
    }
    {
        double *ld = lfos(m, s, WS_LFO_DUTY, n, fs, trng);
        if (ld) {                                  /* pulse-width modulation */
            for (i = 0; i < n; i++) ld[i] = ws_clip(s->duty + ld[i], 0.05, 0.95);
            duty = ld;
        }
    }
    src = source_wave(m, s->source, f0, n, fs, duty, s->duty);
    if (duty) ws_release(m, duty);
    if (s->shaky != 0.0 || s->creak != 0.0) {
        i64 kmax, *kp = period_index(m, f0, n, fs, &kmax), K = n ? kmax + 1 : 1;
        double *g = ws_arr(m, n);
        for (i = 0; i < n; i++) g[i] = 1.0;
        if (s->shaky != 0.0) {                     /* the tremor in the loudness, and uneven pulses */
            double a = s->shaky, *tl, *pulse = ws_arr(m, K);
            ws_rng r4321;
            ws_rng_seed(&r4321, 4321);
            tremor(m, n, fs, &r4321, 5.5, NULL, &tl);
            for (i = 0; i < K; i++) pulse[i] = 1.0 + a * 0.35 * ws_rng_uniform(trng, -1.0, 1.0);
            for (i = 0; i < n; i++) g[i] = g[i] * (1.0 + a * 0.35 * tl[i]) * pulse[kp[i]];
            ws_release(m, tl);
            ws_release(m, pulse);
        }
        if (s->creak != 0.0) {                     /* creaking pulses are uneven too */
            double *e = creak_region(m, sc, fs), *pulse = ws_arr(m, K);
            for (i = 0; i < K; i++) pulse[i] = ws_rng_uniform(trng, 0.45, 1.25);
            for (i = 0; i < n; i++) {
                double ei = e[i] * s->creak;
                g[i] = g[i] * (1 - ei + ei * pulse[kp[i]]);
            }
            ws_release(m, e);
            ws_release(m, pulse);
        }
        for (i = 0; i < n; i++) src[i] = src[i] * g[i];
        ws_release(m, g);
        ws_release(m, kp);
    }
    if (s->growl != 0.0) {                         /* every other pulse louder */
        i64 kmax, *kp = period_index(m, f0, n, fs, &kmax);
        for (i = 0; i < n; i++) src[i] = src[i] * (1.0 + s->growl * ((kp[i] % 2 == 0) ? 1.0 : -1.0));
        ws_release(m, kp);
    }
    ws_release(m, f0);
    {
        double srms = ws_rms(src, n);
        if (srms > 0)
            for (i = 0; i < n; i++) src[i] = src[i] * (0.5 / srms);
    }
    nz = noise(m, s->noise, n, fs, rng);
    asp = noise(m, WS_NZ_WHITE, n, fs, rng);
    av = ws_arr(m, n);
    for (i = 0; i < n; i++) av[i] = sc->AV[i] * s->voicing;
    y = ws_arr(m, n);
    if (s->source == WS_SRC_NONE) {                /* whisper: the voicing becomes breath */
        for (i = 0; i < n; i++) y[i] = (av[i] * 0.9 + sc->AH[i]) * asp[i];
    } else {
        for (i = 0; i < n; i++) y[i] = av[i] * src[i] + (sc->AH[i] + s->breath * av[i]) * asp[i];
    }
    ws_release(m, asp);
    lf = lfos(m, s, WS_LFO_FORMANTS, n, fs, trng);
    if (lf) {                                      /* a head that grows and shrinks */
        fsc = lf;
        for (i = 0; i < n; i++) fsc[i] = fscale * (1.0 + ws_clip(lf[i], -0.6, 1.5));
    }
    {
        static const double BW5[5] = { 70, 100, 160, 250, 200 };
        static const double HF[2] = { 3300, 3750 };
        double *A = ws_arr(m, n), *B = ws_arr(m, n), *C = ws_arr(m, n), bwf = 1.0 + 0.3 * (fscale - 1);
        for (k = 0; k < s->formants; k++) {
            if (k >= 3) {                          /* F4, F5 only when they fit below 0.45 fs */
                double mn = INFINITY;
                for (i = 0; i < n; i++) {
                    double Fk = fsc ? HF[k - 3] * fsc[i] * 1.0 : HF[k - 3] * fscale * 1.0, d = 0.45 * fs - Fk;
                    if (d < mn) mn = d;
                }
                if (mn < 0) continue;
            }
            for (i = 0; i < n; i++) {
                double Fk, bw;
                if (k < 3) Fk = fsc ? sc->F[k][i] * fsc[i] : sc->F[k][i] * fscale;
                else Fk = fsc ? HF[k - 3] * fsc[i] * 1.0 : HF[k - 3] * fscale * 1.0;
                bw = k < 3 ? sc->BW[k][i] * (s->bandwidths[k] / BW5[k]) : s->bandwidths[k];
                coefs(Fk, bw * bwf, fs, &A[i], &B[i], &C[i]);
            }
            resonate(y, n, A, B, C);
        }
        ws_release(m, A);
        ws_release(m, B);
        ws_release(m, C);
    }
    if (fsc) ws_release(m, fsc);
    {
        i64 kv = 0;
        double *tmp = ws_arr(m, n);
        for (i = 0; i < n; i++)
            if (sc->AV[i] > 0.8) tmp[kv++] = y[i];
        vr = kv ? sqrt(ws_mean_sq(tmp, kv)) : ws_rms(y, n);
        ws_release(m, tmp);
        for (i = 0; i < n; i++) y[i] = y[i] * (0.3 / (vr > 1e-9 ? vr : 1e-9));   /* the vowels at a fixed level */
    }
    {                                              /* the hiss: a band of noise in parallel */
        double fsm = fscale < 1.15 ? fscale : 1.15, lim = 0.42 * fs;
        double y1 = 0.0, y2 = 0.0;
        for (i = 0; i < n; i++) {
            double nc = sc->NC[i] * fsm, A, B, C, g, v, fric;
            if (nc > lim) nc = lim;
            coefs(nc, sc->NB[i], fs, &A, &B, &C);
            g = peak_gain(A, B, C, nc, fs);
            v = (A / (g > 1e-6 ? g : 1e-6)) * nz[i] + B * y1 + C * y2;
            y2 = y1;
            y1 = v;
            fric = sc->AF[i] * s->hiss;
            if (s->source != WS_SRC_NONE)          /* voiced fricatives buzz: the noise follows the voice */
                fric = fric * (av[i] > 0.2 ? 0.6 + 0.4 * (src[i] > 0 ? 1.0 : 0.0) : 1.0);
            y[i] = y[i] * s->voice_gain + v * fric * 0.5;
        }
    }
    ws_release(m, nz);
    ws_release(m, av);
    ws_release(m, src);
    return y;
}

/* engine.formant_oscillators: each formant an oscillator of its own, started again every pitch period */
static double *formant_oscillators(ws_ctx *cx, const ws_score *sc, const ws_settings *s) {
    ws_arena *m = cx->m;
    int fs = sc->fs, k;
    i64 n = sc->n, i, hop;
    double fscale = s->formant_scale, *f0, *dutyl, *out, levels = 15.0, dec[3], ph0 = 0.0, ph[3] = { 0, 0, 0 },
           env[3] = { 0, 0, 0 }, acc = 0.0, bit = 1.0, frame_af = 0.0;
    i64 frame = -1;
    unsigned reg = 1;
    int tap = s->short_noise ? 6 : 1;
    ws_rng *trng = cx->trng;
    f0 = pitch_track(cx, sc, s, fs, trng, 1);
    hop = s->frame_hz > 0 ? (i64)(fs / s->frame_hz) : 1;
    {
        double *ld = lfos(m, s, WS_LFO_DUTY, n, fs, trng);
        dutyl = ld ? ld : ws_arr(m, n);
        for (i = 0; i < n; i++) dutyl[i] = ld ? ws_clip(s->duty + ld[i], 0.05, 0.95) : s->duty;
    }
    for (k = 0; k < 3; k++) dec[k] = exp(-WS_PI * s->decay_bw[k] / fs);
    out = ws_arr(m, n);
    for (i = 0; i < n; i++) {
        i64 idx = hop > 1 ? (i / hop) * hop : i, b0, b1, q;
        double v = 0.0, av, af, nzc, fi;
        if (idx > n - 1) idx = n - 1;
        fi = f0[idx];
        av = ws_rint(sc->AV[idx] * levels) / levels;
        if (hop > 1) {                             /* stepped(..., 'max'): the loudest of the frame */
            b0 = (i / hop) * hop;
            if (b0 != frame) {
                double mx = 0.0;
                frame = b0;
                b1 = b0 + hop;
                for (q = b0; q < b1; q++) {
                    i64 qq = q < n ? q : n - 1;
                    double x = sc->AF[qq] > sc->AH[qq] * 0.7 ? sc->AF[qq] : sc->AH[qq] * 0.7;
                    if (q == b0 || x > mx) mx = x;
                }
                frame_af = ws_rint(mx * levels) / levels;
            }
            af = frame_af;
        } else {
            double x = sc->AF[i] > sc->AH[i] * 0.7 ? sc->AF[i] : sc->AH[i] * 0.7;
            af = ws_rint(x * levels) / levels;
        }
        nzc = sc->NC[idx];
        ph0 += fi / fs;
        if (ph0 >= 1.0) {
            ph0 -= 1.0;
            ph[0] = ph[1] = ph[2] = 0.0;
            env[0] = env[1] = env[2] = 1.0;
        }
        for (k = 0; k < 3; k++) {
            double Fk = sc->F[k][idx] * fscale, o, p;
            ph[k] = ws_mod1(ph[k] + Fk / fs);
            env[k] *= dec[k];
            p = ph[k];
            if (s->wave == WS_WAVE_SQUARE) o = p < 0.5 ? 1.0 : -1.0;
            else if (s->wave == WS_WAVE_PULSE) o = p < dutyl[i] ? 1.0 : -1.0;
            else if (s->wave == WS_WAVE_TRIANGLE) o = 1.0 - 4.0 * fabs(p - 0.5);
            else o = sin(2 * WS_PI * p);
            v += s->formant_amps[k] * env[k] * o;
        }
        {                                          /* the noise channel: its clock follows the hiss's centre */
            double inc = 2.2 * nzc / fs;
            acc += inc < 1.0 ? inc : 1.0;
        }
        while (acc >= 1.0) {
            unsigned fb;
            acc -= 1.0;
            fb = (reg ^ (reg >> tap)) & 1u;
            reg = (reg >> 1) | (fb << 14);
            bit = (reg & 1u) ? 1.0 : -1.0;
        }
        out[i] = av * v * 0.5 + af * bit * 0.25;
    }
    ws_release(m, f0);
    ws_release(m, dutyl);
    return out;
}

/* engine.vocoder: a formant voice shapes, band by band, a chord of saw waves (each band's filter, the
 * reference's FFT convolution with the resonators' impulse response, runs here as the resonators) */
static double *vocoder(ws_ctx *cx, const ws_score *sc, const ws_settings *s, ws_rng *rng) {
    ws_arena *m = cx->m;
    int fs = sc->fs, b, nb = s->bands, p, passes = s->passes > 1 ? s->passes : 1, j;
    i64 n = sc->n, i;
    ws_settings plain = *s;
    double *mod, *root, *car, *nzc, *unv, *w_car, *w_nz, *modp, *out, *hiss, *bands, cn = s->carrier_noise, r;
    double *mb, *cv, *cz;
    /* the modulator: a plain formant voice (none of the tools that move the pitch or the pulses) */
    plain.vibrato = 0.0;
    plain.has_vibrato_delay = 0;
    plain.vibrato_rate = 5.5;
    plain.arp_on = 0;
    plain.lfo[0].on = plain.lfo[1].on = 0;
    plain.creak = plain.growl = plain.shaky = plain.jitter = 0.0;
    plain.glide_time = 0.0;
    plain.semitones = -1;
    plain.source = WS_SRC_IMPULSE;
    plain.pitch = 110;
    plain.intonation = 0.8;
    plain.breath = 0.0;
    mod = formant_filters(cx, sc, &plain, rng);
    {
        ws_settings ws_ = *s;
        if (ws_.semitones < 0) ws_.semitones = 1;
        root = pitch_track(cx, sc, &ws_, fs, cx->trng, 1);
    }
    car = ws_arr(m, n);
    for (j = 0; j < s->nchord; j++) {
        double *f = ws_arr(m, n), mul = pow(2.0, s->chord[j] / 12.0), *w;
        for (i = 0; i < n; i++) f[i] = root[i] * mul;
        w = source_wave(m, WS_SRC_SAW, f, n, fs, NULL, 0.5);
        for (i = 0; i < n; i++) car[i] = car[i] + w[i];
        ws_release(m, w);
        ws_release(m, f);
    }
    ws_release(m, root);
    for (i = 0; i < n; i++) car[i] = car[i] / (double)s->nchord;
    r = ws_rms(car, n);
    for (i = 0; i < n; i++) car[i] = car[i] / (r > 1e-9 ? r : 1e-9) * 0.5;
    nzc = ws_arr(m, n);
    for (i = 0; i < n; i++) nzc[i] = ws_rng_normal(rng) * 0.5;
    unv = ws_arr(m, n);
    for (i = 0; i < n; i++) unv[i] = (sc->AF[i] > sc->AH[i] ? sc->AF[i] : sc->AH[i]) * 1.6;
    ws_box(m, unv, n, (i64)(0.01 * fs));
    w_car = ws_arr(m, n);
    w_nz = ws_arr(m, n);
    for (i = 0; i < n; i++) {
        double u = ws_clip(unv[i], 0, 1);
        w_car[i] = (1 - u) * (1 - cn);
        w_nz[i] = (u + cn * (1 - u)) * s->noise_level;
    }
    ws_release(m, unv);
    modp = ws_arr(m, n);
    if (n) modp[0] = mod[0];
    for (i = 1; i < n; i++) modp[i] = mod[i] - s->preemph * mod[i - 1];
    /* np.geomspace(band_lo, min(band_hi, 0.44 fs), bands) */
    bands = ws_arr(m, nb > 0 ? nb : 1);
    if (nb > 0) {
        double lo = s->band_lo, hi = s->band_hi < 0.44 * fs ? s->band_hi : 0.44 * fs, ls = log10(lo), le = log10(hi);
        double step = nb > 1 ? (le - ls) / (double)(nb - 1) : 0.0;
        for (b = 0; b < nb; b++) {
            double yv = (nb > 1 ? (double)b * step : 0.0 * (le - ls)) + ls;
            if (nb > 1 && b == nb - 1) yv = le;
            bands[b] = pow(10.0, yv);
        }
        bands[0] = lo;
        if (nb > 1) bands[nb - 1] = hi;
    }
    out = ws_arr(m, n);
    mb = ws_arr(m, n);
    cv = ws_arr(m, n);
    cz = ws_arr(m, n);
    for (b = 0; b < nb; b++) {
        double fb = bands[b], A, B, C, rv, rz, tenv = (fb > 1500 ? s->env_hi : s->env_lo) / 1000.0;
        coefs(fb, fb / s->q, fs, &A, &B, &C);
        A = A / peak_gain(A, B, C, fb, fs);
        memcpy(mb, modp, (size_t)n * sizeof(double));
        memcpy(cv, car, (size_t)n * sizeof(double));
        memcpy(cz, nzc, (size_t)n * sizeof(double));
        for (p = 0; p < passes; p++) {
            resonate1(mb, n, A, B, C);
            resonate1(cv, n, A, B, C);
            resonate1(cz, n, A, B, C);
        }
        for (i = 0; i < n; i++) mb[i] = fabs(mb[i]);
        follow(mb, n, fs, tenv);
        follow(mb, n, fs, 0.004);
        rv = ws_rms(cv, n);
        rz = ws_rms(cz, n);
        rv = rv > 1e-9 ? rv : 1e-9;
        rz = rz > 1e-9 ? rz : 1e-9;
        for (i = 0; i < n; i++) {
            double a = cv[i] / rv, z = cz[i] / rz;
            out[i] += (a * w_car[i] + z * w_nz[i]) * mb[i];
        }
    }
    ws_release(m, mb);
    ws_release(m, cv);
    ws_release(m, cz);
    ws_release(m, bands);
    ws_release(m, car);
    ws_release(m, nzc);
    ws_release(m, w_car);
    ws_release(m, w_nz);
    ws_release(m, modp);
    r = ws_rms(out, n);
    for (i = 0; i < n; i++) out[i] = out[i] / (r > 1e-9 ? r : 1e-9);
    hiss = ws_arr(m, n);                           /* the modulator's s and t, straight through */
    {
        double prev = 0.0, prev1 = 0.0;
        for (i = 0; i < n; i++) {
            double d1 = mod[i] - prev, d2 = d1 - prev1;
            prev = mod[i];
            prev1 = d1;
            hiss[i] = d2 * ws_clip((sc->AF[i] > sc->AH[i] ? sc->AF[i] : sc->AH[i]) * 1.6, 0, 1);
        }
    }
    ws_release(m, mod);
    r = ws_rms(hiss, n);
    r = r > 1e-9 ? r : 1e-9;
    for (i = 0; i < n; i++) out[i] = out[i] + hiss[i] / r * s->pass_hiss;
    ws_release(m, hiss);
    return out;
}

/* ============================================================================ after the voice */
/* engine.tone_tools: the filter (its cutoff can follow an LFO), tremolo and the loudness LFOs */
static void tone_tools(ws_ctx *cx, double *y, i64 n, int fs) {
    const ws_settings *s = cx->s;
    ws_arena *m = cx->m;
    i64 i;
    if (s->filt_on) {
        double *cut = ws_arr(m, n), *lf;
        for (i = 0; i < n; i++) cut[i] = s->cutoff * 1.0;
        lf = lfos(m, s, WS_LFO_FILTER, n, fs, cx->trng);
        if (lf) {                                  /* depth in octaves */
            for (i = 0; i < n; i++) cut[i] = cut[i] * pow(2.0, lf[i]);
            ws_release(m, lf);
        }
        svf(m, y, n, fs, cut, s->resonance, s->filt_mode);
        ws_release(m, cut);
    }
    if (s->trem_on) {
        double c = 2 * WS_PI * s->trem_rate;
        for (i = 0; i < n; i++) y[i] = y[i] * (1.0 - s->trem_depth * (0.5 + 0.5 * sin(c * (double)i / fs)));
    }
    {
        double *lv = lfos(m, s, WS_LFO_VOLUME, n, fs, cx->trng);
        if (lv) {
            for (i = 0; i < n; i++) y[i] = y[i] * ws_clip(1.0 + lv[i], 0.0, 2.0);
            ws_release(m, lv);
        }
    }
}

/* engine.robot_extras: ring modulation and a short echo with feedback (a tin can) */
static void robot_extras(const ws_settings *s, double *y, i64 n, int fs) {
    i64 i;
    if (s->ring != 0.0) {
        double d = s->ring_depth, c = 2 * WS_PI * s->ring;
        for (i = 0; i < n; i++) y[i] = y[i] * ((1 - d) + d * sin(c * ((double)i / fs)));
    }
    if (s->comb != 0.0) {
        i64 delay = (i64)(s->comb * fs);
        if (delay < 1) delay = 1;
        for (i = delay; i < n; i++) y[i] += s->comb_fb * y[i - delay];
    }
}

/* engine.effects: chorus, flanger, echo and glitch */
static double *effects(ws_ctx *cx, double *y, i64 n, int fs) {
    const ws_settings *s = cx->s;
    ws_arena *m = cx->m;
    i64 i;
    if (s->chorus_on) {                            /* three copies, each a little late and wavering */
        static const double DR[3][2] = { { 0.013, 0.31 }, { 0.019, 0.47 }, { 0.025, 0.23 } };
        double *wet = ws_arr(m, n), *grid = ws_arr(m, n), mix = s->chorus_mix;
        int j;
        for (i = 0; i < n; i++) grid[i] = (double)i;
        for (j = 0; j < 3; j++) {
            double c = 2 * WS_PI * DR[j][1];
            i64 guess = 0;
            for (i = 0; i < n; i++) {
                double t = (double)i / (double)fs, dl = (DR[j][0] + s->chorus_depth * sin(c * t + j)) * fs;
                wet[i] += delayed_at(y, grid, n, (double)i - dl, &guess);
            }
        }
        for (i = 0; i < n; i++) y[i] = (1 - mix) * y[i] + mix * wet[i] / 3.0 * 1.6;
        ws_release(m, wet);
        ws_release(m, grid);
    }
    if (s->flanger_on) {                           /* a very short echo that sweeps: the jet plane */
        double fb = s->fl_fb, mix = s->fl_mix, c = 2 * WS_PI * s->fl_rate, *buf = ws_arr(m, n);
        for (i = 0; i < n; i++) {
            double t = (double)i / (double)fs, d = (0.0005 + 0.0035 * (0.5 + 0.5 * sin(c * t))) * fs;
            double jj = (double)i - d, fr, back = 0.0;
            i64 j0 = (i64)floor(jj);
            fr = jj - (double)j0;
            if (j0 >= 0) back = buf[j0] * (1 - fr) + (j0 + 1 < i ? buf[j0 + 1] * fr : 0.0);
            buf[i] = y[i] + fb * back;
        }
        for (i = 0; i < n; i++) y[i] = (1 - mix) * y[i] + mix * buf[i] * (1 - fb);
        ws_release(m, buf);
    }
    if (s->echo_on) {                              /* an echo with repeats */
        i64 D = (i64)(s->echo_delay * fs), a;
        double fb = s->echo_fb, mix = s->echo_mix, *wet;
        if (D < 1) D = 1;
        wet = ws_arr(m, n);
        if (D < n) {
            for (i = D; i < n; i++) wet[i] = y[i - D];
            for (a = D; a < n; a += D) {           /* feedback, one delay length at a time */
                i64 b = a + D < n ? a + D : n;
                for (i = a; i < b; i++) wet[i] += fb * wet[i - D];
            }
        }
        for (i = 0; i < n; i++) y[i] = y[i] + mix * wet[i];
        ws_release(m, wet);
    }
    if (s->glitch_on) {                            /* now and then a short piece stutters */
        double amount = s->glitch_amount, *env = ws_arr(m, n), thr, mx;
        ws_rng *trng = cx->trng;
        i64 at = (i64)(ws_rng_uniform(trng, 0.25, 0.6) * fs);
        for (i = 0; i < n; i++) env[i] = fabs(y[i]);
        ws_box(m, env, n, (i64)(0.02 * fs));
        mx = 0.0;
        for (i = 0; i < n; i++)
            if (i == 0 || env[i] > mx) mx = env[i];
        thr = 0.15 * mx;
        while (at < n) {
            if (env[at] > thr && ws_rng_uniform(trng, 0.0, 1.0) < amount) {
                i64 L = (i64)(ws_rng_uniform(trng, 0.03, 0.07) * fs), reps = ws_rng_integers(trng, 2, 5), r, q;
                if (L > 0 && at + L <= n) {
                    double *piece = ws_dup(m, y + at, L), *fade = ws_arr(m, L);
                    for (q = 0; q < L; q++) {
                        double v = (double)(q < L - 1 - q ? q : L - 1 - q) / (0.003 * fs);
                        fade[q] = v < 1.0 ? v : 1.0;
                    }
                    for (r = 1; r < reps; r++) {
                        i64 a = at + r * L;
                        if (a + L > n) break;
                        for (q = 0; q < L; q++) y[a + q] = piece[q] * fade[q] + y[a + q] * (1.0 - fade[q]);
                    }
                    ws_release(m, piece);
                    ws_release(m, fade);
                }
                at += L * reps;
            }
            at += (i64)(ws_rng_uniform(trng, 0.35, 0.9) * fs);
        }
        ws_release(m, env);
    }
    return y;
}

/* engine.finish: no offset, the bits, and the level (-18 dB RMS, the peaks bent below full scale) */
static int16_t *finish(ws_arena *m, double *y, i64 n, int fs, int bits) {
    int16_t *out = (int16_t *)ws_alloc(m, (size_t)(n ? n : 1), sizeof(int16_t));
    i64 i;
    dc_block(y, n, fs);
    if (bits < 16) {                               /* few bits: quantise a hot signal, then level it */
        double q = (double)((1 << (bits - 1)) - 1);
        level(m, y, n, -8.0);
        soft_limit(y, n);
        for (i = 0; i < n; i++) y[i] = ws_rint(y[i] * q) / q;
    }
    level(m, y, n, -18.0);
    soft_limit(y, n);
    for (i = 0; i < n; i++) {
        double v = ws_rint(y[i] * 32767);
        if (v > 32767) v = 32767;
        if (v < -32768) v = -32768;
        out[i] = (int16_t)v;
    }
    return out;
}

/* engine.render_settings */
int16_t *ws_render_pcm(ws_arena *m, const ws_line *line, const ws_settings *s, unsigned seed, i64 *n_out) {
    ws_rng rng, trng;
    ws_ctx cx;
    ws_score sc;
    double *y;
    int fs = s->rate, k;
    int16_t *pcm;
    ws_rng_seed(&rng, (uint64_t)seed);
    ws_rng_seed(&trng, (uint64_t)seed + 1000u);
    cx.m = m;
    cx.s = s;
    cx.rng = &rng;
    cx.trng = &trng;
    ws_score_line(m, line, fs, s->speed, &sc);
    if (s->mode == WS_OSCILLATORS) y = formant_oscillators(&cx, &sc, s);
    else if (s->mode == WS_VOCODER) y = vocoder(&cx, &sc, s, &rng);
    else y = formant_filters(&cx, &sc, s, &rng);
    for (k = 0; k < 3; k++) {                      /* the score is done with */
        ws_release(m, sc.F[k]);
        ws_release(m, sc.BW[k]);
    }
    ws_release(m, sc.AV);
    ws_release(m, sc.AH);
    ws_release(m, sc.AF);
    ws_release(m, sc.NC);
    ws_release(m, sc.NB);
    ws_release(m, sc.f0);
    tone_tools(&cx, y, sc.n, fs);
    robot_extras(s, y, sc.n, fs);
    effects(&cx, y, sc.n, fs);
    pcm = finish(m, y, sc.n, fs, s->bits);
    ws_release(m, y);
    *n_out = sc.n;
    return pcm;
}
