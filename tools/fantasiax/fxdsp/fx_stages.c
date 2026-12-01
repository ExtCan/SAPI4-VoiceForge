/* fx_stages.c - streaming versions of the non-pitch stages of voiceforge/fx/stages.py:
 * biquad cascade, modulated delays, gain curves, waveshapers, echo, reverb, dynamics, noise,
 * STFT whisper and bubbles. Each processes sample by sample (frame by frame where the
 * reference uses frames) and emits output n once n + latency < n_in. */
#include "fx_internal.h"

int fx_follower_hop(int sr) {
    int h = (int)fx_iround(sr * 0.005);
    return h < 1 ? 1 : h;
}

static void stage_init(fx_stage *b, const char *name, int latency, void (*push)(fx_stage *, const double *, int, fx_buf *),
                       void (*destroy)(fx_stage *)) {
    b->name = name;
    b->latency = latency;
    b->push = push;
    b->destroy = destroy;
}

static void plain_destroy(fx_stage *b) { free(b); }

/* ============================================================================ biquad (BiquadStage) */
typedef struct { fx_stage base; fx_bq q[16]; int n; double gain; } st_bq;

static void bq_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_bq *st = (st_bq *)b;
    for (int i = 0; i < n; i++) {
        double y = in[i];
        for (int k = 0; k < st->n; k++) y = fx_bq_run(&st->q[k], y);
        fx_buf_push(out, y * st->gain);
        b->n_in++;
        b->n_out++;
    }
}

fx_stage *fx_stage_biquad(const fx_bq *secs, int n, double gain) {
    st_bq *st = (st_bq *)fx_calloc(1, sizeof(st_bq));
    stage_init(&st->base, "biquad", 0, bq_push, plain_destroy);
    st->n = n > 16 ? 16 : n;
    memcpy(st->q, secs, (size_t)st->n * sizeof(fx_bq));
    for (int k = 0; k < st->n; k++) st->q[k].z1 = st->q[k].z2 = 0.0;
    st->gain = gain;
    return &st->base;
}

/* ============================================================================ modulated delays (ModDelayStage) */
typedef struct {
    fx_stage base;
    int sr, ntaps;
    double base_ms[8], wet[8], dry;
    int ncomp[8];
    fx_sine comps[8][4];
    fx_ring x;
} st_md;

static void md_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_md *st = (st_md *)b;
    for (int i = 0; i < n; i++) {
        i64 t = b->n_in;
        FX_RING(st->x, t) = in[i];
        b->n_in++;
        double nn = (double)t;
        double y = st->dry * in[i];
        for (int v = 0; v < st->ntaps; v++) {
            double d = st->base_ms[v];
            for (int c = 0; c < st->ncomp[v]; c++)
                d = d + st->comps[v][c].amp * sin(FX_TWO_PI * st->comps[v][c].f * nn / st->sr + st->comps[v][c].ph);
            d = d * st->sr / 1000.0;
            y = y + st->wet[v] * fx_cubic_ring(&st->x, nn - d);
        }
        fx_buf_push(out, y);
        b->n_out++;
    }
}

static void md_destroy(fx_stage *b) {
    st_md *st = (st_md *)b;
    fx_ring_free(&st->x);
    free(st);
}

fx_stage *fx_stage_moddelay(int ntaps, const double *base, const double *wet, const int *ncomp, const fx_sine *comps,
                            double dry, const fx_ctx *cx) {
    st_md *st = (st_md *)fx_calloc(1, sizeof(st_md));
    stage_init(&st->base, "moddelay", 0, md_push, md_destroy);
    st->sr = cx->sr;
    st->ntaps = ntaps > 8 ? 8 : ntaps;
    st->dry = dry;
    double maxd = 0.0;
    int off = 0;
    for (int v = 0; v < st->ntaps; v++) {
        st->base_ms[v] = base[v];
        st->wet[v] = wet[v];
        st->ncomp[v] = ncomp[v] > 4 ? 4 : ncomp[v];
        double m = base[v];
        for (int c = 0; c < ncomp[v]; c++) {
            if (c < 4) st->comps[v][c] = comps[off + c];
            m += fabs(comps[off + c].amp);
        }
        off += ncomp[v];
        if (m > maxd) maxd = m;
    }
    fx_ring_init(&st->x, (i64)ceil(maxd * cx->sr / 1000.0) + 16);
    return &st->base;
}

