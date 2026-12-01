/* fx_pitch.c - streaming pitch tracker + TD-PSOLA stage (voiceforge/fx/pitch.py: _nccf_raw,
 * _median3, Track.period_at, _analysis_marks, _add_grain, run_psola and the modifiers).
 *
 * The stage keeps its input in a ring, computes tracker frames, analysis marks and synthesis
 * grains lazily and emits output sample n once every voice has placed all grains that can touch
 * it (synthesis time s <= n + A/min(phi,1)). By construction (fx_psola_latency) the input needed
 * for that is always present when n + latency < n_in; if it ever is not, `fault` is set. */
#include "fx_internal.h"

/* ============================================================================ geometry */
typedef struct { int sr, pmax, pmin, hop, tu, amax; } fx_geo;

static fx_geo geo_for(int sr) {
    fx_geo g;
    g.sr = sr;
    g.pmax = (int)ceil(sr / FX_FMIN);
    g.pmin = (int)floor(sr / FX_FMAX);
    if (g.pmin < 2) g.pmin = 2;
    g.hop = (int)fx_iround(sr * 0.005);
    if (g.hop < 1) g.hop = 1;
    g.tu = (int)fx_iround(sr * 0.005);
    if (g.tu < 2) g.tu = 2;
    g.amax = g.pmax + g.pmax / 4;
    return g;
}

int fx_psola_latency(int sr, double phi) {
    fx_geo c = geo_for(sr);
    int g = (int)ceil(c.amax / (phi < 1.0 ? phi : 1.0));
    int w = c.pmax / 2 > 2 ? c.pmax / 2 : 2;
    int q = c.amax + w - 1;
    int m = q;
    if (c.amax + 2 > m) m = c.amax + 2;
    if (2 * c.hop + c.pmax - 1 > m) m = 2 * c.hop + c.pmax - 1;
    return g + c.amax + m;
}

double fx_cubic_ring(const fx_ring *r, double pos) {
    i64 k = (i64)floor(pos);
    double t = pos - (double)k;
    double y0 = k - 1 >= 0 ? FX_RING(*r, k - 1) : 0.0;
    double y1 = k >= 0 ? FX_RING(*r, k) : 0.0;
    double y2 = k + 1 >= 0 ? FX_RING(*r, k + 1) : 0.0;
    double y3 = k + 2 >= 0 ? FX_RING(*r, k + 2) : 0.0;
    return y1 + 0.5 * t * (y2 - y0 + t * (2.0 * y0 - 5.0 * y1 + 4.0 * y2 - y3 + t * (3.0 * (y1 - y2) + y3 - y0)));
}

static double hz_to_cents(double hz) { return 1200.0 * log2(hz / 440.0) + 6900.0; }
static double cents_to_hz(double c) { return 440.0 * pow(2.0, (c - 6900.0) / 1200.0); }

static int nearest_in_scale(double c, int mask) {
    int m0 = (int)floor(c / 100.0);
    int best = m0;
    double bestd = INFINITY;
    for (int m = m0 - 6; m < m0 + 8; m++) {
        int pc = ((m % 12) + 12) % 12;
        if ((mask >> pc) & 1) {
            double d = fabs(c - 100.0 * m);
            if (d < bestd) { best = m; bestd = d; }
        }
    }
    return best;
}

/* ============================================================================ shared schedules */
void fx_hyst_sched(fx_sched *s, const fx_events *ev, int sr, u64 seed, int eff) {
    fx_sched_init(s, ev, MATCH_WORD, 0.9 * sr, 0.3, seed, fx_stream(eff, FX_P_SCHED, 0), 0.15 * sr, 0.0);
}

void fx_cry_sched(fx_sched *s, const fx_events *ev, int sr, u64 seed, int eff, double sob_rate) {
    fx_sched_init(s, ev, MATCH_WORD, sr / sob_rate, 0.35, seed, fx_stream(eff, FX_P_SCHED, 0), 0.25 * sr, 0.0);
}

double fx_hyst_burst(u64 seed, int eff, i64 k, double intensity, int sr) {
    u64 s = fx_stream(eff, FX_P_JUMP, 0);
    if (fx_uniform(seed, s, (u64)(3 * k)) >= 0.3 + 0.7 * intensity) return 0.0;
    return (0.35 + 0.45 * fx_uniform(seed, s, (u64)(3 * k + 1))) * (0.5 + intensity) * sr;
}

int fx_cry_sob(u64 seed, int eff, i64 k, double intensity) {
    return fx_uniform(seed, fx_stream(eff, FX_P_JUMP, 0), (u64)(3 * k)) < 0.35 + 0.5 * intensity;
}

/* ============================================================================ modifiers */
/* pitch.OctaveFit: time-weighted median of the voice's pitch in FX_OCTFIT_BIN-cent bins around the
 * reference; voiced runs shorter than FX_OCTFIT_MIN_RUN_S are dropped; the octave locks after
 * FX_OCTFIT_LOCK_S of counted voicing, with FX_OCTFIT_HYST cents of hysteresis once
 * FX_OCTFIT_HYST_AFTER_S is counted, and the fitted note stays within FX_FMIN..FX_FMAX. The
 * histograms are allocated only when the fit is enabled. */
