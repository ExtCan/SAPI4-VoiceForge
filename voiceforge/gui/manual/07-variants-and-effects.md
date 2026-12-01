# Variants and effects

A **variant** is the same voice with engine effects applied: a whisper, a hall, a telephone line, a robot. Each variant is an extra mode with its own name and GUID, so SAPI 4 programs and MS Agent see it as a voice of its own; or it is *hidden* and reached only through a text tag inside the spoken text. Mary comes with seven (Female Whisper, Mary in Hall, RoboSoft Six ...). Variants live in the voice's `.cfg` file.

## Adding a variant

1. Open [Variants & Effects](page:variants). The list shows the current voice's variants.
2. Type a **Name**; `{name}` becomes the voice's name, so `{name} on the Phone` turns into `Kiddo on the Phone`.
3. Select one or more **Effects** in the list (click again to unselect). They are applied in list order.
4. Optionally add **More effects** as text, for example `reverb:3, gain:2`.
5. Optionally give it a **Text tag** and tick **hidden**; set a **Pitch factor** to make the variant speak higher or lower.
6. Press **Add variant**. Select it in the list and press **Preview** to hear it.

**Remove** deletes the selected variant. Every change goes into an open copy of the voice (a stock voice is copied with fresh GUIDs first); save it to keep it.

## The effects

| Effect | What it does |
|---|---|
| whisper | every sound noise-excited (whispered), plus a gentle high-pass; add `gain:12`, whispers are quiet |
| monotone | flat pitch at the base pitch (the RoboSoft voices) |
| robot | metallic 10 ms comb plus monotone |
| robot2 | jittered comb plus monotone |
| comb | a weak comb, slightly metallic |
| hall | hall reverb |
| room | large room reverb |
| stadium | stadium reverb |
| space | a single 400 ms echo |
| telephone | 300 to 3400 Hz band-pass |
| radio | AM radio: 250 to 4500 Hz with a presence peak |
| megaphone | 600 to 3000 Hz horn with a strong peak |
| tinny | small loudspeaker |
| muffled | behind a door: low-pass at 800 Hz |
| pipe | a narrow resonance at 700 Hz |

Effects written as text (in **More effects**, or in the Designer's variant lines):

- `reverb:N` - one of the engine's seven reverb presets (1 to 7);
- `bandpass:LO:HI`, `lowpass:HZ`, `highpass:HZ` - filters, in Hz;
- `resonator:HZ:BW` - a resonance at HZ with bandwidth BW;
- `gain:DB` - make-up gain in dB. Filters and whispers lose level; `gain:3` to `gain:12` brings it back.

## Text tags

A variant with a **Text tag** can be switched to in the middle of a sentence. With the tag `Whisper`:

```
ch.Speak "I have a secret. \Chr=""Whisper""\ Nobody must know."
```

(In VBScript, double the quotes inside a string as shown.) A *hidden* variant has no GUID and does not appear as a voice; the tag is the only way to reach it.

## Stored in the .cfg or the .vce

Normally variants go into the `.cfg` file next to the `.vce`. **store inside the .vce** puts the variant into the voice file itself; the engine reads such variants only for voices in the newer format (Mary, Mike and voices designed from them), so leave it off when unsure. VoiceForge refuses it for voices where it would not work.

## Reference speed

**Ref. speed** (the reference speed, in words per minute) changes how absolute speed requests are understood (`\Spd=...\` tags, an MS Agent character's speed setting), not the variant's normal tempo. Leave it empty to inherit the voice's value.

## More effects

The engine's own effects above are few: whisper, filters, gain, seven reverbs and monotone. Autotune, vibrato, chorus, bit-crush, laughing, crying, singing and the other novelty effects live on the **Effects & Fantasia X** page: they work on any voice (Microsoft, TruVoice and TTS3000), for WAV export, and live in MS Agent through Fantasia X, an extra engine that plays the original voice through the effects.

In [extreme values mode](extreme-mode) the *Pitch factor* reaches 0.1 to 20 and `gain:DB` -120 to +60 dB; a red badge marks such values.
