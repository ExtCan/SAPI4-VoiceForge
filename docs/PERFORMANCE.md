# Performance tools: morph, speech editor timeline, tagged text, prosody transfer

ARCHITECTURE.md section 14, ROADMAP.md B2 to B4. Code: `voiceforge/ms/morph.py`,
`voiceforge/perform/` (`timeline.py`, `tags.py`, `transfer.py`). Tests:
`tests/test_ms_morph.py`, `tests/test_perform_timeline.py`, `tests/test_perform_tags.py`,
`tests/test_perform_transfer.py`.

All numbers below were measured on this PC with the original engine (`msttssyn.dll` 4.0.4.2512
through `sapi4render`). "Exact" means sample for sample. Everything else is labelled with what was
measured and how.

## 1. Morph between two voices (`voiceforge.ms.morph`)

```python
from voiceforge.ms import MSVoice
from voiceforge.ms.morph import morph, compatible
mary, mike = MSVoice.stock('mary'), MSVoice.stock('mike')
compatible(mary, mike)                       # True: same TreeImage and PhoneFile
half = morph(mary, mike, 0.5)                # MSVoice "Mary-Mike 50%", new GUID, base pitch 138 Hz
half, report = morph(mary, mike, 0.25, name='Mary-ish', return_report=True,
                     progress=lambda f, msg: ..., cancel=lambda: False)
half.save('MaryMike50.vce')                  # the original engine loads it
```

Mary and Mike have byte-identical decision trees and phone sets, so unit *k* is the same senone in
both voices. That holds for any voice designed from either of them too. `compatible()` checks
these:

* TreeImage, PhoneFile and AltUnits
* the unit count
* the Senone list
* the sample rate, LPC order and FFT size

Sam has his own tree, so morphing with Sam is refused with a clear error. The adapt-style
conversion is the route for him.

**What `morph(a, b, t)` does, unit by unit:**

1. **Decode** both units into per-frame parameters, as the decoder 0x636719fa builds them:
   * period
   * the 20 LSFs (the split-VQ vector the decoder receives)
   * gain
   * the 255-bin excitation spectrum (set A absolute; set B as a running sum)

   This is verified against `inventory.unit_excitation`.
2. **Align** the frames of the two units with DTW. The local cost is the per-unit mean-removed
   LSFs in kHz, plus 0.15 times the log-power difference, plus 0.5 when voicing differs, plus 1.5
   times the relative-position difference.
3. **Lay out new frames** pitch-synchronously along the alignment. Each frame's values are
   interpolated as follows:

   | Parameter | Interpolation |
   |---|---|
   | voiced periods | geometric |
   | unvoiced lengths | linear |
   | LSFs | linear, in the LSF domain |
   | frame power | geometric |
   | excitation spectra | geometric magnitude, circular phase |

   Voicing follows the majority weight; the voiced side wins a tie.
4. **Retrain the codebooks** on the morphed frames:
   * the six LSF split codebooks, by Lloyd iterations starting from the nearer voice's codebook;
   * the 11 + 13 excitation codebooks, starting from the union of both voices' entries. They are
     capped at 255 entries, so `transform.rescale_periods` keeps room for its zero entry.

   Then **re-encode** every frame:
   * LSFs by split nearest neighbour;
   * the excitation closed loop: set B codes the difference to the decoder's running spectrum, so
     errors do not accumulate;
   * the gain solved so that the coded frame has the interpolated power. The power model is
     Parseval of the pulse through 1/A(z) per period, or the noise power times the filter's power
     gain.
5. **Senone:** the duration mean and sd and `e1` interpolate linearly. `e2` gets the correction
   that makes the played level the geometric interpolation of the two voices' levels.
6. **Header:** the base pitch interpolates geometrically, the speed and age linearly, and the
   gender follows the nearer voice. CFG variants are dropped unless `keep_variants=True`.

**Parameters** (`morph.PARAMS` has the GUI help text):

| Parameter | Meaning |
|---|---|
| `t` | 0..1, or -0.5..1.5 with `extreme=True`: an anchored caricature, see "Extreme blends" below |
| `name` | name of the new voice |
| `iters` | Lloyd passes; default 8 |
| `exact_endpoints` | default on: t = 0 or 1 returns an exact copy |
| `keep_variants` | keep the nearer voice's CFG variants |
| `exc_entries` | excitation codebook size, at most 255 |
| `units` | morph only these units; the rest are re-coded from the nearer voice |
| `progress`, `cancel` | callbacks; `MorphCancelled` is raised on cancel |