typedef struct {
    double ref, lo, lock_w, min_run, hyst_w, wc, wp, run;
    int enabled, nb, locked, lockv, have_cur, cur, omin, omax;
    double *hist, *pend;
} octfit;

static void octfit_init(octfit *o, double ref, int enabled, int sr) {
    memset(o, 0, sizeof *o);
    o->ref = ref;
    o->enabled = enabled;
    o->lock_w = FX_OCTFIT_LOCK_S * sr;
    o->min_run = FX_OCTFIT_MIN_RUN_S * sr;
    o->hyst_w = FX_OCTFIT_HYST_AFTER_S * sr;
    o->lo = ref - FX_OCTFIT_SPAN;
    o->nb = (int)fx_iround(2.0 * FX_OCTFIT_SPAN / FX_OCTFIT_BIN);
    o->omin = (int)ceil((hz_to_cents(FX_FMIN) - ref) / 1200.0);
    o->omax = (int)floor((hz_to_cents(FX_FMAX) - ref) / 1200.0);
    if (enabled) {
        o->hist = (double *)fx_calloc((size_t)o->nb, sizeof(double));
        o->pend = (double *)fx_calloc((size_t)o->nb, sizeof(double));
    }
}

static void octfit_free(octfit *o) {
    free(o->hist);
    free(o->pend);
    o->hist = o->pend = NULL;
}

static int octfit_bin(const octfit *o, double c) {
    double b = floor((c - o->lo) / FX_OCTFIT_BIN);
    return b < 0.0 ? 0 : b >= (double)o->nb ? o->nb - 1 : (int)b;
}

static double octfit_median(const octfit *o, int with_pending) {
    double tot = with_pending ? o->wc + o->wp : o->wc, half = 0.5 * tot, acc = 0.0;
    int b;
    for (b = 0; b < o->nb; b++) {
        acc += with_pending ? o->hist[b] + o->pend[b] : o->hist[b];
        if (acc >= half) break;
    }
    if (b >= o->nb) b = o->nb - 1;
    return o->lo + (b + 0.5) * FX_OCTFIT_BIN;
}

static int octfit_choose(octfit *o, double c) {
    int v = (int)fx_iround((c - o->ref) / 1200.0);
    if (o->have_cur && v != o->cur && o->wc >= o->hyst_w && fabs(c - (o->ref + 1200.0 * o->cur)) <= 600.0 + FX_OCTFIT_HYST)
        v = o->cur;
    if (v < o->omin) v = o->omin;
    if (v > o->omax) v = o->omax;
    o->cur = v;
    o->have_cur = 1;
    return v;
}

/* pitch.OctaveFit.octave */
static int octfit_octave(octfit *o, double c, double dt) {
    if (!o->enabled) return 0;
    if (o->locked) return o->lockv;
    double w = dt > 0.0 ? dt : 0.0;
    int b = octfit_bin(o, c);
    o->run += w;
    if (o->run >= o->min_run) {
        if (o->wp > 0.0) {                                   /* the run now counts */
            for (int i = 0; i < o->nb; i++) { o->hist[i] += o->pend[i]; o->pend[i] = 0.0; }
            o->wc += o->wp;
            o->wp = 0.0;
        }
        o->hist[b] += w;
        o->wc += w;
        if (o->wc >= o->lock_w) {
            o->lockv = octfit_choose(o, octfit_median(o, 0));
            o->locked = 1;
            return o->lockv;
        }
    } else {
        o->pend[b] += w;
        o->wp += w;
    }
    return octfit_choose(o, o->wc + o->wp > 0.0 ? octfit_median(o, 1) : c);
}

/* pitch.OctaveFit.unvoiced: a voiced run shorter than FX_OCTFIT_MIN_RUN_S is dropped */
static void octfit_unvoiced(octfit *o) {
    if (!o->enabled || o->locked) return;
    if (o->run < o->min_run && o->wp > 0.0) {
        memset(o->pend, 0, (size_t)o->nb * sizeof(double));
        o->wp = 0.0;
    }
    o->run = 0.0;
}

typedef struct {
    int type;
    int sr;
    u64 seed;
    double k;                                   /* shift */
    double depth, rate;                          /* vibrato, boing (depth, freq) */
    int mask; double tau, amount; int cur, have_cur; double corr; int active;   /* autotune */
    double note; octfit fit;                     /* monotone, sing */
    /* sing */
    const double *notes; int nn; double bpm, total, transpose, glide, vib_depth, vib_rate, tempo, mid;
    int unit, loop, has_cursor, idx, implicit, oct, have_oct, have_prev;
    i64 seen_trigger;
    double t_switch, prev, unv, note_start;
    /* schedules (sing, boing, deranged, hyst, cry) */
    fx_sched sch;
    i64 tk;                                      /* newest trigger handled */
    double t0, blen, target, ph1, ph2, wobble, range, intensity;
    int sob;
    u64 jstream;
} fx_mod;

