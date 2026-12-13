/* ws_score.c - the phones the Wave Synth knows (voiceforge/wavesynth/phones.py), the line of a Microsoft
 * engine utterance (Timeline.from_render + PhoneLine.from_timeline) and the score (score.py). */
#include "ws_internal.h"
#include <immintrin.h>
#include <intrin.h>

/* ============================================================================ phones.py */
/* kind: V vowel, D diphthong, S semivowel / liquid, N nasal, F unvoiced fricative, Z voiced fricative,
 * H aspirate, P unvoiced stop, B voiced stop, A unvoiced affricate, J voiced affricate, X flap, Q pause */
typedef struct {
    const char *name;
    char kind;
    double f[3], f2[3], nz[3];      /* formants (Hz), a diphthong's end formants, hiss (centre, bandwidth, level) */
} ws_ph;

static const ws_ph PH[] = {
    { "IY", 'V', { 310, 2020, 2960 }, { 0 }, { 0 } },
    { "IH", 'V', { 400, 1800, 2570 }, { 0 }, { 0 } },
    { "EH", 'V', { 530, 1680, 2500 }, { 0 }, { 0 } },
    { "AE", 'V', { 620, 1660, 2430 }, { 0 }, { 0 } },
    { "AA", 'V', { 700, 1220, 2600 }, { 0 }, { 0 } },
    { "AO", 'V', { 600, 990, 2570 }, { 0 }, { 0 } },
    { "AH", 'V', { 620, 1220, 2550 }, { 0 }, { 0 } },
    { "UH", 'V', { 450, 1100, 2350 }, { 0 }, { 0 } },
    { "ER", 'V', { 470, 1270, 1540 }, { 0 }, { 0 } },
    { "AX", 'V', { 500, 1400, 2300 }, { 0 }, { 0 } },
    { "IX", 'V', { 420, 1700, 2500 }, { 0 }, { 0 } },
    { "UW", 'D', { 350, 1250, 2200 }, { 320, 900, 2200 }, { 0 } },
    { "EY", 'D', { 480, 1720, 2520 }, { 330, 2020, 2600 }, { 0 } },
    { "AY", 'D', { 660, 1200, 2550 }, { 400, 1880, 2500 }, { 0 } },
    { "AW", 'D', { 640, 1230, 2550 }, { 420, 940, 2350 }, { 0 } },
    { "OW", 'D', { 540, 1100, 2300 }, { 450, 900, 2300 }, { 0 } },
    { "OY", 'D', { 550, 960, 2400 }, { 360, 1820, 2450 }, { 0 } },
    { "W", 'S', { 290, 610, 2150 }, { 0 }, { 0 } },
    { "Y", 'S', { 260, 2070, 3020 }, { 0 }, { 0 } },
    { "R", 'S', { 310, 1060, 1380 }, { 0 }, { 0 } },
    { "L", 'S', { 310, 1050, 2880 }, { 0 }, { 0 } },
    { "M", 'N', { 250, 1270, 2130 }, { 0 }, { 0 } },
    { "N", 'N', { 250, 1340, 2470 }, { 0 }, { 0 } },
    { "NG", 'N', { 250, 2000, 2900 }, { 0 }, { 0 } },
    { "F", 'F', { 340, 1100, 2080 }, { 0 }, { 5000, 6000, 0.22 } },
    { "TH", 'F', { 320, 1290, 2540 }, { 0 }, { 5000, 5000, 0.18 } },
    { "S", 'F', { 320, 1390, 2530 }, { 0 }, { 5600, 2000, 1.0 } },
    { "SH", 'F', { 300, 1840, 2750 }, { 0 }, { 2900, 1300, 0.95 } },
    { "HH", 'H', { 0 }, { 0 }, { 0 } },
    { "V", 'Z', { 220, 1100, 2080 }, { 0 }, { 5000, 6000, 0.14 } },
    { "DH", 'Z', { 270, 1290, 2540 }, { 0 }, { 5000, 5000, 0.10 } },
    { "Z", 'Z', { 240, 1390, 2530 }, { 0 }, { 5600, 2000, 0.55 } },
    { "ZH", 'Z', { 300, 1840, 2750 }, { 0 }, { 2900, 1300, 0.5 } },
    { "P", 'P', { 400, 900, 2150 }, { 0 }, { 1500, 3000, 0.55 } },
    { "T", 'P', { 400, 1700, 2600 }, { 0 }, { 4300, 2500, 0.9 } },
    { "K", 'P', { 300, 2000, 2500 }, { 0 }, { 2600, 1500, 0.9 } },
    { "B", 'B', { 200, 900, 2150 }, { 0 }, { 1500, 3000, 0.35 } },
    { "D", 'B', { 200, 1700, 2600 }, { 0 }, { 4300, 2500, 0.5 } },
    { "G", 'B', { 200, 2000, 2500 }, { 0 }, { 2600, 1500, 0.5 } },
    { "CH", 'A', { 300, 1840, 2750 }, { 0 }, { 2900, 1300, 0.9 } },
    { "JH", 'J', { 300, 1840, 2750 }, { 0 }, { 2900, 1300, 0.5 } },
    { "DX", 'X', { 300, 1600, 2600 }, { 0 }, { 0 } },
};
static const double SCHWA[3] = { 500, 1450, 2450 };
static const double BANDWIDTHS3[3] = { 70, 100, 160 };

