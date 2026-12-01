# Effects

VoiceForge's effects turn the old voices into robots, choirs, chipmunks, singers, sobbing or
giggling characters, telephone calls and underwater gurgles. There is one effect model with two
implementations that produce the same samples:

* **`voiceforge.fx`** (Python + numpy): offline renders, previews and WAV/LWV export on any OS;
* **`tools/fantasiax/fxdsp`** (C99, streaming): the same effects **live** inside Fantasia X, the
  SAPI 4 wrapper engine, so a character in MS Agent can speak through them.

Both read the same JSON effect chains and the same random seed. The C version outputs the same
audio, delayed by a fixed latency it reports (Fantasia X shifts lip-sync bookmarks by it). The
parity tests check every effect and preset, bitcrush before every pitch effect and random chains;
the stated tolerance is 1 LSB on at most 0.1 % of the samples, and on the build machine the
outputs are bit-identical, also for 909 realistic pairs and triples on the original voices. Only a
chain that stacks many pitch effects at extreme settings drifts apart (see Limitations). The
32-bit Fantasia X engine differs from the 64-bit reference at rare rounding near-ties (at most
0.1 % of the samples, by 1 LSB or one bitcrush step; docs/FANTASIA_X.md).

## Quick start

```python
from voiceforge import fx
from voiceforge.engines import sapi4

r = sapi4.render('Hello, I am Sam.', voice='Sam', events=True, dump_segments=True)
out = fx.apply(r.pcm, r.rate, fx.preset_chain('Robot monotone in A'))           # int16, same length
out = fx.apply(r.pcm, r.rate, [{'effect': 'vibrato', 'depth': 60, 'rate': 5.5},
                               {'effect': 'reverb', 'room': 70}])
out = fx.apply(r.pcm, r.rate, fx.preset_chain('Funeral singer'), events=fx.events_from_render(r))
js = fx.chain_to_json(fx.preset_chain('Shouting'))      # what FantasiaX.json and the C library take
ms = 1000 * fx.latency(fx.preset_chain('Shouting'), r.rate) / r.rate      # live latency in ms
```

* A **chain** is a list of `{'effect': name, parameter: value, ...}`. Missing parameters take
  their defaults, `'enabled': False` skips an entry, and values may use the extreme range (beyond
  it, `ValidationError`). The effects run in list order.
* Values are numbers (int, float or numpy numbers). `True`/`False` is accepted only for on/off
  parameters (`fit_octave`, `loop`), and text only for choices (`'C#'`, `'minor'`), notes
  (`'A3'`, `'57'`) and melody names. `{'effect': 'echo', 'delay': True}` or `'delay': '500'`
  raises `ValidationError` (a checkbox or an unparsed entry field stored in a number is a bug to
  report, not something to guess). The C library uses the default for such a value.
* `fx.apply(pcm, sr, chain, events=None, seed=1)` takes mono int16 (or float in [-1, 1]) and
  returns int16 of the **same length**. Effects never lengthen the sound: echo and reverb tails
  stop at the end of the input, so leave some silence at the end if you want the tail.
* `seed`: every random choice (noise, jitter, jumps, bubbles, laugh bursts) comes from it. The
  same seed gives the same output, in Python and in C.
* **Events** are word, phone and syllable timings in samples. `fx.events_from_render(result)`
  takes them from an engine render (`sapi4.render(..., events=True)` or `tv.render_result(...,
  events=True)`), and a timeline dict `{'words': [...], 'phones': [...], 'syllables': [...]}` works
  too. They steer *sing*, *boing*, *deranged*, *hysterical* and *crying*. Without them, those
  effects fall back to voiced onsets or an internal clock.
* `fx.EFFECTS` and `fx.PRESETS` are the catalogues the GUI builds its controls from. Each parameter
  has `key, label, min, max, default, unit, help, extreme_min, extreme_max` (plus `step` and,
  for lists, `choices`).

Tools for other modules:

* `fx.pitch_track(pcm, sr) -> (times, f0)` is the pitch tracker the effects use: 5 ms frames,
  0 Hz = unvoiced.
* `fx.psola(pcm, sr, f0_in, ratio_or_target_curve, formant=0, stretch=1, out_len=None)` is
  formant-preserving pitch change. It takes a ratio, a `(times, Hz)` target curve, per-frame
  ratios or a callable `fn(t_s, f_hz) -> f_hz`, and can also time-stretch. Singing uses it for
  TruVoice and TTS3000.
* `fx.time_stretch(pcm, sr, factor)` changes the duration without changing pitch or vowels.

## Where the effects run

| | offline (`voiceforge.fx`) | live in MS Agent (Fantasia X + fxdsp) |
|---|---|---|
| all effects and presets below | yes | yes (`live = True` for every effect) |
| events | everything in the render (words, phones, syllables) | what Fantasia X can pass on while it streams. Effects work without events, so a live voice still bounces, laughs and sings (on voiced onsets) |
| melodies | resolved by name from `voiceforge.sing.melodies` | baked into the JSON as `notes`/`bpm` by `chain_to_json` |
| speed | 30 to 600x real time | 45x real time for pitch effects at 22 kHz, hundreds of times for filters (one core) |
| latency | none (whole file) | constant per chain: 0 for filters, 10 ms with a compressor or a voice-following noise, 46 ms for the whisper, about 71 ms (22 kHz) for any pitch effect |

## Effect reference

Every pitch effect (pitch shift, vibrato, autotune, monotone, sing, boing, deranged, harmony,
and the pitch parts of shout, hysterical, crying and rasp) runs through one engine. A pitch
tracker finds the period and pitch marks one per cycle; formant-preserving TD-PSOLA then
re-spaces those cycles at the new pitch. Consecutive pitch effects in a chain share one pitch
pass and its latency. Unvoiced sounds (s, f, sh, breaths) pass through unchanged.

