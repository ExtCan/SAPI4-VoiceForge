/* fx_core.c - utilities of the fxdsp library: errors, buffers, the counter-based RNG
 * (voiceforge/fx/rng.py), a small JSON reader, a radix-2 FFT, RBJ biquads
 * (voiceforge/fx/stages.biquad), engine events and trigger schedules (voiceforge/fx/events.py). */
#include <stdarg.h>
#include <ctype.h>
#include "fx_internal.h"

#if defined(_MSC_VER)
#include <locale.h>
#include <intrin.h>
#define FX_TLS __declspec(thread)
#else
#define FX_TLS _Thread_local
#endif

/* ============================================================================ errors, memory */
static FX_TLS char g_err[512];

void fx_set_error(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_err, sizeof g_err, fmt, ap);
    va_end(ap);
}

const char *fx_last_error(void) { return g_err; }
const char *fx_version(void) { return FXDSP_VERSION; }

i64 fx_iround(double x) { return (i64)floor(x + 0.5); }

void *fx_calloc(size_t n, size_t sz) {
    void *p = calloc(n ? n : 1, sz ? sz : 1);
    if (!p) {
        fprintf(stderr, "fxdsp: out of memory\n");
        abort();
    }
    return p;
}

int fx_pow2_at_least(i64 n) {
    int p = 1;
    while (p < n) p <<= 1;
    return p;
}

void fx_buf_reserve(fx_buf *b, int cap) {
    if (cap <= b->cap) return;
    int nc = b->cap ? b->cap : 256;
    while (nc < cap) nc *= 2;
    double *v = (double *)realloc(b->v, (size_t)nc * sizeof(double));
    if (!v) { fprintf(stderr, "fxdsp: out of memory\n"); abort(); }
    b->v = v;
    b->cap = nc;
}

void fx_buf_push(fx_buf *b, double v) {
    if (b->n >= b->cap) fx_buf_reserve(b, b->n + 1);
    b->v[b->n++] = v;
}

void fx_buf_free(fx_buf *b) {
    free(b->v);
    b->v = NULL;
    b->n = b->cap = 0;
}

void fx_ring_init(fx_ring *r, i64 min_cap) {
    int cap = fx_pow2_at_least(min_cap < 16 ? 16 : min_cap);
    r->v = (double *)fx_calloc((size_t)cap, sizeof(double));
    r->mask = cap - 1;
}

void fx_ring_free(fx_ring *r) {
    free(r->v);
    r->v = NULL;
}

/* ============================================================================ RNG (rng.py) */
#define K_SEED   0x9E3779B97F4A7C15ULL
#define K_STREAM 0xD1B54A32D192ED03ULL
#define K_INDEX  0xC2B2AE3D27D4EB4FULL
#define K_ADD    0x632BE59BD9B4E019ULL

