# Singing with the old voices

VoiceForge can make Sam, Mary, Mike (and every voice you design from them), the L&H TruVoice
voices and the L&H TTS3000 voices sing a melody, with your own words. This page explains how it
works, how exact it is, and how to use it from Python. The desktop program's Sing page uses the
same functions.

## Quick start

```python
from voiceforge import sing
from voiceforge.wavio import write_wav

tune = sing.melodies.get('twinkle')                                  # a public-domain melody (notes only)
pcm, rate, timeline = sing.render('sam', tune, text='old machines can sing again')
write_wav('sam_sings.wav', pcm, rate)

report = sing.verify(pcm, rate, timeline)                           # pitch and onsets measured from the audio
print(report['max_abs_cents'], report['max_abs_onset_ms'])
```

The voice can be `'sam'`, `'mary'`, `'mike'`, a `.vce` file, an `MSVoice`, `'truvoice'`,
`'truvoice:Adult Female #1'`, `'tts3000:eng/female'`, or a `CharacterVoice` from
`voiceforge.character` (its pitch, speed and voice-quality settings are kept).

## Melodies

A `Melody` is a list of notes measured in beats (one beat = one quarter note), plus a tempo in
beats per minute (optionally a tempo map), a key and a time signature. Three ways to get one:

* **The library** (`sing.melodies`): public-domain tunes as note data only, never lyrics.

  | name | piece | notes about it |
  |---|---|---|
  | `scale` | C major scale | up and down one octave |
  | `twinkle` | traditional French melody (1761) | the whole tune |
  | `ode_to_joy` | Beethoven, Symphony No. 9 (1824) | the 16-bar theme in D |
  | `mountain_king` | Grieg, Peer Gynt (1875) | the opening theme in B minor, twice |
  | `funeral_march` | Chopin, Sonata No. 2 (1837) | the opening theme in B-flat minor |
  | `dies_irae` | Gregorian chant | the first two lines, even note values |
  | `westminster` | Westminster Quarters (1793) | the five four-note chime changes |
  | `frere_jacques` | traditional round | the whole melody |

  `sing.melodies.get(name, tempo=None, transpose=0)`, `sing.melodies.info(name)`,
  `sing.melodies.catalog()`. Aliases such as `'chopin'`, `'grieg'` and `'bells'` work too.
  (Elgar's Pomp and Circumstance is not included: no transcription could be checked offline.)

* **Text notation** (`sing.parse_notation`), one token per note:

  ```
  T=100 K=C M=4/4  C4/4 C4 G4 G4 | A4 A4 G4/2 | R/4 E4/8. D4/16 C4/2~ C4/4
  ```

  `C4` is middle C (MIDI 60), `#` and `b` are sharp and flat, `/4` a quarter note, `/8` an
  eighth, `.` dotted, `t` triplet, `*1.5` a length in beats, `R` a rest, `~` a tie to the next
  note, `:la` a syllable label, `|` a bar line (ignored). Without an octave or length the
  previous note's is used. `T=` tempo, `K=` key, `M=` time signature.

* **MIDI files** (`sing.parse_midi(path_or_bytes, track=None, channel=None, mono='top')`): type
  0, 1 and 2 Standard MIDI Files and RIFF `.rmi` files. It reads the tempo map, the time and key
  signature, and lyric events (`.kar` karaoke text too). It skips the drum channel, picks the
  track with the most notes unless you choose one, and keeps the top note of chords.
  `sing.midi_info()` lists the tracks so you can choose. `sing.write_midi(melody, path)` saves a
  melody as a MIDI file again.

## Lyrics

`sing.assign_lyrics(melody, text)` puts one syllable on each note. `render(..., text=...)` calls
it for you.

* Pronunciations come from the original Microsoft engine when it is available (the engine's own
  front end, through `sapi4render --dump-segments`). Otherwise they come from VoiceForge's
  offline front end. Choose with `phones_source='auto' | 'engine' | 'python'`. The offline front
  end reads data that VoiceForge builds on first run from your own engine (`voiceforge setup`);
  until then the offline path raises a `FormatError` that says so.
* Words are split into syllables by the maximal-onset rule (`T W IH1 NG | K AH0 L`).
* `_` holds the previous syllable over the next note (a melisma). `%` leaves a note silent.
  `twin-kle` only changes how the word's syllables are labelled.
* More syllables than notes: `overflow='repeat'` plays the melody again (default),
  `'squeeze'` splits the last note, and `'drop'` leaves the extra words out.
* More notes than syllables: `underflow='stop'` ends with the words (default), `'rest'`
  keeps the notes silent, `'melisma'` holds the last syllable, `'repeat'` sings the words again,
  and `'vowel'` sings "ah".

Notes without lyrics are sung on a vowel (`vowel='AA1'`, i.e. "ah"; `IY1` "ee", `UW1` "oo",
`OW1` "oh").

Spell nonsense syllables the way the engine reads them. The Microsoft engine (and the offline
front end, which copies it) reads "da" as the letters D-A, so write "dah". "la", "doo" and
"na" are read as expected.

## How a melody becomes pitch (all engines)

Every path follows one pitch plan (`voiceforge.sing.curve.PitchCurve`), so the three engines
agree on when a note's pitch changes:

* **Beats and consonants.** A note's beat is where its vowel starts. Onset consonants are sung
  *before* the beat, and on the Microsoft voices so is a vowel unit's unvoiced start
  (aspiration after P, T or K, or a breathy start after a rest). The voicing, and with it the
  pitch, therefore starts on the beat. Codas end the note.
* **Legato.** Two notes are *joined* when the next syllable's first sound starts within 30 ms
  of the end of the previous note's slot, or when they are one syllable held over several notes
  (a melisma). The same rule holds on every path (`timeline.notes[i]['joined']`). On the PSOLA
  path, joined syllables cross-fade over 10 ms instead of dipping, and a vowel without coda
  consonants runs on into the next syllable instead of ending in the word's breathy fade.
* **Glides** (`glide`, default 0.03 s) **are centred on the beat** between joined notes. Half
  of the glide happens before the beat and half after it, along a raised-cosine curve in log
  frequency, so the pitch is exactly halfway (the geometric mean of the two notes) on the beat.
  A glide is at most 45 % of either note, so short notes keep a steady middle. With
  `glide=0` the pitch changes on the beat. Through a consonant, the consonant carries the old
  pitch until the glide starts. A note after a rest takes its pitch from its first sound.
  Values of 0.05-0.08 s give a smoother legato.
* **Vibrato** (`vibrato_cents`, default 20 cents, at `vibrato_rate` 5.5 Hz) starts
  `vibrato_delay` (0.2 s) after the beat, fades in over 0.15 s, and fades out over 0.08 s
  before a glide into the next note. Notes shorter than about 0.35 s stay straight. Use
  `vibrato_cents=0` for a straight tone.

## How the Microsoft voices sing exactly (`engine='exact'`, the default for them)

The synthesizer back end of msttssyn.dll takes a list of segments (unit, duration, up to five F0
points, amplitude). VoiceForge has a bit-exact port of it (`voiceforge.ms.synth`). The singer
builds that segment list itself, so the result is exactly what the original back end makes of
it: `Synthesizer(voice).render_pcm(timeline.segments)` gives the same samples.

* **Units.** The voice's own decision trees choose a unit for every phone from its neighbours.
  Consonants and the transitions into and out of vowels therefore sound as they do in speech.
* **Reach.** The back end keeps every new pitch period within half to double the unit's
  *recorded* period, and some units have irregular recorded periods. For example, Mary's IY
  unit 2509 has a 28-sample period in the middle of its vowel. Every vowel unit (the single
  natural unit of a short note, the attack, the sustain and the release) and every voiced
  consonant is therefore checked against the pitch it must sing, including glides and vibrato.
  A unit with even one period that cannot reach the pitch is replaced. The replacement keeps
  the real neighbour on the side that matters: the attack keeps the left neighbour, the release
  keeps the right, a natural unit or consonant keeps both. It comes from another word position
  or another neighbour on the free side. Notes whose periods are clamped anyway are listed in
  `timeline.messages` and counted per note (`clamped_periods`).
* **Long notes.** The back end repeats a voiced frame at most 3 times and an unvoiced one at
  most twice, so a unit can only be stretched so far. A long note is therefore a chain: an attack
  unit, several steady *sustain* units of the same vowel, and a release unit. Sustain units are
  chosen from the inventory for low spectral change, no unvoiced frames and periods that reach
  the note. Diphthongs sustain on their first vowel (AY on AA, EY on EH, OY on AO). With
  vibrato, a sustain segment holds at most one vibrato cycle. With `smoothness` above 0 (default
  50) the sustain segments of a note play ONE smooth walk over the sustain unit
  (`voiceforge/ms/smoothloop.py`), cut where the segments meet, instead of restarting the unit in
  every segment: the old chain pulsed about 5 times a second with the default vibrato. 0 keeps
  the old chain; the segments then re-render with the plain back end, otherwise with
  `timeline.synthesizer(voice)`, which knows the walk's virtual units.
* **Timing.** Every segment's output length is predicted with the engine's own period layout
  (0x636710da). Each segment's duration is fitted to end within a period of its target, and the
  next segment absorbs the rounding. Consonants keep their natural length (times
  `consonant_scale`) and are shortened only on fast notes, so the vowel always gets at least
  half the note.
* **Variants.** `variant=` applies a CFG variant's effects (whisper, reverb, filters) exactly as
  the engine would.

### Exactly which periods are exact

The back end reads F0 from a line through whole-Hz points at the start of each new period
(`Lt = ftol(22050 / F)`). VoiceForge reads the pitch plan at each period's *middle*, so a period
that straddles a beat takes the note it mostly belongs to. Then:

* **A note held straight is exact.** Two whole-Hz points far outside the segment make the line
  sit at the value whose period is `round(22050 / f)` samples. Every voiced period of the hold is
  exactly that long. The only error is the whole-sample period: under 1 cent at 65 Hz, about
  4 cents at 220 Hz, at most 17 cents at 440 Hz. The same holds after a glide into the note: the
  glide's points come first, then two far points on the exact line. The back end's point
  search walks past the first far point as soon as the glide is over.
* **A hold followed by a bend in the same segment cannot be exact.** No set of whole-Hz points
  makes a line exact before a later bend; such a hold would get `ftol(22050 / F)` for the best
  whole `F`, which is up to 13 cents off at Sam's lowest notes. The singer avoids that case.
  Through a consonant, the glide starts in the consonant. Between two vowels (a melisma, or
  syllables without consonants), a note's units end where the glide *starts*, and the next
  note's first unit sings the whole glide and then its exact hold. So with `vibrato_cents=0`
  every held period of every note is exact.
* **Glides and vibrato** follow the plan through at most five whole-Hz points per segment.
* `timeline.notes[i]['period_cents_max']` is the largest difference between a period and the
  plan in the note's steady part, taken from the back end's own layout (no measurement), and
  `clamped_periods` counts periods the [Ls/2, 2 Ls] rule kept off the plan.
  `tests/test_sing_regress.py` checks, period by period, that every held note of a lyric render
  is exact (glide 0).

### Measured accuracy (this machine, December 2026)

48 renders: Sam, Mary and Mike x the 8 library melodies x (no lyrics, generated filler
syllables), `glide=0.03`, `vibrato_cents=0`, each checked with `verify()` and against the back
end's own period layout.

| | Sam | Mary | Mike |
|---|---|---|---|
| worst note (`verify`, cents) | 5.1 | 8.4 | 7.8 |
| mean per song (cents) | 1.8-3.0 | 2.5-4.8 | 2.4-4.4 |
| notes measured / unvoiced | 528 / 0 | 528 / 0 | 528 / 0 |
| clamped vowel periods | 0 | 0 | 0 |
| largest held-period error (layout, cents) | 4.5 | 7.7 | 7.7 |

* From the back end's own layout (ground truth, no measurement): there are no clamped vowel periods
  and every held period is the whole-sample period nearest the note. The largest error is
  7.7 cents, which is half a sample at G3. Every vowel's voicing starts within 11.4 ms of its
  beat.
* Measured from the audio, without lyrics: all 519 pitch changes and voicing onsets are within
  12.7 ms of the beat, with mean -1.1 to +1.9 ms per song. With lyrics: 478 of 492 are within
  20 ms. Of the other 14, 13 are voicing onsets after an aspirated or fricative consonant (read
  20-48 ms late), where the measurement itself is coarse (see `verify()` below), and one is a
  pitch crossing read at 21 ms. The ground truth for all 14 notes is within 11.4 ms.
* Glides: the round-3 check found that the default glide made the audible pitch change lag the
  beat by 26-30 ms. On mountain_king without lyrics, with the same estimator before and after:
  the old renderer averaged +18.5 to +23.2 ms (12 to 34 of 43 changes over 20 ms); now it
  averages -0.1 to +0.5 ms (max 6.9 ms; none over 20). With `glide=0`, timing is as before.
* With the default `vibrato_cents=20`: the same 48 renders have no clamped periods, and every voicing
  starts within 11.6 ms of its beat (ground truth). The worst measured note is 9.3-11.9 cents per
  voice, except one short Sam note at 26 cents: its 103 ms steady part lies on a vibrato
  downswing, and the layout follows the vibrato plan within 1.1 cents there. Vibrato points are
  whole Hz, so at Sam's lowest notes a period can be up to 31 cents off the smooth vibrato curve
  (1 Hz is 26 cents at 65 Hz). Pitch changes are measured within 18 ms of the truth.

### Ranges

`sing.voice_range(voice)` gives the notes at which at least half of a voice's stressed-vowel
units reach the pitch with every frame. Measured: Sam B1-G3, Mary G2-D#4, Mike D#2-B3.
`transpose='auto'` (the default) moves the melody by whole octaves into that range. `'fit'`
moves it by any number of semitones, and a number transposes by exactly that much. Notes
outside the range are listed in `timeline.messages`. For more range, design a voice with a
different pitch (`voiceforge.ms.transform`) and sing with that.

### Volume and clipping

Sustained vowels are louder than speech, so at `volume=1` many songs exceed full scale. The
engine itself would clip them. Of the 48 library renders (3 voices x 8 melodies, with and
without lyrics), 24 clip, or 26 with the default vibrato, by up to about 290 samples.
`timeline.peak` is the largest sample before the final clip, as a fraction of full scale.
`timeline.safe_volume` is the largest volume, to 0.01, at which it stays below full scale; the
back end is linear in the segment amplitudes. When samples clip, `timeline.messages` says so and
names that volume, for example
`143 sample(s) clip at full scale (peak 1.32 x full scale at volume 1.00); volume=0.75 or lower
avoids it`. The named volumes were 0.73-0.98. Rendered again at the named volume, none of those
renders clipped (`tests/test_sing_regress.py` checks this). A reverb variant clips inside its
mix, so for it the value is an estimate.

## TruVoice and TTS3000 (`engine='psola'`, the default for them)

These engines cannot be given segments. Each word is therefore spoken by the original engine
(slower than normal and near the melody's pitch), split into syllables at energy valleys, and
every syllable is moved to its note with TD-PSOLA:

* the pitch follows the plan above (centred glides, vibrato);
* the vowel is stretched to fill the note. It starts where its voicing starts when there is no
  onset consonant or the last one is unvoiced, so a soft attack lands on the beat;
* onset consonants keep their spoken length and land before the beat;
* joined syllables cross-fade (10 ms), and a vowel without coda consonants runs on into the
  next syllable.

The PSOLA comes from `voiceforge.fx.psola` when the effects package is installed, otherwise
from the built-in one (`voiceforge.sing.dsp.psola`); `timeline.messages` says which was used.
`voiceforge.fx.psola` is given the syllable's own F0 track (from the clean spoken word, carried
through the time map, with voicing filled across the vowel and across short drop-outs), not its
own tracking of the stretched audio. Otherwise a nasal or the end of a far-stretched vowel can
stay at the speaking pitch. Each syllable's vowel is checked against the plan. Where the effects
PSOLA strays (more than 10 % of its frames more than 50 cents off), the built-in PSOLA renders
that syllable instead, and `timeline.messages` counts how often.

Measured on 16 renders: TruVoice Adult Male #1 / Female #1 and TTS3000 English male / female x
twinkle, mountain_king and funeral_march with filler lyrics, plus mountain_king without lyrics
(`vibrato_cents=0`):

* pitch: the worst note in a song is 0.1-6.8 cents, with means 0.1-1.2 cents, and no note
  unmeasured;
* without lyrics, the measured pitch changes average +4 to +10 ms after the beat, max 32 ms. 4
  of 176 are over 20 ms, all on TruVoice Female. TTS3000 male, which the round-3 check found
  reaching the new note up to 65 ms early, now has none over 20 ms (max 11 ms);
* with lyrics, 26 of 263 measured onsets are more than 20 ms from the beat. Onset nasals and
  liquids keep part of the engine's speaking pitch (about -25 to -55 ms early), and a seam
  between two PSOLA'd syllables can show a short pitch blip (two readings near -113 ms). Voicing
  after S/T/K can read 20-35 ms late;
* the effects PSOLA strayed from the plan in 9 of about 690 syllables, and the built-in one sang
  those.

The sound is that of a pitch-corrected recording, not the engine's own synthesis, and it is less
exact than the Microsoft path.

## The original engine itself (`engine='engine'`, Microsoft voices)

msttssyn.dll can also sing from SAPI 4 tagged text. VoiceForge adds a temporary monotone CFG
variant to a copy of the voice and gives each word `\Pit=` (its first note), `\Spd=` and
`\Pau=`. It renders and finds each word's first vowel in the segment dump (a `\Mrk=` bookmark
per word). It then works out where that vowel's *voicing* starts, from the segment's period
layout, and corrects the pauses and speeds. It renders again, up to four times. The timeline's
notes use the dump's real vowel segments (`vowel_start` / `vowel_end`; `voicing_start`), so
`verify()` measures the vowels and not the pauses the engine adds. Notes that the engine sings
without a vowel of their own (later syllables of a word) are listed in `timeline.messages`.

