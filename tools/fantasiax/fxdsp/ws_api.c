/* ws_api.c - the Wave Synth's public calls (wsdsp.h): the engine settings, the resampler and the voice. */
#include "ws_internal.h"

/* ============================================================================ the settings */
static const char *const MODES[] = { "filters", "oscillators", "vocoder", NULL };
static const char *const SOURCES[] = { "glottal", "impulse", "saw", "square", "pulse", "triangle", "sine", "none",
                                       NULL };
static const char *const NOISES[] = { "white", "lfsr", "lfsr_short", NULL };
static const char *const WAVES[] = { "square", "pulse", "triangle", "sine", NULL };
static const char *const TARGETS[] = { "pitch", "volume", "formants", "filter", "duty", NULL };
static const char *const SHAPES[] = { "sine", "triangle", "square", "saw", "random", "smooth", NULL };
static const char *const FMODES[] = { "lowpass", "highpass", "bandpass", "notch", NULL };

static int bad(const char *fmt, const char *what) {
    char msg[200];
    snprintf(msg, sizeof msg, fmt, what);
    fx_set_error("Wave Synth settings: %s", msg);
    return 0;
}

/* voice.get(key): NULL when missing (a JSON null counts as missing) */
static const fx_json *jget(const fx_json *o, const char *k) {
    const fx_json *j = fx_json_get(o, k);
    return j && j->type != FJ_NULL ? j : NULL;
}

/* Python's truth value */
static int truthy(const fx_json *j) {
    if (!j) return 0;
    if (j->type == FJ_BOOL || j->type == FJ_NUM) return j->num != 0.0;
    if (j->type == FJ_STR) return j->str && j->str[0];
    return j->n > 0;
}

static int jnum(const fx_json *o, const char *k, double def, double *out) {
    const fx_json *j = jget(o, k);
    if (!j) {
        *out = def;
        return 1;
    }
    if (j->type != FJ_NUM && j->type != FJ_BOOL) return bad("'%s' must be a number", k);
    *out = j->num;
    return 1;
}

static int jint(const fx_json *o, const char *k, int def, int *out) {
    double d;
    if (!jnum(o, k, def, &d)) return 0;
    if (!(d > -1e9 && d < 1e9)) return bad("'%s' is out of range", k);
    *out = (int)d;                                 /* int(): towards zero */
    return 1;
}

/* a name from a list; unknown: *out = def_unknown when it is >= 0, else an error */
static int jname(const fx_json *o, const char *k, const char *const *names, int def, int def_unknown, int *out) {
    const fx_json *j = jget(o, k);
    int i;
    if (!j) {
        *out = def;
        return 1;
    }
    if (j->type != FJ_STR) return bad("'%s' must be a name", k);
    for (i = 0; names[i]; i++)
        if (!strcmp(names[i], j->str)) {
            *out = i;
            return 1;
        }
    if (def_unknown >= 0) {
        *out = def_unknown;
        return 1;
    }
    return bad("'%s' is not a name the Wave Synth knows", k);
}

/* a list of numbers: at most max (fewer than min is an error); *count gets the count */
static int jlist(const fx_json *o, const char *k, const double *def, int ndef, int min, int max, double *out,
                 int *count) {
    const fx_json *j = jget(o, k);
    int i;
    if (!j) {
        for (i = 0; i < ndef; i++) out[i] = def[i];
        if (count) *count = ndef;
        return 1;
    }
    if (j->type != FJ_ARR) return bad("'%s' must be a list of numbers", k);
    if (j->n < min || j->n > max) return bad("'%s' has the wrong number of values", k);
    for (i = 0; i < j->n; i++) {
        if (j->items[i].type != FJ_NUM && j->items[i].type != FJ_BOOL) return bad("'%s' must be a list of numbers", k);
        out[i] = j->items[i].num;
    }
    for (; i < ndef; i++) out[i] = def[i];         /* bandwidths: the defaults for formants it does not give */
    if (count) *count = j->n;
    return 1;
}