A whole Mary/Mike morph takes **45-60 s** (up to 75 s seen while other renders ran): about 10 s
of per-unit work, about 30 s of codebook training and about 10 s of re-encoding. `cancel()` is
checked at least once per Lloyd pass and once per re-encoding step, not only when `progress` is
reported, so a cancel takes effect within about 1-2 s (it used to take up to 9 s during the
LSF codebook training).

### Verification in the real engine

Four sentences (16 s of speech) were rendered by `sapi4render --voice-file` with each saved
morph. F0, formants, HNR and level come from `voiceforge.ms.analysis`.

**Envelope position** is the projection of the mean LPC envelope (300-5000 Hz, mean removed) onto
the line from Mary's envelope (0) to Mike's (1).

| voice | median F0 (Hz) | F2 (Hz) | F3 (Hz) | envelope position | level (dB) | HNR (dB) |
|---|---|---|---|---|---|---|
| Mary | 179.9 | 1592 | 2801 | 0.000 | -14.4 | 11.7 |
| morph t = 0.25 | 161.4 | 1569 | 2816 | 0.184 | -15.4 | 11.5 |
| morph t = 0.5 | 146.4 | 1438 | 2779 | 0.402 | -16.3 | 10.8 |
| morph t = 0.75 | 132.3 | 1412 | 2760 | 0.695 | -16.9 | 9.6 |
| Mike | 120.1 | 1333 | 2676 | 1.000 | -17.6 | 8.7 |

**What moves monotonically from Mary to Mike** (tested in `tests/test_ms_morph.py::TestEngine`):
* F0, envelope position, level and HNR;
* F2, and F3 apart from a +15 Hz blip at t = 0.25. F1 hardly differs between the two voices
  (415-426 Hz).

**Total duration is NOT strictly monotonic.** It grows from Mary's to Mike's overall (16.18 s to
16.76 s on the text above), but neighbouring blends can swap by a few ms. On the checker's
3-sentence text the sample counts were Mary 191765, t = 0.25 192672, t = 0.5 192981,
t = 0.75 192810, Mike 194048: t = 0.5 is 171 samples (8 ms) longer than t = 0.75. The Senone
durations do interpolate linearly, but every phone is realised as whole pitch periods, and the
periods change with t, so each phone's rounding changes too.

**HNR** stays between the endpoints, so blending adds no roughness.