/* ============================================================================ gain curves (AmpModStage) */
typedef struct {
    fx_stage base;
    int sr, mode, eff;
    double p1, p2;
    u64 seed;
    fx_sched sch;
    i64 tk;
    double t0, blen;
    int sob;
} st_am;

static void am_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_am *st = (st_am *)b;
    int sr = st->sr;
    for (int i = 0; i < n; i++) {
        double nn = (double)b->n_in;
        double g;
        if (st->mode == AM_TREMOLO) {
            g = 1.0 - 0.5 * st->p1 * (1.0 - sin(FX_TWO_PI * st->p2 * nn / sr));
        } else if (st->mode == AM_GURGLE) {
            g = 1.0 - 0.5 * st->p1 * (1.0 - sin(FX_TWO_PI * 11.0 * nn / sr + 2.5 * sin(FX_TWO_PI * 1.7 * nn / sr)));
        } else {
            double tt;
            i64 k;
            int have = fx_sched_advance(&st->sch, nn, &tt, &k);
            if (have && k != st->tk) {
                st->tk = k;
                st->t0 = tt;
                if (st->mode == AM_HYST) st->blen = fx_hyst_burst(st->seed, st->eff, k, st->p1, sr);
                else st->sob = fx_cry_sob(st->seed, st->eff, k, st->p1);
            }
            double I = st->p1;
            if (st->mode == AM_HYST) {
                g = 1.0 - 0.1 * I * (0.5 - 0.5 * cos(FX_TWO_PI * 7.0 * nn / sr));
                if (have) {
                    double tau = nn - st->t0;
                    if (tau < st->blen) {
                        double ph = st->p2 * tau / sr;
                        double fr = ph - floor(ph);
                        double h = fr < 0.08 ? fr / 0.08 : exp(-(fr - 0.08) * 4.5);
                        g = 1.0 - 0.85 * I * (1.0 - h);
                    }
                }
            } else {
                g = 1.0 - 0.15 * I * (0.5 - 0.5 * sin(FX_TWO_PI * 5.3 * nn / sr));
                if (have && st->sob) {
                    double tau = nn - st->t0;
                    if (tau < FX_CRY_SOB_S * sr) {
                        double c = 1.0 - 0.75 * I * exp(-tau / (0.18 * sr)) * (0.5 - 0.5 * cos(FX_TWO_PI * 7.5 * tau / sr));
                        g = g * c;
                    }
                }
            }
        }
        fx_buf_push(out, in[i] * g);
        b->n_in++;
        b->n_out++;
    }
}

fx_stage *fx_stage_ampmod(int mode, double p1, double p2, int eff, const fx_ctx *cx) {
    st_am *st = (st_am *)fx_calloc(1, sizeof(st_am));
    stage_init(&st->base, mode == AM_TREMOLO ? "ampmod tremolo" : mode == AM_GURGLE ? "ampmod gurgle" : mode == AM_HYST ? "ampmod hyst" : "ampmod cry",
               0, am_push, plain_destroy);
    st->sr = cx->sr;
    st->mode = mode;
    st->eff = eff;
    st->p1 = p1;
    st->p2 = p2;
    st->seed = cx->seed;
    st->tk = -1;
    if (mode == AM_HYST) fx_hyst_sched(&st->sch, cx->ev, cx->sr, cx->seed, eff);
    else if (mode == AM_CRY) fx_cry_sched(&st->sch, cx->ev, cx->sr, cx->seed, eff, p2);
    return &st->base;
}

/* ============================================================================ waveshapers (ShapeStage) */
typedef struct { fx_stage base; int sr, mode; double p1, p2, p3, g, tg; i64 lastk; double hold; } st_sh;