static int parse_lfo(const fx_json *d, ws_lfo *l) {
    double depth;
    memset(l, 0, sizeof *l);
    l->target = WS_LFO_OTHER;
    if (!truthy(d)) return 1;
    if (d->type != FJ_OBJ) return bad("'%s' must be an object", "lfo");
    if (!jnum(d, "depth", 0.0, &depth)) return 0;
    if (depth == 0.0) return 1;                    /* not d.get('depth'): off */
    if (!jname(d, "target", TARGETS, WS_LFO_PITCH, WS_LFO_OTHER, &l->target)) return 0;
    if (!jname(d, "shape", SHAPES, WS_SH_SINE, -1, &l->shape)) return 0;
    if (!jnum(d, "rate", 2.0, &l->rate) || !jnum(d, "phase", 0.0, &l->phase)) return 0;
    l->depth = depth;
    l->on = 1;
    return 1;
}

/* a tool given as an object ('arpeggio', 'tremolo', ...): NULL when it is off (missing, null or empty) */
static int tool(const fx_json *o, const char *k, const fx_json **out) {
    const fx_json *j = jget(o, k);
    *out = NULL;
    if (!truthy(j)) return 1;
    if (j->type != FJ_OBJ) return bad("'%s' must be an object", k);
    *out = j;
    return 1;
}