**Quantisation of the blended frames** (codec loss, comparable to coding one stock voice's
spectra with the other's codebooks, which gives 3.5 dB):
* LSF RMS error: 31-33 Hz;
* excitation spectrum SNR: 4.4 dB at t = 0.5, 9-10 dB at 0.25 and 0.75.

**t = 0 and t = 1:**
* With the shortcut, the result is **PCM-identical** to Mary.
* Through the general path (`exact_endpoints=False`), every unit keeps Mary's frames:
  * same periods and LSF vectors;
  * spectra exact to float32;
  * only the solved gains differ, by float32 rounding.

  The engine renders then match Mary's at **96-97 dB SNR**, and Mike's at 95-96 dB for t = 1.

### Extreme blends: t from -0.5 to 1.5 (`extreme=True`)

**The first version did not work well.** It extrapolated every aligned frame pair with the
in-range formulas. The engine rendered t = 1.5 largely aperiodic, with octave jumps and clipped
samples. The cause: two pulses' phases cannot be extrapolated, near-zero spectrum bins blew up,
and the pairing noise was doubled.

**Now an extreme blend is an anchored caricature.** The anchor is the nearer voice: Mary for
t < 0, Mike for t > 1. Its frames are kept as they are: the frame count, the voicing, the pulse
shapes and the phases. Only smooth per-unit differences between the two voices are pushed further,
by e = t - 1 (or e = t for t < 0):
* **LSFs:** e times the mean log-frequency difference over the aligned frame pairs, capped at
  x1.25. The gaps between neighbouring LSFs then stay within 0.8 to 1.5 times the anchor's gaps
  (`morph.GAP_RATIO`). A squeezed pair is a very sharp resonance: without this rule the median
  smallest gap fell from 113 Hz to 51 Hz, and the voice turned whistly.
* **Voiced periods:** e times the mean log period ratio (the ratio is capped at 2).
* **Excitation:** a bin-smoothed magnitude tilt, at most ±3 dB; the phases stay the anchor's.
* **Level:** units may get quieter by at most 3 dB, never louder (`MAX_EXTREME_LEVEL_DB`). The
  stock voices already peak near full scale.
* **Durations:** the Senone means extrapolate, within 0.5x to 2x the anchor's.
* **Header:** the base pitch extrapolates geometrically, as before: 92 Hz at t = 1.5 and 207 Hz
  at t = -0.5.

`MorphReport.notes` says which voice was the anchor and how many units got quieter.

**Measured in the original engine** on the checker's 3-sentence text, with the checker's
measures:
* "periodic" is the share of loud 40 ms frames whose autocorrelation peak is above 0.5;
* envelope position is the LPC envelope projected onto the line from Mary to Mike, as above.

| voice | periodic | median peak | F0 median / p90 (Hz) | clipped samples | envelope position | level (dB) | HNR (dB) |
|---|---|---|---|---|---|---|---|
| Mary | 80.7 % | 0.76 | 185 / 212 | 1 | 0.000 | -15.2 | 11.0 |
| t = -0.5, before | 70.9 % | 0.64 | 225 / 259 | 265 | | -13.1 | |
| **t = -0.5, now** | **81.4 %** | **0.78** | 227 / 263 | **0** | **-0.254** | -15.0 | 10.7 |
| Mike | 68.6 % | 0.61 | 125 / 142 | 0 | 1.000 | -18.0 | 8.4 |
| Mike with base pitch 92 Hz (reference) | 56.8 % | 0.53 | 103 / - | 2 | | | |
| t = 1.5, before | 29.2 % | 0.41 | 109 / **374** | 112 | | -18.4 | |
| **t = 1.5, now** | **45.3 %** | **0.48** | 105 / **118** | **0** | **+1.273** | -19.6 | 7.9 |

**What this fixes:**
* no clipping;
* no octave jumps;
* t = -0.5 is as periodic as Mary.

**What it does not fix:**
* **t = 1.5 is still less periodic than Mike.** About half of the gap is the lower pitch alone:
  Mike himself at a 92 Hz base pitch measures 56.8 %, because the engine stretches his periods
  and a 40 ms autocorrelation favours higher voices. Most of the rest is the LSF shift. Without
  it, an ablation gave 56.3 %. HNR from `voiceforge.ms.analysis` drops only 0.5 dB against Mike
  (7.9 against 8.4).
* **The caricature reaches about half of the requested distance:** envelope position +1.27
  instead of +1.5, and -0.25 instead of -0.5. The caps (x1.25 per LSF, the gap rule, ±3 dB
  excitation, no level increase) are the price of a clean voice.
* LSF quantisation is coarser than in range: an RMS error of 43-46 Hz, against 31-33 Hz.

Extreme blends are what `limits.py` calls outside the recommended range. They load and play in
the engine; the checker's renders and these show no crash and no NaN.

The demo renders behind these numbers (Mary-Mike blends and the extreme blends) are not part of
the repository: they are made with the original voices, so each user makes their own (the Morph
page, or `voiceforge.ms.morph.morph`).

## 2. Speech editor timeline (`voiceforge.perform.timeline`)

```python
from voiceforge.perform.timeline import Timeline
tl = Timeline.from_text('sam', 'Hello there, how are you today?')   # original engine, exact
tl.set_word_pitch(4, 1.3)            # word index 4 ('you') 30 % higher
tl.stretch(1.4, word=5)              # 'today?' 40 % longer
tl.insert_pause(0.3, after_word=1)   # like \Pau=300\
tl.set_emphasis(3)                   # the engine's own \Emp\ contour (or a model offline)
tl.set_volume(0.6, word=2)
tl.set_pitch_curve([(0.4, 150), (1.2, 90)])     # Hz; also mode='factor' / 'semitones'
pcm, sr = tl.render()                # bit-exact back end
tl.undo(); tl.redo(); tl.reset(word=4)
tl.to_json(); Timeline.from_json(s, voice=...)  # format voiceforge.timeline/1
tl.to_events()                       # phones / words in samples (for LWV export)
tl.to_tagged_text(); tl.measure_tagged()        # section 3
```

**Without the engine.** `from_text(engine='auto')` falls back to the offline front end
(`engine='python'`: close to the engine, not exact). That front end reads pronunciation data that
VoiceForge builds on first run from your own copy of the engine (`voiceforge setup`, or the Home
page), because it is never distributed. Until then the offline path raises
`FrontEndDataMissing` (a `FormatError`) whose message is `firstrun.MISSING_HINT`; when 'auto'
tried the engine and the engine failed, that engine error is raised instead. The engine path
itself does not need the data. Lyrics (`voiceforge.sing.lyrics`) behave the same way.

**Exactness.** `from_text` keeps the engine's segment dump (`sapi4render --dump-segments`) and
its `WordPosition` events. An unedited timeline renders the **engine's PCM sample for sample**
(Sam and Mary, tested).

**Phone lengths.** `phone_lengths()` gives each phone's sample count without synthesising, by
laying out the period train like 0x636710da. It equals the render in every test.

**`fit_lengths(targets)`.** It sets the durations so that phone boundaries follow target sample
counts without drift. The cumulative error stays within one pitch period: under 7 ms for Sam and
3 ms for Mary.

**Back-end limits:**
* A voiced source frame is used at most 3 times and an unvoiced one twice. A phone whose
  duration an edit set beyond that therefore loops (`long_phones='loop'`, the default) so that the
  requested length holds. The engine's own segments are never looped. How it loops is
  `Timeline.smoothness` (0..100, saved in the timeline JSON, default 50; ROADMAP E.8):
  * **0** plays the phone as several copies of its unit, sample for sample as 1.2.0 did;
  * **above 0** plays it once as a smooth walk (`voiceforge/ms/smoothloop.py`): the unit's way in,
    then back and forth over the steadiest stretch of its longest voiced run (70 % of the run at
    0, 35 % at 100), turning early a quarter of the time, then its way out. In the walked part the
    LSFs are averaged along the walk (1 to 8 frames each way) and every frame is scaled so that
    its output energy follows a straight line in dB between the walk's ends. The walk is a
    *virtual unit* (`Synthesizer.add_unit`, ids from `VIRTUAL_BASE` = 2^20), so the back end's
    period layout and filter run on it unchanged, and `phone_lengths()` still knows every
    length without rendering;
  * the singer cuts one walk into the segments of a held note (one per vibrato cycle) instead of
    restarting a sustain unit in each; `SingTimeline.walks` describes the pieces and
    `SingTimeline.synthesizer(voice)` renders the segments again, bit for bit.
* **What counts as "beyond":** `frame_limit_loss(inv, segment)` compares the real period layout
  with the same layout without the frame-use limit, at the segment's F0. A phone is replayed only
  when the limit takes off more than 3 % of it (`LOOP_TOLERANCE`) and more than one period. It is
  replayed as the fewest copies that each fit, and only when the copies come closer to the
  requested length.
* **Rounding never replays a phone.** A voiced phone normally ends up to one period short, and
  that alone does not trigger a replay. The first version split whenever one segment came out
  more than 3 % short, which caught ordinary rounding and repeated units audibly. Sam at x0.5
  replayed 10 of 26 phones and made words 10.5 % too long on average. In transfer output, Mike
  at `\Spd=230\` driving Sam played EH1 as 4 copies, and IH0 and D as 5. Now:
  * x0.5 to x1.3 stretches of Sam, Mary and Mike replay nothing, and `loop` equals `clip`;
  * at x2.0, 2 of 26 phones (Sam) and 3 of 29 (Mary) are replayed, all unvoiced units at
    their 2x limit or voiced units at a raised F0;
  * transfer from Mike at `\Spd=230\` replays nothing; at `\Spd=100\` it replays 4 of 58 phones
    and at `\Spd=60\` 12 of 58, each as 2 copies within 4 % of the wanted length.
* At most 5 F0 points per phone. F0 is in whole Hz.

**Merged words.** The engine speaks some word pairs as one lexicon word. Sam and Mike say "out of"
as AW1 T AH0 V, one dump word. The `WordPosition` event of "of" then lands on the first sample of
the NEXT word. Assigning phones by event time therefore left "of" with no phones:
* its span was 0..0, so an LWV export put it at 0 s;
* `insert_pause(before_word='of')` inserted at the end of the text;
* `stretch(word='of')` did nothing but still recorded an undo step.

`from_render` now splits such a word off its neighbour where the front end's predicted
pronunciations fit best ("out" = AW1 T, "of" = AH0 V). It does so only when the split explains
the phones better than the neighbour alone. The predictions come from the offline front end,
whose data is built on first run (`voiceforge setup`); before that the word is not split. If a
word still has no phones:
* `word_spans()` and `to_events()` give it an empty span at its place in the text;
* pauses before or after it go there;
* edits on it do nothing and record no undo step.

**Edits validate before they change anything.** `set_pitch_curve` with NaN or infinity (values,
times, `start` or `end`) raises `ValidationError` and leaves the phones and the history
untouched. It used to rewrite the points half-way and leave a timeline that could not render until
`undo()`. Huge finite values are clamped to the engine's 16-bit F0. `set_phone` checks its values
the same way. An edit that selects nothing (an empty time range, or a word without phones) records
no undo step.

**Emphasis.** `set_emphasis(word)` renders the text once more with `\Emp\` before the word. It
then applies the engine's per-point F0, duration and amplitude ratios to the whole utterance;
`amount` is an exponent. The result equals the engine's tagged render within 1 Hz (tested).
Without the engine, a model is used: +3 semitones on the word and -1.5 semitones on the rest of
the utterance.

**No engine.** Without the engine (`engine='python'`, or automatically when it is missing), the
package's own front end supplies the segments. Everything works, but the timing and intonation
only approximate the engine's.

## 3. Tagged text for live use (`voiceforge.perform.tags`)

How the Microsoft engine treats each tag, measured with segment dumps (Sam):

| tag | effect |
|---|---|
| `\Pau=ms\` | inserts a SIL of exactly that length, anywhere |
| `\Spd=wpm\` | from the next word on, durations scale by base/wpm exactly when wpm >= 2/3 base. wpm is a whole number. Changing it back right after a word works mid-sentence. Placed **before the punctuation** (`today\Spd=150\?`), it keeps the 360 ms sentence-end pause unscaled; placed after the `?`, that pause grows too. **But the 15 ms SIL before the pause still scales** with the sentence's last word (x1.25: 18.75 ms). |
| `\Vol=0..65535\` | scales the segment amplitudes linearly from the next word on |
| `\Emp\` | re-plans the intonation of the whole utterance: about +3 semitones on the word and lower after it; durations and amplitudes unchanged |
| `\Pit=Hz\` | clean at a sentence start: every F0 target scales by 2^(ceil(48 log2(Hz/100))/48). **Inside a sentence the engine ends the sentence there** (final lengthening, 15 + 360 + 15 ms of pauses). |

**What `to_tagged_text()` writes.** It compares each word with the engine's original values:
* pitch (duration-weighted geometric mean);
* duration;
* volume;
* pauses before the word;
* emphasis marks.

It then writes:
* `\Pau\` for added pauses;
* `\Spd\` and `\Vol\` around changed words;
* `\Emp\` for emphasised words;
* `\Pit\` per sentence (`pitch='sentence'`, the default), at the quarter-semitone step closest to
  the sentence's factor.

`pitch='word'` puts `\Pit\` before any changed word and accepts the sentence breaks; `'none'`
leaves pitch out. Speed and volume are restored at the end (`restore=True`).

**How close the engine gets** (`measure_tagged()`): the engine renders the tagged text, and the
result is compared word by word with the edited render:
* word start error, mean absolute;
* per-word F0 RMS in semitones;
* F0 contour correlation on a word-normalised axis;
* `duration_err_ms`: the difference in total length. Word starts and ends cannot see a pause
  after the last word, so a scaled final SIL shows only here.

"plain" is the unedited engine render compared with the same edit:

| edit | tagged text: start error / F0 RMS / corr | plain text |
|---|---|---|
| A: one sentence x1.25 (Mary) | 2.5 ms / 0.09 st / 1.000 | 2.8 ms / 2.84 st / 0.727 |
| B: word x1.3, word stretched 1.4, 300 ms pause, emphasis, volume 0.6 (Sam) | 7.7 ms / 1.25 st / 0.896 | 380.9 ms / 2.63 st / 0.355 |
| C: two stretches (1.3, 0.75) and a 500 ms pause (Sam) | 0.0 ms / 0.00 st / 1.000 | 327.0 ms / 0.00 st / 1.000 |
| E: one word x1.4 with `pitch='word'` (Mike) | 691.1 ms / 1.32 st / 0.869 | 1.1 ms / 1.61 st / 0.774 |

**When timing-only edits are exact.** The first report said "timing-only edits: exact". That is
too broad. Edit C came out exact although 150 / 1.3 = 115.4 is not a whole wpm, because on one
word the rounding to `\Spd=115\` stays below a pitch period. The rules, as measured (`tests/test_perform_tags.py::TestEngine::test_timing_only_exactness` and the checker's
`c2b_spd.py`):

| edit | result |
|---|---|
| base/factor is a whole wpm, >= 2/3 base, word inside the sentence (Sam 150 / 1.25 = `\Spd=120\`, Mary 170 / 1.25 = `\Spd=136\`) | exact: same segment durations, 0.00 ms, `duration_err_ms` 0 |
| the same on the sentence's **last word** (Sam, "now.") | the words are exact (0.00 ms), but the 15 ms SIL before the final pause becomes 18.75 ms: 83 samples longer in total, `duration_err_ms` 3.75 |
| factor without a whole wpm, a single word (Mary 1.3 -> `\Spd=131\` for 130.77) | usually exact on that word: the error is below one period |
| factor without a whole wpm, a whole sentence (Mary 1.3) | 0.4 ms word starts, 4.0 ms in total; the checker saw 3.0 ms on another text |
| a stretch plus a pause and a second stretch (Sam 1.5, 0.8) | 8.2 ms word starts (checker) |
| factor below 2/3 base (Mike 2.0) | 16.1 ms word starts (checker): the engine adds pauses between words instead |

**What tags cannot do well:**
* **A single word's pitch** cannot be expressed cleanly. `\Pit\` inside a sentence breaks it,
  which costs the 0.7 s in E. `\Emp\` re-plans the whole sentence: on five single-word raises it
  came out worse than leaving the word alone (for example Mike, word x1.4: 1.76 st against
  1.61 st). By default such a word is therefore left out. `raise_to_emphasis=1.15` turns the
  `\Emp\` substitution on.
* **Per-phone edits and drawn curves** inside a word only survive as the word's average.
* **Volume above 1.0** cannot be expressed.

## 4. Prosody transfer: "say it like I said it" (`voiceforge.perform.transfer`)

```python
from voiceforge.perform.transfer import from_recording
tl = from_recording('sam', pcm, sr, 'Hello there, how are you today?')   # pcm: int16 or float
pcm2, sr2 = tl.render()
tl.meta['transfer']        # alignment cost, F0 references, user spans, notes
```

Steps:

1. The engine renders the text (an exact timeline).
2. Both signals become 5 ms frames of mel cepstra plus log energy, normalised per utterance, with
   deltas. No resampling is needed: any sample rate works.
3. **Phone-constrained DTW.** A dynamic programme over the engine's phone sequence gives every
   phone one contiguous stretch of the recording, with a linear time map inside the phone and a
   weak duration prior. Pauses:
   * The render's pauses and *optional* pauses at word junctions compare against a template made
     of the recording's own quietest frames. Each signal is normalised on its own, so the render's
     digital silence would not match the speaker's silence.
   * An optional pause costs extra, is penalised on loud frames, is not offered before stops, and
     becomes a real pause only if it is at least 50 ms long.
4. The durations follow the recording through `fit_lengths`, so there is no drift. The lead-in
   and trailing silence keep the voice's own lengths (`keep_edges`).
5. F0 is tracked with YIN, median-smoothed over 25 ms, cleaned of octave errors, and unvoiced gaps
   are bridged in log Hz. It is sampled at up to 5 points per phone:
   * `pitch='relative'` (default): the speaker's contour in semitones around the voice's own
     average, times `pitch_range`;
   * `'absolute'`: the speaker's Hz;
   * `'none'`: keep the voice's own F0.

   `volume=True` also copies the per-phone loudness.

**Measured** with Mary renders as the "speaker" driving Sam. Mary's segment dump gives her true
phone boundaries.

**How it is measured:**
* Boundary error is the mean absolute error over phone starts and ends, up to one constant shift,
  because lead-in silence is arbitrary.
* F0 correlation uses YIN on both renders, compared through the phone-wise time map, in semitones
  about each median, with octave errors dropped.
* "Plain" is Sam's own engine render of the text.

| Mary speaker (text, tags) | boundary error transfer / plain | F0 corr transfer / plain |
|---|---|---|
| plain text | 19 ms / 120 ms | 0.94 / 0.99 |
| `\Spd=120\`, `\Pau=250\`, 2x `\Emp\` | 34 ms / 457 ms | 0.95 / 0.20 |
| speed changes 90-200 wpm, `\Pau=300\` | 43 ms / 94 ms | 0.97 / 1.00 |
| `\Pit=220\`, `\Emp\`, `\Spd=130\` | 20 ms / 106 ms | 0.99 / 0.64 |
| row 2 at 16 kHz with noise about 35 dB down, driving Sam | 26 ms / 457 ms | 0.90 / 0.20 |
| the same noisy copy driving Mike | 16 ms / 518 ms | 0.99 / 0.17 |

**When it helps most:** the speaker's timing and melody differ from the engine's. In the plain
rows the engine's own contour already matches Mary's front end (the same front end), so the
transfer's tracking loses a little (0.94 against 0.99).

**Where the error comes from:** the hardest case is Mary's slow `\Spd=90\` stretch. Below 2/3 of
the base speed the engine adds pauses between all words, and a few of those short junction
pauses fall inside phones. One transfer takes 1.5-4 s for a 5-7 s line.

**Not yet tested on real human recordings.** No human recordings were available here; the Mary
proxy and the noisy 16 kHz copy are the evidence so far. A real voice differs more from Sam than
Mary does. Expect larger alignment errors on mumbled consonants. Long pauses and changes of speed
are what this method handles well.

The demo renders (Mary as the speaker, plain Sam, Sam speaking like Mary, an edited timeline and
its tagged text played live) are not part of the repository, because they are made with the
original voices. `tests/test_perform_transfer.py` (`TestMaryDrivesSam`) and
`tests/test_perform_tags.py` (`TestEngine`) make the same renders on your computer and check them.

## 5. Notes for the GUI (Morph and Speech editor pages)

**Help texts.** Every user-facing parameter has a one-line help in:
* `voiceforge.ms.morph.PARAMS`
* `voiceforge.perform.timeline.PARAMS`
* `voiceforge.perform.tags.PARAMS`
* `voiceforge.perform.transfer.PARAMS`

**Long-running calls.** Run these in a worker thread:
* `morph()` takes 45-60 s. It has `progress(fraction, message)` and `cancel()` callbacks and
  raises `MorphCancelled`.
* `from_recording` takes 1.5-4 s.
* `measure_tagged` takes about 2 s; it makes two engine renders.
* `Timeline.from_text` takes about 0.8 s (one engine render).
* `set_emphasis` in engine mode takes about 0.8 s (one engine render).

**Fast enough for live redraws** (milliseconds to a fraction of a second):
* `render()`
* `phone_lengths()`
* `word_spans()`
* `f0_curve()`

**Undo.** `undo()` and `redo()` keep 50 steps. `history` lists the edits as JSON-able dicts. An
edit that selects nothing does not add a step, so do not count on every call adding one; compare
`len(history)` before and after instead.

**Errors.** Bad edit values, including NaN and infinity, raise `ValidationError` before anything
changes; show the message. `Timeline.from_text` with a variant the voice does not have raises
`ValidationError` and lists the voice's variants.

**Extreme morphs.** Show `MorphReport.notes` (the anchor voice, how many units got quieter), and
say that the blend reaches about half of the requested distance past the voice (section 1).

**LWV export.** `to_events()` returns `{sample_rate, phones: [{name, unit, start, end, start_s,
end_s, word}], words: [{text, start, end, start_s, end_s, char_offset}], text}`. The keys match
`engines.sapi4.phone_timings`.