static void sh_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_sh *st = (st_sh *)b;
    for (int i = 0; i < n; i++) {
        double x = in[i], y;
        double nn = (double)b->n_in;
        if (st->mode == SH_DRIVE) {
            y = tanh(st->g * x) / st->tg;
        } else if (st->mode == SH_CRUSH) {
            double rate = st->p2 < 1.0 ? 1.0 : st->p2 > st->sr ? (double)st->sr : st->p2;
            i64 k = (i64)floor(nn * rate / st->sr);
            if (b->n_in == 0 || k != st->lastk) st->hold = x;
            st->lastk = k;
            double q = pow(2.0, st->p1 - 1.0);
            double c = floor(st->hold * q + 0.5) / q;
            y = (1.0 - st->p3) * x + st->p3 * c;
        } else {
            double ph = nn * st->p1 / st->sr;
            ph = ph - floor(ph);
            int shape = (int)st->p3;
            double car = shape == 1 ? (ph < 0.5 ? 1.0 : -1.0) : shape == 2 ? 4.0 * fabs(ph - 0.5) - 1.0 : sin(FX_TWO_PI * ph);
            y = (1.0 - st->p2) * x + st->p2 * x * car;
        }
        fx_buf_push(out, y);
        b->n_in++;
        b->n_out++;
    }
}

/* drive: p1 = dB; crush: p1 = bits, p2 = rate, p3 = mix; ring: p1 = freq, p2 = mix, p3 = shape */
fx_stage *fx_stage_shape(int mode, double p1, double p2, double p3, const fx_ctx *cx) {
    st_sh *st = (st_sh *)fx_calloc(1, sizeof(st_sh));
    stage_init(&st->base, mode == SH_DRIVE ? "shape drive" : mode == SH_CRUSH ? "shape crush" : "shape ring", 0, sh_push, plain_destroy);
    st->sr = cx->sr;
    st->mode = mode;
    st->p1 = p1;
    st->p2 = p2;
    st->p3 = p3;
    if (mode == SH_DRIVE) {
        st->g = pow(10.0, p1 / 20.0);
        st->tg = tanh(st->g);
    }
    return &st->base;
}

/* ============================================================================ echo (EchoStage) */
typedef struct { fx_stage base; int D; double fb, d, mix; fx_ring line; } st_echo;

static void echo_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_echo *st = (st_echo *)b;
    for (int i = 0; i < n; i++) {
        i64 t = b->n_in;
        double l1 = t - st->D >= 0 ? FX_RING(st->line, t - st->D) : 0.0;
        double l2 = t - st->D - 1 >= 0 ? FX_RING(st->line, t - st->D - 1) : 0.0;
        double e = (1.0 - st->d) * l1 + st->d * l2;
        FX_RING(st->line, t) = in[i] + st->fb * e;
        fx_buf_push(out, in[i] + st->mix * e);
        b->n_in++;
        b->n_out++;
    }
}

static void echo_destroy(fx_stage *b) {
    st_echo *st = (st_echo *)b;
    fx_ring_free(&st->line);
    free(st);
}

fx_stage *fx_stage_echo(double delay_ms, double fb, double damp, double mix, const fx_ctx *cx) {
    st_echo *st = (st_echo *)fx_calloc(1, sizeof(st_echo));
    stage_init(&st->base, "echo", 0, echo_push, echo_destroy);
    st->D = (int)fx_iround(delay_ms * cx->sr / 1000.0);
    if (st->D < 1) st->D = 1;
    st->fb = fb;
    st->d = damp;
    st->mix = mix;
    fx_ring_init(&st->line, st->D + 4);
    return &st->base;
}

/* ============================================================================ reverb (ReverbStage) */
typedef struct {
    fx_stage base;
    double fb, d, mix, wg;
    int P, cd[8], ad[4];
    fx_ring pre, comb[8], ap[4];
} st_rv;

