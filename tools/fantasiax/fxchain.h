// fxchain.h - the effect chain Fantasia X runs on the base engine's PCM.
//
// One interface, two back ends (ARCHITECTURE.md sections 10 and 11):
//
//   * "builtin": a few diagnostic effects implemented here, so the wrapper and its latency
//     compensation can be tested without the effect library:
//       passthrough             no-op (still goes through the chain path; latency 0)
//       latency_test {samples}  delays the signal by N samples and reports latency N: after
//                               Fantasia X's latency compensation the output must be byte-identical
//                               to the input and every bookmark must land where it did before
//       gain {db}               scales by 10^(db/20), rounds half away from zero, clips to int16
//   * "fxdsp": D1's streaming C library (tools/fantasiax/fxdsp/fxdsp.h), when it is compiled in
//     (FX_HAVE_FXDSP). It receives the mode's "chain" JSON verbatim.
//   * "wavesynth": the Wave Synth (fxdsp/wsdsp.h, compiled in with fxdsp), a chain of one element
//     {"effect": "wavesynth", "settings": {voiceforge.wavesynth.to_engine()}, "seed": 7}. It speaks each
//     utterance of a Microsoft reader with the Wave Synth from the reader's phones (wshook.h), whole
//     utterances at a time; the reader's own audio only gives the length.
//
// The calls mirror fxdsp.h: create(sr, chain_json, seed), latency, process(in, n, out) with
// n samples in and n samples out, event(type, sample_pos, utf8), flush (the last `latency`
// samples; the chain is finished afterwards), destroy.
#pragma once
#include <stdint.h>
#include <string>
#include <vector>

// Event types Fantasia X passes to FxChain::Event (= FX_EV_* of fxdsp.h, voiceforge.fx.events).
// Positions are input samples since the chain was created, flushed or reset, and every event is
// delivered before the sample at its position is processed.
enum FxEventType {
    FXEV_MARK = 0,      // an audio-object bookmark the engine placed before the next samples (write time;
                        // MS: one per phone or silence, TruVoice: per synthesis chunk, TTS3000: per event)
    FXEV_TEXT = 1,      // ITTSCentral::TextData was called; utf8 = the text (with SAPI tags)
    // 2 word, 3 phone, 4 syllable, 5 sentence: not available at write time through SAPI 4 (the
    // engines report them only when the audio plays); event-driven effects use their clocks.
};

// Where a Wave Synth chain gets the phones of the utterance it is given (n samples of the reader's PCM):
// the Microsoft engine's synthesis segments of that utterance (0x50-byte records, wsdsp.h) and the samples
// each became, adding up to n. False + why when they are not known.
typedef bool (*FxSegmentSource)(void *ctx, long long n, std::vector<unsigned char> &recs, std::vector<int> &nout,
                                std::string &why);

class FxChain {
public:
    virtual ~FxChain() {}
    virtual int Latency() const = 0;                                    // samples, constant
    virtual void Process(const int16_t *in, int n, int16_t *out) = 0;   // n in -> n out
    virtual void Event(int type, long long samplePos, const char *utf8) = 0;
    // The last Latency() samples (as if silence followed); the chain is then in its freshly
    // created state again (fxdsp.h: fx_chain_flush resets), ready for the next utterance.
    virtual int Flush(int16_t *out, int max) = 0;
    virtual void Reset() = 0;                                           // fresh state, no output
    virtual int Faults() const { return 0; }                            // fxdsp look-ahead faults (a bug)
    virtual const char *Backend() const = 0;                            // "builtin" | "fxdsp"

    // Whole utterances (fxdsp 1.2.0, the emotion styles): such a chain does not stream. Fantasia X
    // holds the utterance (Claim .. UnClaim), gives its events (positions from its first sample),
    // runs it with Utterance (returns the output length, longer than n, or -1), reads the output
    // and moves every held bookmark with MapPos. The events are used up by the run.
    virtual bool IsUtterance() const { return false; }
    virtual long long Utterance(const int16_t *, long long) { return -1; }
    virtual long long Read(long long, int16_t *, long long) { return 0; }
    virtual long long MapPos(long long pos) const { return pos; }
    virtual bool SetKit(const std::string &, std::string &err) { err = "no whole-utterance engine"; return false; }

    // The Wave Synth (a whole-utterance chain): Fantasia X tells it where the phones come from. Note() says
    // what went wrong with the last utterance ("" = nothing): e.g. its phones were not found, so the
    // reader's own audio was given back.
    virtual bool NeedsSegments() const { return false; }
    virtual void SetSegmentSource(FxSegmentSource, void *) {}
    virtual std::string Note() const { return std::string(); }
    // the reader's pitch for the next utterance, as a ratio to its own (MS Agent's pitch for the character,
    // ITTSAttributes::PitchSet): a Wave Synth chain moves its pitch by the same ratio; returns the pitch it
    // will speak with (Hz), 0 for other chains
    virtual double SetPitchScale(double) { return 0.0; }
};

// Creates the chain for `chainJson` (the JSON array stored as a mode's "chain" in FantasiaX.json).
// * "[]" (or only whitespace / null): *empty = true and nullptr: no processing at all, the audio
//   object is forwarded call for call (byte-identical PCM, identical timing).
// * an error (unknown effect, bad parameter, library missing): nullptr, *empty = false, `err` says
//   why. Fantasia X then passes the audio through untouched rather than failing the speech.
FxChain *FxChainCreate(int sampleRate, const std::string &chainJson, unsigned seed, std::string &err, bool *empty);

// True when `chainJson` is null, blank or an empty JSON array (or not JSON at all: such a chain
// fails in FxChainCreate and is logged there).
bool FxChainIsEmpty(const std::string &chainJson);

// True when `chainJson` has a "wavesynth" element (the mode needs a Microsoft reader and its phones).
bool FxChainIsWaveSynth(const std::string &chainJson);

// "builtin", or "builtin+fxdsp+wavesynth": what this build can run.
const char *FxChainBackends();
