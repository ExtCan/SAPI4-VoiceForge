# Speech editor: directing a line word by word

The **Speech editor** page shows exactly how a voice says a line, and lets you change it: make a word longer, raise its pitch, add a pause, stress a word, draw a new melody, or simply say the line yourself and let the voice copy your timing and intonation.

It works with the Microsoft voices (Sam, Mary, Mike or one of your own) and with the L&H voices: the ten TruVoice voices and the TTS3000 voices of the Beginner Pack (see [TruVoice and TTS3000 lines](#truvoice-and-tts3000-lines) below).

What you hear is exact. The timeline comes from the original engine, and every render of a Microsoft voice goes through VoiceForge's bit-exact copy of the engine's back end: an unedited line sounds sample for sample like the engine. You can then use the result as a WAV file, as a lip-sync sound file for MS Agent (LWV), or as tagged text that a program speaks live.

## Make a timeline

1. Choose the **Voice** (open voices first, then the stock voices, then the TruVoice and TTS3000 voices when VoiceForge finds their engines) and, if you like, a **Variant** of it (Whisper, Hall, RoboSoft...; Microsoft voices only).
2. Type the line in the text box. SAPI tags such as `\Pau=300\` or `\Emp\` work too.
3. Press **Make timeline** (or Ctrl+Enter in the text box). The engine says the line once (about a second) and the timeline appears.

When the original Microsoft engine is not available, the timeline comes from VoiceForge's own front end instead. The line under the timeline then says *Approximate timing* (hover over it for the details): the words, pitch and durations are close to the engine's, not identical. The render of that timeline is still exact.

## TruVoice and TTS3000 lines

The L&H engines cannot be told how long each sound is or which pitch to use, so VoiceForge edits their own recording instead:

1. The engine says the line once, and reports its words and sounds (TruVoice through its lip-sync events, TTS3000 with the exact length of every sound).
2. VoiceForge measures the pitch of the recording and puts up to five pitch points on each sound, as for a Microsoft voice.
3. Every edit then works as described below: word pitch and length, dragged pitch points, drawn melodies, pauses, volume, emphasis, resets, undo and "say it like I said it".

When it renders, sounds you did not touch are copied sample for sample from the recording, so an unedited line is exactly what the engine said. Sounds you made longer, shorter, higher or lower are re-timed and re-pitched from the recording (PSOLA, the method the Sing page uses for these voices) and blended into their neighbours over a few milliseconds. In the builder's tests, a word raised ×1.3 came out between ×1.28 and ×1.30 with both engines.

Good to know:

- The sound names are the engine's own: IPA symbols for TruVoice ("Hello" is `h ɛ l o`), the L&H symbols for TTS3000 (`h E l O`).
- TruVoice reports its sounds in small groups, so the boundaries between sounds are less precise than with TTS3000 or a Microsoft voice. Word boundaries are good.
- **Emphasis** uses the model (the word goes up 3 semitones, the rest of the sentence down 1.5): only the Microsoft engine can be asked how it would stress a word.
- These are not available for TruVoice and TTS3000 lines: **Variant**, **Long sounds**, **Smoothness**, the tagged text (**Copy tagged text**, **Measure how close**) and **live voice + tags** on the MS Agent tab. Use the line as a WAV or LWV file, or with **exact sound** on the MS Agent tab.
- A saved timeline keeps the voice, the text and your edits, not the recording. When you open it, the engine says the line again (it says it the same way every time). If the engine now says it differently, for example after a TTS3000 voice was replaced by a patched one, VoiceForge says so: make the timeline again.

## Reading the timeline

| Lane | What it shows |
|---|---|
| Ruler | Time in seconds. |
| Words | One block per word. The selected word is highlighted; a small orange corner marks emphasis, a green underline a volume change. |
| Phones | One block per sound (phone) the engine plays; hatched blocks are pauses. |
| Pitch | The pitch curve: solid with dots = your timeline, dashed = what the engine planned. Each dot is one pitch target the engine uses. |
| Sound | The waveform of the last render. |

Hover over anything to see what it is (a word's time, a sound's length, a pitch point's frequency). Ctrl + mouse wheel zooms in and out around the pointer, Shift + mouse wheel scrolls sideways, and **−**, **Fit** and **+** on the toolbar do the same.

The engine sometimes says two words as one, as in "out of". VoiceForge normally splits such a stretch between the two words; when it cannot, the word without sounds of its own is drawn together with the word before it ("out of" is one block) and is selected and edited with it.

## Edit by dragging

- **Make a word longer or shorter:** drag the right edge of its block (the small bar at its end). A dashed box shows the new length and the factor (×1.50). Release to apply.
- **Stretch a single sound:** drag the right edge of a phone block. Dragging the edge of a pause changes its length directly.
- **Move a pitch point:** drag a dot up or down. The label shows the new frequency. Where two sounds meet, the end of one and the start of the next share a dot, and both move together, so the curve stays joined. Dragging past the top or bottom of the pitch area keeps going on the same scale, up to the pitch limits (40 to 500 Hz, or 22 to 2000 Hz in extreme mode).
- **Draw a new melody:** drag across empty space in the pitch area. When you let go, the curve you drew replaces the pitch of the sounds under it (VoiceForge puts up to five pitch targets on each sound, about one every 30 ms).
- **Hear one word:** double-click it (or select it and press Enter). **Space** plays the whole line.
- **More:** right-click a word for *Play*, *Insert a pause before/after*, *Emphasize* and *Reset this word*. Left and Right arrows select the previous or next word.

Every drag is one edit: **Undo** (Ctrl+Z) takes it back.

## Edit the selected word

Click a word, then use the **Selected word** tab. **Apply to** chooses between *the selected word* and *the whole line*.

| Control | What it does | Range | Extreme |
|---|---|---|---|
| Pitch × | multiplies the pitch | 0.5 to 2 | 0.25 to 4 |
| Length × | stretches: 2 = twice as long | 0.25 to 4 | 0.1 to 10 |
| Volume × | multiplies the loudness | 0 to 2 | 0 to 8 |
| Emphasis | stresses like `\Emp\` | 0 to 2 | 0 to 4 |
| Pause | silence before or after | 0 to 3 s | 0 to 30 s |

Press **Apply** (or **Before** / **After** for a pause) to make the change. Pitch, Length and Volume multiply what is there now, and their slider returns to 1 afterwards: 1.25 is about 4 semitones up, 2 is twice as long, 1.5 is louder (very loud words can clip). **Emphasis** sets the amount: 1 is exactly the engine's emphasis, 0 removes it. The *Extreme* column applies with **View > Extreme values** on.

**Emphasis** asks the original engine how it would stress that word (one render, about a second) and copies the change exactly; without the engine a model is used (the word goes up 3 semitones, the rest of the sentence down 1.5). The engine's emphasis changes the whole sentence's melody, not just the word.

**Reset word** gives the selected word back the engine's timing, pitch and volume; **Reset everything** goes back to the line exactly as the engine said it. Both can be undone; they sit on the **Apply to** row.

## Undo and redo

**Undo** (Ctrl+Z) and **Redo** (Ctrl+Y or Ctrl+Shift+Z) work for every edit: drags, the Selected word tab, resets and "say it like I said it". The timeline keeps the last 50 edits. While you type in a text box, Ctrl+Z undoes the typing instead. A timeline opened from a file keeps its list of edits but cannot undo the ones made before it was saved.

## Say it like I said it

Record yourself saying the line the way the voice should say it. VoiceForge lines your recording up with the voice, sound by sound, and gives the voice your timing and your melody. The voice keeps its own sound; only the way it speaks changes (this is called prosody transfer).

1. Type the line and make its timeline (optional: the transfer makes one if needed).
2. On the **Say it like I said it** tab press **Record my line...**, say exactly that line, press **Stop**, listen and press **Use this take**. Or press **Load a WAV...** for a recording you already have (any sample rate).
3. The new timeline appears and plays. The notes box says how it went. **Undo** goes back to the timeline before the transfer.
4. Change the options and press **Apply again** to rerun it on the same recording.

The options:

- **Intonation**: *relative* (default) moves your melody to the voice's own pitch; *absolute* uses your exact frequencies; *none* keeps the voice's melody (timing only).
- **copy timing**: give every sound the length it has in your recording.
- **copy loudness**: also follow your louder and softer words.
- **keep edge pauses**: ignore the silence before and after you speak.
- **Melody range**: scales your pitch movements: 1 = as you said it, 0 = flat, 2 = twice as lively.
- **Smoothing**: smooths your pitch track (removes jitter and pitch-tracker slips).

Tips:

- Say exactly the words of the line. If your recording is much longer or shorter than the line, the notes warn that it may be a different sentence.
- A quiet room and a close microphone help; leave a little silence at both ends.
- How close it gets: in tests with other voices as the "speaker" (engine renders of Mary, Mike and TruVoice, and a noisy 16 kHz copy), the sound boundaries landed 16 to 50 ms from the speaker's, against 94 to 457 ms for the plain voice. With a Microsoft voice as the speaker the melody correlation was 0.90 to 0.99; with TruVoice speakers the melody gain was smaller and less clear. It has not yet been measured with many human recordings; expect some differences, especially for very slow speech with pauses between words.

## Export a WAV or a lip-sync file for MS Agent

On the **Export** tab:

- **Export WAV...** saves the edited line (exact render, at the voice's own sample rate).
- **Export LWV...** saves a *linguistically enhanced* sound file for MS Agent: the sound plus the exact time of every phone and word. A character that plays it moves its mouth with the phones and shows the words in its balloon in step:

```
Merlin.Speak "Hello there", "C:\Sounds\hello_there.lwv"
```

The LWV route works with any voice, installed or not, and keeps every edit exactly, including the ones the tagged text cannot carry. A word the engine merged with the word before it gets a share of that word's time. For a TruVoice line the mouth follows its sounds; TTS3000 sounds have no mouth shapes, so for a TTS3000 line the mouth follows the loudness of the sound.

**Save timeline...** (Ctrl+S) writes the timeline with all its edits as a JSON file; **Open timeline...** (Ctrl+O) brings it back. A timeline made with an unsaved voice asks which open voice to use.

## Copy the tagged text for live use

A program that speaks live with an installed voice (an MS Agent script, Double Agent, any SAPI 4 program) cannot play your timeline, but it can pass tags to the engine. For a Microsoft voice the **Export** tab shows the closest tagged text, for example:

```
\Pit=137\ \Spd=125\ Hello! \Pau=78\ \Emp\ Drag\Spd=150\ my words
```

**Copy tagged text** puts it on the clipboard. **Pitch tags**, *speed*, *pauses*, *emphasis* and *volume* choose which kinds of tags are written.

How exact it is:

| Your edit | Tag | How close |
|---|---|---|
| longer or shorter words | the Spd tag | exact or a few ms |
| pauses | the Pau tag | exact |
| sentence pitch | the Pit tag | about 0.1 semitone |
| one word's pitch, curves | the Pit tag | word average only |
| emphasis | the Emp tag | as the engine does it |
| louder, softer | the Vol tag | softer only |

- Speed is exact when it works out to whole words per minute at 2/3 of the voice's speed or faster; otherwise it is within a few ms.
- Pitch can only change at a sentence start: a `\Pit\` inside a sentence makes the engine start a new sentence there, so single words, drawn curves and single sounds survive only as word averages.
- `\Emp\` makes the engine re-plan the whole sentence, exactly as the Emphasis control does.
- `\Vol\` cannot go above full volume, so louder words stay as loud as the rest.

**Measure how close** lets the original engine speak the tagged text and the plain text and compares both with your edit word by word: the average error of the word starts (ms), the word pitch error (semitones) and how well the melody matches. In the builder's tests a sentence pitch change came within 0.09 semitones (plain text: 2.8), and a mix of edits within 7.7 ms and 1.25 semitones (plain text: 381 ms and 2.6 semitones).

## Speak in MS Agent

The **MS Agent** tab makes a real Agent character say the line:

1. Choose the **Character** (Merlin, Genie, Peedy, Robby... from `C:\Windows\msagent\chars`).
2. Choose what it plays:
   - **exact sound (LWV, lip-sync)**: the render of your edited line, with the mouth following the phones. Works with any voice.
   - **live voice + tags**: the character speaks the tagged text with the installed voice itself, as an Agent program would. The voice must be installed (Sam, Mary and Mike are; your own voices after **Build & Install**). It is only as exact as the tagged text. Microsoft voices only.
3. Press **Speak in MS Agent**. The character appears, says the line and hides again; it takes as long as the line plus about three seconds. Only one character speaks at a time.

MS Agent must be installed (the program looks in `C:\Windows\msagent`). Double Agent is not supported by this button; use an LWV file in your own script instead.

## Long sounds: loop or clip, and Smoothness

These controls are for the Microsoft voices. A recorded sound unit can only be stretched so far (each voiced frame plays at most three times, so about three times its length). The **Long sounds** box (on the top row, next to **Variant**) says what happens to a sound stretched further:

- **loop** (recommended): the sound gets the length you asked for, held as **Smoothness** says. Only sounds past that limit loop; shortened words and ordinary stretches keep their length (within a pitch period).
- **clip**: never loop; very long sounds come out shorter than asked (measured: a whole line stretched four times comes out about 28 % short).

**Smoothness** (0 to 100, next to **Long sounds**; on a narrow window it sits on a second line) says how a looping sound is held:

- **0**: the whole unit is played again and again. Every copy starts with the unit's own way in from the sound before it, so a long "o" comes out as "o-o-o-o". This is the loop of VoiceForge 1.2.0 and earlier, kept in case you like it as an effect.
- **Above 0**: the sound is played once. Its beginning and end stay as recorded; in between, VoiceForge walks back and forth over the steadiest part of the recording for as long as needed and blends the tone and the loudness along the way, so there is no join to hear. Low numbers keep more of the sound's own movement (livelier); high numbers hold a shorter, steadier part (like a held note). 25 to 50 sound the most natural; new lines start at 50.

The value is saved with the line (a line saved by VoiceForge 1.2.0 or earlier opens at 50). The line under the timeline says *Long sounds loop smoothly* or *Long sounds replay their unit*. On the command line: `voiceforge timeline edit LINE.json --smoothness 30`.

## Extreme values

With **View > Extreme values** on, the sliders reach further (see the table above), pitch points can go from 22 to 2000 Hz instead of 40 to 500 Hz, and a red badge marks values outside the normal range. Previews and exports work with any of them; such lines can buzz, clip or sound broken.

## When something goes wrong

- **"Approximate timing"** under the timeline: the original engine was not found (Windows with `tools\sapi4render`). The [Troubleshooting](13-troubleshooting.md) topic explains how to check it.
- **No TruVoice or TTS3000 voices in the Voice box**: VoiceForge did not find the engine. The Engine line of **Character Voices** says what is missing ([Character voices with TruVoice](11-character-voices-truvoice.md), [Character voices with TTS3000](10-character-voices-tts3000.md)).
- **"... now speaks this line differently"** when you open a TruVoice or TTS3000 timeline: the engine no longer says the line the way it did when the timeline was saved. Make the timeline again.
- **Measure how close** and engine-exact emphasis need the original engine too.
- **MS Agent was not found**: export an LWV file and use it in your own Agent script, or install MS Agent.
- **The transfer notes warn** (no voiced speech found, a different sentence): record again, closer to the microphone, saying exactly the line.
- **An edit was refused** (for example a pitch outside the range): the message says why and the timeline is left as it was.

More help: [Morphing voices](18-morph.md), [Using a character voice in MS Agent](12-character-voice-in-ms-agent.md), [Glossary](14-glossary.md).