#### `pitch_shift` - Pitch shift

Moves the voice up or down while keeping its vowels (PSOLA).

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `semitones` | Semitones | -12..12 (-24..24) | 0.0 | st | Pitch change in semitones; +12 is one octave up. |
| `cents` | Fine tune | -100..100 | 0.0 | cents | Extra pitch change in cents (1/100 of a semitone). |
| `formant` | Formant shift | -4..4 (-12..12) | 0.0 | st | Moves the vowel resonances too; + sounds smaller (chipmunk), - bigger. |

Stages at the defaults: none at the defaults; latency at 22050 Hz: 0 samples.

#### `vibrato` - Vibrato

Periodic pitch wobble with exact depth and rate.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `depth` | Depth | 0..200 (0..1200) | 50.0 | cents | Peak pitch deviation in cents (100 = one semitone either way). |
| `rate` | Rate | 0.5..12 (0.05..40) | 5.5 | Hz | Wobbles per second. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

#### `tremolo` - Tremolo

Periodic loudness wobble.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `depth` | Depth | 0..100 | 50.0 | % | How far the loudness dips each cycle (100 = to silence). |
| `rate` | Rate | 0.5..20 (0.05..60) | 5.0 | Hz | Wobbles per second (in phase with vibrato at the same rate). |

Stages at the defaults: ampmod tremolo; latency at 22050 Hz: 0 samples.

#### `autotune` - Autotune

Snaps the voice to the notes of a key and scale.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `key` | Key | C, C#, D, D#, E, F, F#, G, G#, A, A#, B | C | choice | Key (tonic) of the scale the voice is snapped to. |
| `scale` | Scale | major, minor, harmonic_minor, chromatic, pentatonic, minor_pentatonic, blues, dorian, mixolydian, whole_tone | major | choice | Which notes are allowed (chromatic = every semitone). |
| `speed` | Retune speed | 0..400 (0..2000) | 20.0 | ms | Time to glide onto a note; 0 = instant hard robot snap. |
| `amount` | Amount | 0..100 | 100.0 | % | How much of the correction is applied; 100 % = exactly on the note. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

#### `monotone` - Monotone

Flattens the voice onto one note.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `note` | Note | 24..96 (0..127) | 57 | midi | Target note as a MIDI number (57 = A3 = 220 Hz, 69 = A4 = 440 Hz). |
| `fit_octave` | Nearest octave | 0..1 | 1 | bool | Use the octave of the note closest to the voice (keeps male/female range); off = exactly this note. |
| `amount` | Amount | 0..100 | 100.0 | % | How flat: 100 % = exactly on the note, less keeps some intonation. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

#### `chorus` - Chorus

Several slightly delayed, wobbling copies: a classic ensemble chorus.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `voices` | Voices | 1..6 (1..8) | 3 | voices | Number of delayed copies mixed with the voice. |
| `depth` | Depth | 0..10 (0..30) | 3.0 | ms | How far each copy's delay swings (more = more detuning). |
| `rate` | Rate | 0.05..8 (0.01..20) | 0.8 | Hz | Speed of the delay swing. |
| `mix` | Mix | 0..100 | 50.0 | % | Share of the chorus copies in the output. |
| `delay` | Delay | 5..40 (1..100) | 15.0 | ms | Average delay of the copies. |

Stages at the defaults: moddelay; latency at 22050 Hz: 0 samples.

#### `bitcrush` - Bitcrush

Lo-fi digital grit: fewer bits and a lower sample rate.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `bits` | Bits | 2..16 (1..16) | 6 | bits | Bits per sample kept (fewer = grittier). |
| `rate` | Target rate | 1000..22050 (100..48000) | 6000.0 | Hz | Sample rate the sound is held down to (clamped to the input rate). |
| `mix` | Mix | 0..100 | 100.0 | % | Share of the crushed signal in the output. |

Stages at the defaults: shape crush; latency at 22050 Hz: 0 samples.

#### `ring_mod` - Ring modulator

Multiplies the voice by a tone: the classic metallic robot.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `freq` | Frequency | 10..1000 (0.1..8000) | 80.0 | Hz | Frequency of the modulating tone (30-100 Hz = robot, higher = bell-like). |
| `mix` | Mix | 0..100 | 100.0 | % | Share of the modulated signal in the output. |
| `shape` | Waveform | sine, square, triangle | sine | choice | Waveform of the modulating tone. |

Stages at the defaults: shape ring; latency at 22050 Hz: 0 samples.

#### `shout` - Shout

Shouting: higher, brighter, pressed, saturated and compressed.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `drive` | Drive | 0..24 (0..40) | 9.0 | dB | Saturation (pressed, strained voice). |
| `brightness` | Brightness | 0..100 | 60.0 | % | Boost of the presence and treble bands. |
| `lift` | Pitch lift | 0..7 (-12..12) | 3.0 | st | Pitch raise in semitones (people shout higher). |
| `compression` | Compression | 1..12 (1..40) | 4.0 | ratio | Compressor ratio (evens out the loudness). |

Stages at the defaults: psola, biquad x4, dynamics, shape drive; latency at 22050 Hz: 1783 samples.

#### `hysterical` - Hysterical

Laughing while talking: bursts of "ha-ha" pitch and loudness pulses with breath. Events: word events (engine word timings) when present, an internal clock otherwise.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `intensity` | Intensity | 0..100 | 70.0 | % | How strong and how frequent the laugh bursts are. |
| `laugh_rate` | Laugh rate | 2..9 (0.5..20) | 4.5 | Hz | "Ha"s per second inside a burst. |

Stages at the defaults: psola, ampmod hyst, noise hyst; latency at 22050 Hz: 1783 samples.

#### `crying` - Crying