static void mod_init(fx_mod *m, const fx_modspec *sp, const fx_ctx *cx) {
    memset(m, 0, sizeof *m);
    m->type = sp->type;
    m->sr = cx->sr;
    m->seed = cx->seed;
    m->tk = -1;
    const double *p = sp->p;
    int sr = cx->sr;
    switch (sp->type) {
    case MOD_SHIFT: m->k = pow(2.0, p[0] / 1200.0); break;
    case MOD_VIBRATO: m->depth = p[0]; m->rate = p[1]; break;
    case MOD_AUTOTUNE: m->mask = (int)p[0]; m->tau = p[1] * sr / 1000.0; m->amount = p[2] / 100.0; break;
    case MOD_MONOTONE: m->note = p[0]; m->amount = p[2] / 100.0; octfit_init(&m->fit, 100.0 * p[0], p[1] != 0.0, sr); break;
    case MOD_SING: {
        m->notes = sp->notes;
        m->nn = sp->nnotes;
        m->bpm = sp->bpm;
        m->unit = (int)p[0];
        m->transpose = p[1];
        m->glide = p[3] * sr / 1000.0;
        m->amount = p[4] / 100.0;
        m->vib_depth = p[5];
        m->vib_rate = p[6];
        m->tempo = p[7] / 100.0;
        m->loop = p[8] != 0.0;
        double lo = INFINITY, hi = -INFINITY, tot = -INFINITY;
        for (int i = 0; i < m->nn; i++) {
            double pp = m->notes[3 * i], e = m->notes[3 * i + 1] + m->notes[3 * i + 2];
            if (pp < lo) lo = pp;
            if (pp > hi) hi = pp;
            if (e > tot) tot = e;
        }
        m->total = tot;
        m->mid = m->nn ? 0.5 * (lo + hi) : 60.0;
        int match = m->unit == 0 ? MATCH_AUTO : m->unit == 1 ? MATCH_SYLLABLE : m->unit == 2 ? MATCH_WORD : 0;
        if (match) {
            fx_sched_init(&m->sch, cx->ev, match, 0.0, 0.0, cx->seed, fx_stream(sp->eff, FX_P_SCHED, 0),
                          (m->unit == 2 ? FX_SING_MIN_GAP_WORD : FX_SING_MIN_GAP) * sr, 0.0);
            m->has_cursor = 1;
        }
        m->seen_trigger = -1;
        m->idx = -1;
        octfit_init(&m->fit, 100.0 * (m->mid + m->transpose), p[2] != 0.0, sr);
        break;
    }
    case MOD_BOING:
        m->depth = p[0]; m->rate = p[1]; m->tau = p[2] * sr / 1000.0;
        fx_sched_init(&m->sch, cx->ev, MATCH_WORD, p[3] * sr / 1000.0, 0.2, cx->seed, fx_stream(sp->eff, FX_P_SCHED, 0), 0.08 * sr, 0.0);
        break;
    case MOD_DERANGED:
        m->range = p[0]; m->glide = p[1] * sr / 1000.0; m->wobble = p[2];
        m->jstream = fx_stream(sp->eff, FX_P_JUMP, 0);
        fx_sched_init(&m->sch, cx->ev, MATCH_WORD, p[3] * sr / 1000.0, 0.35, cx->seed, fx_stream(sp->eff, FX_P_SCHED, 0), 0.06 * sr, 0.0);
        break;
    case MOD_HYST:
        m->intensity = p[0] / 100.0; m->rate = p[1]; m->depth = (double)sp->eff;
        fx_hyst_sched(&m->sch, cx->ev, sr, cx->seed, sp->eff);
        break;
    case MOD_CRY:
        m->intensity = p[0] / 100.0; m->depth = (double)sp->eff;
        m->jstream = fx_stream(sp->eff, FX_P_JITTER, 0);
        fx_cry_sched(&m->sch, cx->ev, sr, cx->seed, sp->eff, p[1]);
        break;
    }
}

/* ---- sing (pitch.SingMod) */
static double sing_spb(const fx_mod *m) { return 60.0 / (m->bpm * m->tempo); }
static double sing_target(const fx_mod *m) { return 100.0 * (m->notes[3 * m->idx] + m->transpose + 12.0 * m->oct); }

static double sing_eff(const fx_mod *m, double t) {
    double tgt = sing_target(m);
    if (!m->have_prev || m->glide <= 0.0) return tgt;
    double g = (t - m->t_switch) / m->glide;
    return g >= 1.0 ? tgt : m->prev + (tgt - m->prev) * g;
}

static void sing_goto(fx_mod *m, double t, int idx) {
    if (m->idx >= 0 && m->have_oct) { m->prev = sing_eff(m, t); m->have_prev = 1; }
    m->idx = idx;
    m->t_switch = t;
    m->note_start = t;
}

static void sing_advance(fx_mod *m, double t) {
    if (m->idx < 0) { sing_goto(m, t, 0); return; }
    if (m->implicit) { m->implicit = 0; return; }
    int nxt = m->idx + 1;
    if (nxt >= m->nn) nxt = m->loop ? 0 : m->nn - 1;
    sing_goto(m, t, nxt);
}