Measured on Sam, twinkle with filler lyrics:

* Each word's vowel median is within 9.9 cents (mean 4.3).
* Inside the vowels the lowest 60 ms chunk is 67.5 cents flat on one note. The spread now shows
  where the engine lets a vowel sag; the round-3 check found this hidden behind the median.
* In the segment dump, the words' first voicing starts within 19.5 ms of their beats. Measured
  from the audio (11 of 42 notes measurable), voicing averages +17 ms late, with a maximum of
  46 ms and 2 notes over 20 ms. Aligning segment starts instead of voicing gave +36 ms on
  average.

Pitch can only change from word to word, and the engine cannot hold a vowel much longer than in
speech (it pauses instead). `timeline.tagged_text` holds the final text. `sing.tagged_text()`
builds such a text without rendering, for use live in MS Agent with a voice that has a monotone
variant.

## Checking a render: `sing.verify()`

`verify(pcm, rate, timeline)` measures the audio. It reads nothing from the timeline except
where each note should be. Per note:

* `measured_hz` / `cents`: the pitch of the note's steady part (`steady_start`..`steady_end`:
  after the glide into it, before the glide out of it). The `method` is the first of these that
  works:
  * `'period-residual'`: each pitch period correlated with the next (`dsp.local_period_track`),
    searched within 2 semitones of the note, on the LPC residual. That signal is pulses, so
    moving formants do not pull the estimate. Median over the middle 80 %.
  * `'period'`: the same on the waveform.
  * `'yin'`: YIN refined by the residual autocorrelation, searched within 10 semitones, so a
    note far off still reads far off and an octave error reads as unvoiced (None).

  Plain YIN frames read Sam's exact B1 25 cents sharp, and the waveform period track read an
  exact F#2 57 cents flat. Both were checked against the back end's own period layout.
