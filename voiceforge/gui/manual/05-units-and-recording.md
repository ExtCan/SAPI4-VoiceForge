# Editing units and recording

A Microsoft voice is built from about 3,300 to 4,500 short recorded pieces called **units**. Each one is a single speech sound (a phone such as `AA1` or `S`) taken from a particular context. When the engine speaks, its decision trees pick the right unit for each sound and its neighbours, then stretch it to the planned length and pitch. The [Units](page:units) page shows them and lets you replace any of them with your own recording.

## Finding a unit

- Type a phone label in **Find** and press Enter: `AA1` lists every AA1 unit, `AA` lists AA0 and AA1, `IY1[3]` is one unit (the third IY1), `S*` uses wildcards, `1503` or `#1503` is unit number 1503. An empty box lists everything.
- Or type a sentence in **units of a sentence** and press **Find units**: the list shows, in order, the units the engine picks to say it. With the original engine this is exactly what it would use.

The list shows each unit's number, label, length in frames and milliseconds, how much of it is voiced, and the mean duration the engine plans for it.

## Looking and listening

Select a unit and three pictures appear:

- the **waveform**, at the unit's stored pitch and length; faint lines mark the frames (each frame is one pitch period in voiced sounds);
- the **spectrogram**: time from left to right, frequency from bottom to top, brighter is louder; formants are the horizontal bands;
- the **LSF tracks**: the 20 line spectral frequencies of every frame in blue (where two lines come close there is a formant) and the pitch in pink.

**Play unit** plays it, **Export WAV...** saves it.

## Replacing a unit with your own recording

1. Select the unit. Pick one the engine really uses: find it through **units of a sentence**.
2. Either press **Replace from WAV...** and choose a recording of just that sound (any sample rate, mono or stereo; trim silence and neighbouring sounds away first), or press **Record...**.
3. In the recorder, press **Record**, say the sound as it sounds inside a word, press **Stop**, listen with **Play** and press **Use this take**. The level meter should reach about two thirds on the loud part without hitting the end.
4. VoiceForge encodes the recording into the voice's own codebooks (a few seconds). **Before** and **After** play the old and the new unit; the report gives the encoding SNR in dB (higher is closer to your recording).

With **keep duration and energy statistics** off (the default), the duration and loudness the engine plans for this unit are taken from your recording. Tick it to keep the old ones.

The edit goes into an open copy of the voice; a stock voice becomes `<Name> Custom` with fresh GUIDs first. Save it on [Build & Install](page:build) or with **File > Save**.

> **Tip:** One replaced unit is used only in the contexts the engine picks it for. Hearing your sound everywhere means replacing every unit of that phone, which is a lot of recording. For an overall "sounds like me", [Adapt](adapting) is the better tool.

## What to expect

The encoder is good, not perfect: on resynthesis of the voices' own units it reaches about 13 to 24 dB, so a replaced unit sounds close to, but not identical with, the recording. Clean, close recordings without room echo work best.

## Recording tips

- Use a headset or a microphone close to your mouth, in a quiet room.
- For a unit, the whole take becomes the unit. With **trim silence** ticked (the default), quiet parts at the start and the end (more than 35 dB below the loudest part) are cut first, so a little silence around the sound does no harm; noise or a breath next to the sound does.
- For adaptation sentences, leave half a second of silence at both ends; adaptation finds the speech itself.
- A recording below -60 dBFS is treated as silence (a muted or unplugged microphone) and refused.
- The recorder uses the Windows default recording device (*Settings > System > Sound > Input*).
