/* fx_chain.c - effect chain: JSON -> stages (voiceforge/fx/compiler.py: _expand, compile_chain),
 * streaming process / flush / events, whole-utterance runs (voiceforge.fx.apply_ex) (fxdsp.h). */
#include <ctype.h>
#include "fx_emo.h"

#define MAX_STAGES 64
#define MAX_UTT 16

/* an emotion style in the chain (a whole-utterance stage) */
typedef struct { int eff, effect, style; double intensity; } fx_utt;

struct fx_chain {
    int sr;
    unsigned seed;
    char *json;
    fx_stage *st[MAX_STAGES];
    int nst;
    int latency;
    fx_events ev;
    fx_ctx cx;
    fx_buf a, b;
    double *fifo;
    int fcap, fhead, fcount;
    int faults;
    /* whole-utterance mode */
    fx_utt utt[MAX_UTT];
    int nutt;
    char *evtext;              /* the FX_EV_TEXT events, joined with ' ' (NULL: none) */
    char *text;                /* fx_chain_set_text */
    int text_set;
    emo_kit *kit;
    int16_t *uout;             /* the last utterance's output */
    i64 un;
    emo_posmap umap;           /* ... and its position map */
};

/* ============================================================================ parameters */
typedef struct {
    const fx_effect_spec *spec;
    double v[16];
    const fx_json *obj;
} fx_entry;

static int streq_ci(const char *a, const char *b) {
    for (; *a && *b; a++, b++)
        if (tolower((unsigned char)*a) != tolower((unsigned char)*b)) return 0;
    return *a == *b;
}

/* spec.note_number for strings such as "A3", "c#4", "Bb2" (C4 = 60) */
static int note_number(const char *s, double *out) {
    char *end = NULL;
    double v = strtod(s, &end);
    if (end && end != s && *end == 0) { *out = v; return 1; }
    while (*s == ' ') s++;
    static const int pcs[7] = {9, 11, 0, 2, 4, 5, 7};   /* A..G */
    char L = (char)toupper((unsigned char)*s);
    if (L < 'A' || L > 'G') return 0;
    int pc = pcs[L - 'A'];
    s++;
    while (*s == '#' || *s == 'b') { pc += *s == '#' ? 1 : -1; s++; }
    int octave = 4;
    if (*s) octave = atoi(s);
    *out = 12.0 * (octave + 1) + pc;
    return 1;
}

static const fx_json *entry_value(const fx_json *e, const char *key) {
    const fx_json *v = fx_json_get(e, key);
    if (v) return v;
    const fx_json *p = fx_json_get(e, "params");
    return p && p->type == FJ_OBJ ? fx_json_get(p, key) : NULL;
}

/* spec.validate_effect, clamping instead of rejecting: a value of the wrong JSON type (true/false
 * for a number, text for a number, a number for a melody) is ignored and the default is used, where
 * the Python validation reports it. */
static void entry_params(fx_entry *en) {
    const fx_effect_spec *sp = en->spec;
    for (int i = 0; i < sp->nparams && i < 16; i++) {
        const fx_param_spec *p = &sp->params[i];
        double x = p->def;
        const fx_json *v = entry_value(en->obj, p->key);
        if (p->is_name) { en->v[i] = 0.0; continue; }
        if (v) {
            if (v->type == FJ_NUM) {
                x = v->num;
                if (p->nchoices > 0) x = (double)(int)x;
            } else if (v->type == FJ_BOOL) {
                if (p->kind == 1) x = v->num;                 /* true/false only for on/off parameters */
            } else if (v->type == FJ_STR && p->nchoices > 0) {
                for (int c = 0; c < p->nchoices; c++)
                    if (streq_ci(v->str, p->choices[c])) { x = c; break; }
            } else if (v->type == FJ_STR && p->kind == 2) {
                double y;
                if (note_number(v->str, &y)) x = y;
            }
        }
        if (!(x == x)) x = p->def;
        if (x < p->emin) x = p->emin;
        if (x > p->emax) x = p->emax;
        if (p->is_int) x = floor(x + 0.5);
        en->v[i] = x;
    }
}

/* spec.validate_effect's legacy rule: a 1.0.0 entry of an emotion effect (no "style" but one of its
 * old parameters, as every saved 1.0.0 chain has) keeps the classic style and the old intensity. */
static void legacy_style(fx_entry *en) {
    const fx_effect_spec *sp = en->spec;
    for (int r = 0; fx_legacy_style[r][0]; r++) {
        if (strcmp(fx_legacy_style[r][0], sp->name)) continue;
        if (entry_value(en->obj, "style")) return;
        int old = 0;
        for (int k = 1; k < 6 && fx_legacy_style[r][k]; k++)
            if (entry_value(en->obj, fx_legacy_style[r][k])) old = 1;
        if (!old) return;
        for (int i = 0; i < sp->nparams && i < 16; i++) {
            const fx_param_spec *p = &sp->params[i];
            if (!strcmp(p->key, "style")) {
                for (int c = 0; c < p->nchoices; c++)
                    if (!strcmp(p->choices[c], "classic")) en->v[i] = c;
            } else if (!strcmp(p->key, "intensity") && strcmp(sp->name, "deranged") && !entry_value(en->obj, "intensity")) {
                en->v[i] = FX_LEGACY_INTENSITY;
            }
        }
        return;
    }
}

/* 1 when the entry has no "style" parameter or its style is "classic" (the 1.0.0 streaming effect) */
static int style_is_classic(const fx_entry *en) {
    for (int i = 0; i < en->spec->nparams; i++) {
        const fx_param_spec *p = &en->spec->params[i];
        if (!strcmp(p->key, "style") && p->nchoices > 0) return !strcmp(p->choices[(int)en->v[i]], "classic");
    }
    return 1;
}