* `cents_low` / `cents_high`: the lowest and highest 60 ms chunk of the same period track
  (inner chunks smoothed by a median of three; the first and last chunk as they are). A falling
  end or a drift shows here even when the median is on pitch (vibrato slower than a chunk
  counts too).
* `onset_ms` / `onset_method`: when the note starts in the audio, relative to its beat.
  * `'pitch'`: after a joined note at least 150 cents away, when the join stays voiced, the
    moment the pitch crosses the middle of the two notes (`dsp.pitch_crossing`).
  * `'voicing'`: through an unvoiced consonant, or after a rest, where the vowel's voicing
    starts (`dsp.voicing_onset`).
  * None otherwise: joined notes closer than 150 cents, or a voiced consonant after a rest.
* `planned_onset_ms`: the timeline's own voicing start against the beat. On the `'exact'` path
  this is ground truth, because the timeline comes from the back end's own period layout.
* `'exact'` path: `period_cents_max` and `clamped_periods` from that layout.

Accuracy of the measurement itself:

* On synthetic pulse trains with known events, the crossing is within 4.5 ms for steps and
  10 ms for 30 ms glides, and the voicing onset is within 3 ms (`tests/test_sing_curve.py`).
* Against the `'exact'` path's ground truth: over the 48 renders above, the pitch crossing is within 17.5 ms of the layout's truth for all
834 measured changes (p95 9.7 ms, mean +0.9 ms). The voicing onset averages +8.6 ms with p95
30.6 ms and max 47.7 ms (177 onsets).
* The voicing onset uses YIN frames about two periods long. On low voices after an aspirated or
  fricative consonant it can read a few tens of milliseconds late.