/* phones.phone_info: (kind, formants, end formants, noise, stress) */
typedef struct {
    char kind;
    const double *f, *f2, *nz;
    int stress;
    char base[WS_MAX_PHONE_NAME + 1];
} ws_pinfo;

static void phone_info(const char *name, ws_pinfo *pi) {
    size_t len = strlen(name), i;
    memset(pi, 0, sizeof *pi);
    for (i = 0; i < len && i < WS_MAX_PHONE_NAME; i++) {
        char c = name[i];
        pi->base[i] = (c >= 'a' && c <= 'z') ? (char)(c - 32) : c;
    }
    pi->base[i] = 0;
    len = i;
    while (len > 0 && (pi->base[len - 1] == '0' || pi->base[len - 1] == '1' || pi->base[len - 1] == '2'))
        pi->base[--len] = 0;                       /* .rstrip('012') */
    {
        size_t nl = strlen(name);
        pi->stress = (nl > 0 && name[nl - 1] >= '0' && name[nl - 1] <= '9') ? name[nl - 1] - '0' : -1;
    }
    for (i = 0; i < sizeof PH / sizeof PH[0]; i++)
        if (strcmp(PH[i].name, pi->base) == 0) {
            pi->kind = PH[i].kind;
            pi->f = pi->kind == 'H' ? NULL : PH[i].f;
            if (pi->kind == 'D') pi->f2 = PH[i].f2;
            if (strchr("FZPBAJ", pi->kind)) pi->nz = PH[i].nz;
            return;
        }
    /* a name the table does not know: a schwa when it starts with a vowel letter (or is empty), else silence */
    if (pi->base[0] == 0 || strchr("AEIOU", pi->base[0])) {
        pi->kind = 'V';
        pi->f = SCHWA;
        pi->stress = 0;
    } else {
        pi->kind = 'Q';
        pi->stress = -1;
    }
}