static double P(const fx_entry *en, const char *key) {
    for (int i = 0; i < en->spec->nparams; i++)
        if (!strcmp(en->spec->params[i].key, key)) return en->v[i];
    fx_set_error("internal: %s has no parameter %s", en->spec->name, key);
    return 0.0;
}

static const fx_effect_spec *find_effect(const char *name) {
    char k[64];
    size_t n = strlen(name);
    if (n >= sizeof k) return NULL;
    size_t a = 0, b = n;
    while (a < b && isspace((unsigned char)name[a])) a++;
    while (b > a && isspace((unsigned char)name[b - 1])) b--;
    size_t m = 0;
    for (size_t i = a; i < b; i++) {
        char c = (char)tolower((unsigned char)name[i]);
        k[m++] = (c == '-' || c == ' ') ? '_' : c;
    }
    k[m] = 0;
    for (int i = 0; fx_aliases[i][0]; i++)
        if (!strcmp(k, fx_aliases[i][0])) { strcpy(k, fx_aliases[i][1]); break; }
    for (int i = 0; i < FX_N_EFFECTS; i++)
        if (!strcmp(k, fx_effects[i].name)) return &fx_effects[i];
    return NULL;
}

/* ============================================================================ compile */
typedef struct {
    int is_psola;
    int utt;                   /* an emotion style: no stage here, nothing merges across it */
    fx_psolaspec ps;
    fx_stage *stage;
    double *notes;             /* owned sing notes for this item */
} fx_item;

typedef struct {
    fx_item it[MAX_STAGES * 2];
    int n;
    const fx_ctx *cx;
    int full;
    fx_utt utt[MAX_UTT];
    int nutt;
} fx_items;

/* the index of the entry's "style" choice (0 without one) */
static int style_index(const fx_entry *en) {
    for (int i = 0; i < en->spec->nparams; i++)
        if (!strcmp(en->spec->params[i].key, "style")) return (int)en->v[i];
    return 0;
}

static fx_item *new_item(fx_items *L) {
    if (L->n >= MAX_STAGES * 2) { L->full = 1; return &L->it[MAX_STAGES * 2 - 1]; }
    fx_item *it = &L->it[L->n++];
    memset(it, 0, sizeof *it);
    return it;
}

static fx_psolaspec *new_psola(fx_items *L, const char *label) {
    fx_item *it = new_item(L);
    it->is_psola = 1;
    it->ps.nvoices = 1;
    it->ps.vcents[0] = 0.0;
    it->ps.vgain[0] = 1.0;
    it->ps.phi = 1.0;
    snprintf(it->ps.label, sizeof it->ps.label, "%s", label);
    return &it->ps;
}

static fx_modspec *add_mod(fx_psolaspec *ps, int type, int eff) {
    if (ps->nmods >= 16) return &ps->mods[15];
    fx_modspec *m = &ps->mods[ps->nmods++];
    memset(m, 0, sizeof *m);
    m->type = type;
    m->eff = eff;
    return m;
}

static void add_stage(fx_items *L, fx_stage *s) {
    fx_item *it = new_item(L);
    it->stage = s;
}

static void bq(fx_bq *q, int kind, double f, double Q, double g, int sr) { fx_bq_design(q, kind, f, Q, g, sr); }

static int sort_notes_cmp_start(const double *a, const double *b) { return a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0; }

