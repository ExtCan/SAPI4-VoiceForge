# Character voices with TTS3000

L&H TTS3000 is the Lernout & Hauspie engine of the Beginner Pack: one male and one female voice in each of nine languages. MS Agent uses it for characters that speak British English, Dutch, French, German, Italian, Japanese, Korean, Russian or Spanish. On the [Character Voices](page:characters) page you turn one of these voices into a character voice of your own: higher or lower, faster or slower, a smaller or bigger head, breathier, flatter or livelier.

Previews need no installation. VoiceForge runs the pack's own TTS3000 files through a small helper (`tools\lhtext`), so what you hear is exactly what the installed engine will say. The Engine line at the top of the page shows a tick and *ready* when this works; otherwise it says why not.

## Make a TTS3000 character

1. Open [Character Voices](page:characters) and choose **L&H TTS3000** next to *1 Engine*.
2. If you want a starting point, click a preset under *3 Presets* first. A preset also chooses its own base voice (Kid, for example, switches to the female voice of the language), so pick it before you change the voice.
3. Choose the base voice next to *2 Voice*: a language and a gender, for example *Peter - British English (male)*. Changing the voice keeps your pitch, speed, head size and breathiness. Then move the sliders below the presets; hover over any control to see what it does and its range.
4. Type a line in the box on the **4 Preview** tab and press **Preview**. B is your character, A the unchanged base voice (untick *A/B with the base voice* to hear only B).
5. Give the character a name and press **Save**. It is stored as a small `.vfchar` file that you can open again with **Open...**.
6. On the **5 Build & install** tab press **Build**. The left side tells you beforehand whether the result is a *settings-only* character or a *patched voice* (see below).
7. Look at the **6 Use in MS Agent** tab for the TTSModeID, the Pitch and Speed values and an example script. A patched voice must be installed first: **Write install script...**, then run the script as administrator.

> **Tip:** Changed values are drawn in the accent colour, and each group heading counts its changes. The ↺ button next to a control sets it back.

## The sliders

The **Basics** are the same for both L&H engines:

- **Pitch** (-12 to +12 semitones): higher or lower than the base voice; 12 semitones are one octave. A patched voice takes quarter semitones. A settings-only character moves in the engine's pitch steps: 2 semitones each (-8 to +8) for most languages, 3 semitones each (-12 to +12) for Japanese.
- **Speed** (0.5 to 2.0): the speaking rate; 1.2 is 20 % faster. The engine changes durations in eighths, so the value is rounded. A patched voice goes from 0.5 to 1.6 (0.5, 0.53, 0.57, 0.62, 0.67, 0.73, 0.8, 0.89, 1, 1.14, 1.33, 1.6); a faster patched voice would break when MS Agent raises the speed further. A settings-only character uses the engine's nine speed steps 0.67, 0.73, 0.8, 0.89, 1, 1.14, 1.33, 1.6 and 2.0, so above 1.6 only 2.0 itself works (speed step 9, with the pitch on a whole step and nothing else changed). A value between 1.6 and 2.0 is rounded to a step when you build as *settings only*, and reported as a problem otherwise.
- **Head size (formants)** (0.75 to 1.4): scales the resonances of the vocal tract. Above 1 sounds smaller and younger (1.2 for a child or a cartoon), below 1 bigger and deeper (0.85 for a giant).
- **Breathiness** (-1 to +1): breath noise in the voice. +1 is whispery; below 0 removes some of the stock breath and sounds cleaner and buzzier.

The group **Voice character** holds the TTS3000 controls:

- **Speaker preset**: each voice has nine built-in variants with their own pitch and tempo. SAPI 4 and MS Agent only ever use variant 1, so VoiceForge copies the one you choose into variant 1 of the patched voice.
- **Intonation range**: how much the pitch moves inside a sentence. 0 is a monotone robot, 1 natural, 1.5 to 2 sing-song and cartoon-like. It also narrows or widens MS Agent pitch changes.
- **Source level** and **Loudness**: levels in dB. **Match stock loudness** (on by default) measures the new voice and sets its volume to that of the stock voice, so bright or breathy designs do not clip; Loudness is then applied on top (+6 dB is twice as loud).

The group **Voice quality** exists only for the two British English voices, whose voice data carries a table of voice-source settings: tilt (brightness), the strength of the breath noise, how fast the vocal folds close, shimmer (random loudness wobble), jitter of the open phase, and the open quotient at low and high pitch.

**Build options** has one control, **Build as**: *automatic* (the default), *settings only* or *patched voice DLL*. The next section explains the difference.

## Settings only or a patched voice