/* ============================================================================ the line */
int ws_line_from_segments(ws_arena *m, const unsigned char *recs, const int *nout, int count, int rate,
                          ws_line *L) {
    i64 pos = 0, total = 0, k;
    int i;
    double sr = (double)rate, duration;
    memset(L, 0, sizeof *L);
    if (count < 0 || rate <= 0) {
        fx_set_error("bad segments (count %d, rate %d)", count, rate);
        return 0;
    }
    L->rate = rate;
    L->nph = count;
    L->names = (char (*)[WS_MAX_PHONE_NAME + 1])ws_alloc(m, (size_t)(count ? count : 1), WS_MAX_PHONE_NAME + 1);
    L->start = (i64 *)ws_alloc(m, (size_t)(count ? count : 1), sizeof(i64));
    L->end = (i64 *)ws_alloc(m, (size_t)(count ? count : 1), sizeof(i64));
    L->amp = ws_arr(m, count);
    for (i = 0; i < count; i++) {
        const unsigned char *r = recs + (size_t)i * WS_SEGMENT_BYTES;
        short unit;
        int n, j;
        memcpy(&unit, r + 0x10, 2);
        memcpy(&n, r + 0x18, 4);
        if (n < 0) n = 0;
        if (n > 5) n = 5;
        if (unit != 0) {
            for (j = 0; j < 16 && r[j]; j++) L->names[i][j] = (char)r[j];
            L->names[i][j] = 0;
        }
        L->start[i] = pos;
        pos += nout[i];
        L->end[i] = pos;
        total += nout[i];
        if (n > 0) {                                   /* float(np.mean(p.amp)) */
            double s = 0.0;
            for (j = 0; j < n; j++) {
                float a;
                memcpy(&a, r + 0x3c + 4 * j, 4);
                s += (double)a;
            }
            L->amp[i] = (0.0 + s) / (double)n;
        }
    }
    /* Timeline.f0_curve(step=0.005) */
    duration = (double)total / sr;
    L->nf0 = (i64)ceil(duration / 0.005) + 1;
    L->f0_t = ws_arr(m, L->nf0);
    L->f0_hz = ws_arr(m, L->nf0);
    for (k = 0; k < L->nf0; k++) L->f0_t[k] = (double)k * 0.005;
    for (i = 0; i < count; i++) {
        const unsigned char *r = recs + (size_t)i * WS_SEGMENT_BYTES;
        short unit;
        int n, j;
        double tt[5], ff[5], as, bs, d;
        i64 a = L->start[i], b = L->end[i], guess = 0;
        memcpy(&unit, r + 0x10, 2);
        memcpy(&n, r + 0x18, 4);
        if (n < 0) n = 0;
        if (n > 5) n = 5;
        if (!unit || !n || b <= a) continue;
        for (j = 0; j < n; j++) {
            float t;
            short f;
            memcpy(&t, r + 0x1c + 4 * j, 4);
            memcpy(&f, r + 0x30 + 2 * j, 2);
            tt[j] = (double)t;
            ff[j] = (double)f;
        }
        as = (double)a / sr;
        bs = (double)b / sr;
        d = (double)(b - a) / sr;
        for (k = 0; k < L->nf0; k++) {
            double t = L->f0_t[k];
            if (t >= as && t < bs) L->f0_hz[k] = ws_interp1((t - as) / d, tt, ff, n, ff[0], ff[n - 1], &guess);
        }
    }
    return 1;
}

int ws_segments_line(const void *records, const int *nout, int count, int line_rate, char *names,
                     long long *starts, long long *ends, double *amps, int max_f0, double *f0_times,
                     double *f0_hz, int *nf0) {
    ws_arena m;
    ws_line L;
    int i;
    i64 k;
    memset(&m, 0, sizeof m);
    fx_set_error("%s", "");
    if (!records && count > 0) return -1;
    if (setjmp(m.jb)) {
        ws_arena_free(&m);
        fx_set_error("out of memory");
        return -1;
    }
    if (!ws_line_from_segments(&m, (const unsigned char *)records, nout, count, line_rate, &L)) {
        ws_arena_free(&m);
        return -1;
    }
    for (i = 0; i < count; i++) {
        if (names) memcpy(names + 16 * i, L.names[i], 16);
        if (names) names[16 * i + 15] = 0;
        if (starts) starts[i] = L.start[i];
        if (ends) ends[i] = L.end[i];
        if (amps) amps[i] = L.amp[i];
    }
    for (k = 0; k < L.nf0 && k < max_f0; k++) {
        if (f0_times) f0_times[k] = L.f0_t[k];
        if (f0_hz) f0_hz[k] = L.f0_hz[k];
    }
    if (nf0) *nf0 = (int)L.nf0;
    ws_arena_free(&m);
    return count;
}

/* ============================================================================ dsp.box */
/* np.convolve(xp, ones(w) / w, 'valid') sums each window with OpenBLAS's ddot. Its kernel for AVX2 CPUs
 * (Haswell and later: what numpy's OpenBLAS picks on them) adds blocks of 16 into four accumulators of four
 * lanes with fused multiply-adds, folds the lanes as below and adds the last w % 16 products one by one,
 * unfused. Done the same way here, the moving averages are numpy's to the last bit, and so is everything
 * that compares them with a threshold (the vowels that set the level, the chip voices' 15 loudness steps).
 * A CPU without FMA gets the same order unfused (a last-bit difference now and then). */