static int expand(fx_items *L, const fx_entry *e, int eff, const fx_json *obj) {
    const fx_ctx *cx = L->cx;
    int sr = cx->sr;
    const char *name = e->spec->name;
    fx_bq q[8];
    if (!strcmp(name, "pitch_shift")) {
        double cents = 100.0 * P(e, "semitones") + P(e, "cents");
        fx_psolaspec *ps = new_psola(L, "shift");
        if (cents != 0.0) add_mod(ps, MOD_SHIFT, eff)->p[0] = cents;
        ps->phi = pow(2.0, P(e, "formant") / 12.0);
    } else if (!strcmp(name, "vibrato")) {
        fx_psolaspec *ps = new_psola(L, "vibrato");
        if (P(e, "depth") != 0.0) {
            fx_modspec *m = add_mod(ps, MOD_VIBRATO, eff);
            m->p[0] = P(e, "depth");
            m->p[1] = P(e, "rate");
        }
    } else if (!strcmp(name, "autotune")) {
        int key = (int)P(e, "key"), sc = (int)P(e, "scale");
        int base = fx_scales[sc].mask, mask = 0;
        for (int b = 0; b < 12; b++) if ((base >> b) & 1) mask |= 1 << ((key + b) % 12);
        fx_modspec *m = add_mod(new_psola(L, "autotune"), MOD_AUTOTUNE, eff);
        m->p[0] = mask;
        m->p[1] = P(e, "speed");
        m->p[2] = P(e, "amount");
    } else if (!strcmp(name, "monotone")) {
        fx_modspec *m = add_mod(new_psola(L, "monotone"), MOD_MONOTONE, eff);
        m->p[0] = P(e, "note");
        m->p[1] = P(e, "fit_octave");
        m->p[2] = P(e, "amount");
    } else if (!strcmp(name, "sing")) {
        fx_psolaspec *ps = new_psola(L, "sing");
        fx_item *it = &L->it[L->n - 1];
        fx_modspec *m = add_mod(ps, MOD_SING, eff);
        const char *keys[9] = {"unit", "transpose", "fit_octave", "glide", "amount", "vib_depth", "vib_rate", "tempo", "loop"};
        for (int i = 0; i < 9; i++) m->p[i] = P(e, keys[i]);
        const fx_json *nv = entry_value(obj, "notes");
        const fx_json *bv = entry_value(obj, "bpm");
        int nn = 0;
        if (nv && nv->type == FJ_ARR) {
            it->notes = (double *)fx_calloc((size_t)(nv->n > 0 ? nv->n : 1) * 3, sizeof(double));
            for (int i = 0; i < nv->n; i++) {
                const fx_json *r = &nv->items[i];
                if (r->type != FJ_ARR || r->n < 3) continue;
                if (r->items[0].type != FJ_NUM || r->items[1].type != FJ_NUM || r->items[2].type != FJ_NUM) continue;
                double *d = it->notes + 3 * nn;
                d[0] = r->items[0].num; d[1] = r->items[1].num; d[2] = r->items[2].num;
                /* stable insertion by start time (music.notes_of sorts by start) */
                for (int j = nn; j > 0 && sort_notes_cmp_start(it->notes + 3 * j, it->notes + 3 * (j - 1)) < 0; j--) {
                    double t[3];
                    memcpy(t, it->notes + 3 * j, sizeof t);
                    memcpy(it->notes + 3 * j, it->notes + 3 * (j - 1), sizeof t);
                    memcpy(it->notes + 3 * (j - 1), t, sizeof t);
                }
                nn++;
            }
        }
        if (nn > 0) {
            m->bpm = (bv && bv->type == FJ_NUM && bv->num != 0.0) ? bv->num : FX_FALLBACK_BPM;
        } else {
            free(it->notes);
            nn = (int)(sizeof fx_fallback_notes / sizeof fx_fallback_notes[0]);
            it->notes = (double *)fx_calloc((size_t)nn * 3, sizeof(double));
            memcpy(it->notes, fx_fallback_notes, sizeof fx_fallback_notes);
            m->bpm = FX_FALLBACK_BPM;
        }
        m->notes = it->notes;
        m->nnotes = nn;
    } else if (!strcmp(name, "boing")) {
        fx_modspec *m = add_mod(new_psola(L, "boing"), MOD_BOING, eff);
        m->p[0] = P(e, "depth"); m->p[1] = P(e, "freq"); m->p[2] = P(e, "decay"); m->p[3] = P(e, "interval");
    } else if (emo_effect_id(name) >= 0 && !style_is_classic(e)) {
        /* emotion.EmotionStage: runs on the whole utterance (fx_chain_utterance) */
        if (L->nutt >= MAX_UTT) {
            fx_set_error("the effect chain has more than %d emotion styles", MAX_UTT);
            return 0;
        }
        fx_utt *u = &L->utt[L->nutt++];
        u->eff = eff;
        u->effect = emo_effect_id(name);
        u->style = style_index(e);
        u->intensity = P(e, "intensity");
        new_item(L)->utt = 1;
    } else if (!strcmp(name, "deranged")) {
        fx_modspec *m = add_mod(new_psola(L, "deranged"), MOD_DERANGED, eff);
        m->p[0] = P(e, "range"); m->p[1] = P(e, "glide"); m->p[2] = P(e, "wobble"); m->p[3] = P(e, "interval");
    } else if (!strcmp(name, "harmony")) {
        fx_psolaspec *ps = new_psola(L, "harmony");
        double lv = P(e, "level") / 100.0, dt = P(e, "detune");
        ps->vcents[1] = 100.0 * P(e, "interval2") + dt;
        ps->vgain[1] = lv;
        ps->nvoices = 2;
        if ((int)P(e, "voices") >= 2) {
            ps->vcents[2] = 100.0 * P(e, "interval3") - dt;
            ps->vgain[2] = lv;
            ps->nvoices = 3;
        }
        ps->harmony = 1;
    } else if (!strcmp(name, "hysterical")) {
        double i = P(e, "intensity") / 100.0, rate = P(e, "laugh_rate");
        fx_modspec *m = add_mod(new_psola(L, "laugh"), MOD_HYST, eff);
        m->p[0] = P(e, "intensity");
        m->p[1] = rate;
        add_stage(L, fx_stage_ampmod(AM_HYST, i, rate, eff, cx));
        bq(&q[0], BQ_HP, 700.0, 0.707, 0.0, sr);
        bq(&q[1], BQ_BP, 2000.0, 0.8, 0.0, sr);
        add_stage(L, fx_stage_noise(eff, q, 2, 0.0, 0.04 * i, 1.2 * i, 0.0, NS_HYST, i, rate, 0.0, 0.0, cx));
    } else if (!strcmp(name, "crying")) {
        double i = P(e, "intensity") / 100.0, rate = P(e, "sob_rate");
        fx_modspec *m = add_mod(new_psola(L, "sob"), MOD_CRY, eff);
        m->p[0] = P(e, "intensity");
        m->p[1] = rate;
        add_stage(L, fx_stage_ampmod(AM_CRY, i, rate, eff, cx));
        bq(&q[0], BQ_HP, 300.0, 0.707, 0.0, sr);
        bq(&q[1], BQ_BP, 1200.0, 0.7, 0.0, sr);
        add_stage(L, fx_stage_noise(eff, q, 2, 0.2 * i, 0.08 * i, 0.0, 0.0, NS_CRY, i, rate, 0.0, 0.0, cx));
    } else if (!strcmp(name, "rasp")) {
        fx_psolaspec *ps = new_psola(L, "rasp");
        ps->rasp.jitter = P(e, "jitter") / 100.0;
        ps->rasp.shimmer = P(e, "shimmer");
        ps->rasp.creak = P(e, "creak") / 100.0;
        ps->rasp.eff = eff;
        ps->rasp.on = 1;
        if (P(e, "noise") > 0.0) {
            bq(&q[0], BQ_HP, 1500.0, 0.707, 0.0, sr);
            bq(&q[1], BQ_LP, 6000.0, 0.707, 0.0, sr);
            add_stage(L, fx_stage_noise(eff, q, 2, 1.2 * P(e, "noise") / 100.0, 0.0, 0.0, 0.0, NS_NONE, 0.0, 0.0, 0.0, 0.0, cx));
        }
    } else if (!strcmp(name, "shout")) {
        double br = P(e, "brightness") / 100.0;
        fx_psolaspec *ps = new_psola(L, "lift");
        if (P(e, "lift") != 0.0) add_mod(ps, MOD_SHIFT, eff)->p[0] = 100.0 * P(e, "lift");
        bq(&q[0], BQ_HP, 120.0, 0.707, 0.0, sr);
        bq(&q[1], BQ_PEAK, 700.0, 1.0, 3.0 * br, sr);
        bq(&q[2], BQ_PEAK, 2500.0, 1.2, 7.0 * br, sr);
        bq(&q[3], BQ_HSHELF, 5000.0, 0.707, 4.0 * br, sr);
        add_stage(L, fx_stage_biquad(q, 4, 1.0));
        double R = P(e, "compression");
        add_stage(L, fx_stage_dynamics(-28.0, R, 3.0, 80.0, 0.5 * 28.0 * (1.0 - 1.0 / R), cx));
        if (P(e, "drive") > 0.0) add_stage(L, fx_stage_shape(SH_DRIVE, P(e, "drive"), 0.0, 0.0, cx));
    } else if (!strcmp(name, "tremolo")) {
        add_stage(L, fx_stage_ampmod(AM_TREMOLO, P(e, "depth") / 100.0, P(e, "rate"), eff, cx));
    } else if (!strcmp(name, "chorus")) {
        int V = (int)P(e, "voices");
        if (V < 1) V = 1;
        if (V > 8) V = 8;
        double m = P(e, "mix") / 100.0, depth = P(e, "depth"), rate = P(e, "rate"), delay = P(e, "delay");
        double base[8], wet[8];
        int nc[8];
        fx_sine comps[8];
        for (int v = 0; v < V; v++) {
            double rate_v = rate * (1.0 + 0.13 * (v - (V - 1) / 2.0));
            double ph = FX_TWO_PI * v / V;
            base[v] = delay + 0.5 * depth;
            wet[v] = sqrt(m / V);
            nc[v] = 1;
            comps[v].amp = 0.5 * depth;
            comps[v].f = rate_v;
            comps[v].ph = ph;
        }
        add_stage(L, fx_stage_moddelay(V, base, wet, nc, comps, sqrt(1.0 - m), cx));
    } else if (!strcmp(name, "bitcrush")) {
        add_stage(L, fx_stage_shape(SH_CRUSH, P(e, "bits"), P(e, "rate"), P(e, "mix") / 100.0, cx));
    } else if (!strcmp(name, "ring_mod")) {
        add_stage(L, fx_stage_shape(SH_RING, P(e, "freq"), P(e, "mix") / 100.0, P(e, "shape"), cx));
    } else if (!strcmp(name, "whisperize")) {
        add_stage(L, fx_stage_whisper(eff, P(e, "amount") / 100.0, P(e, "lowcut"), P(e, "smooth"), cx));
    } else if (!strcmp(name, "echo")) {
        add_stage(L, fx_stage_echo(P(e, "delay"), P(e, "feedback") / 100.0, 0.5 * P(e, "damping") / 100.0, P(e, "mix") / 100.0, cx));
    } else if (!strcmp(name, "reverb")) {
        add_stage(L, fx_stage_reverb(P(e, "room") / 100.0, P(e, "damping") / 100.0, P(e, "mix") / 100.0, P(e, "predelay"), cx));
    } else if (!strcmp(name, "eq")) {
        int n = 0;
        if (P(e, "low_gain") != 0.0) bq(&q[n++], BQ_LSHELF, 200.0, 0.707, P(e, "low_gain"), sr);
        if (P(e, "mid_gain") != 0.0) bq(&q[n++], BQ_PEAK, P(e, "mid_freq"), P(e, "mid_q"), P(e, "mid_gain"), sr);
        if (P(e, "high_gain") != 0.0) bq(&q[n++], BQ_HSHELF, 4000.0, 0.707, P(e, "high_gain"), sr);
        if (P(e, "lowcut") > 0.0) bq(&q[n++], BQ_HP, P(e, "lowcut"), 0.707, 0.0, sr);
        if (P(e, "highcut") > 0.0) bq(&q[n++], BQ_LP, P(e, "highcut"), 0.707, 0.0, sr);
        if (n) add_stage(L, fx_stage_biquad(q, n, 1.0));
    } else if (!strcmp(name, "telephone")) {
        double lo = P(e, "low"), hi = P(e, "high");
        bq(&q[0], BQ_HP, lo, 0.707, 0.0, sr);
        bq(&q[1], BQ_HP, lo, 0.707, 0.0, sr);
        bq(&q[2], BQ_LP, hi, 0.707, 0.0, sr);
        bq(&q[3], BQ_LP, hi, 0.707, 0.0, sr);
        bq(&q[4], BQ_PEAK, 1500.0, 1.0, 3.0, sr);
        add_stage(L, fx_stage_biquad(q, 5, 1.0));
        if (P(e, "drive") > 0.0) add_stage(L, fx_stage_shape(SH_DRIVE, P(e, "drive"), 0.0, 0.0, cx));
        if (P(e, "noise") > 0.0) {
            bq(&q[0], BQ_HP, lo, 0.707, 0.0, sr);
            bq(&q[1], BQ_LP, hi, 0.707, 0.0, sr);
            add_stage(L, fx_stage_noise(eff, q, 2, 0.0, 0.0, 0.0, 0.02 * P(e, "noise") / 100.0, NS_NONE, 0.0, 0.0, 0.0, 0.0, cx));
        }
    } else if (!strcmp(name, "radio")) {
        double lo = P(e, "low"), hi = P(e, "high");
        bq(&q[0], BQ_HP, lo, 0.707, 0.0, sr);
        bq(&q[1], BQ_HP, lo, 0.707, 0.0, sr);
        bq(&q[2], BQ_LP, hi, 0.707, 0.0, sr);
        bq(&q[3], BQ_LP, hi, 0.707, 0.0, sr);
        bq(&q[4], BQ_PEAK, 1000.0, 0.8, 2.0, sr);
        add_stage(L, fx_stage_biquad(q, 5, 1.0));
        double R = P(e, "compress");
        add_stage(L, fx_stage_dynamics(-30.0, R, 1.0, 50.0, 0.5 * 30.0 * (1.0 - 1.0 / R), cx));
        if (P(e, "drive") > 0.0) add_stage(L, fx_stage_shape(SH_DRIVE, P(e, "drive"), 0.0, 0.0, cx));
        double st = P(e, "static") / 100.0;
        if (st > 0.0) {
            bq(&q[0], BQ_HP, lo, 0.707, 0.0, sr);
            bq(&q[1], BQ_LP, hi, 0.707, 0.0, sr);
            add_stage(L, fx_stage_noise(eff, q, 2, 0.0, 0.0, 0.0, 0.03 * st, NS_NONE, 0.0, 0.0, 18.0 * st / sr, 0.25 * st, cx));
        }
    } else if (!strcmp(name, "underwater")) {
        double D = P(e, "depth") / 100.0, W = P(e, "warble") / 100.0, G = P(e, "gurgle") / 100.0, Bb = P(e, "bubbles") / 100.0;
        if (W > 0.0) {
            double base[1] = {3.0}, wet[1] = {1.0};
            int nc[1] = {2};
            fx_sine comps[2] = {{0.9 * W, 0.7, 0.0}, {0.6 * W, 1.9, 1.0}};
            add_stage(L, fx_stage_moddelay(1, base, wet, nc, comps, 0.0, cx));
        }
        double fc = 1800.0 * (1.0 - D) + 350.0;
        bq(&q[0], BQ_LP, fc, 0.9, 0.0, sr);
        bq(&q[1], BQ_LP, fc, 0.6, 0.0, sr);
        bq(&q[2], BQ_LSHELF, 250.0, 0.707, 4.0 * D, sr);
        add_stage(L, fx_stage_biquad(q, 3, 1.0));
        if (G > 0.0) add_stage(L, fx_stage_ampmod(AM_GURGLE, 0.6 * G, 0.0, eff, cx));
        if (Bb > 0.0) add_stage(L, fx_stage_bubbles(eff, Bb, cx));
    } else {
        fx_set_error("effect %s has no compiler rule", name);
        return 0;
    }
    return 1;
}