static void rv_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_rv *st = (st_rv *)b;
    for (int i = 0; i < n; i++) {
        i64 t = b->n_in;
        FX_RING(st->pre, t) = in[i];
        double xin = (t - st->P >= 0 ? FX_RING(st->pre, t - st->P) : 0.0) * FX_REVERB_IN_GAIN;
        double wet = 0.0;
        for (int c = 0; c < 8; c++) {
            int D = st->cd[c];
            double l1 = t - D >= 0 ? FX_RING(st->comb[c], t - D) : 0.0;
            double l2 = t - D - 1 >= 0 ? FX_RING(st->comb[c], t - D - 1) : 0.0;
            double e = (1.0 - st->d) * l1 + st->d * l2;
            FX_RING(st->comb[c], t) = xin + st->fb * e;
            wet = wet + e;
        }
        for (int a = 0; a < 4; a++) {
            int D = st->ad[a];
            double prev = t - D >= 0 ? FX_RING(st->ap[a], t - D) : 0.0;
            FX_RING(st->ap[a], t) = wet + 0.5 * prev;
            wet = prev - wet;
        }
        fx_buf_push(out, sqrt(1.0 - st->mix) * in[i] + sqrt(st->mix) * st->wg * wet);
        b->n_in++;
        b->n_out++;
    }
}

static void rv_destroy(fx_stage *b) {
    st_rv *st = (st_rv *)b;
    fx_ring_free(&st->pre);
    for (int c = 0; c < 8; c++) fx_ring_free(&st->comb[c]);
    for (int a = 0; a < 4; a++) fx_ring_free(&st->ap[a]);
    free(st);
}

fx_stage *fx_stage_reverb(double room, double damping, double mix, double predelay_ms, const fx_ctx *cx) {
    st_rv *st = (st_rv *)fx_calloc(1, sizeof(st_rv));
    stage_init(&st->base, "reverb", 0, rv_push, rv_destroy);
    st->fb = 0.70 + 0.28 * room;
    st->d = 0.4 * damping;
    st->mix = mix;
    st->wg = FX_REVERB_WET_GAIN * sqrt(1.0 - st->fb * st->fb);
    double s = cx->sr / 44100.0;
    for (int c = 0; c < 8; c++) {
        st->cd[c] = (int)fx_iround(fx_reverb_combs[c] * s);
        if (st->cd[c] < 2) st->cd[c] = 2;
        fx_ring_init(&st->comb[c], st->cd[c] + 4);
    }
    for (int a = 0; a < 4; a++) {
        st->ad[a] = (int)fx_iround(fx_reverb_allpasses[a] * s);
        if (st->ad[a] < 2) st->ad[a] = 2;
        fx_ring_init(&st->ap[a], st->ad[a] + 4);
    }
    st->P = (int)fx_iround(predelay_ms * cx->sr / 1000.0);
    fx_ring_init(&st->pre, st->P + 4);
    return &st->base;
}

/* ============================================================================ envelope follower (frame_rms) */
typedef struct {
    int he;
    fx_ring x;           /* input history */
    double bsum;         /* running sum of the current block */
    double blocks[4096]; /* block sums: block j covers x[(j-1)he, j*he); block 0 = silence */
    i64 nblocks;         /* complete blocks (including block 0) */
} fx_follow;

static void follow_init(fx_follow *f, int sr, i64 hist) {
    memset(f, 0, sizeof *f);
    f->he = fx_follower_hop(sr);
    fx_ring_init(&f->x, hist + 4 * f->he + 16);
    f->blocks[0] = 0.0;
    f->nblocks = 1;
}

/* add input sample t (block sums are recomputed from the samples, as frame_rms does) */
static void follow_add(fx_follow *f, i64 t, double v) {
    FX_RING(f->x, t) = v;
    if ((t + 1) % f->he == 0) {
        i64 j = (t + 1) / f->he;          /* block j covers [(j-1)he, j*he) */
        double s = 0.0;
        for (i64 q = (j - 1) * f->he; q < j * f->he; q++) { double u = FX_RING(f->x, q); s += u * u; }
        f->blocks[j & 4095] = s;
        f->nblocks = j + 1;
    }
}

