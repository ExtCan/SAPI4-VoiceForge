// fxchain.cpp - built-in diagnostic effects and the bridge to the fxdsp library (see fxchain.h).
#include "fxchain.h"
#include "fxjson.h"
#include <math.h>
#include <vector>
#include <memory>

#include <algorithm>

#ifdef FX_HAVE_FXDSP
#include "fxdsp/fxdsp.h"          // its own extern "C" guard
#include "fxdsp/wsdsp.h"
static_assert(FX_EV_MARK == FXEV_MARK && FX_EV_TEXT == FXEV_TEXT, "event codes must match fxdsp.h");
#endif

namespace {

// ---------------------------------------------------------------------------------------------
// built-in stages
// ---------------------------------------------------------------------------------------------
struct Stage {
    virtual ~Stage() {}
    virtual int Latency() const = 0;
    virtual void Process(int16_t *buf, int n) = 0;          // in place
    virtual void Reset() {}
};

struct PassStage : Stage {
    int Latency() const override { return 0; }
    void Process(int16_t *, int) override {}
};

struct DelayStage : Stage {                                   // latency_test
    std::vector<int16_t> line; size_t pos = 0;
    explicit DelayStage(int n) : line((size_t)n, 0) {}
    int Latency() const override { return (int)line.size(); }
    void Reset() override { std::fill(line.begin(), line.end(), (int16_t)0); pos = 0; }
    void Process(int16_t *buf, int n) override {
        if (line.empty()) return;
        for (int i = 0; i < n; i++) {
            int16_t x = buf[i];
            buf[i] = line[pos];
            line[pos] = x;
            if (++pos == line.size()) pos = 0;
        }
    }
};

struct GainStage : Stage {
    double g;
    explicit GainStage(double db) : g(pow(10.0, db / 20.0)) {}
    int Latency() const override { return 0; }
    void Process(int16_t *buf, int n) override {
        for (int i = 0; i < n; i++) {
            double v = buf[i] * g;
            v = v < 0 ? ceil(v - 0.5) : floor(v + 0.5);     // round half away from zero
            buf[i] = (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
        }
    }
};

class BuiltinChain : public FxChain {
public:
    std::vector<std::unique_ptr<Stage>> stages;
    int lat = 0;
    int Latency() const override { return lat; }
    void Process(const int16_t *in, int n, int16_t *out) override {
        if (out != in) memcpy(out, in, (size_t)n * sizeof(int16_t));
        for (auto &s : stages) s->Process(out, n);
    }
    void Event(int, long long, const char *) override {}
    int Flush(int16_t *out, int max) override {
        // every built-in stage is a delay line or memoryless: the tail is what zeros push out
        int n = lat < max ? lat : max;
        std::vector<int16_t> z((size_t)n, 0);
        Process(z.data(), n, out);
        Reset();
        return n;
    }
    void Reset() override { for (auto &s : stages) s->Reset(); }
    const char *Backend() const override { return "builtin"; }
};

// The effect name of one chain element: "effect", "type" or "name" (the first that is a string).
std::string EffectName(const fxjson::Value &e) {
    for (const char *k : { "effect", "type", "name" }) {
        const fxjson::Value *v = e.get(k);
        if (v && v->isStr()) return v->s;
    }
    return std::string();
}

// A numeric parameter: nested under "params" or flat in the element.
bool Param(const fxjson::Value &e, const char *key, double *out) {
    const fxjson::Value *p = e.get("params");
    const fxjson::Value *v = (p && p->isObj()) ? p->get(key) : nullptr;
    if (!v) v = e.get(key);
    if (!v || !v->isNum()) return false;
    *out = v->n;
    return true;
}

bool IsBuiltin(const std::string &n) { return n == "passthrough" || n == "latency_test" || n == "gain"; }

bool HasWaveSynth(const fxjson::Value &v) {
    if (!v.isArr()) return false;
    for (auto &e : v.a)
        if (e.isObj() && EffectName(e) == "wavesynth") return true;
    return false;
}

#ifdef FX_HAVE_FXDSP
class DspChain : public FxChain {
public:
    fx_chain *ch;
    explicit DspChain(fx_chain *c) : ch(c) {}
    ~DspChain() override { fx_chain_destroy(ch); }
    int Latency() const override { return fx_chain_latency(ch); }
    void Process(const int16_t *in, int n, int16_t *out) override { fx_chain_process(ch, in, n, out); }
    void Event(int type, long long pos, const char *utf8) override { fx_chain_event(ch, type, pos, utf8); }
    int Flush(int16_t *out, int max) override { return fx_chain_flush(ch, out, max); }   // also resets
    void Reset() override { fx_chain_reset(ch); }
    int Faults() const override { return fx_chain_faults(ch); }
    const char *Backend() const override { return "fxdsp"; }
    bool IsUtterance() const override { return fx_chain_is_utterance(ch) != 0; }
    long long Utterance(const int16_t *in, long long n) override { return fx_chain_utterance(ch, in, n); }
    long long Read(long long from, int16_t *out, long long max) override { return fx_chain_utterance_read(ch, from, out, max); }
    long long MapPos(long long pos) const override { return fx_chain_map_pos(ch, pos); }
    bool SetKit(const std::string &utf8Path, std::string &err) override {
        if (fx_chain_set_kit(ch, utf8Path.c_str()) == 0) return true;
        const char *e = fx_last_error();
        err = e && *e ? e : "the kit could not be read";
        return false;
    }
};

// The Wave Synth: each utterance is spoken again from the reader's phones (Fantasia X's segment source),
// with the reader's timing, at the stream's rate. When the phones are not known, the utterance is the
// reader's own audio (Note() says why).
class WsChain : public FxChain {
public:
    ws_voice *v;
    int sr;
    FxSegmentSource src = nullptr;
    void *ctx = nullptr;
    bool dry = false;                  // the last utterance is the reader's own audio
    std::vector<int16_t> dryPcm;
    long long outLen = 0;
    std::string note;
    double pitch0;                     // the voice's own pitch (its 'pitch' setting)
    WsChain(ws_voice *voice, int rate) : v(voice), sr(rate), pitch0(ws_voice_pitch(voice)) {}
    ~WsChain() override { ws_destroy(v); }
    int Latency() const override { return 0; }
    void Process(const int16_t *in, int n, int16_t *out) override { if (out != in) memcpy(out, in, (size_t)n * sizeof(int16_t)); }
    void Event(int, long long, const char *) override {}
    int Flush(int16_t *, int) override { return 0; }
    void Reset() override {}
    const char *Backend() const override { return "wavesynth"; }
    bool IsUtterance() const override { return true; }
    bool NeedsSegments() const override { return true; }
    void SetSegmentSource(FxSegmentSource fn, void *c) override { src = fn; ctx = c; }
    std::string Note() const override { return note; }
    // voiceforge.wavesynth.native.live_pitch: the pitch times the ratio, within the page's 40..400 Hz (or at
    // the voice's own pitch, if that lies outside)
    double SetPitchScale(double k) override {
        double lo = pitch0 < 40.0 ? pitch0 : 40.0, hi = pitch0 > 400.0 ? pitch0 : 400.0, p = pitch0 * k;
        if (!(k > 0)) p = pitch0;
        p = p < lo ? lo : p > hi ? hi : p;
        ws_set_pitch(v, p);
        return p;
    }
    long long Utterance(const int16_t *in, long long n) override {
        note.clear();
        dry = false;
        dryPcm.clear();
        outLen = 0;
        if (n <= 0) return 0;                       // the reader said nothing: neither does the Wave Synth
        std::vector<unsigned char> recs;
        std::vector<int> nout;
        std::string why;
        if (!src) why = "the reader's phones cannot be heard";
        else if (src(ctx, n, recs, nout, why)) {
            long long m = ws_render_segments(v, recs.data(), nout.data(), (int)nout.size(), sr, sr);
            if (m >= 0) { outLen = m; return m; }
            const char *e = fx_last_error();
            why = std::string("the Wave Synth failed: ") + (e && *e ? e : "unknown error");
        }
        note = why + "; this line is spoken with the reader's own voice";
        try { dryPcm.assign(in, in + n); } catch (...) { return -1; }
        dry = true;
        outLen = n;
        return n;
    }
    long long Read(long long from, int16_t *out, long long max) override {
        if (!dry) return ws_read(v, from, out, max);
        if (from < 0 || from >= outLen || max <= 0) return 0;
        long long k = std::min(max, outLen - from);
        memcpy(out, dryPcm.data() + from, (size_t)k * sizeof(int16_t));
        return k;
    }
    long long MapPos(long long pos) const override {
        if (dry || outLen == 0) return pos < 0 ? 0 : pos > outLen ? outLen : pos;
        return ws_map_pos(v, pos);
    }
};
#endif

}  // namespace

FxChain *FxChainCreate(int sr, const std::string &json, unsigned seed, std::string &err, bool *empty) {
    *empty = false;
    size_t i = json.find_first_not_of(" \t\r\n");
    if (i == std::string::npos || json.compare(i, 4, "null") == 0) { *empty = true; return nullptr; }
    fxjson::Value v;
    if (!fxjson::Parse(json, v, err)) { err = "chain JSON: " + err; return nullptr; }
    if (!v.isArr()) { err = "chain must be a JSON array"; return nullptr; }
    if (v.a.empty()) { *empty = true; return nullptr; }
    if (sr <= 0) { err = "no sample rate"; return nullptr; }
    bool allBuiltin = true;
    for (auto &e : v.a) {
        if (!e.isObj()) { err = "every chain element must be a JSON object"; return nullptr; }
        std::string n = EffectName(e);
        if (n.empty()) { err = "a chain element has no \"effect\" name"; return nullptr; }
        if (!IsBuiltin(n)) allBuiltin = false;
    }
    if (HasWaveSynth(v)) {
#ifdef FX_HAVE_FXDSP
        if (v.a.size() != 1) { err = "the Wave Synth must be the only element of its chain"; return nullptr; }
        const fxjson::Value &e = v.a[0];
        const fxjson::Value *st = e.get("settings");
        std::string settings = (st && st->t != fxjson::Value::Null) ? json.substr(st->begin, st->end - st->begin) : std::string("{}");
        double x = 7;                               // voiceforge.wavesynth.SEED: the page's sound
        const fxjson::Value *sd = e.get("seed");
        if (sd && sd->t != fxjson::Value::Null) {
            if (!sd->isNum() || sd->n < 0 || sd->n > 4294967295.0 || sd->n != floor(sd->n)) { err = "wavesynth \"seed\" must be a whole number 0..4294967295"; return nullptr; }
            x = sd->n;
        }
        ws_voice *wv = ws_create(settings.c_str(), (unsigned)x);
        if (!wv) {
            const char *m = fx_last_error();
            err = std::string("the Wave Synth settings: ") + (m && *m ? m : "not valid");
            return nullptr;
        }
        return new WsChain(wv, sr);
#else
        err = "this FantasiaX.dll was built without the effect library, so it has no Wave Synth";
        return nullptr;
#endif
    }
    if (allBuiltin) {
        auto c = std::make_unique<BuiltinChain>();
        for (auto &e : v.a) {
            std::string n = EffectName(e);
            double x = 0;
            if (n == "passthrough") c->stages.emplace_back(new PassStage());
            else if (n == "latency_test") {
                if (!Param(e, "samples", &x) || x < 0 || x > sr) { err = "latency_test needs \"samples\" 0..sample rate"; return nullptr; }
                c->stages.emplace_back(new DelayStage((int)x));
            } else if (n == "gain") {
                if (!Param(e, "db", &x) || x < -96 || x > 48) { err = "gain needs \"db\" -96..48"; return nullptr; }
                c->stages.emplace_back(new GainStage(x));
            }
        }
        for (auto &s : c->stages) c->lat += s->Latency();
        (void)seed;
        return c.release();
    }
#ifdef FX_HAVE_FXDSP
    fx_chain *ch = fx_chain_create(sr, json.c_str(), seed);
    if (!ch) {
        const char *e = fx_last_error();
        err = std::string("fxdsp rejected the chain: ") + (e && *e ? e : "unknown error");
        return nullptr;
    }
    return new DspChain(ch);
#else
    err = "this FantasiaX.dll was built without the fxdsp effect library (only passthrough, latency_test, gain)";
    return nullptr;
#endif
}

bool FxChainIsEmpty(const std::string &json) {
    size_t i = json.find_first_not_of(" \t\r\n");
    if (i == std::string::npos || json.compare(i, 4, "null") == 0) return true;
    fxjson::Value v; std::string err;
    if (!fxjson::Parse(json, v, err)) return false;
    return v.isArr() && v.a.empty();
}

bool FxChainIsWaveSynth(const std::string &json) {
    fxjson::Value v; std::string err;
    return fxjson::Parse(json, v, err) && HasWaveSynth(v);
}

// The literal doubles as a marker that voiceforge.fantasiax.dll_info() finds in the binary.
const char *FxChainBackends() {
#ifdef FX_HAVE_FXDSP
    return "FantasiaX-backends: builtin+fxdsp+wavesynth";
#else
    return "FantasiaX-backends: builtin";
#endif
}
