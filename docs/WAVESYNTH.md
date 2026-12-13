# The Wave Synth

The Wave Synth is VoiceForge's own voice engine. It makes speech from waveforms and noises, the way the
speech chips of the 1980s, old game consoles and synthesizers did. It is a toolbox with presets: a voice
picks how its vowels are made (formant filters, formant oscillators or a vocoder), the wave that buzzes and
the noise that hisses, and any of the tools a voice or a synthesizer has: vibrato, whole notes or glide,
arpeggio, shaky voice, creak, growl, tremolo, two LFOs, a resonant filter, ring modulator, tin can,
chorus, flanger, echo and glitch.

A Microsoft voice (Sam, Mary or Mike) reads the text. It decides which sounds the text has, how long each
one lasts and how the pitch moves. The Wave Synth then makes those sounds. So a line keeps the engine's
timing, and an MS Agent character's mouth follows it. The sound itself is all new: nothing of the
Microsoft or L&H engines is in it.

The desktop program's **Wave Synth** page uses the functions described here; its manual page is
[manual/22-wave-synth.md](manual/22-wave-synth.md).

## Quick start

```python
from voiceforge import wavesynth
from voiceforge.wavio import write_wav

voice = wavesynth.preset('Robot')          # a dict of every setting (see "Settings")
voice['pitch'] = 80
pcm, rate, line = wavesynth.speak('Hello there.', voice)
write_wav('hello.wav', pcm, rate)

# the same reading, another voice: no second reading
pcm, rate = wavesynth.render(line, wavesynth.preset('Old timer'))
```

`speak(text, voice=None, engine='auto', seed=7)` returns `(pcm, rate, line)`. The PCM is 16-bit mono
(numpy `int16`) at the voice's sample rate. `voice=None` is the default voice (the Classic preset).
`engine` says how the reader reads:

* `'engine'`: the installed Microsoft engine, exactly;
* `'python'`: VoiceForge's own front end (it needs the [one-time setup](manual/01-getting-started.md));
* `'auto'`: the engine when it is installed, otherwise the front end.

## How a line is made

1. **Reading.** `PhoneLine.from_text(reader, text)` (or `wavesynth.read_line(text, voice)`) takes the
   phones of the reader's reading, with their times, their loudness, the words, and the pitch curve every
   5 ms. `PhoneLine.from_phones()` builds a line by hand, and `PhoneLine.from_timeline()` takes a
   timeline of the Speech editor.
2. **The score** (`wavesynth.score`). Every phone gets its formants and its hiss from a table of
   published measurements of speech (Klatt 1980; Peterson and Barney 1952; `wavesynth/phones.py`). The
   score turns them into one value per sample: formants F1 to F3 and their bandwidths, voicing,
   aspiration, frication with the hiss's centre and bandwidth, and the pitch. The tracks are smoothed, so
   the mouth moves rather than jumps. The phones keep the times of the line, scaled by the sample rate and
   the speed. After the last phone the score leaves 0.15 s for the sound to die away.
3. **The pitch.** The reader's intonation is scaled (**pitch**, **intonation**). Then come the tools
   that move it: whole notes or gliding, vibrato, arpeggio, the pitch LFOs, drift, shaky voice and creak.
4. **The vowels**, made one of three ways:
   * `filters`: a buzz and a hiss through a chain of 3 to 5 resonators, one per formant;
   * `oscillators`: each formant is an oscillator of its own, started again at every pitch period and
     fading like a struck string. The values move in steps of a game console's frame, 60 a second by
     default;
   * `vocoder`: a formant voice is split into 8 to 32 bands. The loudness of each band shapes the same
     band of a chord of saw waves; where the voice hisses, the chord is noise.
5. **The tools on the sound**, in this order:
   * the filter (its cutoff can follow an LFO), tremolo and the volume LFOs;
   * the ring modulator and the tin can;
   * chorus, flanger, echo and glitch.
6. **The finish.** The offset is removed and the bits are cut (fewer than 16). The level is set to
   -18 dB RMS, the level of the other VoiceForge voices, and the peaks are bent smoothly below full
   scale.

Every tool keeps the length and the timing of the line, so the lip-sync never moves. An echo's last
repeats are cut at the end of the line.