static int parse(const fx_json *root, ws_settings *s) {
    static const double AMPS[3] = { 1.0, 0.6, 0.35 }, DECAY[3] = { 90.0, 140.0, 220.0 },
                        BWS[5] = { 70, 100, 160, 250, 200 }, CHORD[3] = { 0, 7, 12 }, ARP[3] = { 0, 4, 7 },
                        ENV[2] = { 4.0, 8.0 };
    const fx_json *o = root, *j, *t;
    double env[2];
    int k;
    memset(s, 0, sizeof *s);
    if (!o || o->type != FJ_OBJ) return bad("%s", "the settings must be a JSON object");
    j = jget(o, "settings");                       /* {"settings": {...}} */
    if (j && j->type == FJ_OBJ) o = j;
    if (!jname(o, "mode", MODES, WS_FILTERS, WS_FILTERS, &s->mode)) return 0;
    if (!jint(o, "rate", 22050, &s->rate) || !jint(o, "bits", 16, &s->bits)) return 0;
    if (s->rate < 1000 || s->rate > 192000) return bad("%s", "'rate' must be 1000 to 192000 Hz");
    if (s->bits < 2) return bad("%s", "'bits' must be 2 or more");
    if (!jnum(o, "pitch", 100.0, &s->pitch) || !jnum(o, "intonation", 1.0, &s->intonation) ||
        !jnum(o, "formant_scale", 1.0, &s->formant_scale) || !jnum(o, "speed", 1.0, &s->speed) ||
        !jnum(o, "breath", 0.0, &s->breath) || !jnum(o, "hiss", 1.0, &s->hiss) ||
        !jnum(o, "duty", 0.5, &s->duty) || !jnum(o, "frame_hz", 60.0, &s->frame_hz) ||
        !jnum(o, "voicing", 1.0, &s->voicing) || !jnum(o, "voice_gain", 1.0, &s->voice_gain))
        return 0;
    if (!(s->pitch > 0)) return bad("%s", "'pitch' must be above 0");
    if (!(s->speed >= 0.01 && s->speed <= 100)) return bad("%s", "'speed' must be 0.01 to 100");
    if (!jint(o, "formants", 5, &s->formants)) return 0;
    if (s->formants < 0 || s->formants > 5) return bad("%s", "'formants' must be 0 to 5");
    if (!jname(o, "source", SOURCES, WS_SRC_GLOTTAL, -1, &s->source) ||
        !jname(o, "noise", NOISES, WS_NZ_WHITE, -1, &s->noise) ||
        !jname(o, "wave", WAVES, WS_WAVE_SQUARE, WS_WAVE_SINE, &s->wave))   /* osc(): anything else is a sine */
        return 0;
    if (!jlist(o, "formant_amps", AMPS, 3, 3, 3, s->formant_amps, NULL) ||
        !jlist(o, "decay_bw", DECAY, 3, 3, 3, s->decay_bw, NULL) ||
        !jlist(o, "bandwidths", BWS, 5, s->formants, 5, s->bandwidths, NULL) ||
        !jlist(o, "chord", CHORD, 3, 1, WS_MAX_NOTES, s->chord, &s->nchord) ||
        !jlist(o, "env_ms", ENV, 2, 2, 2, env, NULL))
        return 0;
    s->env_hi = env[0];
    s->env_lo = env[1];
    if (!(env[0] > 0 && env[1] > 0)) return bad("%s", "'env_ms' must be above 0");
    s->short_noise = truthy(jget(o, "short_noise"));
    if (!jint(o, "bands", 20, &s->bands) || !jint(o, "passes", 2, &s->passes)) return 0;
    if (s->bands < 0 || s->bands > 512) return bad("%s", "'bands' must be 0 to 512");
    if (s->passes > 16) return bad("%s", "'passes' must be 16 or fewer");
    if (!jnum(o, "carrier_noise", 0.08, &s->carrier_noise) || !jnum(o, "noise_level", 0.3, &s->noise_level) ||
        !jnum(o, "preemph", 0.5, &s->preemph) || !jnum(o, "band_lo", 120.0, &s->band_lo) ||
        !jnum(o, "band_hi", 7200.0, &s->band_hi) || !jnum(o, "q", 8.0, &s->q) ||
        !jnum(o, "pass_hiss", 0.15, &s->pass_hiss))
        return 0;
    if (!(s->band_lo > 0 && s->band_hi > 0 && s->q > 0)) return bad("%s", "'band_lo', 'band_hi' and 'q' must be above 0");
    /* the tools: off when missing, 0, null or empty (Python's truth value) */
    if (!jnum(o, "jitter", 0.0, &s->jitter) || !jnum(o, "glide_time", 0.0, &s->glide_time) ||
        !jnum(o, "vibrato", 0.0, &s->vibrato) || !jnum(o, "vibrato_rate", 5.5, &s->vibrato_rate) ||
        !jnum(o, "shaky", 0.0, &s->shaky) || !jnum(o, "creak", 0.0, &s->creak) ||
        !jnum(o, "growl", 0.0, &s->growl) || !jnum(o, "ring", 0.0, &s->ring) ||
        !jnum(o, "ring_depth", 0.6, &s->ring_depth) || !jnum(o, "comb", 0.0, &s->comb) ||
        !jnum(o, "comb_fb", 0.55, &s->comb_fb))
        return 0;
    if (s->glide_time < 0) return bad("%s", "'glide_time' must not be below 0");
    j = jget(o, "semitones");
    s->semitones = j ? truthy(j) : -1;
    j = jget(o, "vibrato_delay");
    s->has_vibrato_delay = j != NULL;
    if (j && !jnum(o, "vibrato_delay", 0.0, &s->vibrato_delay)) return 0;
    if (!tool(o, "arpeggio", &t)) return 0;
    if (t) {
        s->arp_on = 1;
        if (!jlist(t, "notes", ARP, 3, 1, WS_MAX_NOTES, s->arp_notes, &s->narp) || !jnum(t, "rate", 50.0, &s->arp_rate))
            return 0;
    }
    if (!tool(o, "tremolo", &t)) return 0;
    if (t) {
        s->trem_on = 1;
        if (!jnum(t, "depth", 0.5, &s->trem_depth) || !jnum(t, "rate", 6.0, &s->trem_rate)) return 0;
    }
    if (!parse_lfo(jget(o, "lfo"), &s->lfo[0]) || !parse_lfo(jget(o, "lfo2"), &s->lfo[1])) return 0;
    if (!tool(o, "filter", &t)) return 0;
    if (t) {
        s->filt_on = 1;
        if (!jnum(t, "cutoff", 1500.0, &s->cutoff) || !jnum(t, "resonance", 1.0, &s->resonance) ||
            !jname(t, "mode", FMODES, WS_FLT_LOWPASS, -1, &s->filt_mode))
            return 0;
    }
    if (!tool(o, "chorus", &t)) return 0;
    if (t) {
        s->chorus_on = 1;
        if (!jnum(t, "mix", 0.5, &s->chorus_mix) || !jnum(t, "depth", 0.003, &s->chorus_depth)) return 0;
    }
    if (!tool(o, "flanger", &t)) return 0;
    if (t) {
        s->flanger_on = 1;
        if (!jnum(t, "rate", 0.3, &s->fl_rate) || !jnum(t, "feedback", 0.6, &s->fl_fb) || !jnum(t, "mix", 0.6, &s->fl_mix))
            return 0;
    }
    if (!tool(o, "echo", &t)) return 0;
    if (t) {
        s->echo_on = 1;
        if (!jnum(t, "delay", 0.18, &s->echo_delay) || !jnum(t, "feedback", 0.35, &s->echo_fb) ||
            !jnum(t, "mix", 0.35, &s->echo_mix))
            return 0;
    }
    if (!tool(o, "glitch", &t)) return 0;
    if (t) {
        s->glitch_on = 1;
        if (!jnum(t, "amount", 0.5, &s->glitch_amount)) return 0;
    }
    for (k = 0; k < 2; k++)
        if (s->lfo[k].on && s->lfo[k].target == WS_LFO_OTHER) s->lfo[k].on = 0;   /* aimed at nothing it moves */
    return 1;
}