static double follow_rms(const fx_follow *f, i64 k) {
    double e = f->blocks[k & 4095] + f->blocks[(k + 1) & 4095];
    return sqrt((e > 0.0 ? e : 0.0) / (2 * f->he));
}

/* ============================================================================ dynamics (DynamicsStage) */
typedef struct {
    fx_stage base;
    fx_follow fo;
    double thr, slope, aa, ar, makeup, g;
    double gdb[4096];
    i64 nframes;          /* frames with a gain: 0..nframes-1 */
} st_dyn;

static void dyn_frames(st_dyn *st) {
    /* frame k needs blocks k and k+1 */
    while (st->nframes + 1 < st->fo.nblocks) {
        i64 k = st->nframes;
        double rms = follow_rms(&st->fo, k);
        double lvl = 20.0 * log10(rms > 1e-6 ? rms : 1e-6);
        double over = lvl - st->thr;
        double tgt = over > 0.0 ? -over * st->slope : 0.0;
        st->g += (tgt < st->g ? st->aa : st->ar) * (tgt - st->g);
        st->gdb[k & 4095] = st->g;
        st->nframes++;
    }
}

static void dyn_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_dyn *st = (st_dyn *)b;
    int he = st->fo.he;
    for (int i = 0; i < n; i++) {
        follow_add(&st->fo, b->n_in, in[i]);
        b->n_in++;
        dyn_frames(st);
        while (b->n_out + b->latency < b->n_in) {
            i64 t = b->n_out;
            i64 k = t / he;
            double fr = (double)(t - k * he) / he;
            if (k + 1 >= st->nframes) b->fault = 1;
            double a = st->gdb[k & 4095], c = st->gdb[(k + 1) & 4095];
            double gdb = a + fr * (c - a);
            fx_buf_push(out, FX_RING(st->fo.x, t) * pow(10.0, (gdb + st->makeup) / 20.0));
            b->n_out++;
        }
    }
}

static void dyn_destroy(fx_stage *b) {
    st_dyn *st = (st_dyn *)b;
    fx_ring_free(&st->fo.x);
    free(st);
}

fx_stage *fx_stage_dynamics(double thr, double ratio, double att_ms, double rel_ms, double makeup, const fx_ctx *cx) {
    st_dyn *st = (st_dyn *)fx_calloc(1, sizeof(st_dyn));
    int he = fx_follower_hop(cx->sr);
    stage_init(&st->base, "dynamics", 2 * he, dyn_push, dyn_destroy);
    follow_init(&st->fo, cx->sr, 2 * he);
    st->thr = thr;
    st->slope = 1.0 - 1.0 / ratio;
    st->aa = 1.0 - exp(-he / (att_ms * cx->sr / 1000.0));
    st->ar = 1.0 - exp(-he / (rel_ms * cx->sr / 1000.0));
    st->makeup = makeup;
    return &st->base;
}

/* ============================================================================ noise (NoiseStage) */
typedef struct {
    fx_stage base;
    int sr, eff, sched, use_env, use_s;
    u64 seed;
    fx_bq q[8];
    int nq;
    double a, b, c, d, s1, s2, cp, camp;
    fx_follow fo;
    fx_sched sch;
    i64 tk;
    double t0, blen;
    int sob;
} st_ns;

static double ns_sched_env(st_ns *st, double nn) {
    double tt;
    i64 k;
    int have = fx_sched_advance(&st->sch, nn, &tt, &k);
    if (!have) return 0.0;
    int sr = st->sr;
    if (k != st->tk) {
        st->tk = k;
        st->t0 = tt;
        if (st->sched == NS_HYST) st->blen = fx_hyst_burst(st->seed, st->eff, k, st->s1, sr);
        else st->sob = fx_cry_sob(st->seed, st->eff, k, st->s1);
    }
    double tau = nn - st->t0;
    if (st->sched == NS_HYST) {
        if (!(tau < st->blen)) return 0.0;
        double ph = st->s2 * tau / sr;
        double fr = ph - floor(ph);
        return exp(-fr * 12.0);
    }
    if (!st->sob) return 0.0;
    double g0 = FX_CRY_SOB_S * sr;
    double u = (tau - g0) / (0.35 * sr);
    if (!(u >= 0.0 && u < 1.0)) return 0.0;
    double s = u < 0.6 ? sin(0.5 * FX_PI * u / 0.6) : cos(0.5 * FX_PI * (u - 0.6) / 0.4);
    return s * s;
}

