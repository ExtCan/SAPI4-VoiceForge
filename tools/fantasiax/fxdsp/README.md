# fxdsp: the streaming effect library (C99)

The C twin of the numpy reference `voiceforge/fx` (ARCHITECTURE.md section 10). Fantasia X
(`tools/fantasiax`) compiles it in (`FX_HAVE_FXDSP`) and runs it on the base engine's PCM, so the
effects work live in MS Agent. It reads the same JSON effect chains that `voiceforge.fx.chain_to_json`
writes, takes the same seed, and produces the same samples, delayed by a constant latency that it
reports.

## Files

| file | what |
|---|---|
| `fxdsp.h` | public API (the only header a client includes) |
| `fx_internal.h` | shared internals |
| `fx_core.c` | errors, buffers, counter RNG, JSON reader, FFT, biquads, events, trigger schedules |
| `fx_pitch.c` | NCCF pitch tracker, pitch marks, TD-PSOLA stage, pitch modifiers |
| `fx_stages.c` | biquad cascade, modulated delays, gain curves, waveshapers, echo, reverb, dynamics, noise, STFT whisper, bubbles |
| `fx_chain.c` | JSON to stages (mirror of `voiceforge/fx/compiler.py`), process / flush / events |
| `fx_params.h` | **generated** by `gen_params.py` from the Python spec (defaults, hard limits, choices, aliases, constants) |
| `gen_params.py` | regenerates `fx_params.h`; `--check` fails when it is stale (a unit test runs it) |
| `build.cmd` | builds `fxdsp64.dll` (64-bit test DLL for ctypes) or `build.cmd check32` (x86 compile check) |

To link it into another program, compile the four `.c` files with `/fp:precise` (never
`/fp:fast`: parity relies on unfused IEEE double arithmetic) and include `fxdsp.h`. It needs only
the C runtime (`math.h`). Define `FXDSP_BUILD_DLL` only when building a DLL that exports the API.

## API

```c
fx_chain *ch = fx_chain_create(sr, chain_json, seed);   /* NULL + fx_last_error() on bad JSON */
int L = fx_chain_latency(ch);                            /* constant look-ahead in samples */
fx_chain_event(ch, FX_EV_WORD, pos, "hello");            /* before the samples at pos are processed */
fx_chain_process(ch, in, n, out);                        /* n in, n out (out = effect delayed by L) */
int k = fx_chain_flush(ch, tail, max);                   /* the last min(L, max) samples, then reset */
fx_chain_destroy(ch);
```

* `fx_chain_process` always writes exactly `n` samples; the first `L` samples of a stream are
  silence. Output sample `k + L` equals sample `k` of `voiceforge.fx.apply()`.
* `fx_chain_flush` feeds silence through every stage to drain the look-ahead (as the numpy
  reference zero-pads), writes `min(L, max)` samples and returns that count, and resets the chain
  to its freshly created state (same seed), ready for the next utterance. With `out == NULL` or
  `max <= 0` it writes nothing and returns 0 (the tail is dropped; the chain is still reset).
  `fx_chain_reset` resets without output.
* Positions count input samples since creation or the last flush/reset.
* Errors: `fx_chain_create` returns NULL and `fx_last_error()` (per thread) says why: malformed
  JSON, unknown effect, a non-object entry. Parameter values outside their hard (extreme) limits
  are clamped, never rejected. A value of the wrong JSON type is ignored and the parameter keeps its
  default (`voiceforge.fx` rejects it): `true`/`false` only for on/off parameters (`fit_octave`,
  `loop`), text only for choices (`"C#"`, `"minor"`), notes (`"A3"`) and melody names. `fx_chain_faults()` is nonzero only if a stage ever needed input
  beyond its declared look-ahead (a bug; the tests assert it stays 0).
* Not thread-safe per chain; use one chain per audio stream.

### Events

| type | value | meaning |
|---|---|---|
| `FX_EV_MARK` | 0 | an engine bookmark placed before the next samples (no meaning attached) |
| `FX_EV_TEXT` | 1 | the text being spoken (informational, ignored by the effects) |
| `FX_EV_WORD` | 2 | a word starts (`utf8` = the word) |
| `FX_EV_PHONE` | 3 | a phone starts (`utf8` = ARPAbet like `EH1`, or IPA); vowels count as syllables |
| `FX_EV_SYLLABLE` | 4 | a syllable / sung note starts |
| `FX_EV_SENTENCE` | 5 | a sentence starts |

