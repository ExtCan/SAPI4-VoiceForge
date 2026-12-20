// settings.cpp - the plugin's settings (settings.h).
#include "settings.h"

#include <cmath>
#include <cstring>

#include "../fantasiax/fxjson.h"
#include "jsonw.h"

namespace vfs {

// key, label, min, max, default, step, unit, decimals, tooltip
const ParamSpec kParams[kParamCount] = {
    {"vibrato_cents", L"Vibrato depth", 0.0, 100.0, 20.0, 1.0, L"cents", 0,
     L"How far the pitch wobbles on long notes (0 = a straight tone, 20-40 = natural, 100 = a full semitone). It "
     L"fades in after the vibrato delay and out before a glide."},
    {"vibrato_rate", L"Vibrato rate", 2.0, 9.0, 5.5, 0.1, L"Hz", 1,
     L"Wobbles per second (5-6 sounds natural; faster sounds nervous)."},
    {"vibrato_delay", L"Vibrato delay", 0.0, 1.0, 0.2, 0.05, L"s", 2,
     L"How long a note is held straight before the vibrato starts (short notes stay straight)."},
    {"glide", L"Glide", 0.0, 0.2, 0.03, 0.005, L"s", 3,
     L"Time to slide between joined notes, centred on the beat: half before it, half after (0 = the pitch changes "
     L"on the beat; 0.05-0.08 = a smoother legato)."},
    {"transpose", L"Transpose", -36.0, 36.0, 0.0, 1.0, L"semitones", 0,
     L"Moves every note by semitones before it is sung (12 = an octave up). The piano roll is not changed."},
    {"consonant_scale", L"Consonant length", 0.3, 2.0, 1.0, 0.05, L"x", 2,
     L"Length of consonants relative to speech (below 1 = crisper, above 1 = more articulated)."},
    {"smoothness", L"Smoothness", 0.0, 100.0, 50.0, 1.0, L"", 0,
     L"How a long note holds its vowel (Microsoft voices only): 0 = copies of a recorded piece in a row, which pulse "
     L"about 5 times a second with vibrato (the old way); higher = the vowel is played once, walking over its "
     L"steadiest part with the joins blended (low keeps more of the sound's own movement, high is steadier). "
     L"TruVoice, TTS3000 and the Wave Synth do not use it."},
    {"volume", L"Volume", 0.0, 2.0, 1.0, 0.05, L"x", 2,
     L"Overall loudness of the voice (1 = its normal level; above 1 may clip)."},
    {"a4", L"Tuning (A4)", 415.0, 466.0, 440.0, 1.0, L"Hz", 0,
     L"Concert pitch: the frequency of A above middle C (440 = modern standard, 415 = baroque)."},
};

const VowelChoice kVowels[kVowelCount] = {
    {"AA1", L"ah (AA1)"}, {"IY1", L"ee (IY1)"}, {"UW1", L"oo (UW1)"}, {"OW1", L"oh (OW1)"},
    {"EH1", L"eh (EH1)"}, {"AE1", L"a as in cat (AE1)"}, {"AO1", L"aw (AO1)"}, {"ER1", L"er (ER1)"},
};

const double kLatencies[kLatencyCount] = {0.25, 0.5, 0.75, 1.0, 1.5};

const RunOutChoice kRunOuts[kRunOutCount] = {
    {"repeat", L"start the lyrics again"},
    {"vowel", L"sing the default vowel"},
    {"silent", L"stay silent"},
};

const char *kDefaultVoice = "wavesynth:Classic";

int paramIndex(const char *key) {
    for (int i = 0; i < kParamCount; i++)
        if (!strcmp(kParams[i].key, key)) return i;
    return -1;
}

Settings::Settings() : voice(kDefaultVoice) {
    for (int i = 0; i < kParamCount; i++) values[i] = kParams[i].def;
}

double Settings::get(const char *key) const {
    int i = paramIndex(key);
    return i < 0 ? 0.0 : values[i];
}

std::string Settings::toJson() const {
    std::string o = "{\"voice\":";
    jsonString(o, voice);
    o += ",\"lyrics\":";
    jsonString(o, lyrics);
    o += ",\"latency\":";
    o += latency > 0 ? jsonNumber(latency) : std::string("\"auto\"");
    o += ",\"run_out\":";
    jsonString(o, runOut);
    o += ",\"params\":{";
    for (int i = 0; i < kParamCount; i++) {
        o += '"';
        o += kParams[i].key;
        o += "\":";
        o += jsonNumber(values[i]);
        o += ',';
    }
    o += "\"vowel\":";
    jsonString(o, vowel);
    o += "}}";
    return o;
}

void Settings::fromJson(const fxjson::Value &v) {
    *this = Settings();
    if (!v.isObj()) return;
    if (const fxjson::Value *x = v.get("voice"))
        if (x->isStr() && !x->s.empty()) voice = x->s;
    if (const fxjson::Value *x = v.get("lyrics"))
        if (x->isStr()) lyrics = x->s;
    if (const fxjson::Value *x = v.get("latency"))
        if (x->isNum() && x->n >= kLatencies[0] && x->n <= kLatencies[kLatencyCount - 1]) latency = x->n;
    if (const fxjson::Value *x = v.get("run_out"))
        if (x->isStr())
            for (int i = 0; i < kRunOutCount; i++)
                if (x->s == kRunOuts[i].key) runOut = x->s;
    if (const fxjson::Value *p = v.get("params")) {
        if (!p->isObj()) return;
        for (int i = 0; i < kParamCount; i++)
            if (const fxjson::Value *x = p->get(kParams[i].key))
                if (x->isNum() && std::isfinite(x->n))
                    values[i] = x->n < kParams[i].min ? kParams[i].min : x->n > kParams[i].max ? kParams[i].max : x->n;
        if (const fxjson::Value *x = p->get("vowel"))
            if (x->isStr())
                for (int i = 0; i < kVowelCount; i++)
                    if (x->s == kVowels[i].phone) vowel = x->s;
    }
}

bool Settings::operator==(const Settings &o) const {
    if (voice != o.voice || lyrics != o.lyrics || latency != o.latency || runOut != o.runOut || vowel != o.vowel)
        return false;
    for (int i = 0; i < kParamCount; i++)
        if (values[i] != o.values[i]) return false;
    return true;
}

bool isMicrosoftVoice(const std::string &key) {
    if (key.size() >= 3 && _strnicmp(key.c_str(), "ms:", 3) == 0) return true;
    return key.size() >= 4 && _stricmp(key.c_str() + key.size() - 4, ".vce") == 0;
}

}  // namespace vfs