static void sing_step(fx_mod *m, double t, int voiced, double dt) {
    int sr = m->sr;
    if (m->unit == 4) {
        double beat = t / sr / sing_spb(m);
        if (m->loop && m->total > 0) beat = beat - m->total * floor(beat / m->total);
        int lo = 0, hi = m->nn;
        while (lo < hi) {
            int mid = (lo + hi) / 2;
            if (beat < m->notes[3 * mid + 1]) hi = mid; else lo = mid + 1;
        }
        int i = lo - 1 > 0 ? lo - 1 : 0;
        if (i != m->idx) sing_goto(m, t, i);
        return;
    }
    if (m->has_cursor) {
        double tt;
        i64 k;
        if (fx_sched_advance(&m->sch, t, &tt, &k) && k != m->seen_trigger) {
            i64 n_new = k - m->seen_trigger;               /* one note per trigger, even coinciding ones */
            m->seen_trigger = k;
            for (i64 q = 0; q < n_new; q++) sing_advance(m, t);
        }
    }
    if (!voiced) { m->unv += dt; return; }
    int onset_mode = m->unit == 3 || !(m->has_cursor && m->sch.seen_any);
    if (onset_mode) {
        if (m->idx < 0) sing_goto(m, t, 0);
        else if (m->unv >= FX_SING_ONSET_GAP * sr) { m->implicit = 0; sing_advance(m, t); }
        else {
            double held = (t - m->note_start) / sr;
            if (held > m->notes[3 * m->idx + 2] * sing_spb(m)) { m->implicit = 0; sing_advance(m, t); }
        }
    } else if (m->idx < 0) {
        sing_goto(m, t, 0);
        m->implicit = 1;
    }
    m->unv = 0.0;
}

/* ---- deranged (pitch.DerangedMod) */
static double der_base(const fx_mod *m, double t) {
    if (m->tk < 0) return 0.0;
    double g = m->glide <= 0.0 ? 1.0 : ((t - m->t0) / m->glide < 1.0 ? (t - m->t0) / m->glide : 1.0);
    g = g * g * (3.0 - 2.0 * g);
    return m->prev + (m->target - m->prev) * g;
}

static void der_update(fx_mod *m, double t) {
    double tt;
    i64 k;
    if (fx_sched_advance(&m->sch, t, &tt, &k) && k != m->tk) {
        m->prev = der_base(m, t);
        m->tk = k;
        m->t0 = t;
        m->target = m->range * (2.0 * fx_uniform(m->seed, m->jstream, (u64)(3 * k)) - 1.0);
        m->ph1 = FX_TWO_PI * fx_uniform(m->seed, m->jstream, (u64)(3 * k + 1));
        m->ph2 = FX_TWO_PI * fx_uniform(m->seed, m->jstream, (u64)(3 * k + 2));
    }
}

static void hyst_update(fx_mod *m, double t) {
    double tt;
    i64 k;
    if (fx_sched_advance(&m->sch, t, &tt, &k) && k != m->tk) {
        m->tk = k;
        m->t0 = tt;
        if (m->type == MOD_HYST) m->blen = fx_hyst_burst(m->seed, (int)m->depth, k, m->intensity, m->sr);
        else m->sob = fx_cry_sob(m->seed, (int)m->depth, k, m->intensity);
    }
}

