# Designing Microsoft voices: parameters, exactness, measured effects

This chapter covers `voiceforge.ms.transform` (voice design), `voiceforge.ms.presets`,
`voiceforge.ms.encoder` (audio to units, unit replacement, codebook training, "sounds like me"
adaptation) and the measuring instruments in `voiceforge.ms.analysis`.

A design never resynthesises audio. It edits the numbers that the original engine
(`msttssyn.dll` 4.0.4.2512) reads: codebooks, per-frame unit data, Senone statistics, VcHeader
fields and CFG effect records. The result is a new `.vce` (plus `.cfg`) with a fresh GUID. The
original engine plays it with its own back end, so what you measure below is exactly what MS Agent
will play.

Every number in this document was measured on renders by the **real engine**: `tools/sapi4render`
`--voice-file`, with no installation and no registry writes. The test sentence is
"We were away a year ago. The quick brown fox jumps over the lazy dog, and my mother is really
nice." The base voice is Sam unless the text says otherwise. The values come from
`Decompiled/demo/B3/measurements.json` and `encoder_benchmark.json`, and the tests in
`tests/test_ms_transform.py`, `test_ms_presets.py` and `test_ms_encoder.py` assert them.

## 1. Quick start

```python
from voiceforge.ms import MSVoice, transform as T, presets as P

sam = MSVoice.stock('sam')
d = T.VoiceDesign(name='Robo Bob', pitch_scale=0.85, formant_shift=0.92, speed_scale=1.1,
                  bandwidth_scale=0.7, tilt_db_per_oct=-1,
                  variants=[{'name': '{name} on the Phone', 'effects': ['telephone', 'gain:3']},
                            {'name': '{name} Robot', 'effects': ['robot']}])
bob, report = T.apply_design(sam, d, return_report=True)   # new voice, new GUID; sam untouched
bob.save('work/bob/bob.vce')                                # + bob.cfg (the variants)

kid = T.apply_design(MSVoice.stock('mary'), P.get('child', name='Kiddo'))
```

A design is plain data. `T.design_to_dict(d)` and `T.design_from_dict(j)` convert it to and from
JSON for `voiceforge design --design file.json`. `T.validate_design(d)` returns two kinds of
message. `error:` means the value is outside the hard limits, and `apply_design` refuses it.
`warning:` means the value is outside the recommended range given below.

## 2. How the effects were measured (`voiceforge.ms.analysis`)

| quantity | function | definition |
|---|---|---|
| F0 | `f0_stats` | YIN (CMNDF, threshold 0.2, 30 ms window, 5 ms hop), median over voiced frames |
| formant warp | `envelope_warp_factor` | Takes the average order-20 LPC envelope of the voiced frames and finds the frequency scale α where `env_test(α f)` best matches `env_ref(f)` over 250–4500 Hz. Grid search with parabolic refinement. Returns 1.0 when either signal has no voiced frames (the cost is flat). |
| bandwidths | `formants` | Median bandwidths of the first three LPC roots: `-ln|z|·sr/π`, pre-emphasis 0.97, order 24 |
| tilt | `spectral_tilt` | Regression slope in dB per octave of the voiced LTAS, 300–8000 Hz, in 1/3-octave bands |
| level | `active_level_db` | RMS of the 20 ms frames within 35 dB of the loudest, in dB re int16 full scale |
| duration | `active_duration` | Seconds of 20 ms frames within 40 dB of the loudest and at least 10 dB above the background (the 10th-percentile frame energy; the threshold stops at 20 dB below the loudest), so room noise and pauses do not count |
| aperiodicity | `hnr_db(band=(1500, 4500))` | Median normalised autocorrelation at the pitch lag of the band-passed signal, as an HNR |
| shimmer | `period_perturbation` | Mean \|20 log10(A_{i+1}/A_i)\| of the per-period waveform peaks |

Measurement tools have limits. The LPC-root formant picker under-reads shifts: a designed
×1.2 shift reads as F2 ×1.06. Use the envelope warp for formant moves. Across *speakers* the warp
cost has several minima, so `adapt_voice` restricts it to 300–3500 Hz (§7).

## 3. Parameters

Ranges are given as hard limit / recommended.

### 3.1 Pitch: `pitch_scale`, `base_pitch_hz`, `period_scale`

* **Mechanism.** The VcHeader field `base_pitch_hz` (FrontEnd 0x636835bc) scales the engine's
  whole F0 contour. The design also writes the new value into the `.cfg` VcHeader, because
  variants inherit from that header and not from the voice. Sam's stock `.cfg` header carries
  Mike's 113 Hz / 170 wpm, which is why stock "Sam Whisper" is pitched above Sam. The engine can
  move each period only within ×0.5…×2 of its *stored* length (0x636710da). So when the pitch
  ratio leaves [0.75, 1.33], the stored voiced periods are rescaled by 1/ratio
  (`period_scale=None` means automatic).
* **Duration is kept.** For scales below 0.75, each voiced frame is repeated round(1/s) times.
  The copies use an all-zero set-B entry, which is appended once to each set-B codebook. A copy
  therefore decodes to exactly the same spectrum, LSFs and gain as the original frame. Without
  the copies, the engine would need more than its 3× frame repetition to fill the durations.
* **Exactness.** The header edit is exact. The period rescale is exact per period: the pulse is
  a 512-point spectrum that the decoder folds into the stored length. The test
  `test_period_rescale_duplicates_exactly` checks this frame by frame.
* **Ranges.** pitch 0.25–4 / 0.5–2.5. Lower pitch lowers the level, because there are fewer
  pulses per second: about −3 dB at ×0.5.

| design (Sam unless noted) | measured F0 ratio | level |
|---|---|---|
| ×0.5, stored periods kept (`period_scale=1`) | 0.534 (the octave clamp limits it) | −2.6 dB |
| ×0.5 (auto: periods ×2) | **0.486** (the low end is at the tracker limit) | −3.0 dB |
| ×0.7 | 0.704 | −1.6 dB |
| ×1.4 | 1.426 | +1.6 dB |
| ×2.0, stored periods kept | 1.894 (saturates at the ×0.5 clamp) | +2.0 dB |
| ×2.0 (auto: periods ×0.5, frames doubled) | **2.003** | +2.0 dB |
| Mary ×0.6 | 0.589 | −2.5 dB |
| Mike ×1.6 | 1.620 | +1.9 dB |

### 3.2 Tempo: `speed_scale`, `duration_scale_by_class`

* **Mechanism.** The Senone `dur_mean` of each unit is scaled. The engine asks for
  `rate·dur_mean·d/1000` seconds (0x636873e1). Classes are `vowel`, `stop`, `fricative`,
  `affricate`, `nasal`, `liquid` and `glide`, plus `consonant` for all non-vowels. Phone names
  such as `S` or `AA1` override their class. Keys are not case-sensitive (`Vowel`, `aa1`); any
  other key is an error in `validate_design` (it used to be accepted and silently ignored).
  `base_speed_wpm` is relabelled as base / scale, so application rate requests keep their
  meaning.
* **Unit lookup.** Each Senone record is matched to its unit by (phone, senone index), as the
  engine does (`transform.senone_units`). The table may be in any order: a `senones.csv` sorted in
  a spreadsheet gives exactly the same durations as the stock order.
* **Limit.** The engine repeats voiced frames at most 3× and unvoiced frames at most 2×. Each
  new `dur_mean` is therefore clamped to 0.95 × (3·voiced + 2·unvoiced samples), and the report
  counts the clamped units. Pauses (SIL) are not Senone-driven and do not change.
* **Ranges.** 0.33–3 / 0.6–1.8.

| design | active-speech duration ratio | clamped units |
|---|---|---|
| ×0.7 | 0.702 | 0 |
| ×1.5 | 1.492 | 24 of 3333 |
| ×2.5 | 2.304 (the stretch limit) | many |
| vowels ×1.5 | 1.263 | – |

### 3.3 Vocal tract: `formant_shift`, `formant_warp`, `formant_method`

* **Warp.** `formant_shift` = s maps f → s·f up to a knee at min(6.6 kHz, 6.6 kHz/s). From
  there it runs straight to 10.36 kHz, and above that it is the identity up to Nyquist.
  `formant_warp` is a piecewise-linear [(Hz_in, Hz_out), …] map, applied after the shift.
* **`formant_method='envelope'` (the default).** Each frame's own envelope `|H_f(W⁻¹(ω))|²` is
  refitted with an order-20 LPC. The 6 split-VQ LSF codebooks are retrained by Lloyd iterations,
  started from the warped old codebooks with the same sizes. Every frame is then re-quantised, and
  each frame's gain is reset so its output power stays the same. This is approximate: the RMS
  log-spectral distance to the ideal warped envelope is a median 1.7–1.9 dB (90th percentile
  2.2–2.5 dB).
* **`formant_method='lsf'`.** This is an exact LSF-domain edit: the monotone warp is applied to
  every LSF codebook value. Because the engine sorts the LSF vector, sort(W(v)) = W(sort(v)), so
  this equals warping every frame (checked by `test_lsf_value_warp_equals_frame_warp`). The
  envelope it produces, however, is not the warped envelope:
  * The power of 1/A(z) follows the *density* of the LSFs. |A(0)|² alone changes by about s⁻²⁰.
  * Warping by 0.8, 1.2 or 1.4 moves 30–45 dB of relative power at high frequencies.
  * Measured in the engine: ×1.2 drives the spectral centroid from 395 to 1366 Hz, and ×1.3–1.4
    turns Sam into a 9–10 kHz whistle.
  * The identity segment above 10.36 kHz keeps the top LSF away from the fixed root at z = −1.
    Squeezing that gap is what makes the whistle.
  * Use `lsf` only for small shifts (0.9–1.1).
