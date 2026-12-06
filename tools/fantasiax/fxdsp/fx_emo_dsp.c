/* fx_emo_dsp.c - the emotion engine's building blocks: exact helpers, noise and filters
 * (voiceforge/fx/emotion/core.py), the offline pitch tracker and the guarded PSOLA
 * (pitch.py: _nccf_raw, _analysis_marks, _add_grain; emotion/psola.py), the line analysis
 * (emotion/line.py), the kit (emotion/kit.py) and the position map (emotion.PosMap). */
#include "fx_emo.h"

/* ============================================================================ vectors */
void *emo_grow(void *p, int *cap, int need, size_t sz) {
    if (need <= *cap) return p;
    int nc = *cap > 0 ? *cap : 16;
    while (nc < need) nc *= 2;
    void *q = realloc(p, (size_t)nc * sz);
    if (!q) { fprintf(stderr, "fxdsp: out of memory\n"); abort(); }
    *cap = nc;
    return q;
}

dvec dv_zeros(i64 n) {
    dvec a;
    a.n = n > 0 ? n : 0;
    a.v = (double *)fx_calloc((size_t)(a.n > 0 ? a.n : 1), sizeof(double));
    return a;
}

dvec dv_from(const double *p, i64 n) {
    dvec a = dv_zeros(n);
    if (a.n > 0) memcpy(a.v, p, (size_t)a.n * sizeof(double));
    return a;
}

dvec dv_concat(const dvec *parts, int k) {
    i64 t = 0;
    for (int i = 0; i < k; i++) t += parts[i].n;
    dvec a = dv_zeros(t);
    i64 o = 0;
    for (int i = 0; i < k; i++) {
        if (parts[i].n > 0) memcpy(a.v + o, parts[i].v, (size_t)parts[i].n * sizeof(double));
        o += parts[i].n;
    }
    return a;
}

void dv_free(dvec *a) {
    free(a->v);
    a->v = NULL;
    a->n = 0;
}

/* ============================================================================ random (core.Rand) */
void er_init(emo_rand *r, u64 seed, int eff, int sub) {
    r->seed = seed & 0xFFFFFFFFULL;
    r->strm = fx_stream(eff, FX_P_EMOTION, sub);
    r->i = 0;
}

double er_uniform(emo_rand *r) {
    double v = fx_uniform(r->seed, r->strm, 4 * r->i);
    r->i++;
    return v;
}

double er_normal(emo_rand *r) {
    double v = fx_gauss(r->seed, r->strm, r->i);
    r->i++;
    return v;
}

void er_uniforms(emo_rand *r, double *out, i64 n) {
    for (i64 k = 0; k < n; k++) out[k] = fx_uniform(r->seed, r->strm, 4 * (r->i + (u64)k));
    r->i += (u64)n;
}

void er_normals(emo_rand *r, double *out, i64 n) {
    for (i64 k = 0; k < n; k++) out[k] = fx_gauss(r->seed, r->strm, r->i + (u64)k);
    r->i += (u64)n;
}

u64 er_sub_seed(emo_rand *r) {
    u64 v = fx_rng_u64(r->seed, r->strm, 4 * r->i);
    r->i++;
    return (v >> 34) + 1;
}

/* ============================================================================ exact helpers */
double emo_lin01(i64 i, i64 m) { return m <= 1 ? 0.0 : (double)i / (double)(m - 1); }

double emo_smoothstep(double u) {
    u = u < 0.0 ? 0.0 : u > 1.0 ? 1.0 : u;
    return u * u * (3.0 - 2.0 * u);
}

static int cmp_dbl(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y ? 1 : 0;
}

static double *sorted_copy(const double *v, i64 n) {
    double *s = (double *)fx_calloc((size_t)(n > 0 ? n : 1), sizeof(double));
    if (n > 0) memcpy(s, v, (size_t)n * sizeof(double));
    qsort(s, (size_t)n, sizeof(double), cmp_dbl);
    return s;
}

double emo_median(const double *v, i64 n) {
    if (n <= 0) return 0.0;
    double *s = sorted_copy(v, n);
    i64 h = n / 2;
    double r = (n & 1) ? s[h] : (s[h - 1] + s[h]) / 2.0;
    free(s);
    return r;
}

double emo_percentile(const double *v, i64 n, double q) {
    if (n <= 0) return 0.0;
    double *s = sorted_copy(v, n);
    double h = (double)(n - 1) * (q / 100.0);
    i64 lo = (i64)floor(h);
    i64 hi = lo + 1 < n - 1 ? lo + 1 : n - 1;
    double r = s[lo] + (s[hi] - s[lo]) * (h - (double)lo);
    free(s);
    return r;
}

double emo_interp_pts(double u, const double *xs, const double *ys, int n) {
    int c = 0;
    while (c < n && xs[c] <= u) c++;                 /* searchsorted(side='right') */
    int j = c - 1;
    if (j > n - 2) j = n - 2;
    if (j < 0) j = 0;
    double out = ys[j] + (ys[j + 1] - ys[j]) * ((u - xs[j]) / (xs[j + 1] - xs[j]));
    if (u <= xs[0]) out = ys[0];
    if (u >= xs[n - 1]) out = ys[n - 1];
    return out;
}

double emo_seqsum(const double *v, i64 n) {
    if (n <= 0) return 0.0;
    double s = v[0];
    for (i64 i = 1; i < n; i++) s += v[i];
    return s;
}

dvec emo_to_rate(const double *curve, i64 nc, i64 n, int sr) {
    dvec o = dv_zeros(n);
    for (i64 i = 0; i < n; i++) {
        double p = (double)i * EMO_CR / sr;
        i64 k = (i64)floor(p);
        if (k > nc - 2) k = nc - 2;
        double fr = p - (double)k;
        o.v[i] = curve[k] + (curve[k + 1] - curve[k]) * fr;
    }
    return o;
}

/* ============================================================================ frames, smoothing, noise */
int emo_frame_hop(int sr) {
    i64 h = fx_iround(sr * 0.005);
    return h < 1 ? 1 : (int)h;
}

dvec emo_frame_energy(const double *x, i64 n, int sr) {
    int h = emo_frame_hop(sr);
    i64 w = fx_iround(sr * 0.025);
    i64 nf = n / h + 1;
    i64 np = n + 2 * w;
    double *c = (double *)fx_calloc((size_t)np + 1, sizeof(double));
    for (i64 j = 0; j < np; j++) {
        double v = (j >= w && j < w + n) ? x[j - w] : 0.0;
        c[j + 1] = c[j] + v * v;
    }
    dvec e = dv_zeros(nf);
    for (i64 k = 0; k < nf; k++) {
        i64 idx = k * h + w;
        i64 a = idx - w / 2, b = idx + w / 2;
        a = a < 0 ? 0 : a > np ? np : a;
        b = b < 0 ? 0 : b > np ? np : b;
        i64 d = b - a > 1 ? b - a : 1;
        e.v[k] = (c[b] - c[a]) / (double)d;
    }
    free(c);
    return e;
}

static double db10(double v) { return 10.0 * log10(v + 1e-12); }

dvec emo_box(const double *v, i64 n, int nb) {
    if (nb <= 1 || n == 0) return dv_from(v, n);
    i64 left = nb / 2, tot = n + nb - 1;
    double *c = (double *)fx_calloc((size_t)tot + 1, sizeof(double));
    for (i64 i = 0; i < tot; i++) {
        i64 k = i - left;
        double x = k < 0 ? v[0] : k >= n ? v[n - 1] : v[k];
        c[i + 1] = c[i] + x;
    }
    dvec o = dv_zeros(n);
    for (i64 i = 0; i < n; i++) o.v[i] = (c[i + nb] - c[i]) / nb;
    free(c);
    return o;
}

dvec emo_smooth_noise(i64 n, double fs, double rate_hz, emo_rand *rnd) {
    i64 step = (i64)(fs / (rate_hz * 2.0));
    if (step < 1) step = 1;
    i64 m = n / step + 4;
    double *pts = (double *)fx_calloc((size_t)m, sizeof(double));
    er_normals(rnd, pts, m);
    if (n <= 0) { free(pts); return dv_zeros(0); }
    dvec y = dv_zeros(n);
    for (i64 i = 0; i < n; i++) {
        i64 k = i / step;
        y.v[i] = pts[k] + (pts[k + 1] - pts[k]) * ((double)(i - k * step) / (double)step);
    }
    free(pts);
    for (int o = 0; o < 2; o++) {
        dvec z = emo_box(y.v, n, (int)step);
        dv_free(&y);
        y = z;
    }
    double mu = emo_seqsum(y.v, n) / (double)n;
    double s2 = 0.0;
    for (i64 i = 0; i < n; i++) {
        double d = y.v[i] - mu;
        s2 = i ? s2 + d * d : d * d;
    }
    double s = sqrt(s2 / (double)n);
    if (s > 0.0)
        for (i64 i = 0; i < n; i++) y.v[i] = y.v[i] / s;
    return y;
}