static int can_merge(const fx_psolaspec *a, const fx_psolaspec *b) {
    return !(a->harmony && b->harmony) && !(a->rasp.on && b->rasp.on);
}

static void merge(fx_psolaspec *a, const fx_psolaspec *b) {
    for (int i = 0; i < b->nmods && a->nmods < 16; i++) a->mods[a->nmods++] = b->mods[i];
    size_t l = strlen(a->label);
    snprintf(a->label + l, sizeof a->label - l, ", %s", b->label);
    if (b->harmony) {
        a->nvoices = b->nvoices;
        memcpy(a->vcents, b->vcents, sizeof a->vcents);
        memcpy(a->vgain, b->vgain, sizeof a->vgain);
        a->harmony = 1;
    }
    a->phi *= b->phi;
    if (b->rasp.on) a->rasp = b->rasp;
}

static void free_stages(fx_chain *ch) {
    for (int i = 0; i < ch->nst; i++) ch->st[i]->destroy(ch->st[i]);
    ch->nst = 0;
}

/* compile_chain over the chain entries lo .. hi-1 (hi < 0: to the end), keeping their indices
 * (compile_chain's eff_base): the stages go to st[] (*nst) and keep cx; the emotion styles are
 * listed in ut[] (*nut, if ut is given) and nothing merges across them. 1 = ok; on failure no
 * stage is left. */
