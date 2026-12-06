# Character voices with TruVoice

L&H TruVoice American English is the engine that Genie, Merlin, Peedy and Robby speak with. It has ten voices: **Adult Male #1** to **#8** and **Adult Female #1** and **#2**. TruVoice is not part of the Beginner Pack; it is installed with the MS Agent speech components (`tv_enua.exe`) as `C:\Windows\lhsp\tv\tv_enua.dll`. The Engine line of the [Character Voices](page:characters) page shows a tick when VoiceForge found it, and otherwise says what is missing.

TruVoice works differently from the Microsoft and TTS3000 voices: it contains no recorded speech. It computes every sound from rules and a small set of numbers per voice (formant frequencies and bandwidths, the shape of the voice pulse, breathiness, pitch, speed...). VoiceForge changes those numbers in a copy of the engine, so a TruVoice character can sound very different from the stock voices and still be a real TruVoice voice.

Previews need no installation and touch neither the registry nor the installed engine: VoiceForge loads the patched copy directly into its rendering helper (`tools\sapi4render`). An unchanged copy sounds exactly like the installed engine.

## Make a TruVoice character

1. Open [Character Voices](page:characters) and choose **L&H TruVoice** next to *1 Engine*.
2. If you want a starting point, click a preset under *3 Presets* first. A preset also chooses its own base voice, so pick it before you change the voice.
3. Choose the base voice next to *2 Voice*, for example *Adult Male #4 (Douglas)*; your pitch, speed, head size and breathiness are kept. Then move the sliders. Hover over any control for its meaning and range.
4. Type a line on the **4 Preview** tab and press **Preview**: B is the character, A the stock voice.
5. Name the character and press **Save**. **The name matters for TruVoice**: it becomes the voice's name in SAPI 4 and MS Agent, and it fixes the character's TTSModeID (the same name always gives the same GUID; a new name gives a new one).
6. Press **Build** on the **5 Build & install** tab, then **Write install script...** and run the script as administrator.
7. Use the TTSModeID, Pitch and Speed from the **6 Use in MS Agent** tab in your character (see [Using a character voice in MS Agent](character-voice-in-ms-agent)).

## The basic sliders