* **Ranges.** 0.6–1.6 / 0.8–1.3. Apply time is about 8 s for Sam and about 25 s for Mary (the
  child preset).

| design | measured warp α | tilt Δ (dB/oct) | level |
|---|---|---|---|
| ×0.8 (envelope) | **0.791–0.801** | −0.3 | −0.1 dB |
| ×0.9 | 0.904 | −0.2 | −0.2 dB |
| ×1.1 | 1.085 | −0.1 | +0.2 dB |
| ×1.2 | **1.181–1.204** | +0.0 | +0.4 dB |
| ×1.4 | **1.394–1.400** | +0.5 | +0.5 dB |
| Mary ×0.85 | 0.866 | −0.0 | −0.4 dB |
| ×0.9 (lsf) | 0.937 | **−2.8** | −0.3 dB |
| ×1.1 (lsf) | 1.054 | **+1.6**, centroid 395→561 Hz | +0.3 dB |
| ×1.2 (lsf) | 1.140 | +1.2, centroid 395→**1366** Hz | +0.5 dB |

Where a range is shown, the first value was measured with the 300–3500 Hz band (sweep run) and
the second with the default band (§2).

### 3.4 Formant sharpness: `bandwidth_scale`

* **Mechanism.** Narrow gaps between neighbouring LSFs mark spectral peaks. Inside every LSF
  codebook entry (values v₀…v_{d−1}, span S), the internal gaps are remapped as
  g'ⱼ = S·gⱼ^γ / Σ g_k^γ with γ = 1/scale, and every gap is kept at 1.2·10⁻³ or more. The
  first and last value of each entry stay put, so the ordering across splits is unchanged.
  Per-frame gains keep the output power.
* **Exactness.** The edit is exact in that it is defined on the shared entries: every frame is
  the concatenation of edited entries. It is a contrast control, not a literal bandwidth
  multiplier, and the measured ratios are below.
* **Ranges.** 0.25–4 / 0.5–2.

| scale | B1 / B2 / B3 ratio (LPC roots) |
|---|---|
| 0.5 | 0.59 / 0.74 / 0.93 |
| 0.7 | 0.77 / 0.87 / 1.02 |
| 1.5 | 1.22 / 1.13 / 1.07 |
| 2.0 | 1.40 / 1.20 / 1.11 |

### 3.5 Excitation colour: `tilt_db_per_oct`, `excitation_eq`

* **Mechanism.** A real gain G_k is applied to every set-A *and* set-B excitation entry. The
  gain is the tilt around 1 kHz, plus EQ points interpolated on a log-frequency axis. Set B is
  additive (`S_f = S_{f−1} + B_f`, 0x636887a7), so G·S_f = G·S_{f−1} + G·B_f. Every coded voiced
  spectrum of every frame is therefore multiplied by G.
* **Exactness.** Exact on the coded voiced spectra: `test_excitation_gain_is_per_bin_gain_of_every_spectrum`
  checks this on more than 100 set-A and set-B frames. In the output it holds at the
  harmonics; the fold of periods shorter than 256 samples truncates the pulse tails. Unvoiced
  frames (table noise) are not affected.
* **Level.** One common factor keeps the voiced output energy unchanged. That energy is measured
  through every frame's 1/A(z), not on the bare excitation; measuring it on the excitation would
  miss the level by 9–13 dB.
* **Ranges.** tilt ±12 / ±6 dB/oct.

| design | measured LTAS tilt Δ | centroid | level |
|---|---|---|---|
| −4 dB/oct | −3.76 | 395 → 196 Hz | −0.2 dB |
| +4 dB/oct | +2.85 | 395 → 920 Hz | −0.3 dB |
| EQ (250 Hz −6 dB, 2.5 kHz +6 dB) | +1.94 | 395 → 722 Hz | −0.3 dB |

### 3.6 Breathiness (0…1)

* **Mechanism.** The engine has no mixed excitation: a voiced period is one coded pulse, and
  unvoiced frames are table noise. Periodicity therefore lives in the frame-to-frame similarity
  of the pulse spectra. For every voiced frame, the codebooks above a cut-off are re-chosen. The
  cut-off falls from 3.36 kHz to 1.89 kHz as the amount grows, always at a split boundary that
  sets A and B share. Each entry is chosen by the score
  `ln(E_j/E)² + 4(ρ_j − ρ)² + 0.3u`, which combines:
  * explicit energy control: the harmonic part is weakened to 1 − 0.3a, and a random part adds up
    to +4 dB;
  * a target correlation with the previous frame (ρ_j against the target ρ);
  * a random tie-breaker u.
* **Exactness.** Approximate, because the high band is re-coded through split VQ. The low band
  keeps its original codes.
* **Limit.** Set B can only add one entry per split to the running spectrum, so the band
  correlation between consecutive periods falls from about 0.75 to about 0.35, not to 0. A
  version that added "cancel" entries to the free codebook slots was tried and dropped: the
  energy drifted upward by 5–7 dB and decorrelation was no better.
* **Ranges.** 0–1 / 0–0.8. For a full whisper use the `whisper` variant.

| amount | HNR (1.5–4.5 kHz) Δ | tilt Δ |
|---|---|---|
| Sam 0.5 | −0.8 dB | +0.3 |
| Sam 1.0 | −2.4 dB | +0.6 |
| Mary 1.0 | −3.3 dB | +0.8 |

### 3.7 Roughness (0…1) and the stored-period-jitter myth

* **Mechanism.** Every output period copies one source frame; there is no overlap-add
  (0x63671429). A frame's stored gain therefore sets that period's amplitude. Voiced gains are
  multiplied by `10^((σ·n_f + δ·(−1)^f)/20)`:
  * shimmer: σ = 3 dB·amount;
  * alternating strong and weak periods, which is creak or a subharmonic: δ = 1.5 dB·amount.
* **Exactness.** Exact; only the gains change.
* **Ranges.** 0–1 / 0–0.7.
* **Measured shimmer.** 1.33 dB stock → 1.46 at 0.3, 1.79 at 0.6, 2.23 at 1.0.
* **Stored-period jitter has no effect.** Jittering the stored periods does **not** create pitch
  jitter. The engine recomputes every output period from the F0 target (`Lt = sr/F0`, only
  clamped to [Ls/2, 2Ls]). With 15% Gaussian jitter on every stored period, F0 changed by
  < 0.6 % and measured jitter moved 0.030 → 0.043 without scaling with the amount
  (`test_stored_period_jitter_has_no_pitch_effect`).

### 3.8 Loudness: `loudness_db`

* **Mechanism.** Senone `e1 += dB·ln(10)/10`, so the default amplitude sqrt(exp(e1 − e2))
  (0x6368733d) scales by 10^(dB/20). Everything after it is linear.
* **Measured.** −6 dB → **−6.00 dB**. +3 dB → +2.98 dB (Sam already peaks at 32767 in places, and
  the engine clips silently).
* **Ranges.** −30…+20 / −12…+6.

### 3.9 Identity

`name`, `gender` ('male', 'female' or 'neutral'), `age` (TTSAGE: child 6, adolescent 14, adult
30, elderly 70), `speaker` and `style` go into the VcHeader. `age` must be a whole number in
0–200 (the same rule as the Studio's identity editor; the header stores a 16-bit value, so -5 used
to come out as 65531). Every design gets a fresh GUID.
`keep_variants` keeps the base voice's variants: they get fresh GUIDs, the new name, and their
pitch overrides scaled.

### 3.10 Variants and effects (CFG records)

A variant is a listed SAPI mode, or a hidden `\Chr=` tag-only one. The engine applies:

* whisper (type 1);
* one post-filter: FIR (type 2) or all-pole IIR `y = c0·x + Σ c_k·y[n−k]` (type 3). An FIR
  record clears the IIR flag and vice versa;
* one reverb preset 1–7 (type 4);
* monotone (type 5, front end).

`variant_effects` therefore combines effects as follows:

* all FIR parts by convolution (exact);
* all IIR parts by multiplying their denominators (exact);
* an IIR mixed with FIRs by converting it to a 256-tap impulse response (approximate).

The filters are designed with numpy:

* `bandpass_fir`: Kaiser-windowed sinc;
* `design_fir`: frequency sampling of dB points;
* `resonator_iir`: two-pole, peak gain 1.

Effect names: `telephone`, `radio`, `megaphone`, `tinny`, `muffled`, `pipe`, `robot`,
`robot2`, `comb`, `hall`, `room`, `stadium`, `space`, `whisper`, `monotone`. Parametric forms:
`reverb:N`, `bandpass:LO:HI[:TAPS]`, `lowpass:HZ`, `highpass:HZ`, `resonator:HZ:BW`,
`gain:DB`. A variant can also override `pitch_scale` / `base_pitch_hz` / `base_speed_wpm`
(measured: ×1.3 → F0 ×1.314). The engine accepts 127-tap FIRs.

Parameter ranges (a `ValidationError`, and an `error:` line from `validate_design`, otherwise):
frequencies inside (0, Nyquist), a band-pass with 0 ≤ LO < HI, 1–1023 taps, a resonator
bandwidth of 1 Hz to Nyquist, `gain:DB` within −60…+40 dB. Every FIR or IIR part, including raw
coefficient dicts and the combined filter, goes through `check_filter`: coefficients must be
finite, an FIR may not amplify any frequency by more than +60 dB, and an IIR needs c0 ≠ 0 and
all poles strictly inside the unit circle. An unstable IIR (for example a resonator with a
negative bandwidth) blows up to full-scale noise in the engine.

The table below was measured on Mike. Band columns are the change in each band's share of the
spectrum.