**The same every time.** The random parts (drift, shaky voice, creak, glitch, the random LFO shapes,
the hiss) come from two generators seeded by `seed` (7 unless you give another). The same line, voice
and seed always give the same samples. Another seed is another take.

## Presets

Every preset is the default voice with a few settings changed. `wavesynth.preset(name)` returns all its
settings, `wavesynth.preset_names()` the names in order, and `wavesynth.find_preset('old-timer')` finds a
name written loosely.

| Preset | Changes from the defaults |
|---|---|
| Classic | (the defaults) |
| Classic higher | `formants=4`, `pitch=185`, `intonation=85`, `formant_shift=117`, `breath=5` |
| Smooth | `buzz=glottal`, `rate=22050`, `pitch=110`, `intonation=100`, `breath=6`, `drift=4`, `vibrato_on=on`, `vibrato_depth=6`, `vibrato_delay=0` |
| Chip | `method=oscillators`, `bits=4`, `pitch=175`, `intonation=100`, `pitch_mode=notes` |
| Chip soft | `method=oscillators`, `chip_wave=triangle`, `chip_f2=75`, `chip_f3=45`, `bits=5`, `pitch=196`, `intonation=100`, `pitch_mode=notes` |
| Robot | `buzz=saw`, `formants=4`, `rate=16000`, `pitch=92`, `intonation=0`, `breath=0`, `ring_on=on`, `ring_depth=85`, `tincan_on=on`, `tincan_feedback=50` |
| Toy | `buzz=pulse`, `pulse_width=30`, `hiss=chip`, `formants=4`, `rate=8000`, `bits=8`, `pitch=135`, `intonation=45`, `speed=108`, `breath=0` |
| Whisper | `buzz=none`, `rate=22050`, `pitch=110`, `intonation=100`, `breath=0` |
| Vocoder | `method=vocoder`, `formants=4`, `rate=16000`, `pitch=98`, `intonation=60`, `breath=0`, `pitch_mode=notes` |
| Vocoder octaves | `method=vocoder`, `formants=4`, `vocoder_chord=octaves`, `rate=16000`, `pitch=98`, `intonation=60`, `breath=0`, `pitch_mode=notes` |
| Old timer | `buzz=glottal`, `rate=22050`, `pitch=96`, `intonation=80`, `speed=94`, `breath=6`, `vibrato_depth=6`, `vibrato_delay=0`, `shaky_on=on`, `shaky=55`, `creak_on=on` |
| Alien | `pitch=150`, `intonation=120`, `formant_shift=108`, `lfo1_target=formants`, `lfo1_shape=smooth`, `lfo1_rate=2.5`, `lfo1_depth=22`, `lfo2_target=pitch`, `lfo2_rate=6.5`, `lfo2_depth=70` |
| Radio | `buzz=glottal`, `rate=22050`, `pitch=110`, `intonation=100`, `breath=6`, `drift=4`, `vibrato_depth=6`, `vibrato_delay=0`, `filter_on=on`, `filter_mode=bandpass`, `filter_cutoff=1700`, `echo_on=on`, `echo_delay=70`, `echo_feedback=20`, `echo_mix=15` |
| Arcade | `method=oscillators`, `pulse_width=25`, `chip_wave=pulse`, `bits=4`, `pitch=175`, `intonation=100`, `pitch_mode=glide`, `glide_time=30`, `lfo1_target=pulse_width`, `lfo1_shape=triangle`, `lfo1_rate=0.8`, `lfo1_depth=18` |
| Monster | `buzz=saw`, `pitch=62`, `intonation=60`, `formant_shift=82`, `creak_on=on`, `creak=40`, `growl_on=on`, `filter_on=on`, `filter_cutoff=2600`, `filter_resonance=0.9` |
| Broken robot | `buzz=saw`, `formants=4`, `rate=16000`, `pitch=92`, `intonation=0`, `breath=0`, `lfo1_target=pitch`, `lfo1_shape=random`, `lfo1_rate=6`, `lfo1_depth=250`, `ring_on=on`, `ring_depth=85`, `tincan_on=on`, `tincan_feedback=50`, `glitch_on=on`, `glitch_amount=60` |

The default is **Classic**. Old timer and Radio are built on Smooth but leave its vibrato off, which is
why their vibrato settings differ from the defaults while the vibrato itself is off.

## Settings