int ws_parse_settings(const char *json, ws_settings *s) {
    fx_json root;
    char err[160];
    int ok;
    if (!json) return bad("%s", "no settings");
    if (!fx_json_parse(json, &root, err, sizeof err)) {
        fx_json_free(&root);
        fx_set_error("Wave Synth settings: %s", err);
        return 0;
    }
    ok = parse(&root, s);
    fx_json_free(&root);
    return ok;
}

/* ============================================================================ voiceforge.wavio.resample */
/* np.i0: Cephes' Chebyshev coefficients (numpy.lib._function_base_impl._i0A, _i0B) */
static const double I0A[30] = {
    -4.4153416464793395e-18, 3.3307945188222384e-17, -2.431279846547955e-16, 1.715391285555133e-15,
    -1.1685332877993451e-14, 7.676185498604936e-14, -4.856446783111929e-13, 2.95505266312964e-12,
    -1.726826291441556e-11, 9.675809035373237e-11, -5.189795601635263e-10, 2.6598237246823866e-09,
    -1.300025009986248e-08, 6.046995022541919e-08, -2.670793853940612e-07, 1.1173875391201037e-06,
    -4.4167383584587505e-06, 1.6448448070728896e-05, -5.754195010082104e-05, 0.00018850288509584165,
    -0.0005763755745385824, 0.0016394756169413357, -0.004324309995050576, 0.010546460394594998,
    -0.02373741480589947, 0.04930528423967071, -0.09490109704804764, 0.17162090152220877, -0.3046826723431984,
    0.6767952744094761 };
static const double I0B[25] = {
    -7.233180487874754e-18, -4.830504485944182e-18, 4.46562142029676e-17, 3.461222867697461e-17,
    -2.8276239805165836e-16, -3.425485619677219e-16, 1.7725601330565263e-15, 3.8116806693526224e-15,
    -9.554846698828307e-15, -4.150569347287222e-14, 1.54008621752141e-14, 3.8527783827421426e-13,
    7.180124451383666e-13, -1.7941785315068062e-12, -1.3215811840447713e-11, -3.1499165279632416e-11,
    1.1889147107846439e-11, 4.94060238822497e-10, 3.3962320257083865e-09, 2.266668990498178e-08,
    2.0489185894690638e-07, 2.8913705208347567e-06, 6.889758346916825e-05, 0.0033691164782556943,
    0.8044904110141088 };

static double chbevl(double x, const double *v, int n) {
    double b0 = v[0], b1 = 0.0, b2 = 0.0;
    int i;
    for (i = 1; i < n; i++) {
        b2 = b1;
        b1 = b0;
        b0 = x * b1 - b2 + v[i];
    }
    return 0.5 * (b0 - b2);
}