A TTS3000 character is realised in one of two ways. The summary under the sliders always says which one you will get.

- **Settings only.** When you change only pitch and speed, and both sit on the engine's own steps, nothing needs to be built into a voice file: MS Agent uses the stock voice with other Pitch and Speed values. Nothing is installed. The L&H wrapper knows 9 pitch steps of 2 semitones each (-8 to +8 semitones around the default; for Japanese 3 semitones each, -12 to +12, because those voices also move their intonation with the step) and 9 speed steps (0.67 to 2.0).
- **Patched voice.** Any other change (head size, breathiness, speaker preset, intonation, levels, voice quality, or pitch and speed between the steps) is built into a copy of the voice DLL, with quarter-semitone pitch resolution. Installed, this copy **replaces** the stock voice of that language and gender for every program on the computer. The original is backed up when the install script runs, and the uninstall script puts it back. TTS3000 cannot add a voice next to the stock ones.

> **Tip:** If several characters must use different British English voices at the same time, make one of them with TTS3000 and the others with TruVoice, which can add new voices next to its stock ones (see [Character voices with TruVoice](character-voices-truvoice)).

## Presets

Every language has the same eight presets, each tuned on the male or female voice that suits it: **Robot**, **Wizard**, **Kid**, **Parrot**, **Giant**, **Old sage**, **Alien** and **Ghost**. The list follows the language of the selected voice. Hover over a preset to read its description. Clicking one replaces every setting, switches to the preset's base voice and starts a new, unsaved character named after it (the page asks first if the current character has unsaved edits).

The presets were built and rendered in all nine languages. Robot is nearly flat (monotone) in every language; Kid, Parrot and Giant move the pitch by roughly +6, +10 and -8 semitones in English.

## Previewing

The first preview of a design that changes the head size or the breathiness builds the patched voice. That takes 5 to 10 seconds, and the status bar shows the progress. Later previews of the same design, and changes that only touch pitch, speed, preset or intonation, take under a second. The A side is rendered once per voice and line, then reused.

The spectrograms under the players show where the formants are: a smaller head moves the dark bands up, a bigger head moves them down. The panel below them lists the length and peak level of each clip and warns when the character clips.

The pitch and speed tags `\Pit=..\` and `\Spd=..\` work inside the line (separate two tags with a space; see [Using a character voice in MS Agent](character-voice-in-ms-agent#tags)). Text is converted to the language's Windows code page; characters that do not exist there become question marks.

## Building and installing

**Build** writes into the build folder (by default `%LOCALAPPDATA%\VoiceForge\characters\<name>`; change it with **Browse...**):

- the patched voice DLL, with the same file name as the stock one (for example `Engvm160.dll`), when the character needs one;
- `preview.wav` of the sample line, `<name>.vfchar`, `agent.json` with the MS Agent settings and `build.json` for the command line.

**Write install script...** builds first when the settings changed since the last build, shows the plan, and writes `install_<name>.ps1` and `uninstall_<name>.ps1` into a folder you choose. **Copy run command** puts the command on the clipboard; paste it into PowerShell opened as administrator. **Install now (admin)...** installs directly, but only when VoiceForge itself runs as administrator, and it asks first. A settings-only character has nothing to install.

After installing, restart every program that uses MS Agent. How to give a character the new voice is explained in [Using a character voice in MS Agent](character-voice-in-ms-agent).

## Limits

- The TTS3000 voices have built-in effects (whisper and others), but the SAPI 4 wrapper of the engine removes the tags that would select them, so MS Agent cannot reach them. Use the presets, intonation, breathiness and voice quality instead.
- Voice quality exists only in the British English voices.
- Pitch and speed of a settings-only character move in whole engine steps; a patched voice is finer, but its speed stops at 1.6 (only a settings-only character reaches 2.0).
- Level matching measures one calibration sentence; depending on the text the loudness can still differ from the stock voice by a few dB.
- The engine reads voice files only from short ASCII paths (79 characters at most). VoiceForge copies files to a short path itself when needed.

## The voices

SAPI 4 and MS Agent list the voices as *Adult Male #1 <language> (L&H)* and *Adult Female #1 <language> (L&H)*, for example *Adult Male #1 British English (L&H)*.

| Language | Male | Female |
|---|---|---|
| British English | Peter | Carol |
| Dutch | Hans | Karen |
| French | Pierre | Véronique |
| German | Stefan | Anna |
| Italian | Stefano | Barbara |
| Japanese | Kenji | Naoko |
| Korean | Jun-Ho | Shin-Ah |
| Russian | Boris | Svetlana |
| Spanish | Julio | Carmen |