Sobbing: shaky falling pitch, catches in the voice and gasps. Events: word events (engine word timings) when present, an internal clock otherwise.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `intensity` | Intensity | 0..100 | 70.0 | % | How strong the sobbing is. |
| `sob_rate` | Sob rate | 0.2..3 (0.05..8) | 0.8 | Hz | Sobs per second when the engine gives no word timings. |

Stages at the defaults: psola, ampmod cry, noise cry; latency at 22050 Hz: 1783 samples.

#### `rasp` - Rasp

Rough, raspy, old voice: period jitter, shimmer, creak and breath noise.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `jitter` | Jitter | 0..10 (0..30) | 2.0 | % | Random period-to-period pitch variation. |
| `shimmer` | Shimmer | 0..6 (0..12) | 1.5 | dB | Random period-to-period loudness variation. |
| `noise` | Breath noise | 0..100 | 30.0 | % | Breathy aspiration noise following the voice. |
| `creak` | Creak | 0..100 | 30.0 | % | Vocal fry: every other pulse is weaker (period doubling). |

Stages at the defaults: psola, noise none; latency at 22050 Hz: 1783 samples.

#### `whisperize` - Whisper

Turns voiced speech into a whisper (noise with the same vowels).

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `amount` | Amount | 0..100 | 100.0 | % | Share of the whisper in the output (100 % = no voice left). |
| `lowcut` | Low cut | 0..1500 (0..4000) | 300.0 | Hz | Removes the low rumble a whisper does not have. |
| `smooth` | Smoothing | 150..1000 (50..3000) | 400.0 | Hz | Spectral smoothing width; wider removes more of the pitch. |

Stages at the defaults: whisper stft 1024; latency at 22050 Hz: 1023 samples.

#### `echo` - Echo

Repeating echo with feedback.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `delay` | Delay | 20..1000 (1..3000) | 250.0 | ms | Time between repeats. |
| `feedback` | Feedback | 0..90 (0..99) | 35.0 | % | How much of each repeat comes back again. |
| `damping` | Damping | 0..100 | 30.0 | % | Each repeat gets duller. |
| `mix` | Mix | 0..100 | 40.0 | % | Loudness of the repeats. |

Stages at the defaults: echo; latency at 22050 Hz: 0 samples.

#### `reverb` - Reverb

Room reverberation (Schroeder/Freeverb-style).

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `room` | Room size | 0..100 | 60.0 | % | Bigger rooms ring longer. |
| `damping` | Damping | 0..100 | 40.0 | % | Soft rooms absorb the treble. |
| `mix` | Mix | 0..100 | 30.0 | % | Share of the reverberation in the output. |
| `predelay` | Pre-delay | 0..100 (0..500) | 10.0 | ms | Gap before the reverberation starts. |

Stages at the defaults: reverb; latency at 22050 Hz: 0 samples.

#### `eq` - Equalizer

Three-band tone control with optional low and high cut.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `low_gain` | Bass | -18..18 (-30..30) | 0.0 | dB | Low shelf at 200 Hz. |
| `mid_gain` | Mid | -18..18 (-30..30) | 0.0 | dB | Peaking band at the mid frequency. |
| `mid_freq` | Mid frequency | 200..5000 (50..10000) | 1000.0 | Hz | Centre of the mid band. |
| `mid_q` | Mid width (Q) | 0.3..6 (0.1..20) | 1.0 | Q | Higher Q = narrower mid band. |
| `high_gain` | Treble | -18..18 (-30..30) | 0.0 | dB | High shelf at 4 kHz. |
| `lowcut` | Low cut | 0..1000 (0..4000) | 0.0 | Hz | High-pass below this frequency (0 = off). |
| `highcut` | High cut | 0..12000 (0..20000) | 0.0 | Hz | Low-pass above this frequency (0 = off). |

Stages at the defaults: none at the defaults; latency at 22050 Hz: 0 samples.

#### `telephone` - Telephone

Narrow telephone band with a little line distortion.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `low` | Low edge | 150..800 (50..2000) | 300.0 | Hz | Lowest frequency the line passes. |
| `high` | High edge | 2000..5000 (1000..10000) | 3400.0 | Hz | Highest frequency the line passes. |
| `drive` | Distortion | 0..18 (0..36) | 6.0 | dB | Line and earpiece distortion. |
| `noise` | Line noise | 0..100 | 5.0 | % | Hiss on the line. |

Stages at the defaults: biquad x5, shape drive, noise none; latency at 22050 Hz: 0 samples.

#### `radio` - Radio

Old AM radio: band-limited, squashed, with static.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `low` | Low edge | 80..600 (30..2000) | 200.0 | Hz | Lowest frequency the radio passes. |
| `high` | High edge | 2000..8000 (1000..12000) | 4500.0 | Hz | Highest frequency the radio passes. |
| `drive` | Distortion | 0..18 (0..36) | 6.0 | dB | Speaker and tube distortion. |
| `static` | Static | 0..100 | 15.0 | % | Hiss and crackle. |
| `compress` | Compression | 1..12 (1..40) | 4.0 | ratio | Broadcast compressor ratio. |

Stages at the defaults: biquad x5, dynamics, shape drive, noise none; latency at 22050 Hz: 220 samples.

#### `underwater` - Underwater

Muffled, warbling, gurgling voice with bubbles.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `depth` | Depth | 0..100 | 60.0 | % | How muffled (deeper = darker). |
| `warble` | Warble | 0..100 | 50.0 | % | Slow wavering of the pitch. |
| `gurgle` | Gurgle | 0..100 | 40.0 | % | Fast bubbly loudness flutter. |
| `bubbles` | Bubbles | 0..100 | 40.0 | % | Rising bubble blips mixed in. |

Stages at the defaults: moddelay, biquad x3, ampmod gurgle, bubbles; latency at 22050 Hz: 0 samples.

#### `sing` - Sing