| effect | records | <300 Hz | 300–3400 | >3400 Hz | level | F0 p5/p95 |
|---|---|---|---|---|---|---|
| telephone | fir[127] | −8.4 | +1.7 | −20.9 | −3.1 | 96/150 |
| radio | fir[127] | −7.0 | +1.6 | −2.7 | −2.2 | 96/149 |
| megaphone | fir[127] | −23.5 | +1.9 | −22.8 | −3.9 | 98/146 |
| tinny | fir[63] | −18.1 | +0.7 | +10.2 | −9.4 | 98/145 |
| muffled | fir[127] | +0.7 | −0.3 | −55.9 | −0.6 | 91/142 |
| pipe | iir[3] | −6.0 | +1.5 | −40.7 | −14.3 | 98/149 |
| robot | reverb 1 + monotone | −0.6 | +0.2 | +2.6 | −3.2 | 100/(comb) |
| robot2 | reverb 7 + monotone | +0.3 | −0.2 | −0.3 | +0.3 | 101/153 |
| hall / stadium / space | reverb 3 / 5 / 6 | ≈0 | ≈0 | ≈0 | −2.8 / −0.5 / −1.2 | – |
| whisper | whisper + fir[3] | −33.0 | −8.3 | +16.0 | −4.9 | unvoiced |
| monotone | monotone | −0.2 | +0.1 | −0.1 | −0.0 | **111/115** (base 93/144) |

Base F0 p5/p95 is 93/144 Hz.

## 4. Presets (`voiceforge.ms.presets`)

`P.names()`, `P.get(name, **overrides)` and `P.describe(name)` give access to the presets.
`PRESET_INFO[name]['mode']` says which mode gives the intended sound: the voice itself, or one
of its variants (the engine applies effects only to variant modes). All 13 presets validate and
render in the real engine: `test_ms_presets` with `VOICEFORGE_FULL_PRESETS=1` (about 5 minutes);
the default engine run covers 5 of them. The renders and the `.vce`/`.cfg` files are in
`demo/B3/presets/<name>/`.

| preset | base | design | mode | F0 ratio | warp α | duration | level | variant level |
|---|---|---|---|---|---|---|---|---|
| child | mary | pitch 1.7; formants 1.22; speed 0.95; tilt 0.5 | voice | 1.687 | 1.227 | 0.944 | +1.0 dB | – |
| giant | mike | pitch 0.6; formants 0.78; speed 1.25; bw 0.85; tilt -1.5; loud 1 | voice | 0.604 | 0.777 | 1.258 | -1.1 dB | – |
| elder | mike | pitch 0.93; formants 0.97; speed 1.18; tilt -1; breath 0.35; rough 0.55 | voice | 0.922 | 0.980 | 1.190 | +0.1 dB | – |
| robot | sam | pitch 0.95; speed 1.05; bw 0.6; variants: Robot [robot, gain:2]; Android [robot2] | Robot | 0.981 | 1.016 | 1.060 | -0.1 dB | +0.7 dB |
| whisper | mary | speed 1.08; tilt 1; breath 0.8; variants: Whispering [whisper, gain:12] | Whispering | 0.974 | 1.010 | 1.070 | +0.4 dB | -4.6 dB |
| telephone | mike | variants: on the Phone [telephone, gain:3] | on the Phone | 1.000 | 1.000 | 1.000 | +0.0 dB | -0.1 dB |
| radio | mike | tilt 0.5; variants: on the Radio [radio, gain:2]; Megaphone [megaphone, gain:2] | on the Radio | 1.002 | 1.000 | 1.000 | -0.1 dB | +0.1 dB |
| chipmunk | mary | pitch 2; formants 1.35; speed 0.8; tilt 1 | voice | 1.993 | 1.357 | 0.797 | +1.5 dB | – |
| deep-narrator | mike | pitch 0.78; formants 0.9; speed 1.12; bw 0.85; tilt -1.5; loud 1; variants: in the Hall [hall] | voice | 0.777 | 0.925 | 1.122 | -0.3 dB | – |
| alien | sam | pitch 1.3; bw 0.6; rough 0.3; warp 500→800, 1500→1300, 2500→3100, 4000→4300; variants: Transmission [pipe, reverb:2] | voice | 1.356 | 1.104 | 0.997 | +1.7 dB | – |
| ghost | mary | pitch 0.9; speed 1.3; tilt -1; breath 1; variants: Haunting [whisper, gain:12, space]; Echo [stadium] | Haunting | 0.891 | 1.002 | 1.297 | -0.6 dB | -5.4 dB |
| monster | mike | pitch 0.5; formants 0.72; speed 1.3; tilt -2; rough 0.8; loud 1 | voice | 0.483 | 0.725 | 1.305 | -1.1 dB | – |
| cartoon | sam | pitch 1.4; formants 1.12; speed 0.88; tilt 0.5 | voice | 1.441 | 1.117 | 0.878 | +1.7 dB | – |

Measured against the stock base voice (warp with the default band). Breathy presets measure F0
less reliably (elder, whisper, ghost). The alien preset uses a non-uniform `formant_warp`, so its α
is only indicative.

## 5. Encoder (`voiceforge.ms.encoder`)

### 5.1 Algorithm

1. **`analyze(pcm, sr)`** proceeds in five steps:
   * YIN F0, with the search bounded by the period range. A looser threshold without a bound
     locks onto T/3 of Mike's 140 Hz units, because of strong F1 ringing near 400 Hz.
   * A pulse-train fallback for frames YIN leaves unvoiced, from the order-20 LPC residual
     envelope.
   * Pulse marks linked by dynamic programming along the period guide. For whole takes (1 s or
     more; adapt analyses each recording whole) the candidates are zero-frequency-filter epochs
     (`analysis.zff_epochs`), shifted by the take's median distance to the residual-energy peak
     and linked inside each voiced region by chains that may restart after a missed epoch. For
     unit-length snippets they are the residual-envelope peaks with locally normalised
     strengths (§7.3 has the comparison).
   * Voicing per period from waveform similarity with the neighbouring period. Undecided periods
     are settled closed-loop: they stay voiced only if pulse coding reaches 5 dB on the frame.
     The bound matters here too, since a pulse every 50 samples fits noise well.
   * Frames start a voice-specific offset before each pulse. The stock voices' decoded excitation
     peaks a median 10 (Sam), 21 (Mary) and 20 (Mike) samples after the frame start, so the
     offset is searched among median + {−6, −3, 0, +3} by a quick closed-loop encode.
2. **LSF.** Pitch-synchronous LPC (Hamming window, 2.5 periods, 320–1024 samples) → LSF → split
   VQ. With `refine_lsf` the encoder also tries the 3 nearest entries per split, closed-loop.
3. **Voiced frames.** The target is the input minus the zero-input response of 1/A(z) from the
   *decoded* past.
   * Every packed-spectrum bin's basis pulse is folded into L samples (0x6368864b) and filtered,
     giving an L × 512 matrix per frame. Each codebook entry's exact output contribution is
     therefore known.
   * Codes are chosen by coordinate descent over the splits (greedy start, then 2 passes), with
     the optimal gain for the whole frame, on top of the running set-B spectrum.
   * Round 3 runs this in batches: every codebook entry is folded once per period length, all
     13 LSF candidates of a frame (the nearest entries and each single-split alternative) are
     filtered and searched together (float32 search, exact float64 gain and error), and the best
     alternatives of several splits are then tried together. The impulse responses come from an
     FFT and are checked against the filter recursion (a pole on or outside the unit circle,
     which float32 coefficients can produce, is computed by the recursion as the decoder runs it).
     The refinement is greedy frame by frame, so the refined unit is kept only when its
     segmental SNR is not below the plain encode's.
   * The set rule is the engine's: set B when the previous frame is voiced.
4. **Unvoiced frames** get the energy-matching gain. The runtime noise position is unknown, so
   their waveform cannot be matched.

### 5.2 Resynthesis benchmark (decode → encode → decode, 210 random units per voice)

Both decodes start at noise position 0 with zero filter memory. "Voiced segSNR" is the segmental
SNR (256-sample segments, clamped to [−10, 35] dB) over the samples of the original's voiced
frames. It is computed for units whose voiced share is above 20%, which is 175–187 per voice.
"Known frames" gives the encoder the original frame lengths: an upper bound for the pitch-mark
analysis, but the excitation and LSF search are the same.

| voice | frames | voiced segSNR mean | p10 | p25 | median | p75 | p90 | units | all-sample segSNR mean | waveform SNR median |
|---|---|---|---|---|---|---|---|---|---|---|
| Sam | analysed | **14.6** | 9.4 | 12.9 | **15.2** | 18.0 | 20.4 | 187 | 13.0 | 12.3 |
| Sam | known | **17.9** | 14.1 | 16.1 | **17.9** | 20.0 | 21.5 | 187 | 16.3 | 16.5 |
| Mary | analysed | **18.9** | 11.5 | 15.4 | **20.5** | 23.1 | 26.1 | 178 | 16.2 | 10.4 |
| Mary | known | **23.3** | 17.5 | 21.2 | **24.1** | 26.8 | 28.3 | 178 | 19.9 | 21.7 |
| Mike | analysed | **13.5** | 7.7 | 11.3 | **14.0** | 16.3 | 18.8 | 175 | 11.5 | 7.8 |
| Mike | known | **19.3** | 15.4 | 17.3 | **19.3** | 21.2 | 23.1 | 175 | 16.7 | 17.4 |
| Sam | analysed, round 3 | **14.4** | 9.1 | 12.1 | **15.2** | 17.3 | 19.1 | 178 | 12.1 | 11.2 |
| Mary | analysed, round 3 | **19.2** | 10.8 | 15.4 | **20.1** | 23.9 | 26.1 | 177 | 16.3 | 11.1 |
| Mike | analysed, round 3 | **12.9** | 7.1 | 11.0 | **13.9** | 16.0 | 17.6 | 180 | 11.1 | 7.8 |

