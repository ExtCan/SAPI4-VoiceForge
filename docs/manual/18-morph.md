# Morphing two voices

The **Morph** page blends two Microsoft voices into a new voice in between: Mary at one end, Mike at the other, and a slider for everything between them. Every recorded sound unit of the new voice is a blend of the same unit in both voices, frame by frame, so the result is a real voice of its own that the original engine loads and MS Agent can use like any other.

## Which voices can be blended?

Only voices that share their **sound-unit tree**. A Microsoft voice picks its recorded units with a decision tree (the *TreeImage*) over its phone set (the *PhoneFile*). Mary and Mike share one tree, so unit #k is the same sound in both, and the morph can blend them unit by unit. Every voice you design from Mary or Mike (on the **Designer**, **Adapt** or a previous morph) keeps that tree and can be blended too.

**Sam cannot be blended with Mary or Mike.** Sam has a tree of his own (and 3365 units instead of 3333): his unit #k is a different sound, so blending would mix unrelated sounds. Two voices designed from Sam can be blended with each other. To move Sam towards another voice, use the [Designer](03-designing.md) (pitch, formants, breathiness) or [Adapt](06-adapting.md) (your recordings).

As soon as you choose the two voices, the line under them says whether they can be blended, and if not, why (different tree, different phone set, different unit count...).

## Step by step

1. Choose **Voice A** and **Voice B** (Mary and Mike are preselected). **Swap** exchanges them.
2. Set **Blend t**: 0 is voice A, 1 is voice B, 0.5 half way. The line under the slider shows the mix ("Mary 65 % + Mike 35 %").
3. Optionally change the **Name**. It follows the voices and the blend ("Mary-Mike 35%") until you type your own.
4. Type a sentence under **Say** and press **Preview A and B** to hear both voices.
5. Press **Build the morph**. It takes about a minute; the status bar shows the progress, and **Cancel** (or Escape) stops it. Blends of exactly 0 and 1 are instant copies.
6. Listen to **Morph** next to **A** and **B**. Try another blend if you like; each build replaces the last one.
7. Press **Open in Build & Install →**. The morph opens as a voice of its own (unsaved) and **Build & Install** appears, where you validate it, save the `.vce` and write the install script for MS Agent. **Save .vce...** saves the file straight away instead.

## What the settings do

| Setting | Range | Default |
|---|---|---|
| Blend t | 0 to 1 (extreme: -0.5 to 1.5) | 0.5 |
| Training | 1 to 40 passes | 8 |
| keep effect variants | on or off | off |
| exact at 0 and 1 | on or off | on |

- **Blend t**: 0 = voice A, 1 = voice B. Pitch moves on a log scale (Mary 169 Hz and Mike 113 Hz meet at 138 Hz half way); the vocal tract, the loudness and the excitation blend in between.
- **Name**: what SAPI 4 and MS Agent list for the new voice. The morph also gets a fresh mode GUID, so it never collides with Mary or Mike.
- **Training**: codebook training passes on the blended frames. More is slightly cleaner and slower.
- **keep effect variants**: copies the nearer voice's effect variants (Whisper, Hall, RoboSoft...) to the morph, renamed after it.
- **exact at 0 and 1**: at blend 0 or 1 the morph is an exact copy of that voice (renamed, new GUID) instead of a re-coded one.

## How good is it?

Measured in the original engine on Mary to Mike, the morph moves steadily from one voice to the other: at blends 0, 0.25, 0.5, 0.75 and 1 the median pitch was about 180, 161, 146, 132 and 120 Hz, and the spectral envelope, the level and the breathiness moved in step. At 0 and 1 the result is identical to Mary and Mike.

In between, the new voice is re-coded with the engine's own codec, which loses a little: the report on the right shows the spectral error (about 32 Hz RMS) and the excitation signal-to-noise ratio (about 4 dB half way, 9 to 10 dB at 0.25 and 0.75; coding Mary with Mike's codebooks loses about as much). Half-way blends can sound slightly rougher than either voice.

## Extreme values: past the voices

With **View > Extreme values** on, the slider reaches from -0.5 to 1.5: past voice A or past voice B, a caricature rather than a person in between. The morph extrapolates and repairs the spectra so the engine can play them. Measured on Mary and Mike at 1.5, about 45 % of the loud frames stay periodic (Mike: 69 %), so the voice sounds rougher and partly breathy, but the pitch stays steady (no octave jumps) and no sample clips; at -0.5 it is as periodic as Mary. The price of that clean sound is distance: the caricature reaches only about half of the requested way past the voice (at 1.5 the spectrum moves to about 1.27, at -0.5 to about -0.25). A note on the page says so. Preview such a voice before you install it.

## When something goes wrong

- **"cannot be blended"**: the voices have different trees. Pick two voices of the same family (Mary, Mike and voices made from them; or two voices made from Sam).
- **"The voices cannot be loaded"**: the stock voices come from the pack folder; see [Troubleshooting](13-troubleshooting.md).
- **Build the morph is greyed out**: the voices are not compatible (the line under them says why).
- **The previews say "python path"**: the original engine was not found, so the previews come from VoiceForge's own front end (close, not identical). The morph itself is built the same way either way.

More help: [Building and installing](09-build-and-install.md), [Speech editor](17-speech-editor.md), [Glossary](14-glossary.md).
