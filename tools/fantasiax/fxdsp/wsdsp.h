/* wsdsp.h - the Wave Synth in C: VoiceForge's own voice engine (round 4, item 7), live in MS Agent.
 *
 * The C twin of voiceforge/wavesynth (engine.py, score.py, dsp.py, phones.py and the pitch curve of
 * line.py): the same engine settings (voiceforge.wavesynth.voice.to_engine, as JSON), the same seed and
 * the same sound (parity tests: tests/test_wavesynth_native.py). Fantasia X (tools/fantasiax) gives it
 * the phones of each utterance of a Microsoft voice (the engine's synthesis segments), so a Wave Synth
 * voice speaks live in MS Agent with the reader's timing; it is also part of the 64-bit test DLL
 * fxdsp64.dll, which voiceforge.wavesynth.native loads with ctypes.
 *
 *   ws_voice *v = ws_create(settings_json, seed);          NULL + fx_last_error() on bad settings
 *   long long m = ws_render_segments(v, recs, nout, k, 22050, 22050);    or ws_render_line()
 *   ws_read(v, 0, out, m);                                  the 16-bit output (m samples at out_rate)
 *   ws_map_pos(v, p);                                       where input sample p of the line went
 *   ws_destroy(v);
 *
 * The output is the Wave Synth's render at its own rate ("rate" in the settings), resampled to out_rate
 * as voiceforge.wavio.resample does, then rounded to 16 bits: what voiceforge.wavesynth.native's reference
 * (live_render) makes in numpy, to the last bit on CPUs with AVX2 and FMA (numpy's moving averages run on
 * OpenBLAS, whose sums ws_score.c repeats; other CPUs give numpy other last bits, so its thresholds move now
 * and then).
 *
 * A render that runs out of memory fails cleanly (-1, fx_last_error()); nothing aborts the program, which
 * matters inside MS Agent. Not thread-safe per voice; different voices may render concurrently. */
#ifndef WSDSP_H
#define WSDSP_H

#include <stdint.h>
#include "fxdsp.h"

#ifdef __cplusplus
extern "C" {
#endif

#define WSDSP_VERSION "1.0.0"

/* one synthesis segment of msttssyn.dll 4.0.4.2512 (its 0x50-byte record S): char name[16] @0, short unit
 * @0x10 (0 = pause), float dur @0x14, int n @0x18 (points used, 0..5), float t[5] @0x1c (fractions of dur),
 * short f0[5] @0x30 (Hz), float amp[5] @0x3c */
#define WS_SEGMENT_BYTES 80

typedef struct ws_voice ws_voice;

/* A voice from engine settings: the JSON object voiceforge.wavesynth.voice.to_engine makes (or
 * {"settings": {...}}). seed: voiceforge.wavesynth.SEED (7) gives the page's sound. NULL on bad JSON. */
FXDSP_API ws_voice *ws_create(const char *settings_json, unsigned seed);
FXDSP_API void ws_destroy(ws_voice *v);

/* The voice's own sample rate (8000..48000) and speed (1.0 = the reader's). */
FXDSP_API int ws_voice_rate(const ws_voice *v);
FXDSP_API double ws_voice_speed(const ws_voice *v);

/* The voice's pitch (its 'pitch' setting, Hz), and a new one for the lines it speaks next (above 0; the
 * same as a voice made with that setting): Fantasia X moves it as MS Agent moves the reader's pitch.
 * ws_set_pitch returns 0, or -1 (fx_last_error()). */
FXDSP_API double ws_voice_pitch(const ws_voice *v);
FXDSP_API int ws_set_pitch(ws_voice *v, double hz);

/* Speak a line: nphones phones (names as in the Microsoft engine, "AA1"; "" is a pause), each from
 * starts[i] to ends[i] (samples at line_rate) with the reader's mean amplitude amps[i] (0 = not known),
 * and the pitch curve (f0_times in seconds, f0_hz in Hz, 0 in pauses). Returns the output length in
 * samples at out_rate, or -1 (fx_last_error()). */
FXDSP_API long long ws_render_line(ws_voice *v, int line_rate, int nphones, const char *const *names,
                                   const long long *starts, const long long *ends, const double *amps,
                                   int nf0, const double *f0_times, const double *f0_hz, int out_rate);

/* Speak the line of a Microsoft engine utterance: count segment records (WS_SEGMENT_BYTES each, in the
 * order the engine made them) and the number of samples each one became (nout, at line_rate), as
 * voiceforge.perform.timeline.Timeline.from_render and PhoneLine.from_timeline read them. Returns the
 * output length at out_rate, or -1. */
FXDSP_API long long ws_render_segments(ws_voice *v, const void *records, const int *nout, int count,
                                       int line_rate, int out_rate);

/* Copy up to max samples of the last render's output from sample `from`; returns the count. */
FXDSP_API long long ws_read(const ws_voice *v, long long from, int16_t *out, long long max);

/* Where input sample pos of the last rendered line (at line_rate) is in the output (at out_rate):
 * scaled by the rates and the speed, rounded, clipped to the output. */
FXDSP_API long long ws_map_pos(const ws_voice *v, long long pos);

/* Diagnostics for the tests: the line ws_render_segments builds from segment records. names gets
 * 16 bytes per phone (NUL-terminated, "" for a pause); starts, ends and amps one value per phone;
 * f0_times / f0_hz up to max_f0 points (*nf0 gets the count). Returns count, or -1. */
FXDSP_API int ws_segments_line(const void *records, const int *nout, int count, int line_rate, char *names,
                               long long *starts, long long *ends, double *amps, int max_f0, double *f0_times,
                               double *f0_hz, int *nf0);

/* Diagnostics for the tests: numpy's pairwise sum (np.sum of a float64 array), np.interp, and the Wave
 * Synth's moving average over w samples (voiceforge.wavesynth.dsp.box) in place; ws_np_box returns 0, or -1
 * when out of memory. */
FXDSP_API double ws_np_sum(const double *a, long long n);
FXDSP_API void ws_np_interp(const double *x, long long nx, const double *xp, const double *fp, long long np_,
                            double *out);
FXDSP_API int ws_np_box(double *x, long long n, long long w);

#ifdef __cplusplus
}
#endif
#endif