Sings a melody: each syllable or word gets the next note. Events: syllable or word events when present, voiced onsets otherwise.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `melody` | Melody | a melody name | scale | name | Tune from the melody library (voiceforge.sing.melodies). |
| `unit` | Notes follow | auto, syllable, word, onset, tempo | auto | choice | What moves to the next note: syllables, words, voiced onsets or the tune's own tempo (auto = best available). |
| `transpose` | Transpose | -12..12 (-36..36) | 0.0 | st | Moves the whole tune up or down. |
| `fit_octave` | Fit octave | 0..1 | 1 | bool | Move the tune by octaves to sit near the voice's own pitch. |
| `glide` | Glide | 0..200 (0..1000) | 40.0 | ms | Slide time between notes (portamento). |
| `amount` | Amount | 0..100 | 100.0 | % | How exactly the notes are hit (100 % = exactly). |
| `vib_depth` | Vibrato depth | 0..100 (0..400) | 25.0 | cents | Singer's vibrato on held notes. |
| `vib_rate` | Vibrato rate | 3..8 (0.5..20) | 5.5 | Hz | Singer's vibrato speed. |
| `tempo` | Tempo | 50..200 (10..400) | 100.0 | % | Speed of the tune for "tempo" and "onset" timing. |
| `loop` | Loop | 0..1 | 1 | bool | Start the tune again when it runs out of notes. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

#### `boing` - Boing

Springy bouncing pitch on every word. Events: word events (engine word timings) when present, an internal clock otherwise.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `depth` | Bounce | 0..12 (0..24) | 5.0 | st | Size of the spring bounce in semitones. |
| `freq` | Spring rate | 2..16 (0.5..40) | 7.0 | Hz | Bounces per second. |
| `decay` | Decay | 50..800 (10..3000) | 250.0 | ms | How quickly each bounce dies away. |
| `interval` | Clock | 200..1500 (50..5000) | 500.0 | ms | Time between bounces when the engine gives no word timings. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

#### `deranged` - Deranged

Wild random pitch jumps and wobbles. Events: word events (engine word timings) when present, an internal clock otherwise.

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `range` | Range | 0..12 (0..24) | 7.0 | st | Largest random jump in semitones. |
| `glide` | Glide | 0..300 (0..2000) | 60.0 | ms | Slide time to each new random pitch. |
| `wobble` | Wobble | 0..6 (0..12) | 1.5 | st | Extra random wobble within each word. |
| `interval` | Clock | 100..1000 (50..5000) | 300.0 | ms | Time between jumps when the engine gives no word timings. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

#### `harmony` - Harmony

Adds one or two extra voices at fixed intervals (detuned trio, organum, choir).

| key | label | range (extreme) | default | unit | what it does |
|---|---|---|---|---|---|
| `voices` | Extra voices | 1..2 | 2 | voices | How many extra voices are added. |
| `interval2` | Interval 1 | -24..24 (-36..36) | 4.0 | st | Pitch of the first extra voice in semitones. |
| `interval3` | Interval 2 | -24..24 (-36..36) | 7.0 | st | Pitch of the second extra voice in semitones. |
| `level` | Level | 0..100 | 70.0 | % | Loudness of the extra voices. |
| `detune` | Detune | 0..30 (0..100) | 8.0 | cents | Detunes the extra voices for a thicker sound. |

Stages at the defaults: psola; latency at 22050 Hz: 1563 samples.

## Presets

Old-Macintosh-style novelty voices under generic names. The sung presets use public-domain tunes from
`voiceforge.sing.melodies` (`a|b` lists fallbacks when a tune is missing); `fx.preset_chain(name)` returns an
editable copy.