static double mod_voiced(fx_mod *m, double t, double dt, i64 j, double f) {
    int sr = m->sr;
    switch (m->type) {
    case MOD_SHIFT: return f * m->k;
    case MOD_VIBRATO: return f * pow(2.0, m->depth / 1200.0 * sin(FX_TWO_PI * m->rate * t / sr));
    case MOD_AUTOTUNE: {
        double c = hz_to_cents(f);
        int n = nearest_in_scale(c, m->mask);
        if (m->active && m->have_cur && n != m->cur)
            if (fabs(c - 100.0 * m->cur) - fabs(c - 100.0 * n) < FX_AUTOTUNE_HYST) n = m->cur;
        m->cur = n;
        m->have_cur = 1;
        double target = 100.0 * n - c;
        if (!m->active || m->tau <= 0.0) m->corr = target;
        else m->corr += (1.0 - exp(-dt / m->tau)) * (target - m->corr);
        m->active = 1;
        return cents_to_hz(c + m->amount * m->corr);
    }
    case MOD_MONOTONE: {
        double c = hz_to_cents(f);
        double target = 100.0 * (m->note + 12.0 * octfit_octave(&m->fit, c, dt));
        return cents_to_hz(c + m->amount * (target - c));
    }
    case MOD_SING: {
        sing_step(m, t, 1, dt);
        double c = hz_to_cents(f);
        m->oct = octfit_octave(&m->fit, c, dt);
        m->have_oct = 1;
        double tgt = sing_eff(m, t);
        double since = t - m->t_switch;
        double ramp = since / (0.25 * sr) < 1.0 ? since / (0.25 * sr) : 1.0;
        double vib = m->vib_depth * ramp * sin(FX_TWO_PI * m->vib_rate * since / sr);
        return cents_to_hz(c + m->amount * (tgt + vib - c));
    }
    case MOD_BOING: {
        double tt;
        i64 k;
        if (!fx_sched_advance(&m->sch, t, &tt, &k)) return f * pow(2.0, 0.0 / 12.0);
        double tau = t - tt;
        double off = m->depth * exp(-tau / m->tau) * sin(FX_TWO_PI * m->rate * tau / sr);
        return f * pow(2.0, off / 12.0);
    }
    case MOD_DERANGED: {
        der_update(m, t);
        double st = der_base(m, t);
        if (m->tk >= 0) {
            double tau = (t - m->t0) / sr;
            st += m->wobble * (0.6 * sin(FX_TWO_PI * 3.1 * tau + m->ph1) + 0.4 * sin(FX_TWO_PI * 7.3 * tau + m->ph2));
        }
        return f * pow(2.0, st / 12.0);
    }
    case MOD_HYST: {
        hyst_update(m, t);
        double i = m->intensity;
        double st = 1.0 * i;
        double tau = t - m->t0;
        if (m->tk >= 0 && tau < m->blen) {
            double ph = m->rate * tau / sr;
            double fr = ph - floor(ph);
            st += 3.0 * i * exp(-4.0 * fr) + 3.0 * i * (tau / m->blen) - 1.5 * i;
        } else {
            st += 0.2 * i * sin(FX_TWO_PI * 7.0 * t / sr);
        }
        return f * pow(2.0, st / 12.0);
    }
    case MOD_CRY: {
        hyst_update(m, t);
        double i = m->intensity;
        double st = 1.5 * i + 0.45 * i * (0.6 * sin(FX_TWO_PI * 5.3 * t / sr) + 0.4 * sin(FX_TWO_PI * 8.1 * t / sr + 1.3));
        if (m->tk >= 0 && m->sob) {
            double tau = t - m->t0;
            double S = FX_CRY_SOB_S * sr;
            if (tau < S) st += i * (4.0 * exp(-tau / (0.07 * sr)) - 2.5 * tau / S);
            else if (tau < S + 0.3 * sr) st += i * (-2.5 * (1.0 - (tau - S) / (0.3 * sr)));
        }
        double g = fx_gauss(m->seed, m->jstream, (u64)j);
        if (g < -2.5) g = -2.5;
        if (g > 2.5) g = 2.5;
        return f * pow(2.0, st / 12.0) * (1.0 + 0.015 * i * g);
    }
    }
    return f;
}

static void mod_unvoiced(fx_mod *m, double t, double dt, i64 j) {
    (void)j;
    switch (m->type) {
    case MOD_AUTOTUNE: m->active = 0; m->have_cur = 0; break;
    case MOD_MONOTONE: octfit_unvoiced(&m->fit); break;
    case MOD_SING: sing_step(m, t, 0, dt); octfit_unvoiced(&m->fit); break;
    case MOD_BOING: fx_sched_advance(&m->sch, t, NULL, NULL); break;
    case MOD_DERANGED: der_update(m, t); break;
    case MOD_HYST: case MOD_CRY: hyst_update(m, t); break;
    default: break;
    }
}

/* ============================================================================ the stage */
#define FRAMES 2048
#define MARKS 2048

typedef struct {
    double s, prev_s;
    int have_prev;
    i64 j, k;
    fx_mod mods[16];
    int nmods;
    double vfac, gain;
    int vi;
} fx_voice;

typedef struct {
    fx_stage base;
    fx_ctx cx;
    fx_geo g;
    double phi, gf;
    fx_ring x, acc;
    double raw[FRAMES], ps[FRAMES];
    i64 n_raw;                       /* raw frames computed: 0..n_raw-1 */
    double mpos[MARKS];              /* fractional analysis marks (pitch._analysis_marks) */
    char mvoiced[MARKS];
    double mper[MARKS];
    i64 n_marks, n_info;
    fx_voice voices[3];
    int nvoices;
    fx_raspspec rasp;
    double *ncbuf;                   /* tracker scratch (pmax + 2) */
    double *mscore;                  /* mark-search scores (pmax + 4) */
    double *notes;                   /* owned copy of the sing notes */
} fx_psola;

#define XGET(st, i) ((i) < 0 ? 0.0 : FX_RING((st)->x, (i)))