static void ns_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_ns *st = (st_ns *)b;
    int he = st->fo.he;
    for (int i = 0; i < n; i++) {
        follow_add(&st->fo, b->n_in, in[i]);
        b->n_in++;
        while (b->n_out + b->latency < b->n_in) {
            i64 t = b->n_out;
            double nn = (double)t;
            double noise = 2.0 * fx_uniform(st->seed, fx_stream(st->eff, FX_P_NOISE, 0), (u64)t) - 1.0;
            for (int k = 0; k < st->nq; k++) noise = fx_bq_run(&st->q[k], noise);
            double lvl = st->d, env = 0.0, S = 0.0;
            if (st->use_env) {
                i64 k = t / he;
                double fr = (double)(t - k * he) / he;
                if (k + 2 >= st->fo.nblocks) b->fault = 1;
                double ra = follow_rms(&st->fo, k), rb = follow_rms(&st->fo, k + 1);
                env = ra + fr * (rb - ra);
            }
            if (st->use_s) S = ns_sched_env(st, nn);
            if (st->use_env && st->a != 0.0) lvl = lvl + st->a * env;
            if (st->use_s && st->b != 0.0) lvl = lvl + st->b * S;
            if (st->use_env && st->use_s && st->c != 0.0) lvl = lvl + st->c * env * S;
            double y = FX_RING(st->fo.x, t) + noise * lvl;
            if (st->cp > 0.0) {
                double u = fx_uniform(st->seed, fx_stream(st->eff, FX_P_CRACKLE, 0), (u64)t);
                double v = fx_uniform(st->seed, fx_stream(st->eff, FX_P_CRACKLE_AMP, 0), (u64)t);
                y = y + (u < st->cp ? (2.0 * v - 1.0) * st->camp : 0.0);
            }
            fx_buf_push(out, y);
            b->n_out++;
        }
    }
}

static void ns_destroy(fx_stage *b) {
    st_ns *st = (st_ns *)b;
    fx_ring_free(&st->fo.x);
    free(st);
}

fx_stage *fx_stage_noise(int eff, const fx_bq *secs, int nsec, double a, double b, double c, double d, int sched,
                         double s1, double s2, double crackle_p, double crackle_amp, const fx_ctx *cx) {
    st_ns *st = (st_ns *)fx_calloc(1, sizeof(st_ns));
    int he = fx_follower_hop(cx->sr);
    st->use_env = (a != 0.0 || c != 0.0);
    st->use_s = (b != 0.0 || c != 0.0) && sched != NS_NONE;
    stage_init(&st->base, sched == NS_HYST ? "noise hyst" : sched == NS_CRY ? "noise cry" : "noise", st->use_env ? 2 * he : 0,
               ns_push, ns_destroy);
    st->sr = cx->sr;
    st->eff = eff;
    st->seed = cx->seed;
    st->nq = nsec > 8 ? 8 : nsec;
    memcpy(st->q, secs, (size_t)st->nq * sizeof(fx_bq));
    for (int k = 0; k < st->nq; k++) st->q[k].z1 = st->q[k].z2 = 0.0;
    st->a = a; st->b = b; st->c = c; st->d = d;
    st->sched = sched;
    st->s1 = s1;
    st->s2 = s2;
    st->cp = crackle_p;
    st->camp = crackle_amp;
    st->tk = -1;
    follow_init(&st->fo, cx->sr, 2 * he);
    if (sched == NS_HYST) fx_hyst_sched(&st->sch, cx->ev, cx->sr, cx->seed, eff);
    else if (sched == NS_CRY) fx_cry_sched(&st->sch, cx->ev, cx->sr, cx->seed, eff, s2);
    return &st->base;
}