| preset | chain | what it does | events help |
|---|---|---|---|
| Laughing | hysterical(intensity=100, laugh_rate=5.0) | Laughs all the way through: ha-ha pitch and loudness pulses with breath. | word timings place the laughs on words |
| Sheep | pitch_shift(semitones=3) > vibrato(depth=120, rate=7.5) > tremolo(depth=60, rate=7.5) > eq(mid_gain=6, mid_freq=1200, mid_q=1.5, lowcut=200) | Bleating: a fast, wide vibrato locked to a tremolo, nasal and a little higher. | - |
| Underwater | underwater(depth=65, warble=60, gurgle=45, bubbles=50) | Muffled and gurgling, wavering pitch, with bubbles. | - |
| Spring | boing(depth=6, freq=7, decay=300) > echo(delay=110, feedback=20, mix=18) | Boing: every word bounces on a spring. | word timings start a bounce on each word |
| Deranged | deranged(range=9, glide=50, wobble=2, interval=280) > tremolo(depth=15, rate=6) | Wild random pitch jumps and wobbles. | word timings move the jumps to word starts |
| Alien trio | monotone(note=57, fit_octave=1, amount=60) > harmony(voices=2, interval2=4, interval3=-8, level=85, detune=20) > ring_mod(freq=40, mix=30) | Three detuned, half-flattened voices with a metallic edge. | - |
| Ring-mod robot | monotone(note=50, fit_octave=1, amount=90) > ring_mod(freq=55, mix=70) | Flat robotic monotone through a ring modulator. | - |
| Bell choir | sing(melody=westminster or bells or twinkle, glide=10, vib_depth=0) > harmony(voices=2, interval2=12, interval3=19, level=50, detune=3) > ring_mod(freq=440, mix=25) > reverb(room=80, mix=35) | Sings a chime tune in octaves with a bell-like metallic ring. | syllable or word timings move to the next note |
| Organ chant | sing(melody=dies_irae or chant, glide=60, vib_depth=10) > harmony(voices=2, interval2=-5, interval3=-12, level=70, detune=4) > chorus(voices=2, depth=1.5, rate=5.5, mix=30) > reverb(room=90, mix=40, predelay=30) | Chants the Dies Irae in parallel fourths and octaves in a big church. | syllable or word timings move to the next note |
| Funeral singer | sing(melody=funeral_march or chopin, vib_depth=40, vib_rate=5.0, glide=60) > reverb(room=70, mix=30) | Sings Chopin's funeral march, slow vibrato, in a hall. | syllable or word timings move to the next note |
| Victory singer | sing(melody=pomp_and_circumstance or pomp or elgar or ode_to_joy, vib_depth=30, glide=30) > shout(drive=4, brightness=40, lift=0, compression=3) > reverb(room=50, mix=25) | Sings a triumphant march tune, bright and strong. | syllable or word timings move to the next note |
| Cello song | sing(melody=mountain_king or grieg, transpose=-12, vib_depth=35, glide=25) > rasp(jitter=0.5, shimmer=0.5, noise=15, creak=0) > eq(low_gain=4, mid_gain=3, mid_freq=400, high_gain=-6) > reverb(room=50, mix=20) | Sings In the Hall of the Mountain King low and bowed. | syllable or word timings move to the next note |
| Raspy old man | pitch_shift(semitones=-2) > rasp(jitter=3, shimmer=2.5, noise=35, creak=45) > tremolo(depth=12, rate=5.5) > eq(lowcut=120, high_gain=-3) | Low, rough, creaky and breathy, with an old man's tremor. | - |
| Whisper | whisperize(amount=100, lowcut=400) | A breathy whisper with the same words. | - |
| Shouting | shout | Raised, bright, strained and compressed: shouting. | - |
| Crying | crying(intensity=80) | Sobbing: shaky falling pitch, catches in the voice and gasps. | word timings put the sobs on word starts |
| Hysterical | hysterical(intensity=70) | Talking while trying not to laugh: giggle bursts between words. | word timings put the giggles on word starts |
| Autotune pop | autotune(key=C, scale=major, speed=0, amount=100) > chorus(voices=2, depth=1.5, mix=25) > reverb(room=40, mix=20) | Hard-snapped to C major, doubled and shiny. | - |
| Robot monotone in A | monotone(note=57, fit_octave=1, amount=100) > bitcrush(bits=8, rate=11025, mix=50) | Dead flat on the note A (nearest octave), slightly digital. | - |
| Chipmunk chorus | pitch_shift(semitones=12, formant=4) > harmony(voices=2, interval2=4, interval3=7, level=60, detune=10) > chorus(voices=2, depth=2, mix=25) | Three tiny high voices singing along in a chord. | - |
| 8-bit | autotune(key=C, scale=chromatic, speed=0, amount=100) > bitcrush(bits=5, rate=5500, mix=100) | Chiptune: pitch stepped to semitones and crushed to a few bits. | - |

## How the character effects work

* **Shout**: raises the pitch (`lift`), then an EQ adds the pressed-voice F1 bump (700 Hz), a
  presence peak (2.5 kHz) and treble. A compressor (threshold -28 dB) evens out the loudness, and
  a tanh drive adds strain while keeping peaks within full scale. On the four voices: +7 to +13 dB
  louder, 1.2 to 1.5 times brighter, and +270 to +295 cents higher with the default 3 semitones.
* **Hysterical / Laughing**: a schedule fires at each word (or every 0.9 s ± 30 % without
  words). With probability `0.3 + 0.7 * intensity`, a trigger starts a laugh burst of 0.35 to
  0.8 s, scaled by intensity. Inside a burst, each "ha" (at `laugh_rate`) has its own shape:
  * pitch jumps up by about 3 semitones, then falls;
  * the burst's pitch rises overall;
  * loudness attacks in 8 % of the cycle, then decays;
  * a breathy "h" noise (band-passed around 2 kHz) starts every pulse.

  Between bursts the voice is slightly raised and trembles at 7 Hz. Laughing is the same effect
  at intensity 100 and 5 "ha"s per second.
* **Crying**: the voice is raised by about 1.5 semitones and shakes, with two incommensurate
  tremor frequencies (5.3 and 8.1 Hz) plus pitch jitter. Sobs come at word starts (or at
  `sob_rate` ± 35 % without words). Each sob does three things:
  * the voice breaks up by 4 semitones, then falls 2.5 semitones over 0.6 s;
  * the loudness flutters at 7.5 Hz (the "catch");
  * an inhaled gasp (band-passed noise, 0.35 s) follows.

  Breathiness about 28 dB below the voice runs throughout.
* **Rasp / Raspy old man**: each pitch cycle gets a random period change (jitter, Gaussian) and a
  random level change (shimmer). Every other cycle is weakened for creak, a period doubling that
  sounds like vocal fry. Breath noise (1.5 to 6 kHz) follows the voice's loudness.
* **Whisperize**: an STFT with 32 ms frames at 75 % overlap. Each frame's spectrum is smoothed over
  `smooth` Hz, which removes the harmonics but keeps the vowel shape. Its phases are replaced by
  seeded random ones, and bass below `lowcut` is rolled off. On the engine voices the voiced
  fraction drops from about 0.7 to 0.03.
* **Sing**: one note per word (`unit = word`), per syllable (syllable events, or vowel phone
  events), per voiced onset, or on the tune's own timing (`tempo`).
  * `auto` uses syllables when the engine gives phones, else words, else onsets.
  * In onset mode a note also moves on after its written length, so long phrases keep moving
    through the tune.
  * Coinciding word events, which TruVoice reports per chunk, each take a note, so the tune stays
    aligned with the words.
  * `fit_octave` moves the tune by octaves next to the voice (see "Nearest octave" below for how
    the octave is chosen).
  * Notes glide (`glide`) and get a singer's vibrato that fades in over 250 ms.
* **Boing / Spring**: a damped sine bounce of the pitch (`depth` semitones, `freq` Hz, `decay`)
  starts at every word. Without words it starts on a clock (`interval` ± 20 %).
* **Deranged**: every word (or `interval` ± 35 %) picks a random target within ± `range`
  semitones. It glides there smoothly and adds a random two-sine wobble.