double emo_rfftfreq(int k, int nfft, int sr) { return (double)k * (1.0 / ((double)nfft * (1.0 / sr))); }

static double hanning(int i, int n) { return n == 1 ? 1.0 : 0.5 - 0.5 * cos(FX_TWO_PI * i / (n - 1)); }

/* np.fft.irfft(spec(re, im over 0..nfft/2), nfft) into out[nfft] */
static void irfft(const double *re, const double *im, int nfft, double *out) {
    double *r = (double *)fx_calloc((size_t)nfft, sizeof(double));
    double *i = (double *)fx_calloc((size_t)nfft, sizeof(double));
    int h = nfft / 2;
    for (int k = 0; k <= h; k++) {
        r[k] = re[k];
        i[k] = (k == 0 || k == h) ? 0.0 : (im ? im[k] : 0.0);
    }
    for (int k = h + 1; k < nfft; k++) { r[k] = r[nfft - k]; i[k] = -i[nfft - k]; }
    fx_fft(r, i, nfft, 1);
    for (int k = 0; k < nfft; k++) out[k] = r[k] / nfft;
    free(r);
    free(i);
}

dvec emo_spectral_env(const double *seg, i64 n, int sr, int nfft) {
    i64 len = n < nfft ? nfft : n;
    int hop = nfft / 4, K = nfft / 2 + 1;
    i64 fr = 1 + (len - nfft) / hop;
    double *P = (double *)fx_calloc((size_t)K, sizeof(double));
    double *re = (double *)fx_calloc((size_t)nfft, sizeof(double));
    double *im = (double *)fx_calloc((size_t)nfft, sizeof(double));
    for (i64 f = 0; f < fr; f++) {
        for (int j = 0; j < nfft; j++) {
            i64 q = f * hop + j;
            re[j] = (q < n ? seg[q] : 0.0) * hanning(j, nfft);
            im[j] = 0.0;
        }
        fx_fft(re, im, nfft, 0);
        for (int k = 0; k < K; k++) P[k] += re[k] * re[k] + im[k] * im[k];
    }
    double *lp = (double *)fx_calloc((size_t)K, sizeof(double));
    for (int k = 0; k < K; k++) lp[k] = log(P[k] / (double)fr + 1e-12);
    double *c = (double *)fx_calloc((size_t)nfft, sizeof(double));
    irfft(lp, NULL, nfft, c);
    int q = (int)(0.0022 * sr);
    if (q < 5) q = 5;
    for (int k = 0; k < nfft; k++) {
        double l = 0.0;
        if (k < q) l = 1.0;
        if (k >= nfft - q + 1) l = 1.0;
        if (k >= q - 4 && k < q) l = 1.0 - (k - (q - 4)) / 3.0;
        re[k] = c[k] * l;
        im[k] = 0.0;
    }
    fx_fft(re, im, nfft, 0);
    dvec env = dv_zeros(K);
    for (int k = 0; k < K; k++) env.v[k] = exp(0.5 * re[k]);
    free(P); free(re); free(im); free(lp); free(c);
    return env;
}

/* full linear convolution of w (nw) and h (nh): samples [start, start + count) */
static dvec conv_part(const double *w, i64 nw, const double *h, i64 nh, i64 start, i64 count) {
    i64 m = nw + nh - 1;
    int P = 1;
    while (P < m) P <<= 1;
    double *ar = (double *)fx_calloc((size_t)P, sizeof(double)), *ai = (double *)fx_calloc((size_t)P, sizeof(double));
    double *br = (double *)fx_calloc((size_t)P, sizeof(double)), *bi = (double *)fx_calloc((size_t)P, sizeof(double));
    for (i64 i = 0; i < nw; i++) ar[i] = w[i];
    for (i64 i = 0; i < nh; i++) br[i] = h[i];
    fx_fft(ar, ai, P, 0);
    fx_fft(br, bi, P, 0);
    for (int k = 0; k < P; k++) {
        double r = ar[k] * br[k] - ai[k] * bi[k], i = ar[k] * bi[k] + ai[k] * br[k];
        ar[k] = r;
        ai[k] = i;
    }
    fx_fft(ar, ai, P, 1);
    dvec y = dv_zeros(count);
    for (i64 i = 0; i < count; i++) y.v[i] = (start + i < P) ? ar[start + i] / P : 0.0;
    free(ar); free(ai); free(br); free(bi);
    return y;
}

dvec emo_shaped_noise(i64 n, int sr, const double *mag, emo_rand *rnd, int nfft) {
    (void)sr;
    if (n <= 0) return dv_zeros(0);
    double *h0 = (double *)fx_calloc((size_t)nfft, sizeof(double));
    double *h = (double *)fx_calloc((size_t)nfft, sizeof(double));
    irfft(mag, NULL, nfft, h0);
    int sh = nfft / 2;
    for (int j = 0; j < nfft; j++) h[j] = h0[((j - sh) % nfft + nfft) % nfft] * hanning(j, nfft);
    double *w = (double *)fx_calloc((size_t)(n + nfft), sizeof(double));
    er_normals(rnd, w, n + nfft);
    dvec y = conv_part(w, n + nfft, h, nfft, nfft, n);
    free(h0); free(h); free(w);
    double s = 0.0;
    for (i64 i = 0; i < n; i++) s = i ? s + y.v[i] * y.v[i] : y.v[i] * y.v[i];
    s = sqrt(s / (double)n);
    if (s > 0.0)
        for (i64 i = 0; i < n; i++) y.v[i] = y.v[i] / s;
    return y;
}

dvec emo_band_mag(int sr, int nfft, const emo_peak *pk, int npk, double floor_, double hp, double lp) {
    int K = nfft / 2 + 1;
    dvec m = dv_zeros(K);
    for (int k = 0; k < K; k++) {
        double f = emo_rfftfreq(k, nfft, sr), v = floor_;
        for (int p = 0; p < npk; p++) {
            double d = (f - pk[p].fc) / (pk[p].bw / 2.0);
            v += pk[p].g / (1.0 + d * d);
        }
        if (hp > 0.0) { double r = hp / (f > 1.0 ? f : 1.0); v *= 1.0 / sqrt(1.0 + r * r * r * r); }
        if (lp > 0.0) { double r = f / lp; v *= 1.0 / sqrt(1.0 + r * r * r * r); }
        m.v[k] = v;
    }
    return m;
}

void emo_tilt(double *mag, int sr, int nfft, double db_per_oct, double f0) {
    int K = nfft / 2 + 1;
    for (int k = 0; k < K; k++) {
        double f = emo_rfftfreq(k, nfft, sr);
        if (f > f0) mag[k] *= pow(10.0, db_per_oct * log2(f / f0) / 20.0);
    }
}

/* ============================================================================ filters and dynamics */
dvec emo_bq(const double *x, i64 n, int sr, const emo_bqsec *s, int ns) {
    dvec y = dv_from(x, n);
    for (int k = 0; k < ns; k++) {
        fx_bq q;
        memset(&q, 0, sizeof q);
        fx_bq_design(&q, s[k].kind, s[k].f, s[k].q, s[k].g, sr);
        q.z1 = q.z2 = 0.0;
        for (i64 i = 0; i < n; i++) y.v[i] = fx_bq_run(&q, y.v[i]);
    }
    return y;
}

void emo_soft_limit(double *y, i64 n, double ceiling) {
    double k = 0.8 * ceiling, r = ceiling - k;
    for (i64 i = 0; i < n; i++) {
        double a = fabs(y[i]);
        if (a > k) y[i] = (y[i] > 0.0 ? 1.0 : -1.0) * (k + r * tanh((a - k) / r));
    }
}