- **Pitch**: higher or lower than the base voice, in semitones. TruVoice accepts 50 to 400 Hz, so the range depends on the voice (Adult Male #1 starts at 85 Hz, Adult Female #1 at 208 Hz).
- **Speed**: a factor of the voice's rate (150 words per minute for most voices, 120 for Adult Male #6). TruVoice accepts 50 to 250 words per minute.
- **Head size (formants)**: scales the formants F1 to F4 together. 1.2 sounds smaller, younger or more female; 0.85 bigger and deeper. The slider stops at 1.25 (lower for the female voices and Adult Male #3), because larger heads made the engine clip.
- **Breathiness**: above 0 adds breath noise and a softer, more open voice; 1 is very breathy. The noise stops at a limit measured for each voice (aspiration 22 to 31), where louder breath would clip; the tooltip names it. Below 0 makes the voice tenser and more pressed.
- **Effect**: **whisper** (a real whisper: no voicing, and breath noise that follows the voice, so the vowels stay; for this VoiceForge changes a few bytes of the engine copy's code), **robot** (flat pitch and a steady buzzy pulse), **hoarse** (strong pitch and loudness wobble plus extra breath), **monotone** (no intonation), **telephone** (the engine's own 8 kHz *Phone Optimized* version of the voice).

## The engine values

Below the basics are the voice's own numbers in folding groups: **Pitch and speed** (intonation range), **Vocal tract** (formants F1 to F5 and bandwidths B1 to B5), **Voice source** (pulse shape, open quotient, aspiration, jitter, shimmer, voicing level), **Output** (tilt, consonant-noise brightness and ceiling) and **Build options**. Click a group heading to open it.

These values **follow the basic sliders** until you change one. For example, Head size moves F1 to F4 and F5, and Breathiness moves aspiration and the open quotient; the engine-value sliders show the result. As soon as you move an engine-value slider yourself, your value overrides what the basics compute for that one number: its name turns to the accent colour and the group heading counts it. The ↺ button removes your value again.

Some useful values:

- **Intonation range**: 32766 is normal; 0 is nearly monotone, 65535 very lively.
- **Pulse shape** (0 to 31): low values give a soft, dark voice; high values a pressed, bright, buzzy one.
- **Open quotient** (1 to 16): low is tense and creaky, high is lax and breathy.
- **Aspiration** (0 to 70): breath noise. Low values mostly colour consonants and onsets; higher ones turn the vowels into noise, and above the voice's limit (22 to 31) loud passages clip. Breathiness stays within that limit; a value you type yourself may go beyond it, and a hint below the sliders then warns. With the whisper effect, Aspiration is the **whisper level** instead: how loud the whispered breath is compared with the voice (12 to 27 depending on the voice, measured so that it does not clip). Raising the **voicing level** of a whisper gives a breathy stage whisper.
- **Jitter** and **Shimmer** (0 to 15): random wobble of pitch and loudness; 4 to 8 sounds rough or old.
- **Output tilt** (-100 to +100): + brighter and thinner, - darker and warmer.
- **Consonant noise brightness** and **Consonant noise ceiling** have (almost) no effect in slot 0: the engine skips them for the voice there. Slot 0 holds Adult Male #1 and the character of every one-mode engine (see [Engine modes](#engine-modes)).

> **Tip:** One combination crashes the original engine: a high consonant-noise brightness together with large F3 or F4 scales. VoiceForge checks it and shows a red warning under the sliders instead of building such a voice.

## Levels and hints

The engine's noise and wobble can drive the output into clipping, so the basic sliders and the effects stay within levels measured for each voice. Below the sliders, orange **hints** point out values that build but may clip, click or do nothing, for example an aspiration above the voice's limit, strong jitter with a high open quotient, or a consonant-noise value in slot 0. The build report lists them too.

**Check levels** renders the character on five test sentences (loud vowels, /h/ and hiss) with the original engine and shows the peak level and any clipping. It takes a few seconds. Treat it as a guide for loud passages, not a guarantee for every text. When you change a setting afterwards, the result gives way to a note to check again.

## New engine or replace

**Install as** (in *Build options*) decides what installing does:

- **new-engine** (the default and recommended): the character becomes an additional TruVoice engine with its own identity. It appears in SAPI 4 and MS Agent as *<name> (VoiceForge)*, next to the ten stock voices, which stay exactly as they were. Several characters can be installed side by side, each with its own TTSModeID. The install script copies the patched engine into the TruVoice folder and creates the registry entries SAPI 4 needs to find it; the uninstall script removes exactly those entries and the file.
- **replace**: the installed `tv_enua.dll` is overwritten by the patched copy (a backup is kept, and the uninstall script restores it). The character takes the place of one stock voice, chosen with **Mode slot**, so every program and every character that uses that voice hears the change.

### Engine modes

**Engine modes** (also in *Build options*, for a new engine only) decides how many voices the new engine lists:

- **single** (the default and recommended): the engine lists only the character, so each installed character adds exactly one entry to the voice lists of SAPI 4 and MS Agent. The character sits in slot 0, so its TTSModeID ends in `00}`, and **Mode slot** is greyed out. Slot 0 ignores the consonant-noise settings (see [The engine values](#the-engine-values)).
- **all**: the engine lists ten modes, like the stock engine: the character in **Mode slot** and nine spare copies of the stock voices, named for example *Kiddo spare 3 - Adult Male #4*. The TTSModeID ends in the slot number (`00}` to `09}`). Choose it when the character needs the consonant-noise settings or a particular slot.

With the **telephone** effect the character is the engine's *Phone Optimized* twin, which is listed after the ten normal modes: a one-mode engine then lists eleven modes and its TTSModeID ends in `0A}` (with Engine modes *all* the engine lists twenty). The **6 Use in MS Agent** tab always shows the right TTSModeID.

**Engine modes** is greyed out for *replace*, which keeps the ten modes of the installed engine. A greyed-out option's tooltip says why it does nothing.

**Mode name** and **Speaker name** set the names SAPI 4 shows (ASCII letters only; empty means the character name). A one-mode engine reports the gender of its base voice. With ten modes (Engine modes *all*, or *replace*) slots 8 and 9 report a female voice and the others a male one. This label does not change the sound.

**Install now (admin)** can install a *replace* character from an elevated VoiceForge, after showing the plan and asking. A *new-engine* character is always installed with its script, because the script also writes the registry entries.

## Presets

| Preset | Base voice | Idea |
|---|---|---|
| Robot | Adult Male #1 | flat, buzzy machine voice |
| Old wizard | Adult Male #4 | slow, breathy and a little shaky |
| Kid | Adult Female #2 | small head, high voice |
| Giant | Adult Male #5 | huge, slow and dark |
| Parrot | Adult Female #1 | squawky, fast and sing-song |
| Ghost | Adult Female #2 | a slow whisper |
| Chipmunk | Adult Male #8 | tiny, fast and squeaky |
| Radio announcer | Adult Male #4 | deep, bright and lively |

Clicking a preset replaces every setting and starts a new, unsaved character named after it.

## Pitch and speed in MS Agent

TruVoice takes pitch in Hz and speed in words per minute. MS Agent passes the Pitch and Speed stored in the character (`.acs`) to the engine, and those values replace the voice's built-in defaults. The **6 Use in MS Agent** tab therefore shows the exact values of your character (for example *Pitch 69 Hz, Speed 120 words/min*), together with a tag prefix that gives the same result from a script.

## Limits

- Each character is built into its own copy of the engine. Putting several characters into one copy is not supported (each copy holds ten voice slots; the new-engine route uses one of them).
- Only TruVoice version 6.0.0.10 is supported; VoiceForge refuses other builds instead of patching them blindly.
- The whisper effect sounds slightly buzzy, because the engine's noise source repeats quickly.
- The F2 scale of the engine is coded with an offset, so Head size moves F2 by an approximation of the requested factor.
- Previews and builds need the TruVoice engine on this computer, or a copy of `tv_enua.dll` named by the `VOICEFORGE_TRUVOICE` environment variable. Without it you can still design and save characters.
