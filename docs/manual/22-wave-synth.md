# Wave Synth: voices made of waves

The **Wave Synth** is VoiceForge's own voice engine. The other pages change the voices of the Microsoft and L&H engines; the Wave Synth makes the sound itself, from waveforms and noises, the way the speech chips of the 1980s, old game consoles and synthesizers did. It is a toolbox with presets: start from a preset, then change any tool.

A Microsoft voice reads the text (**Read by**: Sam, Mary or Mike). It decides which sounds the text has, how long each one lasts and how the pitch moves. The Wave Synth then makes those sounds with its own voice. So a line keeps the engine's timing, and an MS Agent character's mouth follows it.

## Quick start

1. Open **Wave Synth** (under **Synth voices** in the sidebar).
2. Pick a **Preset**, for example **Robot** or **Old timer**.
3. Type the **Text** and press **▶ Speak**.
4. Change something on the **Toolbox** tabs. You hear the change at once: the line is made again and played (**Play each change**, next to **▶ Speak**). The reading is kept, so this is quick.
5. Keep the result: **Save WAV…**, **Export LWV…** (MS Agent lip-sync) or **Speak in MS Agent**. **Save voice…** keeps the voice itself.

## The presets

| Preset | What it is |
|---|---|
| Classic | The speech chip of the 1980s: a buzzing impulse through five formant filters, at 11025 Hz. The default. |
| Classic higher | Classic with a higher, smaller voice. |
| Smooth | The most natural: a glottal buzz, breath, a little drift and a light vibrato, at 22050 Hz. |
| Chip | A game console speaking: square-wave formant oscillators, whole notes, 60 frames a second, 4 bits. |
| Chip soft | Chip with triangle waves and 5 bits: rounder. |
| Robot | A monotone saw buzz with a ring modulator and a tin can. |
| Toy | A talking toy: a thin pulse buzz and chip noise at 8000 Hz and 8 bits, a little fast. |
| Whisper | No buzz at all: every sound is breath. |
| Vocoder | The singing robot: the voice shapes a chord of saw waves (root, fifth and octave), in whole notes. |
| Vocoder octaves | The vocoder with a chord of octaves: clearer words. |
| Old timer | A shaky, creaking old voice, a little slow. |
| Alien | Formants that wander at random and a fast wobble of the pitch. |
| Radio | Smooth through a band-pass filter with a short echo: an old radio. |
| Arcade | Chip with a thin pulse whose width sweeps, and notes that glide. |
| Monster | A deep, growling saw voice with a big head, creaking at the end of phrases, muffled. |
| Broken robot | Robot with a pitch that jumps at random and stutters. |

## The toolbox

The settings are on seven tabs. Hover over any control to see what it does.

- **Every change is heard.** A moment after you change a setting, pick a preset or open a voice file, the line is made again and played. To change several things in silence, untick **Play each change** (next to **▶ Speak**): the line is still made again, so the spectrogram shows the change, and **▶ Play** under **Listen** plays it. **▶ Play** always plays the voice as it is set now.
- **A tool has a switch** (**Vibrato**, **Echo**…). Changing one of its settings while it is off switches it on, so you hear what you changed. An LFO that was off then moves the **Pitch**; the **Arpeggio** plays a **Major chord**. Untick the switch to hear the voice without the tool: its settings keep their values for when you switch it on again.
- **Greyed out** (a grey knob, a grey value) are the settings that do nothing for the way the vowels are made: the **Buzz** belongs to the formant filters, **Chip wave** to the formant oscillators, **Vocoder chord** to the vocoder, **Pulse width** to the Pulse buzz and the Pulse chip wave, **Glide time** to **Whole notes, gliding**. The tooltip says when a setting works.

### Sound

- **Vowels made by**:
  - **Formant filters (classic)**: a buzz and a hiss go through a chain of resonators, one per formant. This is how the speech chips of the 1980s worked.
  - **Formant oscillators (chip)**: each formant is an oscillator of its own, started again at every pitch period: a game console singing.
  - **Vocoder**: a formant voice shapes, band by band, a chord of saw waves.
- **Buzz**: the wave of the voiced sounds. **Impulse** is the classic chip; **Glottal** is like a throat; **Saw**, **Square**, **Pulse**, **Triangle** and **Sine** are machines; **None** whispers.
- **Pulse width**: how thin the **Pulse** wave is (the Pulse buzz and the Pulse chip wave).
- **Hiss**: the noise of s, f, sh, h and of the bursts of p, t, k. **White noise** is like breath; **Chip noise** is the shift-register noise of old consoles; **metallic** is its short, buzzy loop.
- **Formants**: 3 to 5 resonators. 3 sounds thinner and more synthetic.
- **Chip wave**, **Chip frames**, **Chip 2nd formant**, **Chip 3rd formant**: the oscillators' wave, how many times a second they change (0 = smoothly) and how loud the upper formants are. Louder upper formants make the words clearer.
- **Vocoder chord**, **Vocoder bands**: the notes over the voice's pitch, and how many bands the voice is split into. More bands give clearer words; fewer sound more robotic.
- **Sample rate** (8000 to 22050 Hz) and **Bits** (16 is clean, 8 gritty, 4 and 5 crunchy). MS Agent plays every rate.