double emo_active_rms(const double *y, i64 n, int sr) {
    dvec e = emo_frame_energy(y, n, sr);
    if (e.n == 0) { dv_free(&e); return 1e-9; }
    double top = e.v[0];
    for (i64 i = 1; i < e.n; i++) if (e.v[i] > top) top = e.v[i];
    if (!(top > 0.0)) { dv_free(&e); return 1e-9; }
    double lt = 10.0 * log10(top + 1e-12), sw = 0.0, swe = 0.0;
    for (i64 i = 0; i < e.n; i++) {
        double w = emo_smoothstep((db10(e.v[i]) - lt + 41.0) / 6.0);
        sw = i ? sw + w : w;
        swe = i ? swe + w * e.v[i] : w * e.v[i];
    }
    dv_free(&e);
    return sw > 0.0 ? sqrt(swe / sw) : 1e-9;
}

/* core.whisper: the streaming whisper stage run over the whole signal, latency removed */
dvec emo_whisper(const double *y, i64 n, int sr, u64 seed, int eff, double lowcut, double smooth) {
    fx_ctx cx;
    cx.sr = sr;
    cx.seed = seed;
    cx.ev = NULL;
    fx_stage *st = fx_stage_whisper(eff, 1.0, lowcut, smooth, &cx);
    fx_buf out = { 0 };
    const int BL = 4096;
    for (i64 i = 0; i < n; i += BL) st->push(st, y + i, (int)(n - i < BL ? n - i : BL), &out);
    double *z = (double *)fx_calloc((size_t)st->latency + 1, sizeof(double));
    st->push(st, z, st->latency, &out);
    free(z);
    dvec r = dv_zeros(n);
    for (i64 i = 0; i < n && i < out.n; i++) r.v[i] = out.v[i];
    fx_buf_free(&out);
    st->destroy(st);
    return r;
}

dvec emo_pre_emphasis(const double *w, i64 n, double a) {
    dvec o = dv_zeros(n);
    for (i64 i = 0; i < n; i++) o.v[i] = i ? w[i] - a * w[i - 1] : w[0];
    return o;
}

dvec emo_shout(const double *y, i64 n, int sr, double drive_db) {
    emo_bqsec s[2] = { { BQ_HP, 140.0, 0.707, 0.0 }, { BQ_PEAK, 0.22 * sr < 2500.0 ? 0.22 * sr : 2500.0, 1.0, 6.0 } };
    dvec z = emo_bq(y, n, sr, s, 2);
    double g = pow(10.0, drive_db / 20.0), ss = 0.0;
    for (i64 i = 0; i < n; i++) ss = i ? ss + z.v[i] * z.v[i] : z.v[i] * z.v[i];
    double s0 = sqrt(ss / (double)(n > 1 ? n : 1)) + 1e-12;
    for (i64 i = 0; i < n; i++) z.v[i] = tanh(z.v[i] / s0 * 0.3 * g) * s0 / (0.3 * g) * 1.6;
    return z;
}

void emo_finish(double *y, i64 n, int sr, double ref_rms) {
    double r = emo_active_rms(y, n, sr);
    double k = ref_rms / (r > 1e-9 ? r : 1e-9);
    for (i64 i = 0; i < n; i++) y[i] = y[i] * k;
    emo_soft_limit(y, n, 0.97);
}

/* ============================================================================ offline tracker (pitch.py) */
typedef struct { int sr, pmax, pmin, hop, tu, amax; } emo_geo;