The ≥ 15 dB target is met with known frames on all three voices (p10 ≥ 14 dB), and with the
encoder's own pitch analysis on Mary (mean 18.9 dB) and, at the median, on Sam (15.2 dB; mean 14.6 dB).
It is **not met** on Mike (median 14.0 dB, mean 13.5 dB with analysis). The remaining 3–6 dB gap to known frames comes from
pitch-mark and voicing errors in short, low-F0 or mixed units. Isolated stock units are 50–200 ms
snippets cut out of context.

Cross-voice encoding of a whole unit works as well as same-voice encoding: Mary's AA1 unit
encoded into Sam's codebooks reached 17.7 dB waveform SNR. Spans cut out of continuous
recordings by DTW alignment (§7) came out at a 5.0 dB median in round 2, because of boundary errors
and because those spans were not unit-shaped; round 3 cuts them on whole pitch periods from
zero-frequency-filter marks and reaches 7–11 dB (§7.3).

Throughput was about 0.6–1 s per unit with `refine_lsf` (3–4 minutes per 210 units). The round-3
encoder ("round 3" rows, another random draw of 210 units, seed 0) codes the same within ±0.6 dB
at about 0.5–0.6 s per unit in one process and 0.12–0.14 s per unit (wall clock) with
`encode_units` on 8 worker processes: 27–31 s per 210 units.

### 5.3 `replace_unit` / `replace_units`

The function:

* refuses a recording whose speech level is below −60 dBFS (silence, a muted microphone), naming
  the unit, before anything changes. Normalising silence would otherwise turn the encoder's noise
  floor into a loud burst (a silent take used to get a default amplitude near 10⁷);
* encodes the audio with the voice's codebooks;
* sets the unit's Senone `e2 = ln(mean square) + e2_offset(voice)`. `e2` behaves like the
  unit's own log energy (Sam: e2 − ln ms = 0.26 median, correlation 0.76), so the replaced unit
  plays at the level its `e1` asks for. First, the new unit's frame gains are scaled so that its
  decoded power is the one the old `e2` stands for. The played level, sqrt(exp(e1 − offset)), is
  the same either way, but the stored default amplitude sqrt(exp(e1 − e2)) keeps its old value
  instead of growing with the recording's attenuation. As a last guard it is capped at 4× the
  larger of the voice's median amplitude and the old one;
* clamps `dur_mean` into the new unit's repetition range;
* gives a stock voice a fresh GUID and the name "… Custom".

Records are paired with units by (phone, index) here too (`e2_offset`), so the order of the Senone
table does not matter.

Input scaling (`prepare_signal`): integer samples are int16 values. Floating-point samples are
full-scale 1.0 (as `wavio.read_wav` returns them), also when a float WAV peaks above 1.0 (logged).
Only floats peaking above 16 (+24 dBFS) are taken to be on the int16 scale, as the decoders' own
outputs are. Pass `full_scale=` (for example 32768.0) to say it explicitly. NaN or infinite samples
are refused.

Verified in the engine (`test_replaced_unit_is_heard`, demo in `demo/B3/replace/`): Sam's
IY1 units in "Keep it. Please keep the green leaf." were replaced by Mary's renditions.

| Sam IY1 unit (Mary unit) | segment (samples) | envelope distance new → Mary | new → old Sam | old Sam → Mary | F2 old → new (Hz) |
|---|---|---|---|---|---|
| 2385 (2449) | 2655–5136 | **2.9 dB** | 7.4 dB | 8.5 dB | 2045 → 2533 |
| 2351 (2487) | 23757–27553 | **2.0 dB** | 6.8 dB | 7.4 dB | 1915 → 2365 |
| 2385 (2449) | 30875–33421 | **3.1 dB** | 7.4 dB | 8.5 dB | 2051 → 2357 |
| 2402 (2494) | 41011–43503 | **1.7 dB** | 6.0 dB | 6.8 dB | 2191 → 2582 |
| 2350 (2458) | 46722–50066 | **3.0 dB** | 6.6 dB | 8.2 dB | 1895 → 2400 |

The engine output before the first replaced segment (2655 samples) is bit-identical to stock Sam.
In every replaced segment, the spectral envelope (mean-removed average LPC envelope, RMS over
215–8600 Hz) is 2-4 times closer to Mary's unit than to Sam's original, and F2 rises to Mary's
2.4-2.6 kHz. The engine still re-pitches and re-times the new unit to Sam's prosody, as it does for
every unit. The units were encoded with Sam's codebooks at 17-21 dB waveform SNR (one mostly
unvoiced unit at 0 dB, where noise cannot be waveform-matched).

### 5.4 `retrain_codebooks`

* **`mode='extend'` (the default).** Each excitation codebook gets up to 255 − n new entries,
  which are k-means centres of the target units' spectra (set A: absolute, set B: differences).
  Only those units are re-encoded. Existing entries are untouched, so every other unit stays
  bit-identical (`test_retrain_extend_keeps_other_units`). The LSF codebooks are full at 256
  entries and are kept.
* **`mode='full'`.** Lloyd refinement of all codebooks from all units, then re-encoding of
  everything. That takes 20–40 minutes for a stock voice, and a subset is refused.

## 6. Limits of the codebook-domain approach

* Unvoiced frames take no spectral shaping except through their LSFs. Excitation EQ, tilt and
  breathiness act on voiced frames only.
* Pitch range: the front end's F0 contour shape, accents and declination is engine code. A design
  scales it (`base_pitch_hz`) or flattens it (monotone), but cannot reshape it.
* Durations beyond 3× voiced or 2× unvoiced of the stored unit come out shorter than requested.
  Periods should stay within an octave of the F0 the engine will ask for; `period_scale` handles
  this.
* LSF order (20), sample rate (22050 Hz) and FFT size (512) are fixed by engine stack buffers.

## 7. Adaptation: `adapt_voice(voice, [(pcm, sr, text), ...], strength=1.0)`

Every user-facing parameter, with its range and a one-line help text, is in
`voiceforge.ms.encoder.ADAPT_PARAMS` (the GUI builds its tooltips from it):

| parameter | default | what it does |
|---|---|---|
| `strength` | 1.0 | how far the whole voice moves toward the recordings (0..2) |
| `per_class` | on | shift the spectrum of every phone class (vowels, nasals, ...) toward the recordings |
| `adapt_speed`, `adapt_level` | on | match the speaking rate and the loudness |
| `replace_units` | off | cut the recordings into the engine's units and put them into the voice (§7.1) |
| `blend` | 1.0 | for the recorded units: 0 = converted stock unit, 1 = the recorded unit |
| `quality_threshold` | 0.7 (was 0.5; §7.5) | recorded units scoring below this keep the converted stock unit |
| `noise_gate` | on | a light spectral gate for steady room noise (clean takes pass unchanged) |
| `smooth_joins` | on | match level, tilt and spectrum at the edges of each recorded unit |
| `check_transcripts` | on | leave out a take that does not say its transcript (§7.5) |
| `workers` | 0 (auto) | processes that encode units in parallel |

`progress(fraction, message)` is called throughout and `cancel` (a callable or a
`threading.Event`) stops the work with `AdaptCancelled`; the input voice is never modified.
Engine renders (in memory and in `<work folder>/adapt_cache`), recording analyses, encoded units
and the designed voice are cached, so a re-run with another blend or threshold reuses them.
`report['timing']` lists the seconds per stage.

0. **Recording checks.** Each recording (an optional fourth tuple item, such as the file name,
   labels it in messages) is refused with a `ValidationError` naming it when:
   * its speech level is below −50 dBFS (a dead or muted microphone);
   * it has fewer than 50 voiced 5 ms pitch frames (no voiced speech, for example noise only);
   * it has less than 0.5 s of speech.

   A silent take used to produce a drastically altered voice (pitch ×0.3, formant 0.7,
   −20 dB) that validated cleanly. Weak recordings are used with a warning: below 16 kHz, or a
   background within 25 dB of the loudest speech. With `noise_gate` each recording also goes
   through `analysis.noise_gate` before the per-class and unit steps: the background spectrum is
   the mean of the quietest 15 % of 23 ms frames, each bin gets a Wiener-style gain (6 dB
   over-subtraction, at most 12 dB of reduction, smoothed over 3 bins and with a 30 ms release),
   and a take whose background is more than 65 dB down, or which has digital silence between the
   words (an engine render, a take gated already), passes unchanged. The global estimates use the
   recordings as they are.
1. **Global stage.** The base voice renders every text in the real engine. Every comparison is
   made over the recording's own band. The render goes through the recording's sample rate and
   back, as the recording did. Tilt and formants are measured only up to 0.45 × that rate (and at
   most 8000 / 5500 Hz). Then:
   * the F0 median ratio sets `pitch_scale`;
   * the envelope warp over 300–3500 Hz (searched within 0.7–1.5) sets `formant_shift`;
   * the LTAS tilt difference sets `tilt_db_per_oct`;
   * the speaking-rate ratio sets `speed_scale`;
   * the active-level difference sets `loudness_db`.

   The speaking rate is the ratio of speech-only time: 20 ms frames above one activity threshold
   for both signals. That threshold is −40 dB from the peak, raised to 10 dB above the noisier
   signal's background (`analysis.speech_threshold_db`, at most −20 dB). Each recording's ratio is
   limited to 0.7–1.4, and the recordings are combined by the median. F0 and warp are weighted
   geometric means (weight: voiced frames). Tilt and level are weighted means. Each value is
   scaled by `strength` in the log domain and applied with `apply_design`.