static int compile_part(const char *json, const fx_ctx *cx, int lo, int hi, fx_stage **st, int *nst, fx_utt *ut,
                        int *nut) {
    char err[256];
    fx_json root;
    *nst = 0;
    if (nut) *nut = 0;
    if (!fx_json_parse(json, &root, err, sizeof err)) {
        fx_set_error("%s", err);
        fx_json_free(&root);
        return 0;
    }
    const fx_json *arr = &root;
    if (root.type == FJ_OBJ) arr = fx_json_get(&root, "chain");
    if (root.type == FJ_NULL) arr = NULL;
    if (arr && arr->type != FJ_ARR) {
        fx_set_error("the effect chain must be a JSON array");
        fx_json_free(&root);
        return 0;
    }
    fx_items *L = (fx_items *)fx_calloc(1, sizeof(fx_items));
    L->cx = cx;
    int ok = 1;
    int end = arr ? arr->n : 0;
    if (hi >= 0 && hi < end) end = hi;
    for (int eff = lo > 0 ? lo : 0; arr && eff < end && ok; eff++) {
        const fx_json *o = &arr->items[eff];
        if (o->type != FJ_OBJ) { fx_set_error("effect %d is not a JSON object", eff + 1); ok = 0; break; }
        const fx_json *nm = fx_json_get(o, "effect");
        if (!nm || nm->type != FJ_STR) { fx_set_error("effect %d has no \"effect\" name", eff + 1); ok = 0; break; }
        fx_entry en;
        memset(&en, 0, sizeof en);
        en.spec = find_effect(nm->str);
        if (!en.spec) { fx_set_error("unknown effect \"%s\"", nm->str); ok = 0; break; }
        en.obj = o;
        const fx_json *enb = fx_json_get(o, "enabled");
        if (enb && (enb->type == FJ_NULL || ((enb->type == FJ_BOOL || enb->type == FJ_NUM) && enb->num == 0.0))) continue;
        entry_params(&en);
        legacy_style(&en);
        if (!expand(L, &en, eff, o)) ok = 0;
    }
    if (L->full) { fx_set_error("the effect chain is too long"); ok = 0; }
    /* merge consecutive PSOLA items, drop empty ones, build stages */
    int out = 0;
    for (int i = 0; ok && i < L->n; i++) {
        fx_item *it = &L->it[i];
        if (it->is_psola && out > 0 && L->it[out - 1].is_psola && can_merge(&L->it[out - 1].ps, &it->ps)) {
            fx_item *dst = &L->it[out - 1];
            int base = dst->ps.nmods;
            merge(&dst->ps, &it->ps);
            (void)base;
            /* keep the merged item's notes alive: the sing modifier points into it->notes */
            continue;
        }
        if (out != i) {
            fx_item tmp = L->it[out];
            L->it[out] = *it;
            *it = tmp;
        }
        out++;
    }
    for (int i = 0; ok && i < out; i++) {
        fx_item *it = &L->it[i];
        if (it->utt) continue;
        fx_stage *s = it->stage;
        if (it->is_psola) {
            fx_psolaspec *ps = &it->ps;
            if (ps->nmods == 0 && ps->phi == 1.0 && !ps->harmony && !ps->rasp.on) continue;
            s = fx_stage_psola(ps, cx);
        }
        it->stage = NULL;
        if (*nst >= MAX_STAGES) { s->destroy(s); fx_set_error("the effect chain is too long"); ok = 0; break; }
        st[(*nst)++] = s;
    }
    for (int i = 0; i < L->n; i++) {
        if (L->it[i].stage) L->it[i].stage->destroy(L->it[i].stage);
        free(L->it[i].notes);
    }
    if (ok && ut && nut) {
        memcpy(ut, L->utt, (size_t)L->nutt * sizeof(fx_utt));
        *nut = L->nutt;
    }
    free(L);
    fx_json_free(&root);
    if (!ok) {
        for (int i = 0; i < *nst; i++) st[i]->destroy(st[i]);
        *nst = 0;
        if (nut) *nut = 0;
        return 0;
    }
    return 1;
}