static int g_fma = -1;

static int have_fma(void) {
    if (g_fma < 0) {
        int r[4], ok = 0;
        __cpuid(r, 1);
        if ((r[2] & (1 << 12)) && (r[2] & (1 << 27)) && (r[2] & (1 << 28)))   /* FMA, OSXSAVE, AVX */
            ok = (_xgetbv(0) & 6) == 6;                                       /* the OS keeps the YMM state */
        g_fma = ok;
    }
    return g_fma;
}

/* the first n1 (a multiple of 16) products of x with k, summed as OpenBLAS's ddot_kernel_8 */
static double dot16_fma(const double *x, i64 n1, double k) {
    __m256d kk = _mm256_set1_pd(k), a4 = _mm256_setzero_pd(), a5 = a4, a6 = a4, a7 = a4;
    __m128d x4, x5, x6, x7;
    double r;
    i64 i;
    for (i = 0; i < n1; i += 16) {
        a4 = _mm256_fmadd_pd(_mm256_loadu_pd(x + i), kk, a4);
        a5 = _mm256_fmadd_pd(_mm256_loadu_pd(x + i + 4), kk, a5);
        a6 = _mm256_fmadd_pd(_mm256_loadu_pd(x + i + 8), kk, a6);
        a7 = _mm256_fmadd_pd(_mm256_loadu_pd(x + i + 12), kk, a7);
    }
    x4 = _mm_add_pd(_mm256_castpd256_pd128(a4), _mm256_extractf128_pd(a4, 1));
    x5 = _mm_add_pd(_mm256_castpd256_pd128(a5), _mm256_extractf128_pd(a5, 1));
    x6 = _mm_add_pd(_mm256_castpd256_pd128(a6), _mm256_extractf128_pd(a6, 1));
    x7 = _mm_add_pd(_mm256_castpd256_pd128(a7), _mm256_extractf128_pd(a7, 1));
    x4 = _mm_add_pd(_mm_add_pd(x4, x5), _mm_add_pd(x6, x7));
    r = _mm_cvtsd_f64(_mm_add_sd(x4, _mm_unpackhi_pd(x4, x4)));
    _mm256_zeroupper();
    return r;
}

static double dot16_plain(const double *x, i64 n1, double k) {
    double a[4][4] = { { 0 } }, h[4][2], p[2], q[2];
    i64 i;
    int b, l;
    for (i = 0; i < n1; i += 16)
        for (b = 0; b < 4; b++)
            for (l = 0; l < 4; l++) a[b][l] = x[i + 4 * b + l] * k + a[b][l];
    for (b = 0; b < 4; b++) {
        h[b][0] = a[b][0] + a[b][2];
        h[b][1] = a[b][1] + a[b][3];
    }
    p[0] = h[0][0] + h[1][0];
    p[1] = h[0][1] + h[1][1];
    q[0] = h[2][0] + h[3][0];
    q[1] = h[2][1] + h[3][1];
    p[0] = p[0] + q[0];
    p[1] = p[1] + q[1];
    return p[0] + p[1];
}

/* A centred moving average over w samples, the ends held, in place */
void ws_box(ws_arena *m, double *x, i64 n, i64 w) {
    i64 pad, i, j, n1;
    double *xp, k;
    int use_fma = have_fma();
    if (w <= 1 || n <= 0) return;
    pad = w / 2;
    xp = ws_arr(m, n + w - 1);
    for (i = 0; i < pad; i++) xp[i] = x[0];
    memcpy(xp + pad, x, (size_t)n * sizeof(double));
    for (i = 0; i < w - pad - 1; i++) xp[pad + n + i] = x[n - 1];
    k = 1.0 / (double)w;                           /* np.ones(w) / w */
    n1 = w & ~(i64)15;
    for (i = 0; i < n; i++) {
        const double *v = xp + i;
        double dot = 0.0;
        if (n1) dot = use_fma ? dot16_fma(v, n1, k) : dot16_plain(v, n1, k);
        for (j = n1; j < w; j++) dot += k * v[j];
        x[i] = 0.0 + dot;
    }
    ws_release(m, xp);
}