A voice is a dict of the settings below, in the units people think in (Hz, %, ms). `wavesynth.validate(voice)`
checks one and returns it complete:

* a missing setting gets its default;
* a number out of range is brought into range;
* a choice can be given by its value or by its label in the program;
* on/off settings take `True`/`False`, `on`/`off`, `yes`/`no` or `1`/`0`.

Values that are not numbers (NaN, infinity, `True` for a number) are refused. `validate(voice, strict=True)`
also refuses settings it does not know. `wavesynth.default_voice()` is the Classic voice.

A tool has a switch (`vibrato_on`, `echo_on`, `lfo1_target`, `arpeggio`); its other settings do nothing
while it is off. `wavesynth.applies(voice)` says, for every setting, whether it changes the sound of this
voice. `wavesynth.adjustable(voice)` says what the program lets you change: what applies, and also the
settings of a tool that is off, since changing one switches the tool on (to
`wavesynth.switch_on_value(tool)`: on, an LFO on the pitch, the arpeggio on a major chord). The program greys
out the rest, and makes the line again after every change. Some settings belong to one way of making vowels:

* `buzz`, `breath`, `drift` and the growl (`growl_on`, `growl`) work only with `filters`;
* `chip_*` only with `oscillators`, where `formants` and `hiss_level` do nothing;
* `vocoder_*` only with `vocoder`;
* `pulse_width` only with a pulse wave (the `pulse` buzz or the `pulse` chip wave);
* `glide_time` only when the pitch glides (`pitch_mode` `glide`).

`voiceforge wavesynth settings` prints every setting with its help text.

### Sound

| Setting | Values | Default | In the program |
|---|---|---|---|
| `method` | `filters`, `oscillators`, `vocoder` | `filters` | Vowels made by |
| `buzz` | `impulse`, `glottal`, `saw`, `square`, `pulse`, `triangle`, `sine`, `none` | `impulse` | Buzz |
| `pulse_width` | 5 to 95 % | 50 | Pulse width |
| `hiss` | `white`, `chip`, `chip_metallic` | `white` | Hiss |
| `formants` | 3 to 5 | 5 | Formants |
| `chip_wave` | `square`, `pulse`, `triangle`, `sine` | `square` | Chip wave |
| `chip_frames` | 0 to 120 per s | 60 | Chip frames |
| `chip_f2` | 0 to 100 % | 60 | Chip 2nd formant |
| `chip_f3` | 0 to 100 % | 35 | Chip 3rd formant |
| `vocoder_chord` | `fifth_octave`, `octaves`, `major`, `minor`, `single` | `fifth_octave` | Vocoder chord |
| `vocoder_bands` | 8 to 32 | 16 | Vocoder bands |
| `rate` | `8000`, `11025`, `16000`, `22050` | `11025` | Sample rate |
| `bits` | 4 to 16 bits | 16 | Bits |

### Voice

| Setting | Values | Default | In the program |
|---|---|---|---|
| `reader` | `sam`, `mary`, `mike` | `sam` | Read by |
| `pitch` | 40 to 400 Hz | 105 | Pitch |
| `intonation` | 0 to 200 % | 75 | Intonation |
| `formant_shift` | 70 to 140 % | 100 | Formants |
| `speed` | 50 to 200 % | 100 | Speed |
| `breath` | 0 to 30 % | 2 | Breath |
| `hiss_level` | 0 to 200 % | 100 | Hiss level |
| `drift` | 0 to 100 % | 0 | Pitch drift |

### Pitch

| Setting | Values | Default | In the program |
|---|---|---|---|
| `pitch_mode` | `smooth`, `notes`, `glide` | `smooth` | Pitch moves |
| `glide_time` | 5 to 300 ms | 40 | Glide time |
| `vibrato_on` | on / off | off | Vibrato |
| `vibrato_depth` | 0 to 200 cents | 35 | Depth |
| `vibrato_rate` | 1 to 12 Hz | 5.5 | Rate |
| `vibrato_delay` | 0 to 1.5 s | 0.18 | Delay |
| `arpeggio` | `off`, `major`, `minor`, `octave`, `fifth_octave` | `off` | Arpeggio |
| `arpeggio_rate` | 5 to 100 notes/s | 50 | Arpeggio rate |

### Character