u64 fx_rng_u64(u64 seed, u64 stream, u64 idx) {
    u64 z = seed * K_SEED + stream * K_STREAM + K_ADD + idx * K_INDEX;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

double fx_uniform(u64 seed, u64 stream, u64 idx) {
    return (double)(fx_rng_u64(seed, stream, idx) >> 11) * (1.0 / 9007199254740992.0);
}

double fx_gauss(u64 seed, u64 stream, u64 idx) {
    double s = 0.0;
    for (int k = 0; k < 4; k++) s += fx_uniform(seed, stream, 4 * idx + (u64)k);
    return (s - 2.0) * 1.7320508075688772;
}

u64 fx_stream(int eff, int purpose, int voice) {
    return (u64)(eff + 1) * 1000000ULL + (u64)voice * 1000ULL + (u64)purpose;
}

/* ============================================================================ JSON */
typedef struct { const char *p; char *err; int errsz; } jctx;

static void jerr(jctx *c, const char *msg) {
    if (c->err && c->err[0] == 0) snprintf(c->err, (size_t)c->errsz, "JSON: %s near \"%.20s\"", msg, c->p);
}

static void jws(jctx *c) {
    while (*c->p == ' ' || *c->p == '\t' || *c->p == '\r' || *c->p == '\n') c->p++;
}

/* Numbers are parsed in the "C" locale whatever the host process (e.g. MS Agent) has set. */
static double jstrtod(const char *s, char **end) {
#if defined(_MSC_VER)
    _locale_t cloc = _create_locale(LC_NUMERIC, "C");
    double v = cloc ? _strtod_l(s, end, cloc) : strtod(s, end);
    if (cloc) _free_locale(cloc);
    return v;
#else
    return strtod(s, end);   /* the C library default "C" locale */
#endif
}

static void utf8_put(char **o, unsigned cp) {
    char *q = *o;
    if (cp < 0x80) *q++ = (char)cp;
    else if (cp < 0x800) { *q++ = (char)(0xC0 | (cp >> 6)); *q++ = (char)(0x80 | (cp & 0x3F)); }
    else if (cp < 0x10000) { *q++ = (char)(0xE0 | (cp >> 12)); *q++ = (char)(0x80 | ((cp >> 6) & 0x3F)); *q++ = (char)(0x80 | (cp & 0x3F)); }
    else { *q++ = (char)(0xF0 | (cp >> 18)); *q++ = (char)(0x80 | ((cp >> 12) & 0x3F)); *q++ = (char)(0x80 | ((cp >> 6) & 0x3F)); *q++ = (char)(0x80 | (cp & 0x3F)); }
    *o = q;
}

static int hex4(const char *p, unsigned *v) {
    *v = 0;
    for (int i = 0; i < 4; i++) {
        char ch = p[i];
        unsigned d = (ch >= '0' && ch <= '9') ? (unsigned)(ch - '0') : (ch >= 'a' && ch <= 'f') ? (unsigned)(ch - 'a' + 10)
                   : (ch >= 'A' && ch <= 'F') ? (unsigned)(ch - 'A' + 10) : 99u;
        if (d > 15) return 0;
        *v = *v * 16 + d;
    }
    return 1;
}

static char *jstring(jctx *c) {
    /* c->p at the opening quote */
    const char *s = ++c->p;
    size_t n = 0;
    while (s[n] && s[n] != '"') { if (s[n] == '\\' && s[n + 1]) n++; n++; }
    if (!s[n]) { jerr(c, "unterminated string"); return NULL; }
    char *out = (char *)fx_calloc(n * 2 + 8, 1), *o = out;
    while (*c->p != '"') {
        char ch = *c->p++;
        if (ch != '\\') { *o++ = ch; continue; }
        ch = *c->p++;
        switch (ch) {
        case '"': *o++ = '"'; break;
        case '\\': *o++ = '\\'; break;
        case '/': *o++ = '/'; break;
        case 'b': *o++ = '\b'; break;
        case 'f': *o++ = '\f'; break;
        case 'n': *o++ = '\n'; break;
        case 'r': *o++ = '\r'; break;
        case 't': *o++ = '\t'; break;
        case 'u': {
            unsigned cp;
            if (!hex4(c->p, &cp)) { jerr(c, "bad \\u escape"); free(out); return NULL; }
            c->p += 4;
            if (cp >= 0xD800 && cp < 0xDC00 && c->p[0] == '\\' && c->p[1] == 'u') {
                unsigned lo;
                if (hex4(c->p + 2, &lo) && lo >= 0xDC00 && lo < 0xE000) {
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    c->p += 6;
                }
            }
            utf8_put(&o, cp);
            break;
        }
        default: jerr(c, "bad escape"); free(out); return NULL;
        }
    }
    c->p++;
    *o = 0;
    return out;
}

static int jvalue(jctx *c, fx_json *v, int depth);

static int jcontainer(jctx *c, fx_json *v, int depth, int obj) {
    int cap = 8;
    v->type = obj ? FJ_OBJ : FJ_ARR;
    v->items = (fx_json *)fx_calloc((size_t)cap, sizeof(fx_json));
    if (obj) v->keys = (char **)fx_calloc((size_t)cap, sizeof(char *));
    c->p++;
    jws(c);
    if (*c->p == (obj ? '}' : ']')) { c->p++; return 1; }
    for (;;) {
        if (v->n >= cap) {
            cap *= 2;
            v->items = (fx_json *)realloc(v->items, (size_t)cap * sizeof(fx_json));
            if (obj) v->keys = (char **)realloc(v->keys, (size_t)cap * sizeof(char *));
            if (!v->items || (obj && !v->keys)) { fprintf(stderr, "fxdsp: out of memory\n"); abort(); }
        }
        memset(&v->items[v->n], 0, sizeof(fx_json));
        jws(c);
        if (obj) {
            if (*c->p != '"') { jerr(c, "expected a key"); return 0; }
            char *k = jstring(c);
            if (!k) return 0;
            v->keys[v->n] = k;
            jws(c);
            if (*c->p != ':') { v->n++; jerr(c, "expected ':'"); return 0; }
            c->p++;
        }
        if (!jvalue(c, &v->items[v->n], depth + 1)) { v->n++; return 0; }
        v->n++;
        jws(c);
        if (*c->p == ',') { c->p++; continue; }
        if (*c->p == (obj ? '}' : ']')) { c->p++; return 1; }
        jerr(c, obj ? "expected ',' or '}'" : "expected ',' or ']'");
        return 0;
    }
}

static int jvalue(jctx *c, fx_json *v, int depth) {
    if (depth > 64) { jerr(c, "nested too deeply"); return 0; }
    jws(c);
    char ch = *c->p;
    if (ch == '{') return jcontainer(c, v, depth, 1);
    if (ch == '[') return jcontainer(c, v, depth, 0);
    if (ch == '"') { v->type = FJ_STR; v->str = jstring(c); return v->str != NULL; }
    if (!strncmp(c->p, "true", 4)) { v->type = FJ_BOOL; v->num = 1; c->p += 4; return 1; }
    if (!strncmp(c->p, "false", 5)) { v->type = FJ_BOOL; v->num = 0; c->p += 5; return 1; }
    if (!strncmp(c->p, "null", 4)) { v->type = FJ_NULL; c->p += 4; return 1; }
    if (ch == '-' || (ch >= '0' && ch <= '9')) {
        char *end = NULL;
        v->type = FJ_NUM;
        v->num = jstrtod(c->p, &end);
        if (!end || end == c->p) { jerr(c, "bad number"); return 0; }
        c->p = end;
        return 1;
    }
    jerr(c, "unexpected character");
    return 0;
}

int fx_json_parse(const char *s, fx_json *out, char *err, int errsz) {
    jctx c;
    c.p = s ? s : "";
    c.err = err;
    c.errsz = errsz;
    if (err && errsz > 0) err[0] = 0;
    memset(out, 0, sizeof *out);
    if (!jvalue(&c, out, 0)) return 0;
    jws(&c);
    if (*c.p) { jerr(&c, "trailing characters"); return 0; }
    return 1;
}

void fx_json_free(fx_json *j) {
    if (!j) return;
    for (int i = 0; i < j->n; i++) {
        fx_json_free(&j->items[i]);
        if (j->keys) free(j->keys[i]);
    }
    free(j->items);
    free(j->keys);
    free(j->str);
    memset(j, 0, sizeof *j);
}

const fx_json *fx_json_get(const fx_json *obj, const char *key) {
    if (!obj || obj->type != FJ_OBJ) return NULL;
    for (int i = 0; i < obj->n; i++)
        if (obj->keys[i] && !strcmp(obj->keys[i], key)) return &obj->items[i];
    return NULL;
}

/* ============================================================================ FFT */
/* Twiddle factors: cos, sin of (-+2 pi / TW_MAX) * k for k < TW_MAX / 2, one table per direction,
 * made once per process. A stage of length len reads entry k * (TW_MAX / len): (2 pi / len) * k and
 * (2 pi / TW_MAX) * (k * TW_MAX / len) are the same double (dividing by a power of two is exact), so
 * every value equals the stage's own cos(ang * k), sin(ang * k). While another thread is making a
 * table this call computes its twiddles itself; a longer transform makes its own table. */
#define TW_LOG2 13
#define TW_MAX (1 << TW_LOG2)
static double g_tw[2][TW_MAX];              /* cos, sin interleaved: TW_MAX / 2 pairs */
static volatile long g_tw_state[2];         /* 0 none, 1 being made, 2 ready */

static void tw_fill(double *t, int n, int inverse) {
    double ang = (inverse ? FX_TWO_PI : -FX_TWO_PI) / n;
    for (int k = 0; k < n / 2; k++) {
        t[2 * k] = cos(ang * k);
        t[2 * k + 1] = sin(ang * k);
    }
}

static const double *tw_table(int inverse) {
#if defined(_MSC_VER)
    long s = g_tw_state[inverse];               /* a volatile read: acquire */
    if (s == 2) return g_tw[inverse];
    if (s != 0 || _InterlockedCompareExchange(&g_tw_state[inverse], 1, 0) != 0) return NULL;
    tw_fill(g_tw[inverse], TW_MAX, inverse);
    _InterlockedExchange(&g_tw_state[inverse], 2);
#else
    long s = __atomic_load_n(&g_tw_state[inverse], __ATOMIC_ACQUIRE), z = 0;
    if (s == 2) return g_tw[inverse];
    if (s != 0 || !__atomic_compare_exchange_n(&g_tw_state[inverse], &z, 1, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return NULL;
    tw_fill(g_tw[inverse], TW_MAX, inverse);
    __atomic_store_n(&g_tw_state[inverse], 2, __ATOMIC_RELEASE);
#endif
    return g_tw[inverse];
}

void fx_fft(double *re, double *im, int n, int inverse) {
    for (int i = 1, j = 0; i < n; i++) {
        int bit = n >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) {
            double t = re[i]; re[i] = re[j]; re[j] = t;
            t = im[i]; im[i] = im[j]; im[j] = t;
        }
    }
    inverse = inverse != 0;
    const double *tw = NULL;
    double *own = NULL;
    int tn = 0;                                 /* tw: the twiddles of a size-tn transform */
    if (n >= 2 && (n & (n - 1)) == 0) {
        if (n <= TW_MAX) {
            tw = tw_table(inverse);
            tn = TW_MAX;
        } else {
            own = (double *)fx_calloc((size_t)n, sizeof(double));
            tw_fill(own, n, inverse);
            tw = own;
            tn = n;
        }
    }
    for (int len = 2; len <= n; len <<= 1) {
        double ang = (inverse ? FX_TWO_PI : -FX_TWO_PI) / len;
        int half = len >> 1, step = tw ? tn / len : 0;
        for (int k = 0; k < half; k++) {
            double wr, wi;
            if (tw) { wr = tw[2 * k * step]; wi = tw[2 * k * step + 1]; }
            else { wr = cos(ang * k); wi = sin(ang * k); }
            for (int i = k; i < n; i += len) {
                int j = i + half;
                double xr = re[j] * wr - im[j] * wi;
                double xi = re[j] * wi + im[j] * wr;
                re[j] = re[i] - xr;
                im[j] = im[i] - xi;
                re[i] += xr;
                im[i] += xi;
            }
        }
    }
    free(own);
}

/* ============================================================================ biquads */
void fx_bq_design(fx_bq *q, int kind, double f, double Q, double gain_db, int sr) {
    double b0, b1, b2, a0, a1, a2;
    if (f < 10.0) f = 10.0;
    if (f > 0.45 * sr) f = 0.45 * sr;
    if (Q < 0.1) Q = 0.1;
    if (Q > 30.0) Q = 30.0;
    double w0 = FX_TWO_PI * f / sr;
    double cw = cos(w0), sw = sin(w0);
    double al = sw / (2.0 * Q);
    double A = pow(10.0, gain_db / 40.0);
    switch (kind) {
    case BQ_LP: b0 = (1.0 - cw) / 2.0; b1 = 1.0 - cw; b2 = (1.0 - cw) / 2.0; a0 = 1.0 + al; a1 = -2.0 * cw; a2 = 1.0 - al; break;
    case BQ_HP: b0 = (1.0 + cw) / 2.0; b1 = -(1.0 + cw); b2 = (1.0 + cw) / 2.0; a0 = 1.0 + al; a1 = -2.0 * cw; a2 = 1.0 - al; break;
    case BQ_BP: b0 = al; b1 = 0.0; b2 = -al; a0 = 1.0 + al; a1 = -2.0 * cw; a2 = 1.0 - al; break;
    case BQ_PEAK: b0 = 1.0 + al * A; b1 = -2.0 * cw; b2 = 1.0 - al * A; a0 = 1.0 + al / A; a1 = -2.0 * cw; a2 = 1.0 - al / A; break;
    case BQ_LSHELF: {
        double sa = 2.0 * sqrt(A) * al;
        b0 = A * ((A + 1.0) - (A - 1.0) * cw + sa);
        b1 = 2.0 * A * ((A - 1.0) - (A + 1.0) * cw);
        b2 = A * ((A + 1.0) - (A - 1.0) * cw - sa);
        a0 = (A + 1.0) + (A - 1.0) * cw + sa;
        a1 = -2.0 * ((A - 1.0) + (A + 1.0) * cw);
        a2 = (A + 1.0) + (A - 1.0) * cw - sa;
        break;
    }
    case BQ_HSHELF: default: {
        double sa = 2.0 * sqrt(A) * al;
        b0 = A * ((A + 1.0) + (A - 1.0) * cw + sa);
        b1 = -2.0 * A * ((A - 1.0) + (A + 1.0) * cw);
        b2 = A * ((A + 1.0) + (A - 1.0) * cw - sa);
        a0 = (A + 1.0) - (A - 1.0) * cw + sa;
        a1 = 2.0 * ((A - 1.0) - (A + 1.0) * cw);
        a2 = (A + 1.0) - (A - 1.0) * cw - sa;
        break;
    }
    }
    q->b0 = b0 / a0; q->b1 = b1 / a0; q->b2 = b2 / a0; q->a1 = a1 / a0; q->a2 = a2 / a0;
    q->z1 = q->z2 = 0.0;
}

/* ============================================================================ events */
static unsigned utf8_next(const unsigned char **pp) {
    const unsigned char *p = *pp;
    unsigned c = *p++;
    if (c >= 0xF0 && p[0] && p[1] && p[2]) { c = ((c & 7u) << 18) | ((p[0] & 63u) << 12) | ((p[1] & 63u) << 6) | (p[2] & 63u); p += 3; }
    else if (c >= 0xE0 && p[0] && p[1]) { c = ((c & 15u) << 12) | ((p[0] & 63u) << 6) | (p[1] & 63u); p += 2; }
    else if (c >= 0xC0 && p[0]) { c = ((c & 31u) << 6) | (p[0] & 63u); p += 1; }
    *pp = p;
    return c;
}

static int in_list(const unsigned *list, unsigned c) {
    for (; *list; list++) if (*list == c) return 1;
    return 0;
}

/* events.is_vowel */
int fx_is_vowel(const char *utf8) {
    if (!utf8) return 0;
    const char *s = utf8;
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n') s++;
    size_t n = strlen(s);
    while (n > 0 && (s[n - 1] == ' ' || s[n - 1] == '\t' || s[n - 1] == '\r' || s[n - 1] == '\n')) n--;
    if (n == 0) return 0;
    size_t m = n;
    while (m > 0 && (s[m - 1] == '0' || s[m - 1] == '1' || s[m - 1] == '2')) m--;
    if (m > 0 && m < 8) {
        char core[8];
        for (size_t i = 0; i < m; i++) core[i] = (char)toupper((unsigned char)s[i]);
        core[m] = 0;
        for (int i = 0; fx_arpa_vowels[i]; i++) if (!strcmp(core, fx_arpa_vowels[i])) return 1;
    }
    const unsigned char *p = (const unsigned char *)s, *e = (const unsigned char *)s + n;
    while (p < e) {
        unsigned c = utf8_next(&p);
        if (in_list(fx_ipa_skip, c)) continue;
        return in_list(fx_ipa_vowels, c);
    }
    return 0;
}

void fx_events_add(fx_events *e, int type, i64 pos, const char *utf8) {
    if (type < 0 || type > 5) return;
    if (e->n >= (1 << 22)) return;
    if (e->n >= e->cap) {
        int nc = e->cap ? e->cap * 2 : 256;
        fx_event *v = (fx_event *)realloc(e->v, (size_t)nc * sizeof(fx_event));
        if (!v) return;
        e->v = v;
        e->cap = nc;
    }
    if (e->n > 0 && pos < e->v[e->n - 1].pos) pos = e->v[e->n - 1].pos;
    e->v[e->n].pos = pos;
    e->v[e->n].type = type;
    e->v[e->n].vowel = (type == FX_EV_PHONE) ? fx_is_vowel(utf8) : 0;
    e->n++;
}

void fx_events_clear(fx_events *e) {
    free(e->v);
    e->v = NULL;
    e->n = e->cap = 0;
}

/* events._matches: 0 = no, 1 = syllable source, 2 = word source */
static int ev_matches(int match, const fx_event *ev) {
    if (ev->type == FX_EV_SYLLABLE || (ev->type == FX_EV_PHONE && ev->vowel))
        return (match == MATCH_SYLLABLE || match == MATCH_AUTO) ? 1 : 0;
    if (ev->type == FX_EV_WORD && (match == MATCH_WORD || match == MATCH_AUTO)) return 2;
    return 0;
}

void fx_sched_init(fx_sched *s, const fx_events *ev, int match, double interval, double jitter, u64 seed,
                   u64 stream, double min_gap, double clock_start) {
    memset(s, 0, sizeof *s);
    s->ev = ev;
    s->match = match;
    s->interval = interval;
    s->jitter = jitter;
    s->seed = seed;
    s->stream = stream;
    s->min_gap = min_gap;
    s->next_clock = interval > 0.0 ? clock_start : INFINITY;
    s->last_time = -INFINITY;
    s->last_index = -1;
}

/* events.TriggerCursor.advance */
int fx_sched_advance(fx_sched *s, double t, double *time, i64 *index) {
    for (;;) {
        const fx_event *ev = NULL;
        while (s->ev && s->ev_i < s->ev->n) {
            const fx_event *cand = &s->ev->v[s->ev_i];
            int kind = ev_matches(s->match, cand);
            if (kind == 0 || (kind == 2 && s->seen_syl)) { s->ev_i++; continue; }
            ev = cand;
            break;
        }
        double clock = !s->seen_any ? s->next_clock : INFINITY;
        if (ev && (double)ev->pos <= t && (double)ev->pos <= clock) {
            s->ev_i++;
            s->seen_any = 1;
            if (ev_matches(s->match, ev) == 1 && s->match == MATCH_AUTO) s->seen_syl = 1;
            if (s->count == 0 || (double)ev->pos - s->last_time >= s->min_gap) {
                s->last_time = (double)ev->pos;
                s->last_index = s->count++;
            }
        } else if (clock <= t) {
            s->last_time = clock;
            s->last_index = s->count++;
            double u = fx_uniform(s->seed, s->stream, (u64)s->clock_k);
            s->clock_k++;
            s->next_clock = clock + s->interval * (1.0 + s->jitter * (2.0 * u - 1.0));
        } else {
            break;
        }
    }
    if (s->last_index < 0) return 0;
    if (time) *time = s->last_time;
    if (index) *index = s->last_index;
    return 1;
}
