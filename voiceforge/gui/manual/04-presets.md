# Presets

A preset is a ready-made set of Designer settings, tuned by ear and checked on renders by the real engine. It is a starting point: load it, then move any slider.

## Using a preset

1. On the [Designer](page:designer), choose a name in **Preset**. The line under it describes the preset and names the voice it was tuned on.
2. Press **Load preset**. Every control is set from the preset (what you had before is replaced). With *use the preset's base voice* ticked, the base voice switches to the one the preset was made for.
3. Press **Preview A/B**.

Some presets also add effect variants. When a preset's character lives in a variant (robot, whisper, telephone, radio, ghost), the preview speaks with that variant automatically; the **as** box shows which one.

## The presets

| Preset | Base | What it does |
|---|---|---|
| child | Mary | pitch x1.7 with rescaled periods, vocal tract 1.22 (shorter), slightly faster and brighter, age 6 |
| giant | Mike | pitch x0.6, vocal tract 0.78, 25 % slower, firmer formants, darker, a little louder |
| elder | Mike | pitch x0.93, slower, darker, breathy and rough, age 70 |
| robot | Sam | slightly lower and slower with sharp formants; adds the *Robot* variant (metallic comb and monotone) and *Android* |
| whisper | Mary | slower, brighter, very breathy; adds a *Whispering* variant with the tag `Whisper` |
| telephone | Mike | adds an *on the Phone* variant (300-3400 Hz band-pass) |
| radio | Mike | slightly brighter; adds *on the Radio* (AM radio band) and *Megaphone* variants |
| chipmunk | Mary | pitch x2, vocal tract 1.35, faster, brighter |
| deep-narrator | Mike | pitch x0.78, vocal tract 0.9, 12 % slower, darker; adds an *in the Hall* variant |
| alien | Sam | an uneven formant warp, sharp formants, higher pitch, a little rough; adds a *Transmission* variant |
| ghost | Mary | breathy, slow and lower; adds a whispering echo variant (*Haunting*, tag `Haunt`) and *Echo* |
| monster | Mike | an octave down, vocal tract 0.72, rough, slow, dark |
| cartoon | Sam | pitch x1.4, vocal tract 1.12, quicker and brighter |

While [extreme values mode](extreme-mode) is on, five more presets appear, each with values past the normal limits (rendered with the original engine before they were added):

| Preset | Base | What it does |
|---|---|---|
| abyss | Mike | pitch x0.35 with stored periods x2.1, formants halved, slow, dark and rough |
| helium | Mary | pitch x3.5, formants x2.2, fast and bright |
| mosquito | Sam | pitch x8, formants x2.5, very sharp formants, twice as fast |
| slow-motion | Mike | every sound stretched four times, low pitch |
| blown-speaker | Sam | +28 dB into hard clipping, a harsh tilt and heavy roughness |

## Making your own

Set the controls the way you like and press **Save design...**. The `.json` file remembers every setting and the base voice; **Load design...** brings it back later. The same file works on the command line: `voiceforge design --design mydesign.json -o myvoice.vce`.