/* pitch._nccf_raw for one frame */
static double track_frame(fx_psola *st, i64 k) {
    const fx_geo *c = &st->g;
    int W = c->pmax, P = c->pmax;
    i64 s0 = k * c->hop - P;
    double ea = 0.0, e2 = 0.0;
    for (int j = 0; j < W; j++) { double v = XGET(st, s0 + j); ea += v * v; }
    for (int j = 0; j < 2 * P; j++) { double v = XGET(st, s0 + j); e2 += v * v; }
    double rms = sqrt((e2 > 0.0 ? e2 : 0.0) / (2 * P));
    double floor_e = FX_NCCF_FLOOR * e2;
    double *nc = st->ncbuf;
    for (int tau = 1; tau <= P; tau++) {
        double num = 0.0, eb = 0.0;
        for (int j = 0; j < W; j++) {
            double a = XGET(st, s0 + j), b = XGET(st, s0 + tau + j);
            num += a * b;
            eb += b * b;
        }
        double r = (ea >= floor_e && eb >= floor_e && e2 > 0.0) ? num / sqrt(ea * eb) : 0.0;
        nc[tau] = r < -1.0 ? -1.0 : r > 1.0 ? 1.0 : r;
    }
    if (rms < FX_SILENCE_RMS) return 0.0;
    int lo = c->pmin, hi = c->pmax - 1;
    double runmin = INFINITY, rmax = -2.0;
    for (int tau = 1; tau <= hi; tau++) {
        if (nc[tau] < runmin) runmin = nc[tau];
        if (tau >= lo && nc[tau] - runmin >= FX_NCCF_DIP && nc[tau] > rmax) rmax = nc[tau];
    }
    if (rmax < FX_NCCF_VOICED) return 0.0;
    double thr = FX_NCCF_OCTAVE * rmax;
    int t = -1;
    runmin = INFINITY;
    for (int tau = 1; tau <= hi; tau++) {
        if (nc[tau] < runmin) runmin = nc[tau];
        if (tau < lo) continue;
        if (nc[tau] - runmin >= FX_NCCF_DIP && nc[tau] >= thr && nc[tau] > nc[tau - 1] && nc[tau] >= nc[tau + 1]) { t = tau; break; }
    }
    if (t < 0) return 0.0;
    double a = nc[t - 1], bb = nc[t], cc = nc[t + 1];
    double den = a - 2.0 * bb + cc;
    double per = (double)t;
    if (den < 0.0) {
        double d = 0.5 * (a - cc) / den;
        per += d < -0.5 ? -0.5 : d > 0.5 ? 0.5 : d;
    }
    return per;
}

/* make raw frames 0..kmax available; 0 when the input does not reach that far yet */
static int frames_upto(fx_psola *st, i64 kmax) {
    while (st->n_raw <= kmax) {
        i64 k = st->n_raw;
        if (st->base.n_in < k * st->g.hop + st->g.pmax) return 0;
        st->raw[k & (FRAMES - 1)] = track_frame(st, k);
        st->n_raw++;
    }
    return 1;
}

static double med3(double a, double b, double c) {
    if (a > b) { double t = a; a = b; b = t; }
    if (b > c) { double t = b; b = c; c = t; }
    if (a > b) { double t = a; a = b; b = t; }
    return b;
}

static double smoothed(fx_psola *st, i64 k) {
    double a = k > 0 ? st->raw[(k - 1) & (FRAMES - 1)] : 0.0;
    return med3(a, st->raw[k & (FRAMES - 1)], st->raw[(k + 1) & (FRAMES - 1)]);
}

/* Track.period_at: -1 = not computable yet, else voiced flag (period in *per) */
static int period_at(fx_psola *st, double p, double *per) {
    double u = p / st->g.hop;
    i64 k = (i64)floor(u);
    double fr = u - (double)k;
    if (!frames_upto(st, k + 2)) return -1;
    double pa = k >= 0 ? smoothed(st, k) : 0.0;
    double pb = k + 1 >= 0 ? smoothed(st, k + 1) : 0.0;
    if (pa > 0.0 && pb > 0.0) { *per = pa + fr * (pb - pa); return 1; }
    if (pa > 0.0 && fr < 0.5) { *per = pa; return 1; }
    if (pb > 0.0 && fr >= 0.5) { *per = pb; return 1; }
    *per = 0.0;
    return 0;
}

/* pitch._parabola: vertex offset (-0.5..0.5) of the parabola through (-1,s0), (0,s1), (1,s2) */
static double parabola(double s0, double s1, double s2) {
    double den = s0 - 2.0 * s1 + s2;
    if (den < 0.0) {
        double d = 0.5 * (s0 - s2) / den;
        return d < -0.5 ? -0.5 : d > 0.5 ? 0.5 : d;
    }
    return 0.0;
}

