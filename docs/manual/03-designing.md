# Designing voices

The **Designer** turns a base voice into a new one. It changes the data the engine reads (pitch, timing, the vocal-tract filters, the voice source), so the result is an ordinary voice file that the original engine plays. The base voice itself is never changed.

## The workflow

1. Pick the **Base voice**: a stock voice or any open voice.
2. Optionally pick a **Preset** and press **Load preset** ([Presets](04-presets.md) describes them). Loading a preset replaces every control.
3. Move sliders. Every control starts at "no change"; the round-arrow button next to a slider puts it back.
4. Type a **New name** (empty gives `<base> Design`).
5. **Preview A/B** renders the sentence in the Preview box with the base voice (A) and the new voice (B). Change something and preview again: A is remembered, only B is rendered.
6. **Keep as new voice** adds the result to the open voices; **Save as .vce...** keeps it and writes the file straight away.

**Speak with** chooses the synthesis path: *Best available* uses the original engine when the helper tools are present (exact), the *Hybrid* path uses the engine's text analysis with VoiceForge's sound generation (also exact), and *Offline python* works anywhere but its intonation is VoiceForge's own model (close, not identical). **as** lets you hear one of the voice's effect variants instead of the voice itself; it is filled after the first preview.

**Save design...** writes the settings as a small `.json` file; **Load design...** reads one back (also the files `voiceforge presets NAME --json` writes). **Reset all** returns every control to "no change".

## Pitch and tempo

- **Pitch** (x0.25 to x4, recommended 0.5 to 2.5) multiplies the base pitch; the whole intonation follows. 1.3 is clearly higher, 1.7 child-like, 0.6 giant-like. Lower voices also come out a little quieter (about 3 dB at x0.5), because there are fewer pulses per second.
- **Duration** (x0.33 to x3, recommended 0.6 to 1.8) multiplies every sound's planned length: bigger is *slower*. The engine can stretch a recorded sound only so far (three times for voiced sounds, two for unvoiced), so very slow settings stop growing; the report counts the sounds that hit that limit.
- **Base pitch** (tick it to use it) sets an absolute starting pitch in Hz before the Pitch factor. Sam speaks at 100 Hz, Mary at 169 Hz, Mike at 113 Hz.
- **Stored periods**: the engine can only move each recorded pitch period within half to double its stored length. When the pitch factor leaves about 0.75 to 1.33, VoiceForge rescales the stored periods automatically so the voice still reaches the pitch. Tick this only to set that factor yourself.

## Vocal tract and timbre

- **Vocal tract** (0.6 to 1.6, recommended 0.8 to 1.3) scales the formant frequencies, the resonances that make a voice sound big or small. Above 1 sounds smaller and younger (1.2 is a child-sized head), below 1 bigger and deeper. This refits every frame of the voice, so it takes about half a minute.
- **Formant bandwidth** (0.25 to 4) sharpens the resonances below 1 (ringing, robotic at 0.6) or softens them above 1 (muffled at 1.5).
- **Brightness (tilt)** (-12 to +12 dB per octave) tilts the voice source around 1 kHz: +2 is brighter and thinner, -2 darker and warmer.
- **Breathiness** (0 to 1) mixes breath noise into voiced sounds: 0.3 a little breathy, 0.8 whispery. It also takes about half a minute.
- **Roughness** (0 to 1) adds shimmer and creak: 0.3 slightly rough, 0.7 old and creaky.
- **Loudness** (-30 to +20 dB) changes the overall level. Very loud voices clip.
- **Formant method**: `envelope` (the default) refits each frame and retrains the voice's codebooks, which works for any shift; `lsf` moves the line spectral frequencies directly, which is exact and fast but only suits small shifts.
- **Formant warp** (advanced) is a frequency map applied after the shift, written as `Hz:Hz` pairs, for example `500:800, 1500:1300, 2500:3100` (the alien preset moves the first formant up and the second down).
- **Excitation EQ** (advanced) sets gains of the voice source as `Hz:dB` points, for example `250:-6, 2500:6` for a thinner voice with more presence.

## Durations by sound class

Each box multiplies the length of one class of sounds on top of the Duration slider: vowels, all consonants, stops (P T K B D G), fricatives (S F SH TH ...), affricates (CH JH), nasals (M N NG), liquids (L R) and glides (W Y). Long vowels with short consonants (vowel 1.3) give a sing-song, drawn-out style; short vowels (0.8) a clipped one.

## Identity

Gender, age, speaker and style are labels that SAPI 4 programs see; they do not change the sound. *keep* (or an empty box) keeps the base voice's value. The [Identity](08-identity-and-guids.md) page edits them later too.

## Effect variants

Each line in the box adds an extra mode with its own GUID, for example

```
{name} on the Phone = telephone, gain:3
{name} Whispering = whisper, gain:12 ; tag=Whisper
```

`{name}` becomes the voice's name. After `;` you can add `tag=TAG` (the text tag `\Chr="TAG"\` switches to the variant), `pitch=1.2` (the variant speaks higher) and `hidden` (no GUID of its own, reachable only through its tag). [Variants and effects](07-variants-and-effects.md) lists every effect.

- **keep the base voice's variants** copies the base voice's own variants (Mary in Hall, Female Whisper ...) with new names and GUIDs.
- **level compensation** keeps the loudness of each frame when formants or the EQ change; leave it on unless you want to hear the raw filter.
- **Seed** fixes the random parts of breathiness and roughness, so the same settings give the same voice.

## What is exact and what is not

Pitch, duration, bandwidth, tilt, EQ, loudness and the variants are exact edits of what the engine reads. The vocal-tract change refits every frame to new filters; it is very close to the ideal change (about 2 dB of spectral difference), but not identical. Previews made with the original engine are exactly what MS Agent will play; the offline python path is close but uses VoiceForge's own intonation.
