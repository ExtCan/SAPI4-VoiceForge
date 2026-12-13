/* ws_np.c - the Wave Synth's memory arena and the numpy functions it needs, computed as numpy computes
 * them (pairwise sums, np.interp's search, rounding half to even), so the C sums and curves match. */
#include "ws_internal.h"

/* ============================================================================ memory */
void *ws_alloc(ws_arena *m, size_t count, size_t size) {
    void *p;
    if (m->n >= m->cap) {
        int nc = m->cap ? m->cap * 2 : 64;
        void **q = (void **)realloc(m->p, (size_t)nc * sizeof(void *));
        if (!q) longjmp(m->jb, 1);
        m->p = q;
        m->cap = nc;
    }
    if (count == 0) count = 1;
    if (size == 0) size = 1;
    if (count > ((size_t)-1) / size) longjmp(m->jb, 1);
    p = calloc(count, size);
    if (!p) longjmp(m->jb, 1);
    m->p[m->n++] = p;
    return p;
}

double *ws_arr(ws_arena *m, i64 n) { return (double *)ws_alloc(m, (size_t)(n > 0 ? n : 1), sizeof(double)); }

double *ws_dup(ws_arena *m, const double *a, i64 n) {
    double *d = ws_arr(m, n);
    if (n > 0) memcpy(d, a, (size_t)n * sizeof(double));
    return d;
}

void ws_release(ws_arena *m, void *p) {
    int i;
    if (!p) return;
    for (i = m->n - 1; i >= 0; i--)
        if (m->p[i] == p) {
            free(p);
            m->p[i] = m->p[--m->n];
            return;
        }
}

void ws_arena_free(ws_arena *m) {
    int i;
    for (i = 0; i < m->n; i++) free(m->p[i]);
    free(m->p);
    m->p = NULL;
    m->n = m->cap = 0;
}

/* ============================================================================ sums */
/* numpy's DOUBLE_pairwise_sum (blocks of 128, eight accumulators); np.add.reduce of a contiguous
 * float64 array starts from 0.0 and adds it */
static double pw(const double *a, i64 n, int square) {
    i64 i;
    if (n < 8) {
        double res = 0.;
        for (i = 0; i < n; i++) res += square ? a[i] * a[i] : a[i];
        return res;
    } else if (n <= 128) {
        double r[8], res;
        int j;
        for (j = 0; j < 8; j++) r[j] = square ? a[j] * a[j] : a[j];
        for (i = 8; i < n - (n % 8); i += 8)
            for (j = 0; j < 8; j++) r[j] += square ? a[i + j] * a[i + j] : a[i + j];
        res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for (; i < n; i++) res += square ? a[i] * a[i] : a[i];
        return res;
    } else {
        i64 n2 = n / 2;
        n2 -= n2 % 8;
        return pw(a, n2, square) + pw(a + n2, n - n2, square);
    }
}

double ws_psum(const double *a, i64 n) { return 0.0 + pw(a, n, 0); }

double ws_mean_sq(const double *a, i64 n) { return (0.0 + pw(a, n, 1)) / (double)n; }

double ws_rms(const double *a, i64 n) { return sqrt(ws_mean_sq(a, n)); }

static int cmp_double(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y ? 1 : 0;
}

/* np.median: the middle value, or the mean of the two middle values */
double ws_median(ws_arena *m, const double *a, i64 n) {
    double *s, r;
    if (n <= 0) return 0.0;
    s = ws_dup(m, a, n);
    qsort(s, (size_t)n, sizeof(double), cmp_double);
    if (n % 2) r = s[n / 2];
    else r = (0.0 + s[n / 2 - 1] + s[n / 2]) / 2.0;
    ws_release(m, s);
    return r;
}

double ws_max_abs(const double *a, i64 n) {
    double mx = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        double v = fabs(a[i]);
        if (v > mx) mx = v;
    }
    return mx;
}

double ws_rint(double x) { return rint(x); }

double ws_mod1(double x) {
    double r = fmod(x, 1.0);
    if (r != 0.0) {
        if (r < 0.0) r += 1.0;
    } else {
        r = 0.0;                   /* copysign(0, 1.0) */
    }
    return r;
}

double ws_clip(double x, double lo, double hi) {
    if (x < lo) x = lo;
    if (x > hi) x = hi;
    return x;
}

/* ============================================================================ np.interp */
#define LIKELY_IN_CACHE_SIZE 8

/* numpy's binary_search_with_guess (compiled_base.c) */
static i64 search_guess(double key, const double *arr, i64 len, i64 guess) {
    i64 imin = 0, imax = len;
    if (key > arr[len - 1]) return len;
    if (key < arr[0]) return -1;
    if (len <= 4) {
        i64 i;
        for (i = 1; i < len && key >= arr[i]; ++i) {
        }
        return i - 1;
    }
    if (guess > len - 3) guess = len - 3;
    if (guess < 1) guess = 1;
    if (key < arr[guess]) {
        if (key < arr[guess - 1]) {
            imax = guess - 1;
            if (guess > LIKELY_IN_CACHE_SIZE && key >= arr[guess - LIKELY_IN_CACHE_SIZE])
                imin = guess - LIKELY_IN_CACHE_SIZE;
        } else {
            return guess - 1;
        }
    } else {
        if (key < arr[guess + 1]) return guess;
        if (key < arr[guess + 2]) return guess + 1;
        imin = guess + 2;
        if (guess < len - LIKELY_IN_CACHE_SIZE - 1 && key < arr[guess + LIKELY_IN_CACHE_SIZE])
            imax = guess + LIKELY_IN_CACHE_SIZE;
    }
    while (imin < imax) {
        i64 imid = imin + ((imax - imin) >> 1);
        if (key >= arr[imid]) imin = imid + 1;
        else imax = imid;
    }
    return imin - 1;
}

/* one value of numpy's arr_interp (the slopes are computed on the fly, the same value numpy precomputes) */
double ws_interp1(double x, const double *xp, const double *fp, i64 nxp, double left, double right, i64 *guess) {
    i64 j;
    double r;
    if (nxp == 1) return x < xp[0] ? left : (x > xp[0] ? right : fp[0]);
    if (x != x) return x;
    j = search_guess(x, xp, nxp, *guess);
    *guess = j;
    if (j == -1) return left;
    if (j == nxp) return right;
    if (j == nxp - 1) return fp[j];
    if (xp[j] == x) return fp[j];
    {
        double slope = (fp[j + 1] - fp[j]) / (xp[j + 1] - xp[j]);
        r = slope * (x - xp[j]) + fp[j];
        if (r != r) {
            r = slope * (x - xp[j + 1]) + fp[j + 1];
            if (r != r && fp[j] == fp[j + 1]) r = fp[j];
        }
    }
    return r;
}

void ws_interp(const double *x, i64 nx, const double *xp, const double *fp, i64 nxp, double left, double right,
               double *out) {
    i64 i, guess = 0;
    for (i = 0; i < nx; i++) out[i] = ws_interp1(x[i], xp, fp, nxp, left, right, &guess);
}

/* ============================================================================ test exports */
double ws_np_sum(const double *a, long long n) { return n > 0 && a ? ws_psum(a, n) : 0.0; }

void ws_np_interp(const double *x, long long nx, const double *xp, const double *fp, long long np_, double *out) {
    if (!x || !xp || !fp || !out || nx <= 0 || np_ <= 0) return;
    ws_interp(x, nx, xp, fp, np_, fp[0], fp[np_ - 1], out);
}