/* one step of pitch._analysis_marks (fractional marks); 0 when more input is needed */
static int marks_step(fx_psola *st) {
    if (st->n_info < st->n_marks) {
        i64 i = st->n_info;
        double per;
        int v = period_at(st, st->mpos[i & (MARKS - 1)], &per);
        if (v < 0) return 0;
        st->mvoiced[i & (MARKS - 1)] = (char)v;
        st->mper[i & (MARKS - 1)] = per;
        st->n_info++;
        return 1;
    }
    i64 last = st->n_marks - 1;
    double a = st->mpos[last & (MARKS - 1)];
    int v = st->mvoiced[last & (MARKS - 1)];
    int prev_v = last > 0 ? st->mvoiced[(last - 1) & (MARKS - 1)] : 0;
    double nxt;
    if (v) {
        int t = (int)fx_iround(st->mper[last & (MARKS - 1)]);
        if (t < 2) t = 2;
        i64 ai = fx_iround(a);                      /* integer anchor of the fractional mark */
        if (prev_v) {
            i64 lo = ai + t - t / 4, hi = ai + t + t / 4;
            int w = t / 2 > 2 ? t / 2 : 2;
            if (st->base.n_in < hi + w) return 0;
            double best = -INFINITY, et = 0.0;
            for (int j = -w; j < w; j++) { double u = XGET(st, ai + j); et += u * u; }
            if (et < 2 * w * FX_MARK_SILENCE * FX_MARK_SILENCE) nxt = a + t;   /* numerically silent */
            else {
                int nc = (int)(hi - lo + 1), bi = 0;
                double *sc = st->mscore;
                for (int q = 0; q < nc; q++) {
                    i64 m = lo + q;
                    double num = 0.0, en = 0.0;
                    for (int j = -w; j < w; j++) {
                        double b = XGET(st, m + j);
                        num += XGET(st, ai + j) * b;
                        en += b * b;
                    }
                    sc[q] = num / sqrt((en > 0.0 ? en : 0.0) + FX_MARK_FLOOR * et + 1e-20);
                    if (sc[q] > best) { best = sc[q]; bi = q; }
                }
                double d = (bi > 0 && bi < nc - 1) ? parabola(sc[bi - 1], sc[bi], sc[bi + 1]) : 0.0;
                nxt = ((double)(lo + bi) + d) + (a - (double)ai);
                double lo_f = a + (double)(t - t / 4), hi_f = a + (double)(t + t / 4);
                nxt = nxt < lo_f ? lo_f : nxt > hi_f ? hi_f : nxt;
            }
        } else {
            i64 lo = ai + 1, hi = ai + t;
            if (st->base.n_in < hi + 1) return 0;
            double best = -INFINITY, e = 0.0;
            for (i64 m = lo; m <= hi; m++) { double u = XGET(st, m); e += u * u; }
            i64 bm = lo;
            if (e < t * FX_MARK_SILENCE * FX_MARK_SILENCE) nxt = a + t;
            else {
                for (i64 m = lo; m <= hi; m++) {
                    double v2 = XGET(st, m);
                    if (v2 > best) { best = v2; bm = m; }
                }
                nxt = (double)bm;
            }
        }
    } else {
        nxt = a + st->g.tu;
    }
    st->mpos[st->n_marks & (MARKS - 1)] = nxt;
    st->n_marks++;
    return 1;
}

/* ensure mark `idx` has a position (need_pos) or also its voicing/period (need_info);
 * 0 when more input is needed */
static int need_pos(fx_psola *st, i64 idx) {
    while (st->n_marks <= idx)
        if (!marks_step(st)) return 0;
    return 1;
}

static int need_info(fx_psola *st, i64 idx) {
    while (st->n_info <= idx)
        if (!marks_step(st)) return 0;
    return 1;
}

/* pitch._add_grain */
static void add_grain(fx_psola *st, double a, double lw, double rw, double s, double phi, double gain) {
    i64 n0 = (i64)ceil(s - lw / phi);
    i64 n1 = (i64)floor(s + rw / phi);
    if (n0 < 0) n0 = 0;                       /* the reference discards output before sample 0 */
    if (n0 < st->base.n_out) { st->base.fault |= 4; n0 = st->base.n_out; }
    for (i64 n = n0; n <= n1; n++) {
        double u = ((double)n - s) * phi;
        double w = u <= 0.0 ? 0.5 * (1.0 + cos(FX_PI * u / lw)) : 0.5 * (1.0 + cos(FX_PI * u / rw));
        double val = fx_cubic_ring(&st->x, a + u);
        FX_RING(st->acc, n) += gain * w * val;
    }
}

/* one synthesis step of run_psola for voice v; 0 when more input is needed */
static int voice_step(fx_psola *st, fx_voice *v) {
    double ta = v->s;
    for (;;) {
        if (!need_pos(st, v->k)) return 0;
        if (st->mpos[v->k & (MARKS - 1)] >= ta) break;
        v->k++;
    }
    i64 k = v->k;
    i64 i = k;
    if (k > 0 && st->mpos[k & (MARKS - 1)] - ta >= ta - st->mpos[(k - 1) & (MARKS - 1)]) i = k - 1;
    if (!need_info(st, i) || !need_pos(st, i + 1)) return 0;
    double a = st->mpos[i & (MARKS - 1)];
    double lw = i > 0 ? a - st->mpos[(i - 1) & (MARKS - 1)] : (double)st->g.tu;
    double rw = st->mpos[(i + 1) & (MARKS - 1)] - a;
    double s = v->s;
    double dt = v->have_prev ? s - v->prev_s : 0.0;
    double gain = v->gain;
    double step, gphi;
    if (st->mvoiced[i & (MARKS - 1)]) {
        double per = st->mper[i & (MARKS - 1)];
        double f_in = st->g.sr / per;
        double f = f_in;
        for (int q = 0; q < v->nmods; q++) f = mod_voiced(&v->mods[q], s, dt, v->j, f);
        f *= v->vfac;
        double r = f / f_in;
        r = r < FX_RATIO_MIN ? FX_RATIO_MIN : r > FX_RATIO_MAX ? FX_RATIO_MAX : r;
        if (st->rasp.on) {
            if (st->rasp.jitter > 0.0) {
                double g = fx_gauss(st->cx.seed, fx_stream(st->rasp.eff, FX_P_JITTER, v->vi), (u64)v->j);
                g = g < -2.5 ? -2.5 : g > 2.5 ? 2.5 : g;
                r = r * (1.0 + st->rasp.jitter * g);
                r = r < FX_RATIO_MIN ? FX_RATIO_MIN : r > FX_RATIO_MAX ? FX_RATIO_MAX : r;
            }
            if (st->rasp.shimmer > 0.0) {
                double g = fx_gauss(st->cx.seed, fx_stream(st->rasp.eff, FX_P_SHIMMER, v->vi), (u64)v->j);
                g = g < -2.5 ? -2.5 : g > 2.5 ? 2.5 : g;
                gain *= pow(10.0, st->rasp.shimmer * g / 20.0);
            }
            if (st->rasp.creak > 0.0 && (v->j & 1)) gain *= 1.0 - 0.75 * st->rasp.creak;
        }
        step = per / r;
        gphi = st->phi;
        gain *= sqrt(st->phi / r);
    } else {
        for (int q = 0; q < v->nmods; q++) mod_unvoiced(&v->mods[q], s, dt, v->j);
        step = rw;
        gphi = 1.0;
    }
    add_grain(st, a, lw, rw, s, gphi, gain);
    v->prev_s = s;
    v->have_prev = 1;
    v->s = s + step;
    v->j++;
    return 1;
}