static double np_i0(double x) {
    x = fabs(x);
    if (x <= 8.0) return exp(x) * chbevl(x / 2.0 - 2, I0A, 30);
    return exp(x) * chbevl(32.0 / x - 2.0, I0B, 25) / sqrt(x);
}

static double np_sinc(double x) {
    double y = WS_PI * x;
    if (y == 0.0) y = 2.220446049250313e-16;       /* np.finfo(float).eps */
    return sin(y) / y;
}

/* wavio._kernel for one output position: the weights of input samples base + k, k = -kmax+1 .. kmax */
static void kernel_row(double frac, i64 kmax, double scale, double half, double beta, double i0b, double *h) {
    i64 j, L = 2 * kmax;
    double s;
    for (j = 0; j < L; j++) {
        double d = (double)(-kmax + 1 + j) - frac, u = d / half, w = 0.0;
        if (fabs(u) < 1.0) w = np_i0(beta * sqrt(1.0 - u * u)) / i0b;
        h[j] = scale * np_sinc(scale * d) * w;
    }
    s = ws_psum(h, L);                             /* h.sum(axis=1) */
    for (j = 0; j < L; j++) h[j] = h[j] / s;
}

/* np.einsum('ij,ij->i') of one row: numpy's SSE loop (two lanes, four steps of a block of eight, no FMA) */
static double sse_dot(const double *a, const double *b, i64 n) {
    double acc[2] = { 0.0, 0.0 };
    i64 i = 0;
    int l;
    for (; n - i >= 8; i += 8)
        for (l = 0; l < 2; l++) {
            double ab3 = a[i + 6 + l] * b[i + 6 + l] + acc[l];
            double ab2 = a[i + 4 + l] * b[i + 4 + l] + ab3;
            double ab1 = a[i + 2 + l] * b[i + 2 + l] + ab2;
            acc[l] = a[i + l] * b[i + l] + ab1;
        }
    for (; i < n; i += 2)
        for (l = 0; l < 2; l++) {
            double av = i + l < n ? a[i + l] : 0.0, bv = i + l < n ? b[i + l] : 0.0;
            acc[l] = av * bv + acc[l];
        }
    return acc[0] + acc[1];
}

static i64 gcd64(i64 a, i64 b) {
    while (b) {
        i64 t = a % b;
        a = b;
        b = t;
    }
    return a;
}

int16_t *ws_resample(ws_arena *m, const int16_t *x, i64 n, int rate_in, int rate_out, i64 *n_out) {
    const double zero_crossings = 32, rolloff = 0.945, beta = 8.6;
    i64 g, up, down, no, kmax, L, i, j, row = -1;
    double r, scale, half, i0b, *table = NULL, *h, *buf;
    int16_t *out;
    if (rate_in == rate_out || n == 0) {
        out = (int16_t *)ws_alloc(m, (size_t)(n ? n : 1), sizeof(int16_t));
        if (n) memcpy(out, x, (size_t)n * sizeof(int16_t));
        *n_out = n;
        return out;
    }
    g = gcd64(rate_in, rate_out);
    up = rate_out / g;
    down = rate_in / g;
    no = (n * up + down - 1) / down;
    r = (double)up / (double)down;
    scale = (r < 1.0 ? r : 1.0) * rolloff;         /* min(1.0, up / down) * rolloff */
    half = zero_crossings / scale;
    kmax = (i64)ceil(half);
    L = 2 * kmax;
    i0b = np_i0(beta);
    if (up <= 2048) {                              /* one kernel row per polyphase branch */
        table = (double *)ws_alloc(m, (size_t)(up * L), sizeof(double));
        for (i = 0; i < up; i++) kernel_row((double)i / (double)up, kmax, scale, half, beta, i0b, table + i * L);
    }
    h = ws_arr(m, L);
    buf = ws_arr(m, L);
    out = (int16_t *)ws_alloc(m, (size_t)(no ? no : 1), sizeof(int16_t));
    for (i = 0; i < no; i++) {
        i64 num = i * down, base = num / up, phase = num % up;
        double v;
        const double *w;
        if (table) {
            w = table + phase * L;
        } else {
            if (phase != row) kernel_row((double)phase / (double)up, kmax, scale, half, beta, i0b, h);
            row = phase;
            w = h;
        }
        for (j = 0; j < L; j++) {                  /* xp[base + 1 + j]: x[base + 1 + j - kmax], zeros outside */
            i64 q = base + 1 + j - kmax;
            buf[j] = q >= 0 && q < n ? (double)x[q] : 0.0;
        }
        v = ws_rint(sse_dot(buf, w, L));
        if (v > 32767) v = 32767;
        if (v < -32768) v = -32768;
        out[i] = (int16_t)v;
    }
    ws_release(m, buf);
    ws_release(m, h);
    if (table) ws_release(m, table);
    *n_out = no;
    return out;
}