## The timeline

`render()` returns `(pcm, rate, timeline)`. The `SingTimeline` holds:

* `notes`: per sung note, its target Hz, its slot (`start` = the beat, `end`), where its vowel
  sounds (`vowel_start` / `vowel_end`), where its voicing starts (`voicing_start`), its steady
  part (`steady_start` / `steady_end`), `joined`, `onset_phones`, its syllable and word. On the
  `'exact'` path it also has `periods`, `clamped_periods`, `clamped` and `period_cents_max`;
* `words` and `phones`: text and PhoneFile phones with start and end in seconds;
  `timeline.lip_sync()` gives just these, for MS Agent lip-sync (LWV) export;
* `segments`: the exact synthesis segments (`'exact'` and `'engine'` paths);
* `transpose`, `engine`, `messages`, `melody` (as sung), `tagged_text`, `peak`,
  `safe_volume`.

`timeline.to_json()` saves all of it.

## Parameters

Every parameter of `render()` is described in `sing.PARAMS`, with its range, default and a
one-line help text (the GUI builds its tooltips from these):

| key | default | what it does |
|---|---|---|
| `transpose` | `'auto'` | octave shift into the voice's range; `'fit'` or semitones |
| `vibrato_cents` | 20 | vibrato depth on long notes (0 = straight; 20-40 natural) |
| `vibrato_rate` | 5.5 Hz | vibrato speed |
| `vibrato_delay` | 0.2 s | straight tone before the vibrato fades in |
| `glide` | 0.03 s | slide between joined notes, centred on the beat |
| `consonant_scale` | 1.0 | consonant length factor |
| `volume` | 1.0 | loudness factor (see Volume and clipping) |
| `vowel` | `AA1` | vowel for notes without lyrics |
| `lead_in` / `tail` | 0.15 s / 0.3 s | silence before and after |
| `a4` | 440 Hz | tuning |