/* compile_chain: the whole chain (the streaming stages; the emotion styles listed); 1 = ok */
static int compile_chain(fx_chain *ch) {
    if (!compile_part(ch->json, &ch->cx, 0, -1, ch->st, &ch->nst, ch->utt, &ch->nutt)) return 0;
    ch->latency = 0;
    for (int i = 0; i < ch->nst; i++) ch->latency += ch->st[i]->latency;
    return 1;
}

/* ============================================================================ FIFO */
static void fifo_push(fx_chain *ch, double v) {
    if (ch->fcount >= ch->fcap) {
        int nc = ch->fcap ? ch->fcap * 2 : 4096;
        double *f = (double *)fx_calloc((size_t)nc, sizeof(double));
        for (int i = 0; i < ch->fcount; i++) f[i] = ch->fifo[(ch->fhead + i) % ch->fcap];
        free(ch->fifo);
        ch->fifo = f;
        ch->fcap = nc;
        ch->fhead = 0;
    }
    ch->fifo[(ch->fhead + ch->fcount) % ch->fcap] = v;
    ch->fcount++;
}

static double fifo_pop(fx_chain *ch) {
    if (ch->fcount == 0) return 0.0;
    double v = ch->fifo[ch->fhead];
    ch->fhead = (ch->fhead + 1) % ch->fcap;
    ch->fcount--;
    return v;
}

static int16_t to_i16(double y) {
    double v = floor(y * 32768.0 + 0.5);
    if (v > 32767.0) v = 32767.0;
    if (v < -32768.0) v = -32768.0;
    return (int16_t)v;
}

static void prime(fx_chain *ch) {
    ch->fcount = 0;
    ch->fhead = 0;
    for (int i = 0; i < ch->latency; i++) fifo_push(ch, 0.0);
}

/* ============================================================================ public API */
fx_chain *fx_chain_create(int sr, const char *chain_json, unsigned seed) {
    fx_set_error("%s", "");
    if (sr < 4000 || sr > 192000) { fx_set_error("sample rate %d is outside 4000..192000", sr); return NULL; }
    fx_chain *ch = (fx_chain *)fx_calloc(1, sizeof(fx_chain));
    ch->sr = sr;
    ch->seed = seed;
    const char *js = chain_json ? chain_json : "[]";
    ch->json = (char *)fx_calloc(strlen(js) + 1, 1);
    strcpy(ch->json, js);
    ch->cx.sr = sr;
    ch->cx.seed = (u64)seed;
    ch->cx.ev = &ch->ev;
    if (!compile_chain(ch)) {
        free(ch->json);
        free(ch);
        return NULL;
    }
    prime(ch);
    return ch;
}