/* ============================================================================ whisper (WhisperStage) */
typedef struct {
    fx_stage base;
    int sr, eff, nf, hop, K, B;
    u64 seed;
    double amount, lowcut;
    double *win, *re, *im, *cs;
    fx_ring x, acc;
    i64 m0, next_m;
} st_wh;

static void wh_frame(st_wh *st, i64 m) {
    int nf = st->nf, K = st->K;
    i64 s0 = m * st->hop;
    for (int i = 0; i < nf; i++) {
        i64 q = s0 + i;
        st->re[i] = (q >= 0 ? FX_RING(st->x, q) : 0.0) * st->win[i];
        st->im[i] = 0.0;
    }
    fx_fft(st->re, st->im, nf, 0);
    st->cs[0] = 0.0;
    for (int k = 0; k < K; k++) st->cs[k + 1] = st->cs[k] + (st->re[k] * st->re[k] + st->im[k] * st->im[k]);
    u64 stream = fx_stream(st->eff, FX_P_PHASE, 0);
    for (int k = 0; k < K; k++) {
        int lo = k - st->B < 0 ? 0 : k - st->B;
        int hi = k + st->B > K - 1 ? K - 1 : k + st->B;
        double S = (st->cs[hi + 1] - st->cs[lo]) / (hi - lo + 1);
        double mag = sqrt(S > 0.0 ? S : 0.0);
        if (st->lowcut > 0.0) {
            double fk = (double)k * st->sr / nf;
            double wl = fk >= st->lowcut ? 1.0 : (fk / st->lowcut) * (fk / st->lowcut);
            mag = mag * wl;
        }
        double th = FX_TWO_PI * fx_uniform(st->seed, stream, (u64)((m - st->m0) * K + k));
        st->re[k] = mag * cos(th);
        st->im[k] = (k == 0 || k == K - 1) ? 0.0 : mag * sin(th);
    }
    for (int k = 1; k < K - 1; k++) {
        st->re[nf - k] = st->re[k];
        st->im[nf - k] = -st->im[k];
    }
    fx_fft(st->re, st->im, nf, 1);
    for (int i = 0; i < nf; i++) {
        i64 q = s0 + i;
        if (q >= 0) FX_RING(st->acc, q) += st->re[i] / nf * st->win[i] * 0.5;
    }
}

static void wh_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_wh *st = (st_wh *)b;
    for (int i = 0; i < n; i++) {
        FX_RING(st->x, b->n_in) = in[i];
        b->n_in++;
        while (b->n_in >= st->next_m * st->hop + st->nf) {
            wh_frame(st, st->next_m);
            st->next_m++;
        }
        while (b->n_out + b->latency < b->n_in) {
            i64 t = b->n_out;
            double wh = FX_RING(st->acc, t) * FX_WHISPER_GAIN;
            FX_RING(st->acc, t) = 0.0;
            fx_buf_push(out, (1.0 - st->amount) * FX_RING(st->x, t) + st->amount * wh);
            b->n_out++;
        }
    }
}

static void wh_destroy(fx_stage *b) {
    st_wh *st = (st_wh *)b;
    free(st->win); free(st->re); free(st->im); free(st->cs);
    fx_ring_free(&st->x);
    fx_ring_free(&st->acc);
    free(st);
}