| Setting | Values | Default | In the program |
|---|---|---|---|
| `shaky_on` | on / off | off | Shaky voice |
| `shaky` | 0 to 100 % | 50 | Amount |
| `creak_on` | on / off | off | Creak |
| `creak` | 0 to 100 % | 50 | Amount |
| `growl_on` | on / off | off | Growl |
| `growl` | 0 to 100 % | 50 | Amount |
| `tremolo_on` | on / off | off | Tremolo |
| `tremolo_depth` | 0 to 100 % | 40 | Depth |
| `tremolo_rate` | 0.5 to 20 Hz | 7 | Rate |

### LFOs

| Setting | Values | Default | In the program |
|---|---|---|---|
| `lfo1_target` | `off`, `pitch`, `volume`, `formants`, `filter`, `pulse_width` | `off` | LFO 1 moves |
| `lfo1_shape` | `sine`, `triangle`, `square`, `saw`, `random`, `smooth` | `sine` | Shape |
| `lfo1_rate` | 0.05 to 30 Hz | 3 | Rate |
| `lfo1_depth` | 0 to 1200 cents (pitch), 100 % (volume), 60 % (formants), 4 octaves (filter), 45 % (pulse width) | 120 | Depth |
| `lfo2_target` | `off`, `pitch`, `volume`, `formants`, `filter`, `pulse_width` | `off` | LFO 2 moves |
| `lfo2_shape` | `sine`, `triangle`, `square`, `saw`, `random`, `smooth` | `sine` | Shape |
| `lfo2_rate` | 0.05 to 30 Hz | 3 | Rate |
| `lfo2_depth` | 0 to 1200 cents (pitch), 100 % (volume), 60 % (formants), 4 octaves (filter), 45 % (pulse width) | 120 | Depth |

### Filter

| Setting | Values | Default | In the program |
|---|---|---|---|
| `filter_on` | on / off | off | Filter |
| `filter_mode` | `lowpass`, `highpass`, `bandpass`, `notch` | `lowpass` | Kind |
| `filter_cutoff` | 100 to 8000 Hz | 1500 | Cutoff |
| `filter_resonance` | 0.5 to 20 | 1 | Resonance |

### Effects

| Setting | Values | Default | In the program |
|---|---|---|---|
| `ring_on` | on / off | off | Ring modulator |
| `ring_hz` | 5 to 400 Hz | 38 | Tone |
| `ring_depth` | 0 to 100 % | 60 | Depth |
| `tincan_on` | on / off | off | Tin can |
| `tincan_ms` | 1 to 30 ms | 9 | Size |
| `tincan_feedback` | 0 to 90 % | 55 | Ring |
| `chorus_on` | on / off | off | Chorus |
| `chorus_mix` | 0 to 100 % | 50 | Mix |
| `chorus_depth` | 0.5 to 10 ms | 3 | Depth |
| `flanger_on` | on / off | off | Flanger |
| `flanger_rate` | 0.05 to 5 Hz | 0.3 | Rate |
| `flanger_feedback` | 0 to 90 % | 60 | Feedback |
| `flanger_mix` | 0 to 100 % | 60 | Mix |
| `echo_on` | on / off | off | Echo |
| `echo_delay` | 30 to 1000 ms | 180 | Delay |
| `echo_feedback` | 0 to 90 % | 35 | Repeats |
| `echo_mix` | 0 to 100 % | 35 | Mix |
| `glitch_on` | on / off | off | Glitch |
| `glitch_amount` | 0 to 100 % | 50 | Amount |

An LFO's `depth` is in the unit of what it moves: cents of pitch, % of the volume, % of the formants,
octaves of the filter cutoff, or % of pulse width. The highest value depends on the target (see the
table), and the program sets a suitable depth when you choose a target.

`wavesynth.describe(voice)` says what a voice is in one line, for example
`Formant filters (classic), 11025 Hz, pitch 105 Hz; ring modulator, tin can`.

## Voice files (.wsv)

`wavesynth.save_voice(path, voice, name)` writes a voice file, and `wavesynth.load_voice(path)` returns
`(settings, name)`. A voice file is UTF-8 JSON:

```json
{"format": "voiceforge-wavesynth-voice", "version": 1, "name": "Tin man",
 "settings": {"method": "filters", "buzz": "saw", "pitch": 80.0, "ring_on": true, "...": "..."}}
```