int fx_chain_latency(const fx_chain *ch) { return ch ? ch->latency : 0; }

int fx_chain_stage_count(const fx_chain *ch) { return ch ? ch->nst : 0; }

const char *fx_chain_stage_name(const fx_chain *ch, int i) {
    return (ch && i >= 0 && i < ch->nst) ? ch->st[i]->name : "";
}

int fx_chain_faults(const fx_chain *ch) {
    if (!ch) return 0;
    int f = ch->faults;
    for (int i = 0; i < ch->nst; i++) f |= ch->st[i]->fault;
    return f;
}

static void run_stages(fx_chain *ch, fx_buf **pa, fx_buf **pb, int k0) {
    for (int k = k0; k < ch->nst; k++) {
        (*pb)->n = 0;
        ch->st[k]->push(ch->st[k], (*pa)->v, (*pa)->n, *pb);
        fx_buf *t = *pa; *pa = *pb; *pb = t;
    }
}

int fx_chain_process(fx_chain *ch, const int16_t *in, int n, int16_t *out) {
    if (!ch) return -1;
    if (n <= 0) return 0;
    if (ch->nutt > 0) {                         /* an emotion style does not stream */
        if (out != in) memmove(out, in, (size_t)n * sizeof(int16_t));
        return -1;
    }
    fx_buf *a = &ch->a, *b = &ch->b;
    fx_buf_reserve(a, n);
    a->n = 0;
    for (int i = 0; i < n; i++) a->v[a->n++] = in[i] / 32768.0;
    run_stages(ch, &a, &b, 0);
    for (int i = 0; i < a->n; i++) fifo_push(ch, a->v[i]);
    for (int i = 0; i < n; i++) out[i] = to_i16(fifo_pop(ch));
    return n;
}

static char *str_dup(const char *s) {
    size_t n = strlen(s);
    char *d = (char *)fx_calloc(n + 1, 1);
    memcpy(d, s, n);
    return d;
}

/* fx.text_of_events: the non-empty FX_EV_TEXT texts joined with ' ' */
static void add_text(fx_chain *ch, const char *utf8) {
    if (!utf8 || !*utf8) return;
    size_t a = ch->evtext ? strlen(ch->evtext) : 0, b = strlen(utf8);
    char *t = (char *)fx_calloc(a + b + 2, 1);
    if (a) {
        memcpy(t, ch->evtext, a);
        t[a++] = ' ';
    }
    memcpy(t + a, utf8, b);
    free(ch->evtext);
    ch->evtext = t;
}

static void clear_text(fx_chain *ch) {
    free(ch->evtext);
    free(ch->text);
    ch->evtext = ch->text = NULL;
    ch->text_set = 0;
}

int fx_chain_event(fx_chain *ch, int type, long long sample_pos, const char *utf8) {
    if (!ch) return -1;
    if (type == FX_EV_TEXT) add_text(ch, utf8);
    fx_events_add(&ch->ev, type, sample_pos, utf8);
    return 0;
}

static int rebuild(fx_chain *ch) {
    int faults = fx_chain_faults(ch);
    free_stages(ch);
    fx_events_clear(&ch->ev);
    clear_text(ch);
    int ok = compile_chain(ch);
    ch->faults = faults;
    prime(ch);
    return ok;
}

int fx_chain_flush(fx_chain *ch, int16_t *out, int max) {
    if (!ch) return 0;
    if (max < 0 || !out) max = 0;                /* nothing can be written: the tail is dropped */
    fx_buf *a = &ch->a, *b = &ch->b;
    a->n = 0;
    for (int k = 0; k < ch->nst; k++) {
        b->n = 0;
        fx_stage *s = ch->st[k];
        s->push(s, a->v, a->n, b);
        if (s->latency > 0) {
            fx_buf_reserve(a, s->latency);
            for (int i = 0; i < s->latency; i++) a->v[i] = 0.0;
            s->push(s, a->v, s->latency, b);
        }
        fx_buf *t = a; a = b; b = t;
    }
    for (int i = 0; i < a->n; i++) fifo_push(ch, a->v[i]);
    int n = 0;
    while (ch->fcount > 0) {
        double v = fifo_pop(ch);
        if (n < max) out[n] = to_i16(v);
        n++;
    }
    int written = n < max ? n : max;
    if (n != ch->latency) ch->faults |= 2;
    rebuild(ch);
    return written;
}

void fx_chain_reset(fx_chain *ch) {
    if (!ch) return;
    rebuild(ch);
}

void fx_chain_destroy(fx_chain *ch) {
    if (!ch) return;
    free_stages(ch);
    fx_events_clear(&ch->ev);
    fx_buf_free(&ch->a);
    fx_buf_free(&ch->b);
    free(ch->fifo);
    free(ch->json);
    clear_text(ch);
    emo_kit_free(ch->kit);
    free(ch->uout);
    emo_map_free(&ch->umap);
    free(ch);
}

/* ============================================================================ whole utterances */
int fx_chain_is_utterance(const fx_chain *ch) { return ch && ch->nutt > 0; }