/* ============================================================================ the voice */
struct ws_voice {
    ws_settings s;
    unsigned seed;
    int16_t *out;                  /* the last render, at out_rate */
    i64 n_out;
    int line_rate, out_rate;
};

#define WS_MAX_SECONDS 1200.0      /* a line longer than 20 minutes is refused */

ws_voice *ws_create(const char *settings_json, unsigned seed) {
    ws_voice *v;
    fx_set_error("%s", "");
    v = (ws_voice *)calloc(1, sizeof *v);
    if (!v) {
        fx_set_error("out of memory");
        return NULL;
    }
    if (!ws_parse_settings(settings_json, &v->s)) {
        free(v);
        return NULL;
    }
    v->seed = seed;
    return v;
}

void ws_destroy(ws_voice *v) {
    if (!v) return;
    free(v->out);
    free(v);
}

int ws_voice_rate(const ws_voice *v) { return v ? v->s.rate : 0; }

double ws_voice_speed(const ws_voice *v) { return v ? v->s.speed : 0.0; }

double ws_voice_pitch(const ws_voice *v) { return v ? v->s.pitch : 0.0; }

int ws_set_pitch(ws_voice *v, double hz) {
    fx_set_error("%s", "");
    if (!v) {
        fx_set_error("no voice");
        return -1;
    }
    if (!(hz > 0) || hz > 1e6) {
        fx_set_error("'pitch' must be above 0");
        return -1;
    }
    v->s.pitch = hz;
    return 0;
}

static ws_arena *arena_new(void) {
    ws_arena *m = (ws_arena *)calloc(1, sizeof *m);
    if (!m) fx_set_error("out of memory");
    return m;
}

static void arena_done(ws_arena *m) {
    ws_arena_free(m);
    free(m);
}

/* the render of a line, resampled to out_rate and kept in the voice (the arena's setjmp is the caller's) */
static i64 speak(ws_voice *v, ws_arena *m, const ws_line *L, int out_rate) {
    i64 n;
    int16_t *pcm = ws_render_pcm(m, L, &v->s, v->seed, &n), *keep;
    if (out_rate != v->s.rate) pcm = ws_resample(m, pcm, n, v->s.rate, out_rate, &n);
    keep = (int16_t *)malloc((size_t)(n ? n : 1) * sizeof(int16_t));
    if (!keep) longjmp(m->jb, 1);
    if (n) memcpy(keep, pcm, (size_t)n * sizeof(int16_t));
    free(v->out);
    v->out = keep;
    v->n_out = n;
    v->line_rate = L->rate;
    v->out_rate = out_rate;
    return n;
}

static int check_rates(const ws_voice *v, int line_rate, int out_rate) {
    if (!v) {
        fx_set_error("no voice");
        return 0;
    }
    if (line_rate < 1000 || line_rate > 192000 || out_rate < 1000 || out_rate > 192000) {
        fx_set_error("bad sample rates (%d, %d)", line_rate, out_rate);
        return 0;
    }
    return 1;
}