All settings are written. When a file is read:

* settings this VoiceForge does not know are dropped, so a file from a newer version still opens;
* missing settings get their defaults;
* out-of-range values are brought into range.

A file of a newer `version`, or one that is not a voice file, is refused with a clear message. A file is
written to `path.tmp` first and then renamed, so a failed save never leaves half a file.

## Lines (.json)

`voiceforge wavesynth line TEXT -o LINE.json` saves the reader's reading (`PhoneLine.to_dict()`): the
rate of its times, the text, the reader, the phones as `[name, start, end, amp, word]` (an empty name
is a pause), the words as `[text, [phone indexes]]`, and the pitch curve (`f0_times`, `f0_hz`).
`speak --line LINE.json` speaks it again with any voice, without reading the text again, on any machine.

## MS Agent

* **LWV lip-sync files.** `wavesynth.lwv_timeline(line, voice)` gives the phones and words in samples of
  the voice's sound (its rate and speed move them), and
  `voiceforge.agent.lwv.write_lwv(path, pcm, rate, line.balloon_text(), timeline)` writes the file. An
  MS Agent character plays it with its mouth following the words: `Character.Speak "", "line.lwv"`.
  `speak --lwv OUT.lwv` and the program's **Export LWV…** do this.
* **Speak in MS Agent** (the program) hands the sound and the same timeline to
  `voiceforge.agent.msagent.speak()`: the character says the line with lip-sync and the words in its
  balloon. Nothing has to be installed besides MS Agent 2.0.