int fx_chain_set_kit(fx_chain *ch, const char *path) {
    if (!ch) return -1;
    emo_kit_free(ch->kit);
    ch->kit = NULL;
    if (!path || !*path) return 0;
    char err[256];
    err[0] = 0;
    ch->kit = emo_kit_load(path, err, sizeof err);
    if (!ch->kit) {
        fx_set_error("%s", err[0] ? err : "the kit could not be read");
        return -1;
    }
    return 0;
}

int fx_chain_set_text(fx_chain *ch, const char *utf8) {
    if (!ch) return -1;
    free(ch->text);
    ch->text = utf8 ? str_dup(utf8) : NULL;
    ch->text_set = utf8 != NULL;
    return 0;
}

/* stage.run of each stage over the whole signal: y[0..n) and `latency` zeros in, n samples out */
static int run_offline(fx_stage **st, int nst, double *y, i64 n) {
    enum { BLK = 8192 };
    double *zeros = (double *)fx_calloc(BLK, sizeof(double));
    fx_buf out;
    memset(&out, 0, sizeof out);
    int fault = 0;
    for (int k = 0; k < nst; k++) {
        fx_stage *s = st[k];
        out.n = 0;
        for (i64 i = 0; i < n; i += BLK) s->push(s, y + i, (int)(n - i < BLK ? n - i : BLK), &out);
        for (int z = 0; z < s->latency; z += BLK) s->push(s, zeros, s->latency - z < BLK ? s->latency - z : BLK, &out);
        if ((i64)out.n != n || s->fault) fault = 1;
        i64 m = (i64)out.n < n ? (i64)out.n : n;
        memcpy(y, out.v, (size_t)m * sizeof(double));
        for (i64 i = m; i < n; i++) y[i] = 0.0;
    }
    fx_buf_free(&out);
    free(zeros);
    return fault;
}

/* voiceforge.fx.apply_ex: the streaming parts of the chain run offline, each emotion style on the
 * whole signal so far; the events move through each style's position map. */
long long fx_chain_utterance(fx_chain *ch, const int16_t *in, long long n) {
    if (!ch || n < 0 || (n > 0 && !in)) return -1;
    fx_set_error("%s", "");
    i64 ny = n;
    double *y = (double *)fx_calloc((size_t)(ny > 0 ? ny : 1), sizeof(double));
    for (i64 i = 0; i < ny; i++) y[i] = in[i] / 32768.0;
    emo_posmap pmap;
    emo_map_identity(&pmap, ny);
    fx_events ev;
    memset(&ev, 0, sizeof ev);
    if (ch->ev.n > 0) {
        ev.v = (fx_event *)fx_calloc((size_t)ch->ev.n, sizeof(fx_event));
        memcpy(ev.v, ch->ev.v, (size_t)ch->ev.n * sizeof(fx_event));
        ev.n = ev.cap = ch->ev.n;
    }
    const char *text = ch->text_set ? ch->text : ch->evtext;
    fx_ctx cx = { ch->sr, (u64)ch->seed, &ev };
    int start = 0, fault = 0;
    for (int u = 0; u <= ch->nutt; u++) {
        int end = u < ch->nutt ? ch->utt[u].eff : -1;
        if (end < 0 || end > start) {
            fx_stage *st[MAX_STAGES];
            int nst = 0;
            if (!compile_part(ch->json, &cx, start, end, st, &nst, NULL, NULL)) fault = 1;
            fault |= run_offline(st, nst, y, ny);
            for (int i = 0; i < nst; i++) st[i]->destroy(st[i]);
        }
        if (u == ch->nutt) break;
        const fx_utt *e = &ch->utt[u];
        double *z = NULL;
        emo_posmap m;
        i64 nz = emo_perform(y, ny, ch->sr, e->effect, e->style, e->intensity, text, ch->kit, (u64)ch->seed, e->eff, &z,
                             &m);
        free(y);
        y = z;
        ny = nz;
        emo_map_then(&pmap, &m);
        for (int i = 0; i < ev.n; i++) ev.v[i].pos = emo_map_pos(&m, ev.v[i].pos);
        emo_map_free(&m);
        start = e->eff + 1;
    }
    free(ch->uout);
    ch->uout = (int16_t *)fx_calloc((size_t)(ny > 0 ? ny : 1), sizeof(int16_t));
    for (i64 i = 0; i < ny; i++) ch->uout[i] = to_i16(y[i]);
    ch->un = ny;
    emo_map_free(&ch->umap);
    ch->umap = pmap;
    free(y);
    fx_events_clear(&ev);
    if (fault) ch->faults |= 4;
    fx_events_clear(&ch->ev);                   /* the utterance used them up; the next starts at 0 */
    clear_text(ch);
    return ny;
}

long long fx_chain_utterance_read(const fx_chain *ch, long long from, int16_t *out, long long max) {
    if (!ch || !out || max <= 0 || from < 0 || from >= ch->un) return 0;
    i64 m = ch->un - from < max ? ch->un - from : max;
    memcpy(out, ch->uout + from, (size_t)m * sizeof(int16_t));
    return m;
}

long long fx_chain_map_pos(const fx_chain *ch, long long pos) {
    if (!ch) return pos;
    if (!ch->umap.n) return pos < 0 ? 0 : pos;
    return emo_map_pos(&ch->umap, pos);
}

int fx_chain_map_segments(const fx_chain *ch, double *out, int max) {
    if (!ch) return 0;
    if (out)
        for (int i = 0; i < ch->umap.n && i < max; i++) {
            out[4 * i] = ch->umap.s[i].a;
            out[4 * i + 1] = ch->umap.s[i].b;
            out[4 * i + 2] = ch->umap.s[i].oa;
            out[4 * i + 3] = ch->umap.s[i].ob;
        }
    return ch->umap.n;
}