static emo_geo geo_of(int sr) {
    emo_geo g;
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

typedef struct { const double *v; i64 n; } xbuf;
#define XB(b, i) ((i) >= 0 && (i) < (b).n ? (b).v[(i)] : 0.0)

/* pitch._nccf_raw for frame k (xp[off + n] = x[n]); energies as differences of running sums.
 * Every lag's correlation is summed over j in order (Python's direct sums); a frame whose samples all
 * lie inside the buffer reads them without bounds checks and sums four lags at a time, so the
 * additions of different lags overlap (the same sums, about four times faster). */
static void frame_sums(xbuf xp, i64 s0, int W, int P, double *num, double *c2) {
    c2[0] = 0.0;
    if (s0 >= 0 && s0 + 2 * (i64)P <= xp.n) {
        const double *a = xp.v + s0;
        for (int j = 0; j < 2 * P; j++) c2[j + 1] = c2[j] + a[j] * a[j];
        int tau = 1;
        for (; tau + 3 <= P; tau += 4) {
            const double *b = a + tau;
            double n0 = 0.0, n1 = 0.0, n2 = 0.0, n3 = 0.0;
            for (int j = 0; j < W; j++) {
                double aj = a[j];
                n0 += aj * b[j];
                n1 += aj * b[j + 1];
                n2 += aj * b[j + 2];
                n3 += aj * b[j + 3];
            }
            num[tau] = n0; num[tau + 1] = n1; num[tau + 2] = n2; num[tau + 3] = n3;
        }
        for (; tau <= P; tau++) {
            const double *b = a + tau;
            double n0 = 0.0;
            for (int j = 0; j < W; j++) n0 += a[j] * b[j];
            num[tau] = n0;
        }
        return;
    }
    for (int j = 0; j < 2 * P; j++) { double v = XB(xp, s0 + j); c2[j + 1] = c2[j] + v * v; }
    for (int tau = 1; tau <= P; tau++) {
        double n0 = 0.0;
        for (int j = 0; j < W; j++) n0 += XB(xp, s0 + j) * XB(xp, s0 + tau + j);
        num[tau] = n0;
    }
}

static double track_frame_x(xbuf xp, int off, i64 k, const emo_geo *c, double *nc, double *c2) {
    int W = c->pmax, P = c->pmax;
    i64 s0 = off + k * c->hop - P;
    frame_sums(xp, s0, W, P, nc, c2);                  /* nc[tau] = the correlation sums, then the NCCF */
    double ea = c2[W], etot = c2[2 * P] > 0.0 ? c2[2 * P] : 0.0;
    double floor_e = FX_NCCF_FLOOR * etot;
    for (int tau = 1; tau <= P; tau++) {
        double num = nc[tau];
        double eb = c2[tau + W] - c2[tau];
        if (eb < 0.0) eb = 0.0;
        double r = (ea >= floor_e && eb >= floor_e && etot > 0.0) ? num / sqrt(ea * eb) : 0.0;
        nc[tau] = r < -1.0 ? -1.0 : r > 1.0 ? 1.0 : r;
    }
    double rms = sqrt(etot / (2 * P));
    int lo = c->pmin, hi = c->pmax - 1;
    double runmin = INFINITY, rmax = -2.0;
    for (int tau = 1; tau <= hi; tau++) {
        if (nc[tau] < runmin) runmin = nc[tau];
        if (tau >= lo && nc[tau] - runmin >= FX_NCCF_DIP && nc[tau] > rmax) rmax = nc[tau];
    }
    if (rms < FX_SILENCE_RMS || rmax < FX_NCCF_VOICED) return 0.0;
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
    double den = a - 2.0 * bb + cc, per = (double)t;
    if (den < 0.0) {
        double d = 0.5 * (a - cc) / den;
        per += d < -0.5 ? -0.5 : d > 0.5 ? 0.5 : d;
    }
    return per;
}

static double med3(double a, double b, double c) {
    if (a > b) { double t = a; a = b; b = t; }
    if (b > c) { double t = b; b = c; c = t; }
    if (a > b) { double t = a; a = b; b = t; }
    return b;
}

/* pitch._track: smoothed periods of frames 0..n_frames-1 */
static double *track_x(xbuf xp, int off, i64 n_frames, const emo_geo *c) {
    double *raw = (double *)fx_calloc((size_t)n_frames + 2, sizeof(double));
    double *nc = (double *)fx_calloc((size_t)c->pmax + 2, sizeof(double));
    double *c2 = (double *)fx_calloc((size_t)(2 * c->pmax) + 2, sizeof(double));
    for (i64 k = 0; k <= n_frames; k++) raw[k] = track_frame_x(xp, off, k, c, nc, c2);
    double *ps = (double *)fx_calloc((size_t)n_frames + 1, sizeof(double));
    for (i64 k = 0; k < n_frames; k++) ps[k] = med3(k > 0 ? raw[k - 1] : 0.0, raw[k], raw[k + 1]);
    free(raw); free(nc); free(c2);
    return ps;
}

/* Track.period_at */
static int period_at_x(const double *ps, i64 nps, int hop, double p, double *per) {
    double u = p / hop;
    i64 k = (i64)floor(u);
    double fr = u - (double)k;
    double pa = (k >= 0 && k < nps) ? ps[k] : 0.0;
    double pb = (k + 1 >= 0 && k + 1 < nps) ? ps[k + 1] : 0.0;
    if (pa > 0.0 && pb > 0.0) { *per = pa + fr * (pb - pa); return 1; }
    if (pa > 0.0 && fr < 0.5) { *per = pa; return 1; }
    if (pb > 0.0 && fr >= 0.5) { *per = pb; return 1; }
    *per = 0.0;
    return 0;
}

static double parabola(double s0, double s1, double s2) {
    double den = s0 - 2.0 * s1 + s2;
    if (den < 0.0) {
        double d = 0.5 * (s0 - s2) / den;
        return d < -0.5 ? -0.5 : d > 0.5 ? 0.5 : d;
    }
    return 0.0;
}

typedef struct { double *pos, *per; char *voiced; int n, cap, cp, cv; } emo_marks;

static void marks_push(emo_marks *m, double a, int v, double per) {
    int n = m->n;
    EMO_PUSH(m->pos, m->n, m->cap, a);
    int k = n;
    EMO_PUSH(m->per, k, m->cp, per);
    k = n;
    EMO_PUSH(m->voiced, k, m->cv, (char)v);
}

static void marks_free(emo_marks *m) { free(m->pos); free(m->per); free(m->voiced); }

/* pitch._analysis_marks */
static void marks_build(emo_marks *m, xbuf xp, int off, const double *ps, i64 nps, const emo_geo *c, double limit) {
    double a = 0.0;
    int prev_v = 0;
    double *sq = NULL, *sc = NULL;
    int sqcap = 0, sccap = 0;
    for (;;) {
        double per;
        int v = period_at_x(ps, nps, c->hop, a, &per);
        marks_push(m, a, v, per);
        if (a > limit) break;
        double nxt;
        if (v) {
            int t = (int)fx_iround(per);
            if (t < 2) t = 2;
            i64 ai = fx_iround(a);
            if (prev_v) {
                i64 lo = ai + t - t / 4, hi = ai + t + t / 4;
                int w = t / 2 > 2 ? t / 2 : 2;
                double et = 0.0;
                for (int j = 0; j < 2 * w; j++) { double u = XB(xp, off + ai - w + j); et = j ? et + u * u : u * u; }
                if (et < 2 * w * FX_MARK_SILENCE * FX_MARK_SILENCE) nxt = a + t;
                else {
                    int ns = (int)(hi - lo) + 2 * w, nq = (int)(hi - lo + 1);
                    sq = (double *)emo_grow(sq, &sqcap, ns + 1, sizeof(double));
                    sc = (double *)emo_grow(sc, &sccap, nq, sizeof(double));
                    i64 s0 = off + lo - w;
                    sq[0] = 0.0;
                    for (int j = 0; j < ns; j++) { double u = XB(xp, s0 + j); sq[j + 1] = sq[j] + u * u; }
                    int bi = 0;
                    for (int q = 0; q < nq; q++) {
                        double num = 0.0;
                        for (int j = 0; j < 2 * w; j++) num += XB(xp, s0 + q + j) * XB(xp, off + ai - w + j);
                        double en = sq[q + 2 * w] - sq[q];
                        sc[q] = num / sqrt((en > 0.0 ? en : 0.0) + FX_MARK_FLOOR * et + 1e-20);
                        if (sc[q] > sc[bi]) bi = q;
                    }
                    double d = (bi > 0 && bi < nq - 1) ? parabola(sc[bi - 1], sc[bi], sc[bi + 1]) : 0.0;
                    nxt = ((double)(lo + bi) + d) + (a - (double)ai);
                    double lo_f = a + (double)(t - t / 4), hi_f = a + (double)(t + t / 4);
                    nxt = nxt > lo_f ? nxt : lo_f;
                    nxt = nxt < hi_f ? nxt : hi_f;
                }
            } else {
                i64 lo = ai + 1, hi = ai + t;
                double e = 0.0;
                for (i64 q = lo; q <= hi; q++) { double u = XB(xp, off + q); e = q > lo ? e + u * u : u * u; }
                if (e < t * FX_MARK_SILENCE * FX_MARK_SILENCE) nxt = a + t;
                else {
                    i64 bm = lo;
                    for (i64 q = lo; q <= hi; q++) if (XB(xp, off + q) > XB(xp, off + bm)) bm = q;
                    nxt = (double)bm;
                }
            }
        } else {
            nxt = a + c->tu;
        }
        prev_v = v;
        a = nxt;
    }
    free(sq);
    free(sc);
}

static double cubic_x(xbuf xp, double pos, int off) {
    double kf = floor(pos);
    double t = pos - kf;
    i64 k = (i64)kf + off;
    double y0 = XB(xp, k - 1), y1 = XB(xp, k), y2 = XB(xp, k + 1), y3 = XB(xp, k + 2);
    return y1 + 0.5 * t * (y2 - y0 + t * (2.0 * y0 - 5.0 * y1 + 4.0 * y2 - y3 + t * (3.0 * (y1 - y2) + y3 - y0)));
}

/* pitch._add_grain */
static void add_grain_x(double *out, i64 nout, i64 oo, xbuf xp, int off, double a, double lw, double rw, double s,
                        double phi, double gain) {
    i64 n0 = (i64)ceil(s - lw / phi), n1 = (i64)floor(s + rw / phi);
    for (i64 n = n0; n <= n1; n++) {
        double u = ((double)n - s) * phi;
        double w = u <= 0.0 ? 0.5 * (1.0 + cos(FX_PI * u / lw)) : 0.5 * (1.0 + cos(FX_PI * u / rw));
        double val = cubic_x(xp, a + u, off);
        if (oo + n >= 0 && oo + n < nout) out[oo + n] += gain * w * val;
    }
}

dvec emo_pitch_track(const double *x, i64 n, int sr) {
    emo_geo c = geo_of(sr);
    int off = c.pmax + 8;
    i64 nf = n / c.hop + 1;
    i64 nxp = off + n + c.pmax + 3 * c.hop + 8;
    double *xp = (double *)fx_calloc((size_t)nxp, sizeof(double));
    if (n > 0) memcpy(xp + off, x, (size_t)n * sizeof(double));
    xbuf xb = { xp, nxp };
    double *ps = track_x(xb, off, nf, &c);
    dvec f0 = dv_zeros(nf);
    for (i64 k = 0; k < nf; k++) f0.v[k] = ps[k] > 0.0 ? (double)sr / ps[k] : 0.0;
    free(ps);
    free(xp);
    return f0;
}

/* ============================================================================ guarded PSOLA (emotion/psola.py) */
#define GUARD_BELOW 1.5
#define GUARD_KNEE (-4.0)
#define GUARD_MAX_DROP (-6.5)
#define OCT_LO 0.62
#define OCT_HI 1.6
#define BLEND_LO 0.77
#define BLEND_HI 1.3
#define REF_MARKS 8

double emo_intonation(double f, double fref, double exag) {
    double k = f > fref ? exag : (exag < 1.0 ? exag : 1.0);
    return fref * pow(f / fref, k);
}

static double guard_target(double ft, double f_eff, double floor_) {
    if (floor_ > 0.0) {
        double fl = floor_ < f_eff ? floor_ : f_eff;
        double x = 12.0 * log2(ft / fl);
        if (x < 0.0) ft = fl * pow(2.0, -GUARD_BELOW * (1.0 - exp(x / GUARD_BELOW)) / 12.0);
    }
    double r = 12.0 * log2(ft / f_eff);
    if (r < GUARD_KNEE) {
        double w = GUARD_KNEE - GUARD_MAX_DROP;
        ft = f_eff * pow(2.0, (GUARD_KNEE - w * (1.0 - exp((r - GUARD_KNEE) / w))) / 12.0);
    }
    return ft;
}

double emo_tmap_at(const emo_tmap *m, double s) {
    const double *to = m->to, *ti = m->ti;
    int n = m->n;
    if (s <= to[0]) return ti[0] + (s - to[0]);
    if (s >= to[n - 1]) return ti[n - 1] + (s - to[n - 1]);
    int lo = 0, hi = n;
    while (lo < hi) {
        int mid = (lo + hi) / 2;
        if (s < to[mid]) hi = mid; else lo = mid + 1;
    }
    int j = lo - 1;
    return ti[j] + (ti[j + 1] - ti[j]) * ((s - to[j]) / (to[j + 1] - to[j]));
}

static double clampd(double v, double lo, double hi) { return v < lo ? lo : v > hi ? hi : v; }

dvec emo_psola(const double *x, i64 N, int sr, const emo_tmap *tm, i64 M, emo_fn fn, const void *fctx, double phi,
               const emo_rasp *rs, u64 seed, double floor_, emo_glogs *log) {
    emo_geo c = geo_of(sr);
    int lat = fx_psola_latency(sr, phi);
    int off = c.pmax + 8;
    i64 tail = (i64)lat + 7 * c.amax + 2 * c.pmax + 4 * c.hop + 16;
    i64 nxp = off + N + tail;
    double *xpv = (double *)fx_calloc((size_t)nxp, sizeof(double));
    if (N > 0) memcpy(xpv + off, x, (size_t)N * sizeof(double));
    xbuf xp = { xpv, nxp };
    i64 sp = (i64)ceil(emo_tmap_at(tm, (double)(M + 2 * c.amax)));
    i64 span_in = (N > sp ? N : sp) + lat + 3 * c.amax;
    i64 n_frames = span_in / c.hop + 4;
    double *ps = track_x(xp, off, n_frames, &c);
    emo_marks mk;
    memset(&mk, 0, sizeof mk);
    marks_build(&mk, xp, off, ps, n_frames, &c, (double)span_in);
    free(ps);
    const double *pos = mk.pos, *period = mk.per;
    const char *voiced = mk.voiced;
    int npos = mk.n;
    double *ref = (double *)fx_calloc((size_t)npos, sizeof(double));
    double *tmp = (double *)fx_calloc(2 * REF_MARKS + 2, sizeof(double));
    for (int i = 0; i < npos; i++) {
        if (!voiced[i]) continue;
        int nt = 0;
        for (int q = (i - REF_MARKS > 0 ? i - REF_MARKS : 0); q < (npos < i + REF_MARKS + 1 ? npos : i + REF_MARKS + 1); q++)
            if (voiced[q]) tmp[nt++] = period[q];
        ref[i] = emo_median(tmp, nt);
    }
    free(tmp);
    double pmin1 = phi < 1.0 ? phi : 1.0;
    i64 gmax = (i64)ceil(c.amax / pmin1);
    i64 oo = gmax + 4;
    i64 nout = oo + M + 4 * gmax + c.amax + 8;
    double *out = (double *)fx_calloc((size_t)nout, sizeof(double));
    double limit = (double)(M - 1) + c.amax / pmin1;
    double s = 0.0;
    i64 j = 0;
    int k = 0;
    while (s <= limit) {
        double ta = emo_tmap_at(tm, s);
        while (k < npos - 1 && pos[k] < ta) k++;
        int i = k;
        if (k > 0 && (pos[k] - ta) >= (ta - pos[k - 1])) i = k - 1;
        if (i >= npos - 1) break;
        int i0 = k > 0 ? k - 1 : k, i1 = k;
        double w1 = 0.0;
        if (i1 != i0 && pos[i1] > pos[i0]) w1 = clampd((ta - pos[i0]) / (pos[i1] - pos[i0]), 0.0, 1.0);
        int both = 0;
        if (i0 >= 1 && i1 < npos - 1 && voiced[i0] && voiced[i1]) {
            double q = period[i0] / period[i1];
            both = BLEND_LO < q && q < BLEND_HI;
        }
        double a = pos[i];
        double lw = i > 0 ? a - pos[i - 1] : (double)c.tu;
        double rw = pos[i + 1] - a;
        double gain = 1.0, step, gphi;
        if (voiced[i]) {
            double per = both ? (1.0 - w1) * period[i0] + w1 * period[i1] : period[i];
            double f_in = sr / per, f_eff = f_in;
            if (ref[i] > 0.0) {
                double q = ref[i] / per;
                if (q < OCT_LO) f_eff = 2.0 * f_in;
                else if (q > OCT_HI) f_eff = 0.5 * f_in;
            }
            double f = fn(fctx, s / sr, f_eff);
            if (!(f > 0.0)) f = f_eff;
            f = guard_target(f, f_eff, floor_);
            if (log) {
                emo_glog g = { s / sr, f_in, f_eff, f };
                EMO_PUSH(log->v, log->n, log->cap, g);
            }
            double f_ret = f / f_eff * (f_in > f_eff ? f_in : f_eff);
            double r = clampd(f_ret / f_in, FX_RATIO_MIN, FX_RATIO_MAX);
            if (rs) {
                if (rs->jitter > 0.0) {
                    double g = clampd(fx_gauss(seed, fx_stream(rs->eff, FX_P_JITTER, 0), (u64)j), -2.5, 2.5);
                    r = clampd(r * (1.0 + rs->jitter * g), FX_RATIO_MIN, FX_RATIO_MAX);
                }
                if (rs->shimmer > 0.0) {
                    double g = clampd(fx_gauss(seed, fx_stream(rs->eff, FX_P_SHIMMER, 0), (u64)j), -2.5, 2.5);
                    gain *= pow(10.0, rs->shimmer * g / 20.0);
                }
                if (rs->creak > 0.0) {
                    double u = fabs(fx_gauss(seed, fx_stream(rs->eff, FX_P_SHIMMER, 1), (u64)j)) / 1.6;
                    if (u > 1.0) u = 1.0;
                    gain *= 1.0 - 0.75 * rs->creak * u;
                }
            }
            step = per / r;
            gphi = phi;
            gain *= sqrt(phi / r);
        } else {
            step = rw;
            gphi = 1.0;
        }
        if (both) {
            int ii[2] = { i0, i1 };
            double ww[2] = { 1.0 - w1, w1 };
            for (int z = 0; z < 2; z++)
                if (ww[z] > 1e-4)
                    add_grain_x(out, nout, oo, xp, off, pos[ii[z]], pos[ii[z]] - pos[ii[z] - 1], pos[ii[z] + 1] - pos[ii[z]],
                                s, gphi, gain * ww[z]);
        } else {
            add_grain_x(out, nout, oo, xp, off, a, lw, rw, s, gphi, gain);
        }
        s += step;
        j++;
    }
    dvec y = dv_zeros(M);
    for (i64 q = 0; q < M; q++) y.v[q] = out[oo + q];
    free(out);
    free(ref);
    marks_free(&mk);
    free(xpv);
    return y;
}

/* ============================================================================ text (emotion/line.py) */
static int py_isspace(unsigned cp) {
    if (cp < 128) return (cp >= 9 && cp <= 13) || (cp >= 0x1C && cp <= 0x20);
    return cp == 0x85 || cp == 0xA0 || cp == 0x1680 || (cp >= 0x2000 && cp <= 0x200A) || cp == 0x2028 ||
           cp == 0x2029 || cp == 0x202F || cp == 0x205F || cp == 0x3000;
}

/* UTF-8 -> code points (an invalid byte counts as one code point) */
static unsigned *utf8_decode(const char *s, int *n) {
    size_t L = strlen(s);
    unsigned *cp = (unsigned *)fx_calloc(L + 1, sizeof(unsigned));
    const unsigned char *p = (const unsigned char *)s;
    int k = 0;
    size_t i = 0;
    while (i < L) {
        unsigned c = p[i];
        int extra = c >= 0xF0 && c < 0xF8 ? 3 : c >= 0xE0 ? 2 : c >= 0xC0 ? 1 : 0;
        if (c >= 0x80 && c < 0xC0) extra = 0;
        if (c >= 0xF8) extra = 0;
        unsigned v = extra == 0 ? c : extra == 1 ? (c & 0x1F) : extra == 2 ? (c & 0x0F) : (c & 0x07);
        int ok = i + (size_t)extra < L;
        for (int e = 1; ok && e <= extra; e++) {
            if ((p[i + e] & 0xC0) != 0x80) ok = 0;
            else v = (v << 6) | (p[i + e] & 0x3F);
        }
        if (!ok) { v = 0xFFFD; extra = 0; }
        cp[k++] = v;
        i += 1 + (size_t)extra;
    }
    *n = k;
    return cp;
}

/* punctuation_shares(clean_text(text)) */
int emo_punctuation_shares(const char *utf8, double *out, int max) {
    if (!utf8) return 0;
    int n0;
    unsigned *cp = utf8_decode(utf8, &n0);
    unsigned *t = (unsigned *)fx_calloc((size_t)n0 + 1, sizeof(unsigned));
    int n = 0;
    for (int i = 0; i < n0;) {                         /* drop \tags\ */
        if (cp[i] == '\\') {
            int j = i + 1;
            while (j < n0 && cp[j] != '\\') j++;
            if (j < n0) { i = j + 1; continue; }
        }
        t[n++] = cp[i++];
    }
    int k = 0;
    for (int i = 0; i < n && n > 0; i++) {
        unsigned c = t[i];
        if (!(c == '.' || c == ',' || c == ';' || c == ':' || c == '!' || c == '?')) continue;
        int j = i + 1;
        if (j >= n || !py_isspace(t[j])) continue;
        while (j < n && py_isspace(t[j])) j++;
        if (j >= n) continue;
        if (k < max) out[k] = (double)(i + 1) / (double)n;
        k++;
    }
    free(cp);
    free(t);
    return k;                                          /* all of them; out holds the first `max` */
}

/* ============================================================================ line (emotion/line.py) */
#define PAD_S 0.35
#define SILENCE_DB 45.0
#define NUCLEUS_DB 24.0

static double secs(const emo_line *L, i64 k) { return (double)(k * L->h) / L->sr; }

typedef struct { i64 a, b; } irun;

static int cmp_run(const void *x, const void *y) {
    const irun *a = (const irun *)x, *b = (const irun *)y;
    if (a->a != b->a) return a->a < b->a ? -1 : 1;
    return a->b < b->b ? -1 : a->b > b->b ? 1 : 0;
}

static int line_analyze(emo_line *L) {
    int sr = L->sr;
    dvec f0 = emo_pitch_track(L->x, L->nx, sr);
    L->f0 = f0.v;
    L->nf0 = f0.n;
    double *v = (double *)fx_calloc((size_t)f0.n + 1, sizeof(double));
    i64 nv = 0;
    for (i64 i = 0; i < f0.n; i++) if (f0.v[i] > 0.0) v[nv++] = f0.v[i];
    if (nv < 4) { free(v); return 0; }
    L->fref = emo_median(v, nv);
    L->p5 = emo_percentile(v, nv, 5.0);
    free(v);
    L->h = emo_frame_hop(sr);
    dvec e = emo_frame_energy(L->x, L->nx, sr);
    for (i64 i = 0; i < e.n; i++) e.v[i] = db10(e.v[i]);
    L->edb = e.v;
    L->ne = e.n;
    double top = e.v[0];
    for (i64 i = 1; i < e.n; i++) if (e.v[i] > top) top = e.v[i];
    L->top = top;
    i64 n = e.n, h = L->h;
    irun *runs = NULL;
    int nr = 0, rcap = 0;
    for (i64 i = 0; i < n;) {
        if (e.v[i] < top - SILENCE_DB) {
            i64 j = i;
            while (j < n && e.v[j] < top - SILENCE_DB) j++;
            irun r = { i, j };
            EMO_PUSH(runs, nr, rcap, r);
            i = j;
        } else {
            i++;
        }
    }
    if (nr < 2 || runs[0].a != 0 || runs[nr - 1].b != n) { free(runs); return 0; }
    irun lead = runs[0], trail = runs[nr - 1];
    irun *inner = (irun *)fx_calloc((size_t)nr, sizeof(irun)), *chosen = (irun *)fx_calloc((size_t)nr + 2, sizeof(irun));
    int ni = 0, nc = 0;
    for (int r = 1; r < nr - 1; r++)
        if ((double)((runs[r].b - runs[r].a) * h) / sr >= 0.025) inner[ni++] = runs[r];
    if (!L->text) {
        for (int r = 0; r < ni; r++)
            if ((double)((inner[r].b - inner[r].a) * h) / sr >= 0.15) chosen[nc++] = inner[r];
    } else {
        double t0s = secs(L, lead.b), t1s = secs(L, trail.a);
        int nsh = emo_punctuation_shares(L->text, NULL, 0);
        double *shares = (double *)fx_calloc((size_t)nsh + 1, sizeof(double));
        emo_punctuation_shares(L->text, shares, nsh);
        for (int q = 0; q < nsh; q++) {
            double te = t0s + shares[q] * (t1s - t0s);
            int best = -1;
            double bs = -1.0;
            for (int r = 0; r < ni; r++) {
                int taken = 0;
                for (int c2 = 0; c2 < nc; c2++) if (chosen[c2].a == inner[r].a && chosen[c2].b == inner[r].b) taken = 1;
                if (taken) continue;
                double a = secs(L, inner[r].a), b = secs(L, inner[r].b);
                double d = fabs(0.5 * (a + b) - te) / (t1s - t0s);
                double s = ((b - a < 0.4 ? b - a : 0.4) + 0.05) / (1.0 + 12.0 * d);
                if (s > bs) { best = r; bs = s; }
            }
            if (best >= 0) chosen[nc++] = inner[best];
        }
        free(shares);
    }
    qsort(chosen, (size_t)nc, sizeof(irun), cmp_run);
    int np = nc + 2;
    irun *pz = (irun *)fx_calloc((size_t)np, sizeof(irun));
    pz[0] = lead;
    for (int q = 0; q < nc; q++) pz[q + 1] = chosen[q];
    pz[np - 1] = trail;
    L->pauses = (emo_ab *)fx_calloc((size_t)np, sizeof(emo_ab));
    L->npause = np;
    for (int q = 0; q < np; q++) { L->pauses[q].a = secs(L, pz[q].a); L->pauses[q].b = secs(L, pz[q].b); }
    int nsp = np - 1;
    irun *sf = (irun *)fx_calloc((size_t)nsp + 1, sizeof(irun));
    L->spans = (emo_ab *)fx_calloc((size_t)nsp + 1, sizeof(emo_ab));
    L->nspan = nsp;
    for (int q = 0; q < nsp; q++) {
        sf[q].a = pz[q].b;
        sf[q].b = pz[q + 1].a;
        L->spans[q].a = secs(L, sf[q].a);
        L->spans[q].b = secs(L, sf[q].b);
    }
    /* syllable nuclei: voiced peaks of the smoothed loudness */
    i64 nf = n < L->nf0 ? n : L->nf0;
    char *fv = (char *)fx_calloc((size_t)n + 1, 1);
    for (i64 i = 0; i < nf; i++) fv[i] = L->f0[i] > 0.0;
    dvec es = emo_box(e.v, n, 9);
    emo_nuc *nuc = NULL;
    int nn = 0, ncap = 0;
    i64 *pk = (i64 *)fx_calloc((size_t)n + 1, sizeof(i64)), *kept = (i64 *)fx_calloc((size_t)n + 1, sizeof(i64));
    for (int q = 0; q < nsp; q++) {
        i64 ia = sf[q].a, ib = sf[q].b;
        const double *seg = es.v + ia;
        const char *vv = fv + ia;
        i64 ls = ib - ia;
        int npk = 0, nk = 0;
        for (i64 k = 1; k < ls - 1; k++)
            if (seg[k] >= seg[k - 1] && seg[k] > seg[k + 1] && vv[k] && seg[k] > top - NUCLEUS_DB) pk[npk++] = k;
        for (int z = 0; z < npk; z++) {
            i64 k = pk[z];
            if (nk) {
                i64 kp = kept[nk - 1];
                double dip = seg[kp];
                for (i64 u = kp; u <= k; u++) if (seg[u] < dip) dip = seg[u];
                double mn = seg[kp] < seg[k] ? seg[kp] : seg[k];
                if ((double)((k - kp) * h) / sr < 0.09 || mn - dip < 2.5) {
                    if (seg[k] > seg[kp]) kept[nk - 1] = k;
                    continue;
                }
            }
            kept[nk++] = k;
        }
        for (int z = 0; z < nk; z++) {
            i64 k = kept[z], lo = k, hi = k;
            while (lo > 0 && vv[lo - 1] && seg[lo - 1] > seg[k] - 8.0) lo--;
            while (hi < ls - 1 && vv[hi + 1] && seg[hi + 1] > seg[k] - 8.0) hi++;
            emo_nuc u = { secs(L, ia + lo), secs(L, ia + k), secs(L, ia + hi + 1), seg[k] };
            EMO_PUSH(nuc, nn, ncap, u);
        }
    }
    emo_nuc *outn = (emo_nuc *)fx_calloc((size_t)nn + 1, sizeof(emo_nuc));
    int no = 0;
    for (int q = 0; q < nn; q++) {
        emo_nuc u = nuc[q];
        if (!(u.b - u.a >= 0.035)) continue;
        if (no && u.a < outn[no - 1].b) {
            double mid = 0.5 * (outn[no - 1].p + u.p);
            outn[no - 1].b = mid;
            u.a = mid;
        }
        outn[no++] = u;
    }
    L->nuc = outn;
    L->nnuc = no;
    free(nuc); free(pk); free(kept); free(fv); dv_free(&es);
    free(sf); free(pz); free(inner); free(chosen); free(runs);
    return L->nspan > 0 && L->nnuc > 0;
}

void emo_line_init(emo_line *L, const double *x, i64 n, int sr, const char *text) {
    memset(L, 0, sizeof *L);
    L->sr = sr;
    L->pad = (int)fx_iround(PAD_S * sr);
    L->pad_s = (double)L->pad / sr;
    L->n_in = n;
    L->nx = n + 2 * L->pad;
    L->x = (double *)fx_calloc((size_t)L->nx, sizeof(double));
    if (n > 0) memcpy(L->x + L->pad, x, (size_t)n * sizeof(double));
    L->end_s = (double)L->nx / sr;
    L->text = text;
    L->ok = line_analyze(L);
}

void emo_line_free(emo_line *L) {
    free(L->x); free(L->f0); free(L->edb); free(L->pauses); free(L->spans); free(L->nuc);
    memset(L, 0, sizeof *L);
}

int emo_nuclei_in(const emo_line *L, int k, emo_nuc *out) {
    double a = L->spans[k].a, b = L->spans[k].b;
    int m = 0;
    for (int q = 0; q < L->nnuc; q++)
        if (a - 0.01 <= L->nuc[q].p && L->nuc[q].p <= b + 0.01) out[m++] = L->nuc[q];
    return m;
}

double emo_cut_point(const emo_line *L, double a, double b) {
    int h = L->h, sr = L->sr;
    i64 ia = (i64)(a * sr) / h, ib = (i64)(b * sr) / h;
    if (ib <= ia + 1) return 0.5 * (a + b);
    i64 bi = ia;
    for (i64 q = ia; q < ib && q < L->ne; q++) if (L->edb[q] < L->edb[bi]) bi = q;
    return secs(L, bi);
}

/* ============================================================================ kit (emotion/kit.py) */
static const char *const KIT_SYL[10] = { "ha", "he", "hi", "uh", "ho", "ah", "aw", "oo", "ih", "eh" };
#define MIN_VOWEL_S 0.06

static int syl_rank(const char *s) {
    for (int i = 0; i < 10; i++) if (!strcmp(KIT_SYL[i], s)) return i;
    return 99;
}

static int kit_cmp(const emo_kentry *a, const char *syl, int pitch) {
    int ra = syl_rank(a->syl), rb = syl_rank(syl);
    if (ra != rb) return ra < rb ? -1 : 1;
    int c = strcmp(a->syl, syl);
    if (c) return c < 0 ? -1 : 1;
    return a->pitch < pitch ? -1 : a->pitch > pitch ? 1 : 0;
}

emo_kit *emo_kit_new(int sr) {
    emo_kit *k = (emo_kit *)fx_calloc(1, sizeof(emo_kit));
    k->sr = sr;
    return k;
}

void emo_kit_free(emo_kit *k) {
    if (!k) return;
    for (int i = 0; i < k->n; i++) free(k->e[i].v);
    free(k->e);
    free(k);
}

static void kit_put(emo_kit *k, const char *syl, int pitch, int16_t *v, i64 n, double f0) {
    int i = 0;
    while (i < k->n && kit_cmp(&k->e[i], syl, pitch) < 0) i++;
    if (i < k->n && kit_cmp(&k->e[i], syl, pitch) == 0) {
        free(k->e[i].v);
    } else {
        k->e = (emo_kentry *)emo_grow(k->e, &k->cap, k->n + 1, sizeof(emo_kentry));
        memmove(k->e + i + 1, k->e + i, (size_t)(k->n - i) * sizeof(emo_kentry));
        k->n++;
    }
    memset(&k->e[i], 0, sizeof(emo_kentry));
    strncpy(k->e[i].syl, syl, 4);
    k->e[i].pitch = pitch;
    k->e[i].f0 = f0;
    k->e[i].v = v;
    k->e[i].n = n;
}

void emo_kit_add(emo_kit *k, const char *syl, int pitch, const double *v, i64 n, double f0) {
    if (n <= 0 || !isfinite(f0) || !(f0 > 0.0)) return;
    int16_t *s = (int16_t *)fx_calloc((size_t)n, sizeof(int16_t));
    for (i64 i = 0; i < n; i++) {
        double q = floor(v[i] * 32768.0 + 0.5);
        s[i] = (int16_t)(q > 32767.0 ? 32767.0 : q < -32768.0 ? -32768.0 : q);
    }
    kit_put(k, syl, pitch, s, n, f0);
}

/* fopen for a UTF-8 path (Windows: as UTF-16, so any folder name works; else / failing that as is) */
static FILE *kit_fopen(const char *path) {
#ifdef _WIN32
    int n = 0;
    unsigned *cp = utf8_decode(path, &n);
    wchar_t *w = (wchar_t *)fx_calloc((size_t)(2 * n + 1), sizeof(wchar_t));
    int k = 0;
    for (int i = 0; i < n; i++) {
        unsigned c = cp[i];
        if (c >= 0x10000 && c <= 0x10FFFF) {
            c -= 0x10000;
            w[k++] = (wchar_t)(0xD800 + (c >> 10));
            w[k++] = (wchar_t)(0xDC00 + (c & 0x3FF));
        } else {
            w[k++] = (wchar_t)c;
        }
    }
    FILE *f = _wfopen(w, L"rb");
    free(w);
    free(cp);
    if (f) return f;
#endif
    return fopen(path, "rb");
}

emo_kit *emo_kit_load(const char *path, char *err, int errsz) {
    FILE *fh = kit_fopen(path);
    if (!fh) { snprintf(err, (size_t)errsz, "%s: cannot open the kit file", path); return NULL; }
    fseek(fh, 0, SEEK_END);
    long L = ftell(fh);
    fseek(fh, 0, SEEK_SET);
    unsigned char *d = (unsigned char *)fx_calloc((size_t)(L > 0 ? L : 1), 1);
    size_t got = L > 0 ? fread(d, 1, (size_t)L, fh) : 0;
    fclose(fh);
    emo_kit *k = NULL;
#define RD32(o) ((unsigned)d[o] | ((unsigned)d[(o) + 1] << 8) | ((unsigned)d[(o) + 2] << 16) | ((unsigned)d[(o) + 3] << 24))
    if (got < 4 || memcmp(d, "VFKT", 4)) { snprintf(err, (size_t)errsz, "%s is not a VoiceForge kit file", path); goto done; }
    if (got < 16) { snprintf(err, (size_t)errsz, "%s: the kit file is cut short", path); goto done; }
    if (RD32(4) != 1) { snprintf(err, (size_t)errsz, "%s: kit version %u is not supported", path, RD32(4)); goto done; }
    unsigned sr = RD32(8), count = RD32(12);
    if (sr < 4000 || sr > 192000) { snprintf(err, (size_t)errsz, "%s: damaged kit file (sample rate %u)", path, sr); goto done; }
    k = emo_kit_new((int)sr);
    size_t o = 16;
    for (unsigned q = 0; q < count; q++) {
        if (o + 20 > got) { snprintf(err, (size_t)errsz, "%s: the kit file is cut short", path); emo_kit_free(k); k = NULL; goto done; }
        char syl[5] = { 0 };
        memcpy(syl, d + o, 4);
        unsigned pitch = RD32(o + 4);
        double f0;
        memcpy(&f0, d + o + 8, 8);
        unsigned n = RD32(o + 16);
        o += 20;
        if (o + 2 * (size_t)n > got) { snprintf(err, (size_t)errsz, "%s: the kit file is cut short", path); emo_kit_free(k); k = NULL; goto done; }
        int bad = 0;
        for (int c = 0; c < 4 && syl[c]; c++) if ((unsigned char)syl[c] >= 128) bad = 1;
        if (bad) { snprintf(err, (size_t)errsz, "%s: damaged kit file", path); emo_kit_free(k); k = NULL; goto done; }
        if (n > 0 && isfinite(f0) && f0 > 0.0) {
            int16_t *s = (int16_t *)fx_calloc(n, sizeof(int16_t));
            for (unsigned i = 0; i < n; i++) s[i] = (int16_t)(d[o + 2 * i] | (d[o + 2 * i + 1] << 8));
            kit_put(k, syl, (int)pitch, s, n, f0);
        }
        o += 2 * (size_t)n;
    }
#undef RD32
done:
    free(d);
    return k;
}

static dvec kit_vec(const emo_kentry *e, double *f0) {
    dvec v = dv_zeros(e->n);
    for (i64 i = 0; i < e->n; i++) v.v[i] = e->v[i] / 32768.0;
    if (f0) *f0 = e->f0;
    return v;
}

dvec emo_kit_vowel(const emo_kit *k, const char *syl, int pitch, double *f0) {
    int any = 0;
    for (int i = 0; i < k->n; i++) {
        if (strcmp(k->e[i].syl, syl)) continue;
        any = 1;
        if (k->e[i].pitch == pitch) return kit_vec(&k->e[i], f0);
    }
    int best = -1, bd = 0;
    for (int i = 0; i < k->n; i++) {
        if (any && strcmp(k->e[i].syl, syl)) continue;
        int d = abs(k->e[i].pitch - pitch);
        if (best < 0 || d < bd) { best = i; bd = d; }
    }
    return kit_vec(&k->e[best], f0);
}

dvec emo_kit_best(const emo_kit *k, const char *syl, double target_f0, double *f0) {
    i64 mn = (i64)(MIN_VOWEL_S * k->sr);
    int any = 0, good = 0;
    for (int i = 0; i < k->n; i++) if (!strcmp(k->e[i].syl, syl)) any = 1;
    for (int i = 0; i < k->n; i++)
        if ((!any || !strcmp(k->e[i].syl, syl)) && k->e[i].n >= mn) good = 1;
    int bk = -1;
    double bd = 0.0;
    for (int i = 0; i < k->n; i++) {
        if (any && strcmp(k->e[i].syl, syl)) continue;
        if (good && k->e[i].n < mn) continue;
        double d = fabs(log(target_f0 / k->e[i].f0));
        if (bk < 0 || d < bd) { bk = i; bd = d; }
    }
    return kit_vec(&k->e[bk], f0);
}

emo_kit *emo_kit_from_line(const emo_line *L) {
    emo_kit *k = emo_kit_new(L->sr);
    if (!L->ok || L->nnuc == 0) return k;
    emo_nuc best = L->nuc[0];
    for (int q = 0; q < L->nnuc; q++) if (L->nuc[q].b - L->nuc[q].a > best.b - best.a) best = L->nuc[q];
    int sr = L->sr, h = L->h;
    i64 a = (i64)(best.a * sr), b = (i64)(best.b * sr);
    i64 f_a = a / h, f_b = b / h + 1;
    if (f_b > L->nf0) f_b = L->nf0;
    double *fr = (double *)fx_calloc((size_t)(f_b > f_a ? f_b - f_a : 1), sizeof(double));
    i64 nfr = 0;
    for (i64 q = f_a; q < f_b; q++) if (L->f0[q] > 0.0) fr[nfr++] = L->f0[q];
    double f0 = nfr ? emo_median(fr, nfr) : L->fref;
    free(fr);
    if (a < 0) a = 0;
    if (b > L->nx) b = L->nx;
    if (b > a) emo_kit_add(k, "ha", 0, L->x + a, b - a, f0);
    return k;
}

/* ============================================================================ position map (emotion.PosMap) */
static void map_push(emo_posmap *m, double a, double b, double oa, double ob) {
    emo_seg4 s = { a, b, oa, ob };
    EMO_PUSH(m->s, m->n, m->cap, s);
}

void emo_map_identity(emo_posmap *m, i64 n) {
    memset(m, 0, sizeof *m);
    m->n_in = m->n_out = n;
    map_push(m, 0.0, (double)n, 0.0, (double)n);
}

void emo_map_free(emo_posmap *m) {
    free(m->s);
    memset(m, 0, sizeof *m);
}

double emo_map_at(const emo_posmap *m, double p) {
    for (int i = 0; i < m->n; i++) {
        const emo_seg4 *s = &m->s[i];
        if (s->b > s->a && s->a <= p && p <= s->b) return s->oa + (p - s->a) / (s->b - s->a) * (s->ob - s->oa);
        if (s->b == s->a && p == s->a) return s->oa;
        if (s->a > p) return s->oa;
    }
    if (!m->n) return p;
    return m->s[m->n - 1].ob + (p - m->s[m->n - 1].b);
}

double emo_map_right(const emo_posmap *m, double p) {
    for (int i = 0; i < m->n; i++) {
        const emo_seg4 *s = &m->s[i];
        if (s->b > s->a && s->a <= p && p < s->b) return s->oa + (p - s->a) / (s->b - s->a) * (s->ob - s->oa);
        if (s->a > p) return s->oa;
    }
    if (!m->n) return p;
    return m->s[m->n - 1].ob + (p - m->s[m->n - 1].b);
}

i64 emo_map_pos(const emo_posmap *m, i64 p) {
    double v = emo_map_at(m, (double)p);
    i64 q = (i64)floor(v + 0.5);
    return q < 0 ? 0 : q > m->n_out ? m->n_out : q;
}

static int map_is_identity(const emo_posmap *m, i64 n) {
    return m->n_in == n && m->n_out == n && m->n == 1 && m->s[0].a == 0.0 && m->s[0].b == (double)n &&
           m->s[0].oa == 0.0 && m->s[0].ob == (double)n;
}

static int cmp_dbl2(const void *a, const void *b) { return cmp_dbl(a, b); }

void emo_map_then(emo_posmap *m, const emo_posmap *o) {
    if (map_is_identity(o, m->n_out)) return;
    if (map_is_identity(m, o->n_in)) {
        i64 n_in = m->n_in;
        emo_map_free(m);
        m->n_in = n_in;
        m->n_out = o->n_out;
        for (int i = 0; i < o->n; i++) map_push(m, o->s[i].a, o->s[i].b, o->s[i].oa, o->s[i].ob);
        return;
    }
    int nc = 0;
    double *cuts = (double *)fx_calloc((size_t)(2 * o->n + 1), sizeof(double));
    for (int i = 0; i < o->n; i++) { cuts[nc++] = o->s[i].a; cuts[nc++] = o->s[i].b; }
    qsort(cuts, (size_t)nc, sizeof(double), cmp_dbl2);
    int u = 0;
    for (int i = 0; i < nc; i++) if (!u || cuts[i] != cuts[u - 1]) cuts[u++] = cuts[i];
    nc = u;
    emo_posmap r;
    memset(&r, 0, sizeof r);
    r.n_in = m->n_in;
    r.n_out = o->n_out;
    double *ts = (double *)fx_calloc((size_t)nc + 2, sizeof(double));
    for (int i = 0; i < m->n; i++) {
        double a = m->s[i].a, b = m->s[i].b, oa = m->s[i].oa, ob = m->s[i].ob;
        if (b == a || ob <= oa) { map_push(&r, a, b, emo_map_at(o, oa), emo_map_at(o, ob)); continue; }
        int nt = 0;
        ts[nt++] = oa;
        for (int q = 0; q < nc; q++) if (oa < cuts[q] && cuts[q] < ob) ts[nt++] = cuts[q];
        ts[nt++] = ob;
        double k = (b - a) / (ob - oa);
        for (int q = 0; q < nt - 1; q++) {
            double p0 = a + (ts[q] - oa) * k;
            double p1 = q == nt - 2 ? b : a + (ts[q + 1] - oa) * k;
            double lo = emo_map_at(o, ts[q]), hi = emo_map_right(o, ts[q]);
            if (hi > lo) map_push(&r, p0, p0, lo, hi);
            map_push(&r, p0, p1, hi, emo_map_at(o, ts[q + 1]));
        }
    }
    if (m->n) {
        double b = m->s[m->n - 1].b, ob = m->s[m->n - 1].ob;
        double lo = emo_map_at(o, ob), hi = emo_map_right(o, ob);
        if (hi > lo) map_push(&r, b, b, lo, hi);
    }
    free(ts);
    free(cuts);
    emo_map_free(m);
    *m = r;
}