* **Harmony**: one or two extra PSOLA voices at fixed intervals, detuned ± `detune` cents. It is
  used for Alien trio (detuned trio), Bell choir (octave + twelfth), Organ chant (organum in
  fourths and octaves) and Chipmunk chorus (a major chord).
* **Underwater**: a slow two-sine delay warble shifts the pitch by about 2 % at 0.7 and 1.9 Hz.
  Two resonant low-passes (about 1 kHz at the default depth) plus a bass shelf muffle the voice.
  An FM'd 11 Hz loudness flutter adds gurgle, and rising-pitch bubble blips are mixed in.
* **Telephone / Radio**: fourth-order band limits plus a mid peak and tanh distortion. Radio adds
  a broadcast compressor, hiss and random crackle. Telephone adds line hiss.

## Measured on the original voices

All numbers come from renders of the original engines on this machine: Sam, Mary and Mike
(22050 Hz, msttssyn.dll) and TruVoice Adult Male #1 (11025 Hz). The sentence was "Hello there. I
am a talking computer, and today I will try something new." Run `py -m voiceforge.fx.demo --out
DIR` to repeat them. Pitch was measured with `voiceforge.fx.measure`, a normalised
autocorrelation (40 ms windows), so the check does not rely on the effects' own tracker.

**Pitch shift** (share of voiced frames within ± 50 cents of the target):

| voice | +5 semitones | -7 semitones | left unshifted |
|---|---:|---:|---:|
| Sam | 95.5 % | 96.6 % | 0.7 % |
| Mary | 92.2 % | 92.2 % | 0.8 % |
| Mike | 91.6 % | 91.6 % | 3.5 % |
| TruVoice | 76.9 % | 75.6 % | 7 to 10 % |

The median shift is within 3 cents of the request. Most of the remaining frames sit at voicing
boundaries, where a 40 ms window mixes two pitches. TruVoice is harder: at 11 kHz its noisy
excitation leaves 7 to 10 % of voiced frames below the tracker's voicing threshold, so those
frames keep their pitch.

**Vibrato** (synthetic vowels at 110, 150 and 210 Hz; 8, 11.025 and 22.05 kHz; depth 10 to 300
cents, rate 2 to 8 Hz; per-cycle zero-crossing pitch). The rate is exact to 0.01 Hz. The depth
is within 2.4 % in the worst case (300 cents at 6 Hz on a 110 Hz voice, slightly smoothed
because each output cycle holds one pitch) and within 1 % typically. Against an exactly
synthesised vibrato measured with the same independent tracker (72 cases at 11.025 and 22.05
kHz), the depth is within 1.1 % and the rate within 0.001 Hz at both rates; a 10-cent vibrato at
11 kHz carries 0.6 cents of extra jitter (before the fractional pitch marks of fxdsp 1.1: 11
cents, and depth errors up to 9 %).

**Autotune**, hard (`speed` 0, `amount` 100), on frames where two trackers agree:

| voice | C major: median distance to the nearest note | within 10 cents | chromatic: median |
|---|---:|---:|---:|
| Sam | 1.9 cents | 95 % | 2.3 cents |
| Mary | 2.2 cents | 92 % | 2.6 cents |
| Mike | 2.2 cents | 92 % | 2.4 cents |
| TruVoice | 3.8 cents | 86 % | 4.2 cents |

The input sits 38 to 48 cents from the C-major notes. With `speed` 40 ms the median deviation is
13 to 19 cents, which is intended: natural glides pass through, as with a moderate retune speed.

**Monotone** ("Robot monotone in A", nearest octave) lands on A2 (110 Hz) for Sam, Mike and
TruVoice and on A3 (220 Hz) for Mary. The median deviation is under 6 cents and the measured
median shift for Sam is +145 cents (101 to 110 Hz is +147 cents). A held note is flat: on a steady
vowel at 118, 150 and 210 Hz, monotone to A3 and a +3 semitone shift measure a mean within 0.2
cents of the target, a cycle-to-cycle standard deviation under 1.6 cents and a worst cycle under 4
cents, at 11.025 kHz (TruVoice, every MS Agent character) as at 22.05 kHz. (Before fxdsp 1.1 the
pitch marks sat on whole samples: at 11 kHz that gave up to 12 cents of cycle jitter, 24 cents
worst, and a bias of up to 9 cents when the input period's fraction stayed on one side of .5.)
When the input pitch moves a lot, PSOLA output still has a few cents of cycle-to-cycle jitter,
about the size of natural voice jitter.

**Nearest octave** (`fit_octave` of monotone and sing: Robot monotone in A, Ring-mod robot, Alien
trio and the singers). Measured on 672 renders: 8 such presets, 12 sentences (8 start with a
fricative or affricate: "Check", "Shall", "Sixty", "Seven", "She", ...), Sam, Mary and Mike at
22.05 kHz and TruVoice Male #1, #2, #3 and #7 (Genie, Peedy, Merlin, Robby) at 11.025 kHz,
measuring the monotone or sing stage alone. No output is two octaves from the octave nearest the
whole sentence any more. Before fxdsp 1.1, 37 of 200 renders of the same kind jumped one or two
octaves ("Check the settings first." on Sam went from 107 to 428 Hz, live too), because the octave
locked within 11 ms of a spurious 434 Hz "voiced" blip at the "Ch". Now 120 of the 672 land one
octave from the whole-sentence octave: in 86 the first 0.3 s of the sentence are in that octave (a
live effect cannot hear the rest of the sentence; TruVoice's sentences rise and fall a lot), in 21
the voice sits within 1.5 semitones of the half-way point, in 4 the nearer note would be below
60 Hz (Peedy), and the rest are measurement errors on Peedy's creaky voice. The checker's original
script (5 presets on the full chain, 8 sentences, 200 renders) now flags 15 instead of 37: 14 are
harmony presets measured on the full chord (the tracker follows a lower harmony voice; the
monotone or sing stage alone is on target) and 1 is a sentence that starts in the upper octave.

**Sing**: with the engines' word events, every measurable word of all four voices lands on its
own melody note, within 30 cents (tests/test_fx_engines.py).

**Presets** (level change, spectral-centroid ratio, median pitch change; "-" where the output has
no single pitch: chords, whisper, ring modulation):

| preset | Sam | Mary | Mike | TruVoice |
|---|---|---|---|---|
| Laughing | -8.4 dB, x1.31, +128 c | -7.8 dB, x1.21, +118 c | -7.6 dB, x1.27, +103 c | -7.3 dB, x1.07, +109 c |
| Sheep | -4.2 dB, x1.77, +318 c | -4.4 dB, x1.41, +300 c | -3.7 dB, x1.36, +318 c | -3.5 dB, x1.21, +292 c |
| Underwater | -0.3 dB, x0.53, +0 c | -0.3 dB, x0.75, +5 c | -1.2 dB, x0.54, +4 c | -1.4 dB, x0.56, -4 c |
| Spring | -0.4 dB, x0.97, -27 c | -0.6 dB, x1.01, -23 c | -0.8 dB, x1.02, -5 c | -0.8 dB, x0.93, -6 c |
| Deranged | -1.1 dB, x0.95, -1 c | -1.4 dB, x0.96, -37 c | -1.4 dB, x1.00, -38 c | -1.9 dB, x0.91, +3 c |
| Alien trio | -3.0 dB, x0.94, - | -3.8 dB, x1.05, - | -3.5 dB, x0.96, - | -3.6 dB, x0.92, - |
| Ring-mod robot | -5.6 dB, x1.01, - | -5.6 dB, x0.97, - | -5.9 dB, x0.98, - | -6.3 dB, x1.05, - |
| Bell choir | -2.2 dB, x0.96, -327 c | -2.9 dB, x0.99, +31 c | -2.7 dB, x0.92, -401 c | -2.5 dB, x0.69, +537 c |
| Organ chant | +0.9 dB, x0.87, - | +0.0 dB, x0.89, - | -0.2 dB, x0.87, - | -0.2 dB, x0.53, -122 c |
| Funeral singer | -0.0 dB, x0.93, +250 c | -0.6 dB, x1.01, -682 c | -0.4 dB, x0.86, +1 c | -0.4 dB, x0.83, -56 c |
| Victory singer | +4.2 dB, x1.42, -109 c | +3.5 dB, x1.22, +111 c | +4.5 dB, x1.16, +796 c | +8.5 dB, x1.09, +726 c |
| Cello song | +2.5 dB, x0.76, -543 c | +2.4 dB, x0.87, -273 c | +1.6 dB, x0.75, -799 c | +1.6 dB, x0.71, -849 c |
| Raspy old man | -3.3 dB, x1.40, -199 c | -3.0 dB, x1.19, -342 c | -2.9 dB, x1.10, -207 c | -2.8 dB, x1.15, -207 c |
| Whisper | -5.3 dB, x1.83, - | -5.2 dB, x1.60, - | -3.6 dB, x1.38, - | -3.7 dB, x1.40, - |
| Shouting | +7.7 dB, x1.49, +295 c | +6.7 dB, x1.36, +292 c | +7.9 dB, x1.34, +294 c | +12.6 dB, x1.21, +268 c |
| Crying | -1.5 dB, x0.94, +60 c | -1.6 dB, x0.97, +84 c | -2.0 dB, x0.86, +66 c | -2.1 dB, x0.95, +70 c |
| Hysterical | -4.7 dB, x1.07, +79 c | -4.2 dB, x1.06, +62 c | -4.4 dB, x0.99, +65 c | -4.4 dB, x0.85, +108 c |
| Autotune pop | -0.2 dB, x0.94, -53 c | -0.4 dB, x0.96, -43 c | +0.1 dB, x0.88, -99 c | +0.2 dB, x0.73, -9 c |
| Robot monotone in A | -0.4 dB, x0.98, +145 c | -1.2 dB, x1.09, +411 c | -0.9 dB, x0.93, -106 c | -1.2 dB, x0.93, -160 c |
| Chipmunk chorus | -0.5 dB, x1.24, -32 c | -2.1 dB, x1.48, -1069 c | -1.2 dB, x1.35, -70 c | -0.9 dB, x0.96, +119 c |
| 8-bit | -0.1 dB, x1.27, +35 c | -0.1 dB, x1.27, +8 c | -0.1 dB, x1.17, -6 c | -0.1 dB, x1.05, -60 c |

**Speed** on Sam (5.7 s, one core): pitch presets run 30 to 60x real time in numpy and about 45x
in C; whisper runs 140x and 270x; filters run hundreds of times faster than real time.

## Tips

* **Order matters.** Put pitch effects first: they track the clean voice best, and consecutive
  pitch effects share one pass. Put space effects last (echo, reverb). *Shout before reverb*
  sounds like a shout in a hall; *reverb before shout* compresses the reverb too.
* **Pitch down more than an octave** leaves gaps between pulses (a PSOLA limit), so it buzzes.
  For a huge low voice, combine `pitch_shift -7` with `formant -3`.
* **Chipmunk**: pitch up with `formant` +3 to +4. A pitch shift alone keeps the adult vowels, which
  sounds like a high-pitched adult rather than a small creature.
* **Autotune**: `speed` 0 gives the hard robot / T-Pain snap, 20 to 50 ms sounds natural, and
  `amount` 50 % gives a gentle pull. Pick the key of the backing music; `chromatic` only quantises
  to semitones.
* **Monotone** with `fit_octave` keeps each voice in its own register. Turn it off to force the
  exact note: A4 on Sam sounds like a chipmunk. The octave is the one nearest the voice's first
  0.3 s of real voicing, and it does not change after that, so the robot stays on one note even
  when the sentence falls. Fitted notes stay within 60 to 600 Hz (a 73 Hz voice gets A2, not A1).
* **Sing** follows the words, so short texts with one word per note work best. Use `unit = tempo`
  to sing the tune with its own rhythm whatever the text is. In MS Agent (live), syllables come from
  voiced onsets, and a note never outlasts its written length.
* **Laughing / crying / boing** sound best with engine word events (offline renders). Live in
  Fantasia X they use their clocks: lower `interval` / raise `sob_rate` for more activity.
* **Levels**: shout, radio and telephone get louder (compression and drive), and laughing is
  about 8 dB quieter on average (the pulses). Add an `eq` with gain if you need to match levels.
* **Determinism**: change `seed` in `fx.apply` (or the Fantasia X mode) to get a different but
  repeatable laugh, rasp or bubble pattern.
* **Extreme mode** widens every parameter to its hard range: vibrato to 12 semitones, pitch
  shift to two octaves, formant to an octave, echo feedback to 99 %. The C library clamps to
  the same hard limits.

## Limitations (honest list)

* TD-PSOLA needs a voiced, periodic signal. Breathy or noisy frames that the tracker calls
  unvoiced keep their pitch, which is up to 10 % of TruVoice's voiced frames (see above). Pitch
  changes above about one octave sound increasingly synthetic.
* Pitch effects add about 71 ms of latency live, at any sample rate (1563 samples at 22050 Hz,
  781 at 11025 Hz). Fantasia X compensates bookmarks, so lip-sync stays aligned, but a live chain
  starts speaking that much later.
* Echo and reverb tails are cut at the end of the input (effects preserve the length).
* Live (Fantasia X) event support depends on what the base engine reports while streaming. The
  library takes word/phone/syllable events, but without them the event-driven effects use
  onsets and clocks.
* The measurements above use one sentence per voice, except the nearest-octave measurement (12
  sentences, 7 voices) and the flatness measurements (synthetic vowels). They show the effects
  work as designed; they do not prove every sentence or voice will sound the same.
* **The nearest octave is decided early.** It is the octave of the voice's first 0.3 s of voicing
  (voiced stretches under 30 ms do not count), with 100 cents of hysteresis around the half-way
  point once 0.1 s is counted, and then it is locked for the sentence. A sentence that starts high
  and falls far (or starts low and rises) keeps the first octave: 86 of the 672 renders (13 %) in the
  measurement above, mostly TruVoice. While the first 0.3 s are still coming in, the octave can
  still change.
* **Parity of stacked extreme chains.** A chain of many effects with several pitch effects in a
  row on already-processed audio, at extreme settings (the 23-effect chain with every parameter at
  its extreme maximum, at 44.1 kHz), drifts apart between numpy and C (thousands of LSB on 28 % of
  the samples). The values passed between stages then differ in the last bit (numpy's vectorised
  sin/exp and summation order against the C runtime's), and a later stage's tracker makes a
  different decision. Each stage on its own is exact on 16-bit input, and realistic chains are
  exact (909 pairs and triples on the original voices, 150 random chains, every preset).

## Implementation (for developers)

* `voiceforge/fx/spec.py`: `EFFECTS`, parameters, validation. `presets.py`: `PRESETS`.
  `compiler.py`: effect to stages, merging of pitch passes, latency. `pitch.py`: tracker, marks,
  PSOLA, modifiers. `stages.py`: everything else. `events.py`: events and trigger schedules.
  `rng.py`: counter-based random numbers. `music.py`: scales and melodies. `native.py`: ctypes
  bridge to the C library. `measure.py`: independent measurements. `demo.py`: demos and metrics.
* `tools/fantasiax/fxdsp/` is the C99 library: see its README for the API, the event types, the
  latency formulas and the parity rules. `fx_params.h` is generated from `spec.py` by
  `gen_params.py`, and a unit test checks that it is current.
* **Tracker**: normalised cross-correlation on 5 ms frames, 60 to 600 Hz. A lag counts only if
  its correlation rises at least 0.2 above every shorter lag. The voicing threshold is 0.5, and
  the shortest peak within 93 % of the best one wins, to avoid octave errors. A 3-frame median
  follows. YIN was tried first, but it missed 10 to 36 % of these TTS voices' voiced frames. The
  correlations are direct sums (numpy: `einsum` over a strided view, as fast as the FFT it
  replaced): on quantised input, above all after `bitcrush`, neighbouring lags often tie exactly,
  and only exact arithmetic breaks the tie as C does (with the FFT, bitcrush > pitch chains were
  up to 56232 LSB apart).
* **Pitch marks** follow each cycle by normalised cross-correlation with the previous one, refined
  to a fraction of a sample by a parabola through the neighbouring scores, so every mark sits at
  the same phase without drift; asymmetric Hann windows sum to exactly 1 and grains are read with
  Catmull-Rom interpolation.
* **Nearest octave** (`pitch.OctaveFit`, C `octfit_*`): a time-weighted histogram (25-cent bins)
  of the voice's pitch; voiced runs under 30 ms are dropped when they end; the median's octave
  locks after 0.3 s of counted voicing, with 100 cents of hysteresis once 0.1 s is counted, within
  60 to 600 Hz.
  Synthesis is time-synchronous: each output cycle takes the nearest analysis grain, spaced at
  `period / ratio`, with gain `sqrt(phi / ratio)` and Catmull-Rom interpolation for formant
  scaling.
* Tests: `tests/test_fx_spec.py` (catalogue, JSON, events, RNG), `test_fx_dsp.py` (measured
  behaviour on synthetic signals), `test_fx_parity.py` (C vs numpy) and `test_fx_engines.py`
  (original voices; skipped with `VOICEFORGE_FAST=1`).