static void psola_push(fx_stage *base, const double *in, int n, fx_buf *out) {
    fx_psola *st = (fx_psola *)base;
    for (int i = 0; i < n; i++) {
        FX_RING(st->x, base->n_in) = in[i];
        base->n_in++;
        while (base->n_out + base->latency < base->n_in) {
            i64 t = base->n_out;
            for (int q = 0; q < st->nvoices; q++) {
                fx_voice *v = &st->voices[q];
                while (v->s <= (double)t + st->gf)
                    if (!voice_step(st, v)) { base->fault |= 1; break; }
            }
            fx_buf_push(out, FX_RING(st->acc, t));
            FX_RING(st->acc, t) = 0.0;
            base->n_out++;
        }
    }
}

static void psola_destroy(fx_stage *base) {
    fx_psola *st = (fx_psola *)base;
    for (int q = 0; q < st->nvoices; q++)
        for (int m = 0; m < st->voices[q].nmods; m++) octfit_free(&st->voices[q].mods[m].fit);
    fx_ring_free(&st->x);
    fx_ring_free(&st->acc);
    free(st->ncbuf);
    free(st->mscore);
    free(st->notes);
    free(st);
}

fx_stage *fx_stage_psola(const fx_psolaspec *ps, const fx_ctx *cx) {
    fx_psola *st = (fx_psola *)fx_calloc(1, sizeof(fx_psola));
    st->cx = *cx;
    st->g = geo_for(cx->sr);
    st->phi = ps->phi;
    st->gf = st->g.amax / (ps->phi < 1.0 ? ps->phi : 1.0);
    st->base.name = "psola";
    st->base.latency = fx_psola_latency(cx->sr, ps->phi);
    st->base.push = psola_push;
    st->base.destroy = psola_destroy;
    i64 cap = (i64)st->base.latency + 4 * (i64)st->gf + 4 * st->g.amax + 4 * st->g.pmax + 1024;
    fx_ring_init(&st->x, cap);
    fx_ring_init(&st->acc, cap);
    st->ncbuf = (double *)fx_calloc((size_t)st->g.pmax + 4, sizeof(double));
    st->mscore = (double *)fx_calloc((size_t)st->g.pmax + 4, sizeof(double));
    st->mpos[0] = 0.0;
    st->n_marks = 1;
    st->rasp = ps->rasp;
    /* copy the sing notes the modifiers point to */
    int total = 0;
    for (int q = 0; q < ps->nmods; q++) if (ps->mods[q].type == MOD_SING) total += ps->mods[q].nnotes;
    st->notes = (double *)fx_calloc((size_t)(total > 0 ? total : 1) * 3, sizeof(double));
    fx_modspec mods[16];
    int off = 0;
    for (int q = 0; q < ps->nmods; q++) {
        mods[q] = ps->mods[q];
        if (mods[q].type == MOD_SING) {
            memcpy(st->notes + 3 * off, ps->mods[q].notes, (size_t)ps->mods[q].nnotes * 3 * sizeof(double));
            mods[q].notes = st->notes + 3 * off;
            off += ps->mods[q].nnotes;
        }
    }
    st->nvoices = ps->nvoices;
    double sum = 0.0;
    for (int q = 0; q < ps->nvoices; q++) sum += ps->vgain[q] * ps->vgain[q];
    double norm = ps->nvoices > 1 ? 1.0 / sqrt(sum) : 1.0;
    for (int q = 0; q < ps->nvoices; q++) {
        fx_voice *v = &st->voices[q];
        v->vi = q;
        v->vfac = pow(2.0, ps->vcents[q] / 1200.0);
        v->gain = ps->vgain[q] * norm;
        v->nmods = ps->nmods;
        for (int m = 0; m < ps->nmods; m++) mod_init(&v->mods[m], &mods[m], cx);
    }
    return &st->base;
}
