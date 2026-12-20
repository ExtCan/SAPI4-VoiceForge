// settings.h - what the plugin saves in the project and sends to the singer: the voice, the lyrics, the
// lookahead and the singing settings (voiceforge.sing.render.PARAMS; tests/test_singer_plugin.py checks
// that the table here matches it).
#pragma once
#include <string>

namespace fxjson { struct Value; }

namespace vfs {

struct ParamSpec {
    const char *key;             // the singer's name (voiceforge.sing.render.PARAMS)
    const wchar_t *label;
    double min, max, def, step;
    const wchar_t *unit;         // after the value ("" for none)
    int decimals;
    const wchar_t *help;         // the tooltip
};

static const int kParamCount = 9;
extern const ParamSpec kParams[kParamCount];
int paramIndex(const char *key);

struct VowelChoice {
    const char *phone;
    const wchar_t *label;
};
static const int kVowelCount = 8;
extern const VowelChoice kVowels[kVowelCount];

// The lookahead choices (session.LATENCIES), after "auto".
static const int kLatencyCount = 5;
extern const double kLatencies[kLatencyCount];

struct RunOutChoice {
    const char *key;
    const wchar_t *label;
};
static const int kRunOutCount = 3;
extern const RunOutChoice kRunOuts[kRunOutCount];

extern const char *kDefaultVoice;   // voices.DEFAULT_VOICE

struct Settings {
    std::string voice;               // a voice key (voiceforge/singer/voices.py), UTF-8
    std::string lyrics;              // UTF-8
    double latency = 0.0;            // seconds; 0 = auto
    std::string runOut = "repeat";   // after the last syllable: repeat | vowel | silent
    std::string vowel = "AA1";
    double values[kParamCount];

    Settings();
    double get(const char *key) const;
    // {"voice", "lyrics", "latency", "run_out", "params": {...}}: the singer's settings
    std::string toJson() const;
    // From that object; what is missing or out of range keeps its default.
    void fromJson(const fxjson::Value &v);
    bool operator==(const Settings &o) const;
    bool operator!=(const Settings &o) const { return !(*this == o); }
};

// Is the voice key a Microsoft-engine voice (ms:..., a .vce)? Smoothness only works for those.
bool isMicrosoftVoice(const std::string &key);

}  // namespace vfs