fx_stage *fx_stage_whisper(int eff, double amount, double lowcut, double smooth, const fx_ctx *cx) {
    st_wh *st = (st_wh *)fx_calloc(1, sizeof(st_wh));
    int nf = 1;
    while (nf < 0.032 * cx->sr) nf <<= 1;
    if (nf < 64) nf = 64;
    stage_init(&st->base, "whisper", nf - 1, wh_push, wh_destroy);
    st->sr = cx->sr;
    st->eff = eff;
    st->seed = cx->seed;
    st->nf = nf;
    st->hop = nf / 4;
    st->K = nf / 2 + 1;
    st->B = (int)fx_iround(0.5 * smooth / ((double)cx->sr / nf));
    if (st->B < 1) st->B = 1;
    st->amount = amount;
    st->lowcut = lowcut;
    st->win = (double *)fx_calloc((size_t)nf, sizeof(double));
    st->re = (double *)fx_calloc((size_t)nf, sizeof(double));
    st->im = (double *)fx_calloc((size_t)nf, sizeof(double));
    st->cs = (double *)fx_calloc((size_t)st->K + 1, sizeof(double));
    for (int i = 0; i < nf; i++) st->win[i] = sqrt(0.5 - 0.5 * cos(FX_TWO_PI * i / nf));
    fx_ring_init(&st->x, 2 * nf + 16);
    fx_ring_init(&st->acc, 2 * nf + 16);
    st->m0 = -(nf / st->hop - 1);
    st->next_m = st->m0;
    return &st->base;
}

/* ============================================================================ bubbles (BubbleStage) */
typedef struct { i64 t; double f0; i64 dur; double amp; } fx_bubble;
typedef struct {
    fx_stage base;
    int sr, eff;
    u64 seed, stream;
    double amount, mean_gap;
    fx_bubble next;
    i64 k;
    fx_bubble act[64];
    int nact;
} st_bb;

static void bb_make(st_bb *st, i64 prev_t) {
    i64 k = st->k;
    fx_bubble b;
    b.t = prev_t + fx_iround((0.5 + fx_uniform(st->seed, st->stream, (u64)(5 * k))) * st->mean_gap);
    double f0 = 250.0 + 900.0 * fx_uniform(st->seed, st->stream, (u64)(5 * k + 1));
    double fmax = 0.4 * st->sr / 4.0;
    b.f0 = f0 < fmax ? f0 : fmax;
    b.dur = fx_iround((0.04 + 0.08 * fx_uniform(st->seed, st->stream, (u64)(5 * k + 2))) * st->sr);
    if (b.dur < 8) b.dur = 8;
    b.amp = 0.06 * st->amount * (0.5 + 0.5 * fx_uniform(st->seed, st->stream, (u64)(5 * k + 3)));
    st->next = b;
}

static void bb_push(fx_stage *b, const double *in, int n, fx_buf *out) {
    st_bb *st = (st_bb *)b;
    int sr = st->sr;
    for (int i = 0; i < n; i++) {
        i64 t = b->n_in;
        while (st->next.t <= t) {
            if (st->nact < 64) st->act[st->nact++] = st->next;
            st->k++;
            bb_make(st, st->next.t);
        }
        double y = in[i];
        int w = 0;
        for (int q = 0; q < st->nact; q++) {
            fx_bubble *bu = &st->act[q];
            double tau = (double)(t - bu->t);
            if (t - bu->t < bu->dur) {
                double dur = (double)bu->dur;
                double ph = FX_TWO_PI * bu->f0 * (tau + 1.5 * tau * tau / dur) / sr;
                double env = sin(FX_PI * tau / dur) * exp(-3.0 * tau / dur);
                y += bu->amp * env * sin(ph);
                st->act[w++] = *bu;
            }
        }
        st->nact = w;
        fx_buf_push(out, y);
        b->n_in++;
        b->n_out++;
    }
}

fx_stage *fx_stage_bubbles(int eff, double amount, const fx_ctx *cx) {
    st_bb *st = (st_bb *)fx_calloc(1, sizeof(st_bb));
    stage_init(&st->base, "bubbles", 0, bb_push, plain_destroy);
    st->sr = cx->sr;
    st->eff = eff;
    st->seed = cx->seed;
    st->stream = fx_stream(eff, FX_P_BUBBLE, 0);
    st->amount = amount;
    st->mean_gap = cx->sr * (0.6 - 0.45 * amount);
    st->k = 0;
    bb_make(st, 0);
    return &st->base;
}