int ws_np_box(double *x, long long n, long long w) {
    ws_arena m;
    memset(&m, 0, sizeof m);
    if (!x || n <= 0) return 0;
    if (setjmp(m.jb)) {
        ws_arena_free(&m);
        fx_set_error("out of memory");
        return -1;
    }
    ws_box(&m, x, n, w);
    ws_arena_free(&m);
    return 0;
}

/* ============================================================================ score.py */
#define TAIL 0.15

static void fill(double *a, i64 n, i64 lo, i64 hi, double v) {
    i64 i;
    if (lo < 0) lo = 0;
    if (hi > n) hi = n;
    for (i = lo; i < hi; i++) a[i] = v;
}

static void fill3(double *F[3], i64 n, i64 lo, i64 hi, const double f[3]) {
    int k;
    for (k = 0; k < 3; k++) fill(F[k], n, lo, hi, f[k]);
}

static int next_voiced(const ws_pinfo *inf, int nph, int i, const double **out) {
    int j, hi = i + 4 < nph ? i + 4 : nph;
    for (j = i + 1; j < hi; j++) {
        char k = inf[j].kind;
        if (strchr("VDSNX", k) && inf[j].f) {
            *out = inf[j].f;
            return 1;
        }
        if (k == 'Q') break;
    }
    *out = NULL;
    return 0;
}

static int cmp_d(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y ? 1 : 0;
}

