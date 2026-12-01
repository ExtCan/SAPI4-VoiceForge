/* fxdsp.h - VoiceForge streaming effect library (C99), ARCHITECTURE.md section 10.
 *
 * The C twin of the numpy reference voiceforge/fx: the same JSON effect chains, the same seeds,
 * the same output (parity tests: tests/test_fx_parity.py) plus a constant, reported latency.
 * Fantasia X (tools/fantasiax) runs it on the base engine's PCM; it is also built as a 64-bit
 * test DLL (fxdsp64.dll, build.cmd) that voiceforge.fx.native loads with ctypes.
 *
 * Streaming contract:
 *   - fx_chain_process takes n mono int16 samples and writes exactly n: the effect output delayed
 *     by fx_chain_latency() samples (the first `latency` samples of a stream are silence);
 *   - fx_chain_flush writes the last `latency` samples (as if the input continued with silence)
 *     and resets the chain to its freshly created state (same seed), ready for the next stream;
 *   - output sample k + latency equals sample k of voiceforge.fx.apply() on the same input;
 *   - events (word / phone / syllable / mark positions) steer sing, boing, deranged, hysterical and
 *     crying. Deliver an event before the input sample at `sample_pos` is passed to
 *     fx_chain_process (an engine bookmark placed "before the next samples" satisfies this).
 *     Positions count input samples since the chain was created or last flushed. An event older
 *     than the newest one already given is moved to the newest position.
 *
 * Not thread-safe per chain (one chain per audio stream); different chains may run concurrently.
 */
#ifndef FXDSP_H
#define FXDSP_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(FXDSP_BUILD_DLL)
#define FXDSP_API __declspec(dllexport)
#else
#define FXDSP_API
#endif

#define FXDSP_VERSION "1.1.0"

/* event types (shared with voiceforge.fx.events and tools/fantasiax/fxchain.h) */
#define FX_EV_MARK     0   /* an engine bookmark / unit boundary placed before the next samples */
#define FX_EV_TEXT     1   /* the text being spoken (informational) */
#define FX_EV_WORD     2   /* a word starts; utf8 = the word */
#define FX_EV_PHONE    3   /* a phone starts; utf8 = ARPAbet ("EH1") or IPA */
#define FX_EV_SYLLABLE 4   /* a syllable / sung note starts */
#define FX_EV_SENTENCE 5   /* a sentence starts */

typedef struct fx_chain fx_chain;

/* Library version string, e.g. "1.0.0". */
FXDSP_API const char *fx_version(void);

/* The last error of fx_chain_create on this thread ("" if none). */
FXDSP_API const char *fx_last_error(void);

/* Build a chain for sample rate `sr` (4000..192000) from the JSON array of effects (or an object
 * {"chain": [...]}) that voiceforge.fx.chain_to_json writes. Unknown effects or malformed JSON:
 * NULL and fx_last_error(). Parameter values are clamped to their hard (extreme) limits. */
FXDSP_API fx_chain *fx_chain_create(int sr, const char *chain_json, unsigned seed);

/* Constant look-ahead in samples (0 for chains without look-ahead stages). */
FXDSP_API int fx_chain_latency(const fx_chain *ch);

/* Process n samples (in and out may be the same buffer). Returns n, or -1 on a NULL chain. */
FXDSP_API int fx_chain_process(fx_chain *ch, const int16_t *in, int n, int16_t *out);

/* Feed an engine event (see the FX_EV_* types). Returns 0, or -1 when the chain is NULL. */
FXDSP_API int fx_chain_event(fx_chain *ch, int type, long long sample_pos, const char *utf8);

/* Write the remaining min(latency, max) samples to out and reset the chain. Returns the count
 * written: 0 when out is NULL or max <= 0 (the tail is then dropped, the chain is still reset). */
FXDSP_API int fx_chain_flush(fx_chain *ch, int16_t *out, int max);

/* Reset to the freshly created state without producing output. */
FXDSP_API void fx_chain_reset(fx_chain *ch);

/* Free the chain (NULL is ignored). */
FXDSP_API void fx_chain_destroy(fx_chain *ch);

/* Diagnostics: number of compiled stages, and a description of stage i ("psola", "biquad", ...). */
FXDSP_API int fx_chain_stage_count(const fx_chain *ch);
FXDSP_API const char *fx_chain_stage_name(const fx_chain *ch, int i);

/* Diagnostics: nonzero when a stage ever needed input beyond its declared look-ahead (a bug). */
FXDSP_API int fx_chain_faults(const fx_chain *ch);

#ifdef __cplusplus
}
#endif
#endif