2. **Per-class LSF mapping.** The adapted voice renders the texts again. Each render is aligned
   to its (gated) recording by DTW on 5 ms mel cepstra with deltas, normalised per utterance
   (`encoder._align_path`, the same alignment as the unit step; it replaced 10 ms LPC cepstra,
   §7.3). The engine's own phone segments come from the `--dump-segments` dump. Within them,
   aligned 10 ms frame pairs give a mean LSF difference per phone class. Every frame of every
   unit of that class is shifted by it, re-quantised, and level-compensated (each frame keeps its
   output power for the voice's average excitation). Recordings below 16 kHz are left out of
   this step, because their LSFs describe a different band than the voice's. For 16 kHz or
   more, LSFs above 0.95 × the band edge are not shifted. At 16 kHz the shifts of the lower
   LSFs agree with those from the same speech at 22.05 kHz.
   **Transcript check** (`check_transcripts`, before this step whenever it or the unit step runs;
   §7.5). Each recording is aligned to the adapted voice's render of its own text and to renders
   of six unrelated sentences, and its frames are compared with phone templates cut from those
   renders. A take that matches its own text less than 15 % better than unrelated text is left
   out of this step and the unit step, the global design is made again without it, and the report
   and a warning name it.
3. **`replace_units=True`: the speaker's own units** (§7.1).

Estimates beyond the range a design step accepts are limited, with a warning. The limits are
pitch 0.3–3.5, formant 0.65–1.55, tilt ±10 dB/oct, speed 0.4–2.5 and loudness −20…+10 dB. A warp
estimate at its search bound also gives a warning. So do recordings whose speaking rates differ by
more than 25 %, and recorded units that fell back. Warnings are logged (the CLI prints them) and
listed in `report['warnings']`.

### 7.1 Using the recordings as units

Round 2 replaced every unit the engine used for a text by the DTW-aligned stretch of the
recording (the longest occurrence). It was slow (151.5 s for three sentences, two thirds of it in
the unit encoder) and sounded poor: the stretches came from whole-sentence alignment, were cut
anywhere inside a pitch period, were coded at a 5 dB median waveform SNR, and every join between a
recorded unit and a stock one was audible. The round-3 unit step:

1. **Guided prompts** (`voiceforge.ms.adapt_script`, §7.2). The prompts are chosen so that the
   units typical MS Agent text uses most are recorded, and for each prompt the engine's exact
   unit list is known in advance. Any text works; the guided ones cover the most per word spoken.
2. **Unit-level alignment.** The adapted voice's render of each text comes with its segment dump:
   the exact list of units and their sample ranges. The recording is aligned to that render by
   DTW on 5 ms mel cepstra (26 mel bands up to the recording's band edge, 13 cepstra + deltas,
   mean and variance normalised per utterance, a small penalty on non-diagonal steps), and every
   unit boundary of the render is mapped into the recording through the path.
3. **Pitch marks by zero-frequency filtering.** Each recording is analysed as a whole:
   `analysis.zff_epochs` (Murty and Yegnanarayana 2008: two zero-frequency resonators with trend
   removal over 1.5 periods, positive-going zero crossings, polarity chosen by where the LPC
   residual is larger), each epoch moved onto the residual-energy peak within 12 % of a period,
   linked inside the YIN-voiced regions by a dynamic programme that may start a new chain after a
   missed epoch. Each unit's stretch is then snapped to the nearest frame boundaries of that
   analysis (`Analysis.slice`), so a unit holds whole pitch periods; before, the remainder of a
   period at each end became a burst of noise.
4. **Encoding.** Up to two occurrences per unit (the best by a pre-score of alignment cost,
   duration ratio, relative level and distance from the noise floor) are encoded in parallel
   worker processes (`encoder.encode_units`), each with the pulse offset chosen closed-loop.
5. **Quality score and fallback.** Each candidate gets a score 0..1, the weighted geometric mean
   (`SCORE_WEIGHTS`) of:

   | part | weight | 1.0 when | 0 when |
   |---|---|---|---|
   | align | 1.0 | DTW cost ≤ 1.2 × the prompt's median | ≥ 2 × |
   | duration | 1.0 | recorded / engine length within 0.66–1.5 | beyond 0.38–2.6 |
   | level | 0.7 | level relative to the prompt within 8 dB of the engine's | 18 dB off |
   | noise | 0.7 | 20 dB or more above the recording's noise floor | 6 dB |
   | fidelity | 1.0 | coded at ≥ 8 dB voiced segmental SNR (unvoiced part: ≤ 8 dB spectral distance) | 0 dB / 16 dB |
   | spectrum | 1.5 | mean mel cepstrum within 1.3 × its phone class's median distance to the engine's unit | 2.2 × |
   | voicing | 1.0 | voiced share within 0.3 of the engine's unit | 0.75 off |
   | content | 3.0 | the recording sounds like this phone here: phone-template mismatch at most 0.4 of the way from the take's own level to an unrelated sentence's (averaged over the unit and two units on each side) | 0.9 of the way (§7.5) |

   The better candidate of each unit is used when its score reaches `quality_threshold`;
   otherwise the converted stock unit stays. `report['units']` lists every unit with its score,
   parts, SNR, recording and time, and `report['rerecord']` the prompts whose units fell back,
   worst first; a take the transcript check left out is listed there too, with `reason`
   'transcript' (the others have 'score').
6. **Joins** (`smooth_joins`, `encoder.smooth_unit_edges`). The first and last 30 ms of each
   recorded unit (at most 40 % of it) move toward the converted stock unit it replaces, ramped
   from full weight × 0.7 at the very edge to nothing inside: the LSFs are interpolated toward the
   mean LSFs of the stock unit's edge, the remaining tilt difference of the decoded edges
   (dB/oct, 300–5000 Hz) is applied to the edge envelopes by an LPC refit, and the edge level
   relative to the unit's mean is matched (at most ±6 dB). The middle is untouched. Every unit
   joins any other unit at run time, so the stock unit it replaces is the best available model of
   how its edges should look.
7. **Blend** (`encoder.blend_units`). Between 0 and 1 the frames of the unit with the larger
   weight are kept and each frame's LSFs and level are interpolated with the other unit's frame
   at the same relative time; the excitation switches at 0.5.
8. **Install.** The unit's Senone level is fitted as in `replace_units` (§5.3).

### 7.2 Guided recording script (`voiceforge.ms.adapt_script`)

`make_script(voice, n=20)` returns a `Script` of `n` prompts, each with the engine's exact unit
list, the units it adds and the usage share they carry; `save_script` / `load_script` keep it as
JSON and `Script.text()` numbers the prompts for reading. The parameters with help texts are in
`adapt_script.SCRIPT_PARAMS`.

1. **Corpus** (`corpus(n=3000)`). Half of it is generated: sentences in the register of desktop
   assistant characters (greetings, offers of help, instructions, notifications, questions)
   filled from 40 original templates (`agent_sentences`, about 1200 distinct). The other half is
   harvested at run time from text already on the computer: the docstrings of the Python standard
   library (`harvest_sentences`; readable sentences of 4–22 words, letters and simple punctuation
   only). VoiceForge's own manual is harvested only to top up when the library's sources are
   missing (a frozen build): it changes whenever VoiceForge is edited, and with it the corpus,
   the prompts and the coverage figures (in review a script's held-out figure moved by 2–3
   points between two runs on one afternoon). Nothing harvested is shipped; `coverage['corpus_id']`
   identifies the corpus a script was chosen from.
2. **Usage** (`unit_usage(voice)`). Every corpus sentence is rendered by the original engine with
   the segment dump, 40 sentences per render with a `\Mrk=n\` bookmark before each and four
   renders at a time; the bookmarks split the dump into sentences (equal to single renders,
   `test_batched_unit_lists_are_exact`). 3000 sentences take 25–27 s per voice and are cached in
   `<work folder>/adapt_cache` per tree (Mary and Mike share one; Sam has his own). Both halves of
   the corpus weigh the same. Without the engine the offline front end gives approximate lists.
3. **Choice** (`make_script`). Greedy weighted set cover over the readable corpus sentences (5–14
   words): each step takes the sentence whose units carry the most usage per unit spoken, a unit
   counting fully the first time it is covered and 0.35 the second time (so that some units get a
   second take to choose from), divided by (units + 10). 20 % of the corpus is held out, and the
   usage weights of the greedy choice are counted on the other 80 % only. (Round 3 first counted
   them over the whole corpus, hold-out included, which read the held-out figure about 1.5 points
   too high; `test_heldout_does_not_leak`.)

Coverage = the usage-weighted share of unit occurrences in typical text whose unit is recorded.
"Random" = the same number of readable sentences drawn at random from the same pool and measured
on the same held-out sentences (mean and 95th percentile of 200 draws; `make_script` reports them
as `heldout_random_mean`/`_p95` and `heldout_other_random_mean`/`_p95`, 50 draws by default).
Measured 2026-12-01 (corpus `43ccbdd1c618`; two runs gave the same figures):

| voice | prompts | coverage (corpus) | held-out, all | random, all (mean / p95) | held-out, harvested text only | random, harvested (mean / p95) |
|---|---|---|---|---|---|---|
| Sam | 10 | 40.9 % | 41.7 % | 29.5 / 34.1 % | 26.4 % | 25.3 / 30.0 % |
| Sam | 20 | 57.5 % | 57.4 % | 46.0 / 50.4 % | 42.5 % | 40.1 / 44.7 % |
| Sam | 40 | 74.8 % | 74.9 % | 64.2 / 67.1 % | 63.2 % | 57.3 / 61.1 % |
| Sam | 80 | 88.4 % | 88.0 % | 79.9 / 82.0 % | 81.5 % | 73.5 / 76.3 % |
| Mary | 10 | 39.2 % | 39.5 % | 28.6 / 33.5 % | 24.3 % | 24.3 / 29.0 % |
| Mary | 20 | 56.6 % | 56.8 % | 44.8 / 49.0 % | 41.6 % | 38.7 / 43.1 % |
| Mary | 40 | 73.3 % | 72.8 % | 62.9 / 65.9 % | 61.4 % | 55.9 / 59.6 % |
| Mary | 80 | 87.9 % | 87.4 % | 78.8 / 80.9 % | 80.8 % | 72.4 / 75.2 % |

On typical text as a whole (half assistant-style sentences) the guided prompts cover 8–12
points more than random ones, well above the random 95th percentile. On text of another kind
(the harvested sentences alone) 10–20 guided prompts are only 0–3 points better than random
sentences, inside the random spread; 40–80 prompts are 5–9 points better. So the honest claim
for the GUI is "covers about X % of the sound units in typical assistant text", not of any text.
The unit list is per tree: a script made for Sam is no use for Mary (`make_script` refuses a
usage table of another tree).

### 7.3 Measurements: before and after the round-3 overhaul

Setup: the "speaker" is another stock voice rendered by the real engine (Mary's renders for
adapting Sam, Sam's for adapting Mary), so every number below can be reproduced and the true unit
boundaries are known. The base voice's 20-prompt guided script (§7.2) is spoken by the speaker;
the adapted voice is then compared with the speaker on 8 *held-out* corpus sentences that no
prompt contains. "Before" is the round-2 code (`replace_units=True`, the same recordings), run
unchanged. Scripts: `build_tmp/A2-adapt/experiment.py`, `eval_variants.py`, `eval_align.py`,
`eval_marks.py`, `bench_encoder.py`; results next to them. All runs share the machine with other
work, so times are ±20 %.

**Speed.**

| job | before | after | |
|---|---|---|---|
| encode one stock unit (`refine_lsf`, serial; 40 random units) | Sam 1.06 s, Mary 1.34 s | Sam 0.57 s, Mary 0.61 s | the batched search, cached entry waveforms |
| the same, 8 worker processes (wall clock per unit) | – | Sam 0.11 s, Mary 0.09 s | 10–15 × the round-2 serial time; not reproduced in review (4–5 ×, machine 63 % busy), see §7.5 |
| adapt, 3 recordings (22 s of speech), `replace_units`, cold | 151.5 s | 65.6 s (2.3 ×; unit stage 24.5 s instead of 98 s, its units at 10.6 dB instead of 5.1 dB) | |
| the same again with another `blend` (warm caches) | 151.5 s | 25.8 s (5.9 ×) | renders, design, analyses and encodes reused |
| adapt Sam to Mary, 20 guided prompts, `replace_units`, cold | 722.8 s | 146.8 s | 4.9 × |
| the same with another `blend` or without smoothing (warm) | 722.8 s | 55–76 s | 10–13 × |
| adapt Mary to Sam, 20 guided prompts, cold | 681.5 s | 162.0 s | 4.2 × |

In a cold run the unit stage itself (alignment, 650 encodes of up to two takes per unit,
scoring, installing) takes 74–93 s, of which 50–66 s is encoding on 8 processes; most of the
rest of the cold time is `apply_design` (transform, 20–35 s) and the two per-class power passes.
The vectorised analysis functions (YIN, LPC envelopes, formants, residual envelope, cepstra, DTW)
give the same results as before (tests compare them) at 2–6 × the speed.

**Unit encoding and alignment.**

| measure | before | after |
|---|---|---|
| unit boundaries vs the speaker's true phone boundaries (18 sentences, 1380 boundaries; Sam's render adapted by the global design aligned to Mary's) | median 11.6 ms, mean 14.8 ms, 71 % within 20 ms | median 8.8 ms, mean 11.9 ms, 82 % within 20 ms |
| the same with stock Sam's render (no global design; not what adapt aligns to, shown for completeness) | median 12.7 ms, 70 % within 20 ms | median 11.5 ms, 71 % within 20 ms |
| share of the speech in voiced frames (whole takes; YIN says 53–63 %) | 13–24 % | 49–56 % |
| 40 random 60–160 ms spans of whole takes coded with Sam's codebooks: waveform SNR median, L&H male / L&H female / TruVoice / Mary | −2.6 / −2.4 / −2.4 / −1.2 dB | 8.9 / 16.8 / 10.5 / 11.4 dB |
| ... of these, spans coded mostly voiced | 11 / 14 / 11 / 18 of 40 | 34 / 37 / 34 / 34 of 40 |
| recorded units used by adapt: waveform SNR median (Sam ← Mary / Mary ← Sam) | 4.4 / 3.5 dB | 9.9 / 7.3 dB (voiced segmental SNR 17.2 / 11.5 dB) |

On whole takes the old pulse marks (residual-energy peaks linked by one dynamic-programming chain
over the take) left most of the voiced speech in unvoiced frames, which the codebooks can only
fill with noise. Zero-frequency-filter epochs, linked inside each voiced region with chains that
may restart, and shifted by the take's median distance between the zero crossing and the residual
peak (+11 samples for Mary, −5 for Mike, −47 for Sam), fix it. On isolated stock units (snippets
without context) the residual peaks remain better (by 4–5 dB on units over 0.25 s), so
`analyze(marks='auto')` uses the zero-frequency filter only for signals of 1 s or more.

**Sounding like the speaker, and the joins.** "Cepstral distance" is the DTW distance on 10 ms
LPC cepstra that the adapt reports use (lower = closer to the speaker). "Join" columns: at each
boundary between two non-silent units of the held-out renders, the level difference and the
mean-removed LPC-envelope difference between the 20 ms on either side (`analysis.join_distances`;
natural phone changes are included, so compare rows, not absolute values). "Mixed" joins are
those between a unit the prompts recorded and one they did not.

**Sam adapted to Mary** (20 guided prompts spoken by the target voice; 8 held-out sentences)

| voice | time (s) | units used | unit waveform SNR median (dB) | voiced segSNR median (dB) | cepstral distance to the speaker | join level jump, all / mixed (dB) | join shape change, all / mixed (dB) |
|---|---|---|---|---|---|---|---|
| stock base voice |  |  |  |  | 1.002 | 5.52 / 5.30 | 6.39 / 6.50 |
| global + per-class only (no units) | 33.5 |  |  |  | 0.921 | 6.31 / 6.45 | 6.51 / 6.51 |
| before: round-2 replace_units | 722.8 | 514 | 4.4 |  | 0.899 | 7.02 / 6.91 | 6.23 / 6.69 |
| after: round-3, blend 1 | 146.8 | 522 | 9.9 | 17.2 | 0.816 | 6.15 / 6.46 | 6.28 / 6.57 |
| after, without join smoothing (warm re-run) | 55.5 | 522 | 9.9 | 17.2 | 0.809 | 6.07 / 6.29 | 6.32 / 6.73 |
| after, blend 0.5 (warm re-run) | 76.4 | 522 | 9.9 | 17.2 | 0.851 | 5.99 / 6.36 | 6.32 / 6.54 |

Round 3: 527 units scored, 5 fell back, 650 takes encoded (49.6 s on 8 processes), unit stage 73.8 s, score median 0.993.

**Mary adapted to Sam** (20 guided prompts spoken by the target voice; 8 held-out sentences)

| voice | time (s) | units used | unit waveform SNR median (dB) | voiced segSNR median (dB) | cepstral distance to the speaker | join level jump, all / mixed (dB) | join shape change, all / mixed (dB) |
|---|---|---|---|---|---|---|---|
| stock base voice |  |  |  |  | 1.008 | 7.20 / 6.78 | 6.74 / 6.70 |
| global + per-class only (no units) | 49.8 |  |  |  | 0.889 | 6.74 / 6.92 | 6.59 / 6.69 |
| before: round-2 replace_units | 681.5 | 501 | 3.5 |  | 0.771 | 7.08 / 6.48 | 6.06 / 6.88 |
| after: round-3, blend 1 | 162.0 | 498 | 7.3 | 11.5 | 0.771 | 6.58 / 6.23 | 6.24 / 6.50 |
| after, without join smoothing (warm re-run) | 61.2 | 498 | 7.3 | 11.5 | 0.759 | 6.69 / 6.26 | 6.47 / 7.50 |
| after, blend 0.5 (warm re-run) | 80.0 | 498 | 7.3 | 11.5 | 0.820 | 6.69 / 6.55 | 6.34 / 6.43 |

Round 3: 505 units scored, 7 fell back, 633 takes encoded (65.9 s on 8 processes), unit stage 93.5 s, score median 0.994.

* The recorded units now help on text they were not recorded in: the held-out distance to Mary
  falls from 0.921 (global + per-class only) to 0.816, where round 2 reached 0.899; for Mary
  adapted to Sam both reach 0.771.
* Level jumps at the joins were the main defect of round 2 (7.0–7.1 dB average against 5.5 for
  stock Sam). A replaced unit is now scaled to the decoded level of the converted stock unit it
  replaces and its Senone e2 is kept, so it plays exactly as loud as that unit did; e2 alone
  stands for the level only within ±5 dB. In these two runs the level jumps were no larger than
  in the converted voice without recorded units (6.15 against 6.31 dB, 6.58 against 6.74 dB on
  average). That does not hold in general: an independent review run with 4 prompts measured
  3.90 dB with recorded units against 3.65 dB without (round 2: 4.04 dB), and §7.5 has a run with
  a human-recorded voice as the speaker.
* Edge smoothing lowers the spectral-shape jump where a recorded unit meets a stock one (6.73 →
  6.57 dB and 7.50 → 6.51 dB) at a small cost in closeness to the speaker (0.809 → 0.816,
  0.759 → 0.771); its level part makes no measurable difference. It stays on by default.
* `blend` 0.5 lies between the two ends on every measure (it used to be worse than both before
  the frames were matched by DTW).
* 5 and 7 of about 520 units fell back to the converted stock unit (scores below 0.5); score
  median 0.99. With real recordings, expect more fallbacks where the take is
  noisy, mumbled or misread; the report lists those prompts.

Listening demos, held-out sentences 1 and 2 (`Decompiled/demo/A2-adapt/sam_as_mary/` and
`mary_as_sam/`): `*_speaker_*.wav` (the target), `*_base_*.wav` (stock), `*_before.wav`
(round 2), `*_after.wav`, `*_after_no_smoothing.wav`, `*_after_blend05.wav` and
`*_global_per_class_only.wav`.

**Controls** (Mary's own engine renders as the "recordings"; ideal result: no change; measured in an
independent review run):

| recordings | before the fix | now |
|---|---|---|
| 22.05 kHz, clean | identity | identity |
| 22.05 kHz, 0.6 s padding + white noise 30 dB below the speech | speed ×1.658 (58 % slower) | speed ×1.009 |
| band-limited to 11.025 kHz | tilt −8.34 dB/oct (centroid 508 → 204 Hz) | tilt +0.0003, centroid unchanged |
| 3 s of zeros | pitch ×0.3, formant 0.7, −20 dB, exit 0 | refused: "recording 1 (...) is silent or far too quiet" |

With the TruVoice female references (11.025 kHz, three prompts including a slow "ah, ee, oo."),
the per-recording rate ratios are now 1.14, 1.12 and 2.32. The last is limited to 1.4, and the
median gives speed ×1.14 instead of ×1.55. On the held-out digits sentence the recording takes
14.55 s and stock Mary 14.34 s. The adapted voice now takes 16.21 s, instead of 21.35 s.

Limitation: room noise still biases the timbre steps. Noise fills the spectral valleys, so it
raises the measured LTAS tilt (about +1 dB/oct at 30 dB SNR) and moves the LSFs of every frame.
The noise gate (`noise_gate`, on by default) roughly halves the per-class part: with Mary's own
render, 0.6 s padding and white noise 30 dB below the speech, the mean per-class LSF shifts are
154 / 152 / 146 / 187 / 45 Hz without the gate and 76 / 63 / 68 / 93 / 48 Hz with it (vowel,
stop, liquid, nasal, fricative; the clean control gives 0.1–0.3 Hz). Spectral subtraction before
the LPC fit (round 2) removed only about a third. Record in a quiet room, or use
`per_class=False` for noisy material.

A second global pass, which re-measures the residual, exists as `global_iterations` but is off
by default. Across speakers the warp estimate is multi-modal, and in the demo below a second pass
overshot to the 1.55 clip and worsened the cepstral distance from 0.86 to 0.91.

### 7.4 Round-2 demo (global and per-class stages)

Measured with the round-2 code; the global stage is unchanged, the per-class stage now aligns
with mel cepstra, and `replace_units` is the round-3 unit step (§7.1, §7.3).

**Demo: Sam adapted toward Mary.** The "user recordings" are Mary's reference renders
`hello`, `pangram` and `digits` from `Decompiled/reference/sapi4oracle/ms_mary`. The adapted
voice is evaluated on a *held-out* sentence ("Please call Stella. Ask her to bring these things
with her from the store.") that none of the three recordings contains. Files are in
`demo/B3/adapt/`.

| held-out render | F0 median (Hz) | F1 / F2 / F3 (LPC roots, Hz) | warp to Mary (300-3500 Hz; 1 = same) | cepstral DTW distance to Mary | LTAS tilt (dB/oct) |
|---|---|---|---|---|---|
| Sam (stock) | 110 | 336 / 1337 / 2217 | 1.203 | 1.045 | -8.64 |
| adapted: global | 191 | 367 / 1386 / 2323 | 1.031 | 1.017 | -10.45 |
| adapted: global+per_class | 190 | 376 / 1375 / 2337 | 0.982 | 0.937 | -10.83 |
| adapted: global+per_class+replace_units | 190 | 393 / 1384 / 2394 | 0.923 | 0.930 | -11.01 |
| Mary (stock, target) | 187 | 400 / 1521 / 2753 | 1.000 | 0.000 | -11.65 |

The adapted voice was also measured on the three adaptation texts themselves (Mary's recordings vs
the adapted render):

| stage | F0 (Hz): recording / Sam / adapted | warp to recording: Sam → adapted | cepstral distance: Sam → adapted |
|---|---|---|---|
| global | 176/102/175, 180/106/186, 193/113/197 | 1.215 → 1.103, 1.236 → 1.101, 1.243 → 1.500 (estimator at its bound) | 0.972 → 0.964, 1.011 → 1.037, 0.975 → 0.987 |
| + per-class LSF | 176/102/175, 180/106/185, 193/113/196 | 1.215 → 1.032, 1.236 → 1.120, 1.243 → 1.112 | 0.972 → **0.866**, 1.011 → 0.962, 0.975 → 0.921 |
| + replaced units (161 units, round 2) | 176/102/177, 180/106/189, 193/113/194 | 1.215 → 0.977, 1.236 → 0.988, 1.243 → 0.981 | 0.972 → **0.702**, 1.011 → 0.737, 0.975 → 0.791 |

The global estimates were F0 ×1.709, vocal-tract scale 1.237, tilt −2.3 dB/oct, duration ×0.874
(Mary is faster) and level +2.75 dB. The current speaking-rate estimator (speech-only time, median
of 0.879 / 0.915 / 0.864) gives ×0.879 on these recordings, and the other estimates are identical,
so the table still describes the current code within measurement noise. The per-class LSF shifts averaged 115 Hz for vowels (925
frames), 186 Hz for fricatives, 82 Hz for nasals, 83 Hz for liquids, 76 Hz for stops and 78 Hz for
glides. Runtimes were 69 s, 89 s and 311 s.

On the held-out text:

* F0 moves from Sam's 110 Hz to 190 Hz (Mary: 187 Hz).
* The remaining formant warp to Mary falls from 1.203 to 0.98–1.03 after the global and per-class
  stages.
* The cepstral distance to Mary falls from 1.045 to 0.937 with per-class LSF, and to 0.930 with
  replaced units.
* Replacing units with Mary's own audio overshoots the held-out warp slightly (0.923). The units it
  replaces were cut from other contexts and encoded at a 5.0 dB median waveform SNR (DTW-aligned
  spans with their boundary errors).

It helps most where the speaker's own words are reused: the cepstral distance on the training
texts is 0.70–0.79. F0 range is reported but not adapted, because the contour shape is engine
code.

### 7.5 Review fixes: transcripts, determinism, honest figures (round 3, second pass)

An independent review of the round-3 adapt overhaul found that a take with the wrong
transcript was still installed as units, that parallel and serial encodes differed, and that
several figures were overstated. Each was reproduced first; the scripts and logs are in
`build_tmp/fix-adapt/` and the listening demos in `Decompiled/demo/fix-adapt/`.

**A take that does not say its transcript** (`check_transcripts`, on by default). Reproduced:
Mary saying "Look at the small green boat drifting under the bridge." under the transcript "The
printer is ready, and your report has three pages." had 30 of its 34 units installed (median
score 0.92). The per-unit scores could not see it, because each was relative to the same take
(`align` against the take's median cost, `spectrum` against the run's class median). Absolute
alignment costs do not separate it either: across speakers the mel-cepstral DTW cost of a
correct take (5.2–6.2) overlaps that of a wrong one (5.5–6.6).

What works is a comparison within the take, against text it certainly does not say:

1. The adapted voice renders every text and six unrelated sentences (`TRANSCRIPT_DECOYS`,
   written for this), together, in one engine batch.
2. Phone templates: the 10 ms frames of all those renders, labelled with their phone from the
   segment dump. For each recording frame, the distance to the nearest frame of every phone.
3. Per frame of the take's own alignment, the "phone mismatch": the distance to the phone the
   alignment puts there minus the distance to the nearest phone of any kind (0 = the expected
   phone is the best match; a relative measure, so the speaker's general distance to the voice
   cancels out). The take's median is `own`.
4. The take is also aligned (DTW on every 2nd frame) to stretches of the unrelated sentences of
   the same length as its own render (`_length_matched`; a much shorter or longer text costs
   more for that reason alone). Their median mismatch is `chance`.
5. `rel = (own - chance) / chance`. A take that says its text sits near −0.5; one that does not,
   near 0. Below `TRANSCRIPT_REL_LIMIT` = −0.15 it passes.

A take that fails is left out of the per-class step and the unit step, the global design is made
again from the other takes (its speaking rate and level describe another sentence), and
`report['transcript']`, `report['rerecord']` (`reason` 'transcript') and a warning name it:
"take2.wav does not seem to say its transcript '...': its sounds match that text no better than
unrelated sentences ...". The check costs about 1 s per take plus the six extra renders.

Measured against the adapted voice (speakers: four AT&T Natural Voices, which are recordings of
people, Mary, TruVoice male #3 and L&H British female; 12–14 harvested sentences each; "wrong" =
another sentence's transcript):

| takes | n | `rel`: median (range) | left out (`rel` > −0.15) |
|---|---|---|---|
| correct transcript, seven speakers | 98 | −0.62 (−0.87 … −0.20) | 0 |
| correct, four AT&T voices: clean / white noise at 20 dB SNR / reverberation / 8 kHz band | 48 each | −0.56 / −0.55 / −0.39 / −0.50 (worst −0.22) | 0 |
| one word of the transcript replaced, seven speakers | 98 | −0.53 (−0.78 … −0.17) | 0 (the units handle it, below) |
| another sentence's transcript: clean / noise / reverberation / 8 kHz | 48 each | −0.05 / −0.06 / −0.05 / −0.06 | 81 / 79 / 94 / 81 % |

So about one wrong take in five still passes (its sentence happened to share sounds with the
transcript); its units then meet the `content` part below. The limit sits 0.05 above the worst
correct take seen; with the decoys at their natural lengths (the first version) the margin was
0.01 under reverberation and only 62–71 % of wrong takes were caught at −0.10.

Per unit, the same mismatch over a unit's frames, on the take's own scale (0 = the take's
median, 1 = the unrelated-text level) and averaged with two units on each side (a slip or a
misread word changes several units in a row, one unit can read high by chance), is the new
`content` part of the score (weight 3; 1 at ≤ 0.4, 0 at ≥ 0.9). With one word of the transcript
replaced by another word (98 takes):

| smoothed content level | correctly read takes (4332 units) | the misread word's units (574) | the other units of those takes (3899) |
|---|---|---|---|
| above 0.4 (`content` < 1) | 17.8 % | 76.8 % | 19.3 % |
| above 0.6 | 8.7 % | 58.9 % | 11.5 % |
| above 0.9 (`content` 0, refused) | 3.1 % | 34.7 % | 5.6 % |

Without the averaging 13.6 % of correctly read units and 45.1 % of misread ones were above 0.9.

So a misread word is caught in part: about a third of its units are refused outright and most of
the others are marked down, at the cost of 3 % of correctly read units. A whole wrong sentence
is caught by the take check. A misread is still best avoided at the source: listen to each take
against its prompt.

End to end (`wrong_text.py`), the review's case plus a one-word misread (transcript "the
folder", spoken "the file"), Sam adapted to four of Mary's takes: the wrong take scores `rel`
+0.05 (the right ones −0.47 to −0.61) and none of its units are used (was 30 of 34); in the
misread take all five units of "folder" (F, OW1, L, D, ER0; content levels 0.82–1.12) fell back,
with 4 of its 36 other units (scores 0.43–0.60, under the new 0.7 threshold). Leaving the take
out and making the design again costs one more `apply_design` (about 20 s cold). Tests:
`test_wrong_transcript_take_is_left_out` (engine) and `TestTranscriptCheck` (no engine).

**Parallel = serial.** Reproduced: workers=4 against workers=1 gave different units for 1 of 16
Sam units and 5 of 24 Mary units, and 8 of 3366 units in a whole adaptation. Cause: the worker
processes run one BLAS thread, this process several, and the float32 matrix products of the
excitation search round differently with the thread count (checked directly: `sgemm` results
change with `OPENBLAS_NUM_THREADS`). Near-ties then went either way. Fix: the search still scores
in float32, but every choice that the rounding could change is decided again in float64
(`_Coder.search`): a per-entry bound on the float32 error (`SEARCH_KAPPA` × √L × 2⁻²⁴ ×
t·t × |y_j| / |v + y_j|, plus the rounding of the score itself) leaves the entries that could be
the best, usually one; when several are left (4–8 % of the choices) they are scored again in
float64 from the frame's impulse response and the entry waveforms. The measured float32 errors
reach 1/4.7 of the bound. Checks after the fix:

* the float32 search with float64 re-decisions equals a search done entirely in float64 on
  every frame of 60 random units (13 912 frame × candidate rows; `test_search_decides_in_float64`);
* workers=4 against workers=1, 60 random stock units per voice: 0 of 180 units differ
  (`par60_final.log`); the review's sets (Sam seed 5, Mary seed 9) 0 of 40;
* the review's whole-adaptation check (`adapt_check.py`, `adapt_check_final.log`): workers 4
  against 1, 0 of 3366 units differ (was 8); cold = warm, cached = uncached, blend 0 = no units,
  input unchanged.

Cost: 10–25 % more CPU per unit (below). A tie in float64 itself (1e-16) could still go either
way in principle; none was seen.

**Decoder.** `decode_unit` was documented as equal to `inventory.synth_unit` within 1e-9 and
20 × faster. Measured: up to 1.5e-7 of the peak (Sam unit 548), 1.6 × faster. The 1.5e-7 came
from the vectorised LSF → LPC conversion rounding one float32 coefficient the other way;
`decode_unit` now takes the reference coefficients (`inventory.unit_lpc`) and agrees within
1e-8 of the peak (900 random units: median 1e-10, largest 7.2e-9; about 12 % of units above
1e-9, from convolution against recursion in resonant frames), about 1.5 × faster than
`exact=True`. The encoder keeps the vectorised coefficients internally (2e-7 of the peak).

**Guided-script figures** (§7.2). The held-out coverage leaked (greedy weights counted on the
whole corpus); fixed. The corpus also changed whenever VoiceForge's docs were edited; it is now
the generated sentences plus the Python library's docstrings, stable for a Python installation.
The script now reports a random baseline on the same held-out sentences; the table in §7.2 is
the honest picture: clearly better than random on assistant-style text, only slightly better on
other text unless 40 or more prompts are recorded.

**Speed.** Re-measured on this PC (20 logical processors) at a quiet moment (15–27 % busy with
other work; `speed_bench.py`), 48 random stock units per voice:

| encode one unit, wall clock | Sam | Mary |
|---|---|---|
| this process (`workers=1`, several BLAS threads) | 0.58 s | 0.69 s |
| 8 worker processes | 0.18 s | 0.14 s |
| round 2, serial (§7.3) | 1.06 s | 1.34 s |

So 8 workers are 3–5 × this version's serial encode and 6–10 × round 2's; the "10–15 ×" of §7.3
was the best case. On a busy machine the review measured 0.16–0.18 s per unit (4–5 × its
round-2 serial times). The float64 re-decisions cost 10–25 % CPU per unit
(`exact_cost.py`, one BLAS thread, alternating runs). The whole-adaptation speed-ups of §7.3
(cold 2.3–4.9 ×, warm 10–13 ×) were confirmed by the review (cold 3.6 ×; warm 9.5 s against
41 s).

**Recorded units and their joins: do they help?** The §7.3 measurements used another stock
voice as the "speaker", which the codebooks code well (unit SNR 7–10 dB, score median 0.99).
With recordings of people the picture is less rosy. AT&T Natural Voices are concatenations of
recordings of real speakers (16 kHz); two of them read the 20 guided prompts of the base voice
(`qual_eval.py`; 8 held-out sentences; "cepstral distance" as in §7.3, lower = closer):

| speaker → base | variant | units used | unit SNR median | held-out distance | join level, mixed / stock–stock (dB) | join shape, mixed / stock–stock (dB) |
|---|---|---|---|---|---|---|
| Audrey → Mary | global + per-class only | | | 0.866 | – / 4.98 | – / 6.14 |
| | units, threshold 0.5 (old default) | 491 (33 fell back) | 17.1 dB | 0.869 | 4.59 / 5.22 | 6.34 / 6.01 |
| | units, threshold 0.7 (new default) | 384 (140) | 20.2 dB | **0.860** | 4.39 / 5.70 | 6.12 / 6.01 |
| Charles → Sam | global + per-class only | | | 0.930 | – / 3.85 | – / 6.61 |
| | units, threshold 0.5 | 433 (74) | 3.3 dB | 0.910 | 4.09 / 3.64 | 6.69 / 6.63 |
| | units, threshold 0.7 | 302 (205) | 7.1 dB | **0.906** | 4.45 / 3.78 | 6.69 / 6.61 |

* With the old threshold the recorded units made Audrey's adapted Mary *less* like her on new
  text than the voice without them (0.869 against 0.866): the units scoring 0.5–0.7 cost more
  than the good ones gained. At 0.7 both speakers end up closest to the speaker. The default
  `quality_threshold` is now 0.7 (`ADAPT_PARAMS`); expect a quarter to two fifths of the units
  of a real voice to stay converted stock units, and record those prompts again or accept it.
* Sam's codebooks code Charles poorly (unit SNR 3–7 dB against 17–20 dB for Audrey in Mary's):
  how good recorded units can sound depends on how well the base voice's excitation codebooks fit
  the speaker. Choosing the base voice closest to the speaker matters (the codebooks are not
  retrained by adapt; `retrain_codebooks(mode='extend')` exists but is not part of adapt).
* Joins: for Audrey, joins between a recorded unit and a stock one are smaller than the joins
  between stock units (4.4–4.6 against 5.2–5.7 dB); for Charles they are 0.3–0.7 dB larger. Join
  smoothing still matters: without it Audrey's mixed joins were 5.64 dB level and 6.52 dB shape
  (with it 4.63 and 6.19, an earlier run of the same prompts). A stronger level match at the edges
  (`smooth_unit_edges(level_amount=1, level_flat=0.67, max_db=9)`) halves the 20 ms edge-level
  gap to the replaced unit when measured on the units themselves (median 2.1–2.6 → 1.7–1.3 dB on
  2 × 20 random unit pairs) but showed no consistent gain in the rendered joins (Charles 4.45 →
  4.37 dB level, 6.69 → 6.80 dB shape; Audrey mixed), so it is available but not the default.
* Not done: phone-template refinement of the unit boundaries was tried (move each boundary
  within ±15–25 ms to where the frames switch from one phone's templates to the next) and made
  them worse (median error 10 → 17 ms against Mary's true boundaries), so the DTW boundaries stay.

Listening demos (held-out sentence 1; `Decompiled/demo/fix-adapt/`): `final_<speaker>_speaker`,
`_none` (global + per-class), `_units_quality_threshold0.5` and `_units_quality_threshold0.7`.

The render cache's clean-up listed the whole cache with one `getmtime` per file on every write
once it was full (600 files): about 1 s per render here, 12 s of a 24 s warm adaptation. It now
uses `os.scandir` and prunes to 90 % only when over the limit.