Values 0 and 1 match Fantasia X's `FXEV_MARK`/`FXEV_TEXT`. Deliver an event no later than the
`fx_chain_process` call that contains its position; an event older than the newest one already
given is moved to the newest position. Without word/phone events the event-driven effects still
work: `sing` advances on voiced onsets (with the tune's note lengths as a cap), `boing`,
`deranged`, `hysterical` and `crying` use their internal clocks. MARK events alone do not
trigger anything.

## Latency

Constant per chain: the sum of its stages' look-ahead.

| stage | look-ahead |
|---|---|
| PSOLA (all pitch effects, merged per run of consecutive pitch effects) | `ceil(A/min(phi,1)) + A + max(A + max(2, Pmax/2) - 1, A + 2, 2H + Pmax - 1)`, `Pmax = ceil(sr/60)`, `A = Pmax + Pmax/4`, `H = round(sr/200)`: 1563 samples (71 ms) at 22050 Hz, 781 at 11025, 567 at 8000 |
| dynamics (shout, radio), noise following the voice (hysterical, crying, rasp) | `2 * round(sr/200)` (10 ms) |
| whisper (STFT) | `N - 1`, `N` = the power of two >= 32 ms (1023 at 22050 Hz) |
| everything else | 0 |

Fantasia X shifts audio bookmarks by this latency, so lip-sync stays aligned.

## Parity

`tests/test_fx_parity.py` runs every effect, every preset, seeded random chains (with values in
the extreme range, 8 to 44.1 kHz, block sizes from 1 sample), bitcrush before every pitch effect and
the octave fit on a spurious onset through both implementations. The stated tolerance is 1 LSB with
at most 0.1 % of samples differing; on the build machine these outputs are bit-identical, as are
909 realistic pairs and triples on engine renders (every effect followed by every pitch effect,
150 pitch > other > pitch triples, every preset plus a pitch effect) and 150 random chains.

Where it does not hold: a chain that stacks many pitch effects on already-processed audio at
extreme settings (the 23-effect chain with every parameter at its extreme maximum, at 44.1 kHz)
drifts apart, because inter-stage values then differ in the last bit (numpy's vectorised `sin`,
`exp`, ... and summation order against the C runtime's) and a later stage's tracker can make a
different voicing or mark decision. Each stage on its own is exact on 16-bit input.

Rules that keep it so:

* the same expressions in the same order in both implementations (see the comments naming the
  Python function each C function mirrors);
* every random number is a pure function of `(seed, stream, index)` (`fx_rng_u64`,
  `voiceforge/fx/rng.py`), so block sizes never matter;
* decisions never hinge on rounding noise: correlations are 0 for windows below 1e-9 of the frame
  energy and clamped to [-1, 1]; numerically silent stretches (RMS < 1e-5) step one period;
* the tracker's correlations are direct sums in both implementations, never an FFT: on quantised
  input (16-bit samples, and above all after `bitcrush`) neighbouring lags often tie *exactly*, and
  only exact arithmetic breaks the tie the same way (with the FFT the numpy tracker picked a
  different peak, and bitcrush > pitch effect chains were up to 56232 LSB apart);
* the octave fit (`fit_octave` of monotone and sing) and the fractional pitch marks use only
  `+ - * /`, `sqrt` and comparisons, in the same order;
* `fx_params.h` is generated from the Python spec.

## Building

```
tools\fantasiax\fxdsp\build.cmd            -> fxdsp64.dll (ctypes test DLL)
tools\fantasiax\fxdsp\build.cmd my_dev     -> my_dev.dll (leaves a loaded fxdsp64.dll alone)
tools\fantasiax\fxdsp\build.cmd check32    -> obj\x86\fxdsp32.lib (x86 compile check)
py -X utf8 tools\fantasiax\fxdsp\gen_params.py   (after changing voiceforge/fx/spec.py or the constants)
```

Toolchain: `%VCVARS64%` / `%VCVARS32%` if set, else vswhere, else the Visual Studio 18 default path.