long long ws_render_line(ws_voice *v, int line_rate, int nphones, const char *const *names, const long long *starts,
                         const long long *ends, const double *amps, int nf0, const double *f0_times,
                         const double *f0_hz, int out_rate) {
    ws_arena *m;
    ws_line L;
    i64 r, last = 0;
    int i;
    fx_set_error("%s", "");
    if (!check_rates(v, line_rate, out_rate)) return -1;
    if (nphones < 0 || nf0 < 0 || (nphones > 0 && (!names || !starts || !ends)) || (nf0 > 0 && (!f0_times || !f0_hz))) {
        fx_set_error("bad line");
        return -1;
    }
    for (i = 0; i < nphones; i++) {
        if (starts[i] < 0 || ends[i] < starts[i]) {
            fx_set_error("bad line: phone %d runs from %lld to %lld", i, starts[i], ends[i]);
            return -1;
        }
        if (ends[i] > last) last = ends[i];
    }
    if (nphones > 0 && ends[nphones - 1] < last) {
        fx_set_error("bad line: the last phone must end last");
        return -1;
    }
    if ((double)last / line_rate > WS_MAX_SECONDS) {
        fx_set_error("the line is too long");
        return -1;
    }
    if (!(m = arena_new())) return -1;
    if (setjmp(m->jb)) {
        arena_done(m);
        fx_set_error("out of memory");
        return -1;
    }
    memset(&L, 0, sizeof L);
    L.rate = line_rate;
    L.nph = nphones;
    L.names = (char (*)[WS_MAX_PHONE_NAME + 1])ws_alloc(m, (size_t)(nphones ? nphones : 1), WS_MAX_PHONE_NAME + 1);
    L.start = (i64 *)ws_alloc(m, (size_t)(nphones ? nphones : 1), sizeof(i64));
    L.end = (i64 *)ws_alloc(m, (size_t)(nphones ? nphones : 1), sizeof(i64));
    L.amp = ws_arr(m, nphones);
    for (i = 0; i < nphones; i++) {
        if (names[i]) {
            strncpy(L.names[i], names[i], WS_MAX_PHONE_NAME);
            L.names[i][WS_MAX_PHONE_NAME] = 0;
        }
        L.start[i] = starts[i];
        L.end[i] = ends[i];
        L.amp[i] = amps ? amps[i] : 0.0;
    }
    L.nf0 = nf0;
    L.f0_t = ws_dup(m, f0_times, nf0);
    L.f0_hz = ws_dup(m, f0_hz, nf0);
    r = speak(v, m, &L, out_rate);
    arena_done(m);
    return r;
}

long long ws_render_segments(ws_voice *v, const void *records, const int *nout, int count, int line_rate,
                             int out_rate) {
    ws_arena *m;
    ws_line L;
    i64 r, total = 0;
    int i;
    fx_set_error("%s", "");
    if (!check_rates(v, line_rate, out_rate)) return -1;
    if (count < 0 || (count > 0 && (!records || !nout))) {
        fx_set_error("bad segments");
        return -1;
    }
    for (i = 0; i < count; i++) {
        if (nout[i] < 0) {
            fx_set_error("bad segments: segment %d has %d samples", i, nout[i]);
            return -1;
        }
        total += nout[i];
    }
    if ((double)total / line_rate > WS_MAX_SECONDS) {
        fx_set_error("the utterance is too long");
        return -1;
    }
    if (!(m = arena_new())) return -1;
    if (setjmp(m->jb)) {
        arena_done(m);
        fx_set_error("out of memory");
        return -1;
    }
    if (!ws_line_from_segments(m, (const unsigned char *)records, nout, count, line_rate, &L)) {
        arena_done(m);
        return -1;
    }
    r = speak(v, m, &L, out_rate);
    arena_done(m);
    return r;
}

long long ws_read(const ws_voice *v, long long from, int16_t *out, long long max) {
    i64 k;
    if (!v || !v->out || !out || from < 0 || from >= v->n_out || max <= 0) return 0;
    k = v->n_out - from < max ? v->n_out - from : max;
    memcpy(out, v->out + from, (size_t)k * sizeof(int16_t));
    return k;
}

long long ws_map_pos(const ws_voice *v, long long pos) {
    double p;
    if (!v || !v->out || v->line_rate <= 0) return 0;
    p = ws_rint((double)pos * ((double)v->out_rate / (double)v->line_rate / v->s.speed));
    if (p < 0) p = 0;
    if (p > (double)v->n_out) p = (double)v->n_out;
    return (long long)p;
}