void ws_score_line(ws_arena *m, const ws_line *line, int fs, double speed, ws_score *sc) {
    int nph = line->nph, i, k;
    i64 n, j;
    double scale = (double)fs / (double)line->rate / speed, ref_amp = 1.0, *burst, *vamps;
    double last_f[3] = { SCHWA[0], SCHWA[1], SCHWA[2] };
    int nv = 0;
    ws_pinfo *inf = (ws_pinfo *)ws_alloc(m, (size_t)(nph ? nph : 1), sizeof(ws_pinfo));
    memset(sc, 0, sizeof *sc);
    sc->fs = fs;
    sc->nph = nph;
    sc->sa = (i64 *)ws_alloc(m, (size_t)(nph ? nph : 1), sizeof(i64));
    sc->sb = (i64 *)ws_alloc(m, (size_t)(nph ? nph : 1), sizeof(i64));
    sc->kind = (char *)ws_alloc(m, (size_t)(nph ? nph : 1), 1);
    for (i = 0; i < nph; i++) {                    /* PhoneLine.spans */
        sc->sa[i] = (i64)ws_rint((double)line->start[i] * scale);
        sc->sb[i] = (i64)ws_rint((double)line->end[i] * scale);
    }
    n = nph ? sc->sb[nph - 1] : 0;
    n += (i64)(TAIL * fs);
    sc->n = n;
    for (k = 0; k < 3; k++) {
        sc->F[k] = ws_arr(m, n);
        sc->BW[k] = ws_arr(m, n);
        fill(sc->BW[k], n, 0, n, BANDWIDTHS3[k]);
    }
    sc->AV = ws_arr(m, n);
    sc->AH = ws_arr(m, n);
    sc->AF = ws_arr(m, n);
    sc->NC = ws_arr(m, n);
    sc->NB = ws_arr(m, n);
    fill(sc->NC, n, 0, n, 4000.0);
    fill(sc->NB, n, 0, n, 3000.0);
    burst = ws_arr(m, n);
    for (i = 0; i < nph; i++) {
        if (line->names[i][0]) phone_info(line->names[i], &inf[i]);
        else inf[i].kind = 'Q', inf[i].stress = -1;
        sc->kind[i] = inf[i].kind;
    }
    vamps = ws_arr(m, nph);
    for (i = 0; i < nph; i++)
        if ((inf[i].kind == 'V' || inf[i].kind == 'D') && line->amp[i] > 0) vamps[nv++] = line->amp[i];
    if (nv) {                                      /* float(np.median(vamps)) */
        qsort(vamps, (size_t)nv, sizeof(double), cmp_d);
        ref_amp = nv % 2 ? vamps[nv / 2] : (0.0 + vamps[nv / 2 - 1] + vamps[nv / 2]) / 2.0;
    }
    ws_release(m, vamps);
    for (i = 0; i < nph; i++) {
        const ws_pinfo *p = &inf[i];
        char kind = p->kind;
        i64 a = sc->sa[i], b = sc->sb[i], mm = b - a > 1 ? b - a : 1;
        double dyn = 1.0, f[3], f2[3];
        int has_f2 = p->f2 != NULL;
        if (kind == 'Q') {
            fill3(sc->F, n, a, b, last_f);
            continue;
        }
        if (line->amp[i] > 0 && ref_amp > 0) dyn = ws_clip(line->amp[i] / ref_amp, 0.55, 1.4);
        if (p->f) for (k = 0; k < 3; k++) f[k] = p->f[k];
        if (has_f2) for (k = 0; k < 3; k++) f2[k] = p->f2[k];
        if (kind == 'V' || kind == 'D') {
            if (p->stress == 0) {                  /* unstressed: a little towards schwa */
                for (k = 0; k < 3; k++) f[k] = 0.75 * f[k] + 0.25 * SCHWA[k];
                if (has_f2) for (k = 0; k < 3; k++) f2[k] = 0.75 * f2[k] + 0.25 * SCHWA[k];
            }
            if (has_f2) {
                for (j = a; j < b && j < n; j++) {
                    double t = ws_clip(((double)(j - a) / (double)mm - 0.2) / 0.6, 0, 1);
                    for (k = 0; k < 3; k++) sc->F[k][j] = f[k] + (f2[k] - f[k]) * t;
                }
                if (b - a <= 0) {                  /* np.arange(1) broadcast into an empty slice: nothing */
                }
            } else {
                fill3(sc->F, n, a, b, f);
            }
            fill(sc->AV, n, a, b, 1.0 * dyn);
            for (k = 0; k < 3; k++) last_f[k] = has_f2 ? f2[k] : f[k];
        } else if (kind == 'S') {
            fill3(sc->F, n, a, b, f);
            fill(sc->AV, n, a, b, 0.8 * (dyn < 1.1 ? dyn : 1.1));
            for (k = 0; k < 3; k++) last_f[k] = f[k];
        } else if (kind == 'N') {
            static const double nb[3] = { 110.0, 320.0, 420.0 };   /* the nose damps the upper formants */
            fill3(sc->F, n, a, b, f);
            for (k = 0; k < 3; k++) fill(sc->BW[k], n, a, b, nb[k]);
            fill(sc->AV, n, a, b, 0.55);
            for (k = 0; k < 3; k++) last_f[k] = f[k];
        } else if (kind == 'X') {                  /* a flap */
            fill3(sc->F, n, a, b, f);
            fill(sc->AV, n, a, b, 0.55);
        } else if (kind == 'F' || kind == 'Z') {
            fill3(sc->F, n, a, b, f);
            fill(sc->AF, n, a, b, p->nz[2]);
            fill(sc->NC, n, a, b, p->nz[0]);
            fill(sc->NB, n, a, b, p->nz[1]);
            if (kind == 'Z') fill(sc->AV, n, a, b, 0.45);
        } else if (kind == 'H') {
            const double *nvf;
            if (!next_voiced(inf, nph, i, &nvf)) nvf = last_f;
            fill3(sc->F, n, a, b, nvf);
            fill(sc->AH, n, a, b, 0.55);
        } else if (strchr("PBAJ", kind)) {
            const double *nvf;
            int has_nv = next_voiced(inf, nph, i, &nvf);
            double loc[3] = { f[0], f[1], f[2] }, c = p->nz[0], bw = p->nz[1], lev = p->nz[2];
            const char *base = p->base;
            i64 rel = (i64)(0.008 * fs), s0;
            int unv = kind == 'P' || kind == 'A';
            if ((!strcmp(base, "K") || !strcmp(base, "G") || !strcmp(base, "NG")) && has_nv) {
                loc[1] = ws_clip(nvf[1] + 250, 1500, 2400);       /* the velar pinch follows the vowel */
                loc[2] = loc[2] > loc[1] + 350 ? loc[2] : loc[1] + 350;
            }
            fill3(sc->F, n, a, b, loc);
            if ((!strcmp(base, "K") || !strcmp(base, "G")) && has_nv) c = ws_clip(nvf[1] + 600, 1800, 3400);
            if (kind == 'A' || kind == 'J') {      /* affricate: a short closure, then the hiss */
                i64 fric = (i64)(0.55 * (double)mm), clo = mm - fric - rel;
                if (clo < 1) clo = 1;
                s0 = a + clo;
                fill(burst, n, s0, s0 + rel, lev);
                fill(sc->NC, n, s0, b, c);
                fill(sc->NB, n, s0, b, bw);
                fill(sc->AF, n, s0 + rel, b, lev * 0.9);
                if (!unv) fill(sc->AV, n, a, b, 0.3);
            } else {
                double x1 = 0.045 * fs, x2 = 0.4 * (double)mm, y1 = 0.012 * fs, y2 = 0.2 * (double)mm;
                i64 asp = (unv && has_nv) ? (i64)(x1 < x2 ? x1 : x2) : (i64)(y1 < y2 ? y1 : y2), clo = mm - asp - rel;
                if (clo < 1) clo = 1;
                s0 = a + clo;
                fill(burst, n, s0, s0 + rel, lev * (unv ? 1.0 : 0.6));
                fill(sc->NC, n, s0, s0 + rel, c);
                fill(sc->NB, n, s0, s0 + rel, bw);
                if (unv) {
                    fill(sc->AH, n, s0 + rel, b, 0.45);
                    if (has_nv) {                  /* the aspiration already shows the vowel coming */
                        double mix[3];
                        for (k = 0; k < 3; k++) mix[k] = 0.5 * loc[k] + 0.5 * nvf[k];
                        fill3(sc->F, n, s0 + rel, b, mix);
                    }
                } else {
                    fill(sc->AV, n, a, s0, 0.12);  /* the voice bar */
                    fill(sc->AV, n, s0 + rel, b, 0.5);
                }
            }
        }
    }
    /* pauses hold the formants of the sound before (nothing is heard); the tracks are smoothed */
    {
        i64 sm_f = (i64)(0.022 * fs), sm_a = (i64)(0.006 * fs);
        for (k = 0; k < 3; k++) {
            ws_box(m, sc->F[k], n, sm_f);
            ws_box(m, sc->F[k], n, sm_f);
            ws_box(m, sc->BW[k], n, (i64)(0.012 * fs));
        }
        ws_box(m, sc->AV, n, sm_a);
        ws_box(m, sc->AH, n, sm_a);
        ws_box(m, sc->AF, n, (i64)(0.004 * fs));
        ws_box(m, sc->NC, n, sm_a);
        ws_box(m, sc->NB, n, sm_a);
        for (j = 0; j < n; j++)
            if (burst[j] > sc->AF[j]) sc->AF[j] = burst[j];
    }
    ws_release(m, burst);
    /* the pitch from the reader's contour, held through pauses and unvoiced sounds */
    sc->f0 = ws_arr(m, n);
    {
        i64 nv0 = 0, q, guess = 0;
        double *tv, *hv;
        for (q = 0; q < line->nf0; q++)
            if (line->f0_hz[q] > 0) nv0++;
        if (nv0) {
            tv = ws_arr(m, nv0);
            hv = ws_arr(m, nv0);
            nv0 = 0;
            for (q = 0; q < line->nf0; q++)
                if (line->f0_hz[q] > 0) {
                    tv[nv0] = line->f0_t[q];
                    hv[nv0] = line->f0_hz[q];
                    nv0++;
                }
            for (j = 0; j < n; j++) {
                double t = (double)j / (double)fs * speed;
                sc->f0[j] = ws_interp1(t, tv, hv, nv0, hv[0], hv[nv0 - 1], &guess);
            }
            ws_release(m, tv);
            ws_release(m, hv);
        } else {
            fill(sc->f0, n, 0, n, 110.0);
        }
    }
}