The following keyword arguments are also accepted:

* `variant`: a CFG variant (Microsoft voices);
* `overflow`, `underflow` and `phones_source`: passed to `assign_lyrics`;
* `source_speed`: the speaking rate of the source words in the PSOLA path (default 0.8);
* `progress(fraction, message)` and `cancel() -> bool`: callbacks for long renders. Progress
  ends at 1.0 on every path.

## Command line

```
py -m voiceforge.sing --voice sam --melody twinkle --text "old machines can sing again" -o out.wav
py -m voiceforge.sing --voice truvoice --midi song.mid --track 1 -o out.wav --vibrato 30
py -m voiceforge.sing --list
```

The command prints the messages and a JSON summary of `verify()`: pitch, spread, measured
onsets, clamped periods, peak and safe volume.

## Notes for developers

* The package re-exports `render()`, so `voiceforge.sing.render` is that function. To reach the
  module itself, use `from voiceforge.sing.render import ...` or
  `importlib.import_module('voiceforge.sing.render')`.
* Only numpy and the standard library are used. The `'exact'` path runs on any platform; the
  other paths need the original engines (Windows).
* Tests:
  * `tests/test_sing_melody.py`, `test_sing_midi.py` (generated MIDI files),
    `test_sing_melodies.py`, `test_sing_lyrics.py` and `test_sing_render.py`;
  * `test_sing_curve.py`: the pitch plan and the onset estimators on synthetic signals;
  * `test_sing_regress.py`: one test per finding of the round-3 check (clipping advice, exact
    periods, centred glides, aspiration before the beat, PSOLA legato and glide, audio-measured
    onsets, engine-path vowel spans).

  Engine-heavy tests are skipped with `VOICEFORGE_FAST=1`, and voice-dependent tests are
  skipped when the pack is missing.