### Voice

**Pitch** (the middle of the voice: about 100 Hz for a man, 200 Hz for a woman), **Intonation** (0 % is a monotone, 100 % as the reader says it), **Formants** (above 100 % a smaller head, below a bigger one), **Speed**, **Breath**, **Hiss level** and **Pitch drift** (the pitch wanders a little, as a real voice does).

### Pitch

- **Pitch moves**: **Smooth** as in speech; **Whole notes**, jumping from note to note like a keyboard; or **Whole notes, gliding**, sliding into each note over the **Glide time**.
- **Vibrato**: **Depth** in cents (100 cents is a semitone), **Rate**, and **Delay**: how long a sound is held before the vibrato starts, as a singer does.
- **Arpeggio**: the chip chord. The pitch steps very fast through the notes of a chord, the way old consoles played chords on one channel.

### Character

**Shaky voice** (a tremor in the pitch and the loudness, rough pulses), **Creak** (the voice drops into a low, uneven creak at the end of each phrase), **Growl** (every other pulse louder) and **Tremolo** (the volume pulses). Each one starts at 50 % when you switch it on.

### LFOs

An LFO is a slow oscillator that moves something. There are two. Each has:

- **moves**: the **Pitch**, the **Volume**, the **Formants** (a head that grows and shrinks), the **Filter cutoff** (switch the Filter on) or the **Pulse width**;
- **Shape**: **Sine**, **Triangle**, **Square**, **Saw**, **Random steps** (a new value every cycle: the computer thinking) or **Smooth random**;
- **Rate**: how many times a second it goes round;
- **Depth**: in the unit of what it moves: cents of pitch, % of volume or of the formants, octaves of the filter, % of pulse width. When you choose what it moves, the depth jumps to a value that suits it.

Try this: the Filter on as **Low-pass**, **Cutoff** 1000 Hz, **Resonance** 5, and an LFO moving the **Filter cutoff** at 1.2 Hz with a depth of 1.5 octaves gives the wah-wah.

### Filter

A resonant synthesizer filter on the whole voice:

- **Low-pass** is muffled, as through a wall;
- **High-pass** is a tiny speaker;
- **Band-pass** is a telephone or a radio;
- **Notch** takes one band out.

**Cutoff** is where it works. **Resonance** above 5 whistles at the cutoff.

### Effects

**Ring modulator** (metal), **Tin can** (a short ringing echo), **Chorus** (a choir of one), **Flanger** (the jet plane), **Echo** and **Glitch** (now and then a piece stutters).

None of the tools changes the timing of the line. That is why the echo does not make the line longer: its last repeats are cut.

## Voice files

**Save voice…** writes every setting to a Wave Synth voice file (`.wsv`); **Open voice…** opens one again (Ctrl+S and Ctrl+O on this page). **Reset** undoes every change since you picked the preset or opened the file. The line under the preset says where the voice came from, shows **(changed)** after a change, and lists the tools that are on.

A voice says a line the same way every time. The random tools (drift, shaky voice, glitch, the random LFO shapes) are random but repeatable.

## Exports and MS Agent

- **Save WAV…** saves the line as a WAV file. The **Save…** button next to **▶ Play** does the same.
- **Export LWV…** saves it as an LWV lip-sync file. An MS Agent character plays it with its mouth following the words: `Character.Speak "", "line.lwv"`.
- **Speak in MS Agent**: choose a **Character** under **Listen**. The character appears on the desktop and says the line, its mouth following the words and the balloon showing them. Nothing has to be installed besides MS Agent 2.0.

These three make the line again first if the text or the voice changed since it was last made.

**Live in MS Agent:** not yet. For a character to speak any text a program gives it, with a Wave Synth voice, MS Agent needs the Wave Synth as an engine of its own, and that is not built yet. Until then, use **Export LWV…** or **Speak in MS Agent**. Every tool keeps the timing of the line, so the lip-sync stays right.

## The command line

```
voiceforge wavesynth presets
voiceforge wavesynth speak "Hello there." --preset Robot -o hello.wav --lwv hello.lwv
voiceforge wavesynth speak "Hi." --voice tin.wsv --set echo_on=on --set pitch=80 -o hi.wav
voiceforge wavesynth save tin.wsv --preset Robot --set pitch=80 --name "Tin man"
voiceforge wavesynth settings
```

`settings` lists every setting with its range, unit and help; `--set KEY=VALUE` changes one.

## Good to know

- Reading the text needs the installed Microsoft engine, or VoiceForge's own pronunciation data (the [One-time setup](01-getting-started.md#one-time-setup) on the Home page).
- The Wave Synth's sound has nothing of the Microsoft or L&H engines in it. Its formants come from published measurements of speech (Klatt 1980; Peterson and Barney 1952).
- Very short texts and texts without vowels give short, quiet lines; a sentence with punctuation sounds best.
- More help: [Troubleshooting](13-troubleshooting.md) and the [Glossary](14-glossary.md).