* **Live in MS Agent.** A Wave Synth voice can be a voice of [Fantasia X](FANTASIA_X.md), VoiceForge's
  SAPI 4 engine, so that MS Agent characters (and any SAPI 4 program) speak every line with it. The
  program's **Live in MS Agent…** adds the voice to the Fantasia X voices (the Effects & Fantasia X
  page); `voiceforge fantasiax add-wavesynth PRESET|FILE.wsv` does the same. After **Write install
  scripts…** and one run of `Install-FantasiaX.ps1` as administrator, a character uses it through its
  TTSModeID.

  How it works: the voice's reader (Sam, Mary or Mike, Microsoft's `msttssyn.dll`) reads each line under
  Fantasia X as usual. Fantasia X keeps the reader's synthesis segments of the line (the phones, their
  lengths and the pitch points, the same data `--dump-segments` gives) and the Wave Synth speaks them,
  in C (`tools/fantasiax/fxdsp/ws_*.c`), at the stream's 22,050 Hz. The reader's timing is kept, so the
  word and mouth positions are moved onto the new sound (`ws_map_pos`) and lip-sync and bookmarks work.
  * **The same sound as the page.** The C engine is a port of `engine.py`. For every preset and tool it
    gives the samples of numpy's `render_settings()` resampled to 22,050 Hz (`native.live_render`).
    The vocoder can differ by 1 or 2 steps out of 32,767: numpy's FFT filter cuts its resonators'
    responses off at 1e-9, while the C engine runs them in full. Cutting at 1e-15 instead gives the
    same samples.
  * **Speed and pitch.** MS Agent's speed for the character (`ITTSAttributes::SpeedSet`) changes the
    reader's timing. MS Agent's pitch (`ITTSAttributes::PitchSet`) moves the voice's **Pitch** by the
    same ratio over the reader's own pitch (Sam 100, Mary 169, Mike 113), within 40 to 400 Hz
    (`native.live_pitch`; `ws_set_pitch`). It does so also where the reader itself refuses the pitch
    (Sam takes about 50 to 200, Mary 120 to 300, Mike 60 to 200).
  * **Pitch tags** (`\Pit=N\`, `\Rst\`) are followed as the readers keep them: a tag lasts into
    the next texts, and `\Rst\` is the reader's own pitch again. A line's pitch is the pitch asked
    for at each spoken character, averaged on a log scale, to 1/1000 Hz (`native.tag_pitch`; the same
    code in `FantasiaX.cpp`, `TagPitch`). A line with no tag, or with tags only before its first
    word, gets exactly that pitch. The Wave Synth sets the middle of each line's intonation to the
    voice's pitch, so a tag in the middle of a line moves the rest of the line against the start;
    the average puts the line about where the reader's own intonation is. `wavesynth.render()` follows
    the tags in a line's text in the same way (`native.line_pitch_ratio`), so the page sounds like MS
    Agent.
  * **Needs** `msttssyn.dll` 4.0.4.2512 (January 1999), the engine of Sam, Mary and Mike, because
    Fantasia X takes the segments from its code (`tools/fantasiax/wshook.cpp`, patched in memory, never
    on disk). With another build, an older FantasiaX.dll or a line whose segments cannot be matched to
    its audio, that line is spoken with the reader's own voice, and Fantasia X's log says why. The
    program warns about the first two (`fantasiax.wavesynth_reader_problem`, the install plan, **Test in
    MS Agent**).

## Command line

```
voiceforge wavesynth presets                       the presets
voiceforge wavesynth presets Robot                 one preset in full
voiceforge wavesynth settings                      every setting: range, unit, what it does
voiceforge wavesynth speak "Hello there." --preset Robot -o hello.wav --lwv hello.lwv
voiceforge wavesynth speak "Hi." --voice tin.wsv --set echo_on=on --set pitch=80 -o hi.wav
voiceforge wavesynth save tin.wsv --preset Robot --set pitch=80 --name "Tin man"
voiceforge wavesynth line "Hello there." -o hello.line.json
voiceforge wavesynth speak --line hello.line.json --preset Chip -o chip.wav
```

`speak` options:

* `--text-file FILE`, or `-` as the text to read stdin;
* `--engine auto|engine|python` for how the reader reads;
* `--reader sam|mary|mike`;
* `--seed N` for another take of the random parts;
* `--play` to play the result (Windows);
* `--json` to print a JSON summary.

`--set KEY=VALUE` refuses a setting it does not know. Every action prints `error: ...` and exits with 1
when something is wrong.

## Notes for developers

* The package (`voiceforge/wavesynth/`) uses only numpy and the standard library (`native.py`, the bridge
  to the C engine for the tests, also uses ctypes):
  * `line.py`: the reader's line;
  * `phones.py`: the phone table;
  * `score.py`: the per-sample tracks;
  * `dsp.py`: the building blocks: waves with band-limited edges, noises, resonators, a state-variable
    filter, LFO shapes and the limiter;
  * `engine.py`: the synthesizer;
  * `voice.py`: the settings, presets, voice files, `applies()` and `adjustable()`;
  * `__main__.py`: the command line.
* `voice.to_engine()` turns a voice's settings into the engine settings `engine.render_settings()` works
  on. Percentages are divided exactly, so a voice and the settings it was approved with give the same
  samples.
* **The sound was approved by ear** in December 2026, from a prototype and over three rounds of
  samples: the 9 first presets, then the tools, then the shaky voice and creak. When the engine was
  ported into this package, every preset and 25 tool settings were checked to give exactly the
  prototype's samples. Change the sound on purpose only, and with new listening samples.
* Tests:
  * `tests/test_wavesynth.py`: lines, phones, every preset (length, level, peaks, the same output every
    time), every tool (keeps the timing, changes the sound, off means off), pitch tools, settings,
    voice files, and the building blocks measured (filter gains, LFO shapes, waves);
  * `tests/test_gui_wavesynth.py`: the page, and **Live in MS Agent…** with the Effects page;
  * `tests/test_cli.py` (`TestWaveSynthCommands`): the command line;
  * `tests/test_wavesynth_native.py`: the C engine (`fxdsp64.dll`) against numpy, for every preset, tool
    and rate, and the building blocks one by one;
  * `tests/test_wavesynth_live.py`: the Wave Synth in Fantasia X: the configuration, the pitch rules, how
    Fantasia X matches segments to lines (`wshook_test.exe`, no engine needed) and, with Sam, Mary and
    Mike installed, whole lines through `FantasiaX.dll` against numpy: several lines on one central, a
    stop in the middle of a line, MS Agent's calls with speed and pitch, pitch tags, and the preview.
* A new setting needs:
  * a `Param` in `voice.PARAMS` (with its help: the program's tooltip);
  * its conversion in `to_engine()` and its work in `engine.py`;
  * a rule in `applies()` when it depends on other settings;
  * a row in this file (a test checks that every setting is here) and a word in the manual page.
