# VoiceForge tutorial

Five short walkthroughs:

1. [Your first voice in five minutes](#1-your-first-voice-in-five-minutes)
2. [Make an MS Agent character speak with it](#2-make-an-ms-agent-character-speak-with-it)
3. [Clone your own voice with `adapt`](#3-clone-your-own-voice-with-adapt)
4. [An L&H character voice](#4-an-lh-character-voice)
5. [Character voices in the desktop program](#5-character-voices-in-the-desktop-program)

The easiest way to do all of this is the desktop program: double-click `VoiceForge.exe` in the
`VoiceForge` folder (or run `py -m voiceforge gui`). Every control has a tooltip, and the **Manual** page
walks through each task; walkthrough 5 below uses it. The other walkthroughs show the command line, in a
Windows command prompt in the `VoiceForge` folder (`py -m voiceforge`). Most steps also have an
equivalent in the browser-based Studio, named in *italics*; start it with `py -m voiceforge studio`.

**Before you start:** build the offline pronunciation data once, from your own Microsoft engine. Run
`py -m voiceforge setup` (a few minutes; it installs nothing), or press **Build now** in the
*One-time setup* box at the top of the program's Home page. Everything that runs the original engines
works without it; the offline speaking path, singing lyrics, the speech editor's offline mode and
adapt's guided recording script need it.

---

## 1. Your first voice in five minutes

**Listen to the stock voices.** The pack has three Microsoft voices: Sam (the robotic "second male"
voice), Mary and Mike.

```bat
py -m voiceforge speak sam  "Hello, I am Sam."  -o sam.wav --play
py -m voiceforge speak mary "Hello, I am Mary." -o mary.wav --play
py -m voiceforge info mary
```

`info` lists Mary's seven variants: "Female Whisper", "Mary in Hall", "RoboSoft Six" and so on. They
are the same voice with engine effects applied. *(Library: Listen on each card.)*

**Pick a starting point.** `voiceforge presets` lists thirteen presets. Each names the base voice it
was tuned on:

```bat
py -m voiceforge presets
py -m voiceforge presets cartoon
```

**Design.** Start from the cartoon preset on Sam, make it a little higher and slower, and give it a
name:

```bat
py -m voiceforge design sam --preset cartoon --pitch 1.5 --speed 1.05 --name "Captain Pip" ^
    --variant "{name} on the Radio=radio,gain:2" -o voices\pip.vce --preview "Ahoy! Captain Pip reporting."
```

What happened:

* `--preset cartoon` loaded the preset's parameters (pitch x1.4, formants x1.12, quicker, brighter).
  `--pitch 1.5` then replaced its pitch factor. Command-line values always win over the preset.
* The formant shift refits every frame of the voice, which takes a few seconds.
* The result is `voices\pip.vce` plus `voices\pip.cfg`. The `.cfg` holds the variants: Sam's own
  hidden whisper and the new "Captain Pip on the Radio". The voice and each variant got fresh GUIDs.
* `--preview` rendered `voices\pip_preview.wav` with the best available path. On Windows with the
  tools that path is the original 1999 engine itself.

*(Designer: choose the base voice and the preset, press Load preset, move the Pitch slider to 1.50,
type the name, add the variant line, then press Design & preview. The A/B players compare Captain Pip
with Sam.)*

**Listen and check.**

```bat
py -m voiceforge speak voices\pip.vce "I sail the seven seas." -o pip.wav --play
py -m voiceforge speak voices\pip.vce "Over and out." --variant "Captain Pip on the Radio" -o radio.wav --play
py -m voiceforge validate voices\pip.vce
```

`validate` should report `OK (0 error(s), ...)`. A warning about a parameter outside its
recommended range is fine. Errors mean the engine would refuse or crash, so the design command never
writes a voice that has errors.

**Keep it editable.** `--project projects` on the design command (or `voiceforge decompile
voices\pip.vce -o projects`) writes `projects\Captain_Pip.vfvoice\`. Edit `voice.json` (name, speaker
text), `senones.csv` (durations) or `variants.json`, then rebuild:

```bat
py -m voiceforge compile projects\Captain_Pip.vfvoice -o voices\pip.vce
```

---

## 2. Make an MS Agent character speak with it

MS Agent asks SAPI 4 for voices. SAPI 4 lists the files that sit next to the registered
`msttssyn.dll`, so installing a voice means copying its `.vce`/`.cfg` there and telling SAPI 4 to
re-read the list. VoiceForge writes a script that does exactly that. It does not run the script
itself.

1. Make sure the Microsoft engine is installed (run `MS Voices\vSamVoiceInstaller.exe` from the pack
   once). `py -m voiceforge engines` shows `installed_ms_engine_dir`.
2. Plan and write the scripts:

   ```bat
   py -m voiceforge install voices\pip.vce -o install_pip.ps1
   ```

   The output lists the modes SAPI 4 will show (`Captain Pip`, `Captain Pip on the Radio`), every
   step, any warnings, and the `Character.TTSModeID` line. It also writes `uninstall_pip.ps1`. Keep
   that file: it undoes this install exactly.
3. Open **PowerShell as administrator** and run
   `powershell -NoProfile -ExecutionPolicy Bypass -File install_pip.ps1`.
4. Restart any program that uses MS Agent; voices are cached per process.
5. Point a character at the voice. `py -m voiceforge snippet voices\pip.vce` prints a VBScript you
   can save as `pip.vbs` and run with `cscript pip.vbs`:

   ```vbscript
   Set agent = CreateObject("Agent.Control.2")
   agent.Connected = True
   agent.Characters.Load "Merlin", "merlin.acs"
   Set ch = agent.Characters("Merlin")
   ch.TTSModeID = "{...the GUID of Captain Pip...}"
   ch.Show
   ch.Speak "Hello! I am speaking with a VoiceForge voice."
   ```

   For the radio effect, use the variant's GUID (`py -m voiceforge snippet voices\pip.vce --variant
   "Captain Pip on the Radio"`). SAPI 4 tags work inside `Speak`, for example
   `ch.Speak "\Pit=180\ Excited! \Rst\ Calm again."`.

*(Build & install: Validate, then Create install script. You can download the script or run it from
the path shown; the GUID and the VBScript/JScript snippets have copy buttons.)*

To remove the voice, run `uninstall_pip.ps1` as administrator, or create a fresh one with
`py -m voiceforge uninstall "Captain Pip"`. Details and troubleshooting are in
[INSTALLING_VOICES.md](INSTALLING_VOICES.md).

---

## 3. Clone your own voice with `adapt`

`adapt` moves a stock voice towards a speaker. It works from a handful of sentences you record. It is
voice conversion inside the 1999 engine's limits: pitch level, vocal-tract length, brightness, tempo,
loudness and the average spectrum of each sound class follow you. The intonation style stays the
engine's own.

**Record.** Three to six sentences of two to five seconds each, in a quiet room, at a normal
distance from the microphone. Record at 16 kHz or more (22.05 kHz or 44.1 kHz is best): lower rates
still adapt pitch, tempo, loudness and the overall vocal-tract size, but the per-sound-class step is
skipped with a warning, because such a recording lacks the upper band the voice is built on. The easiest way is Studio's *Adapt* panel, which
records in the browser and stores WAV files directly. With another recorder, put the files in one
folder and save each transcript, exactly as spoken, in a `.txt` file of the same name:

```
my_voice\
  01.wav   01.txt   "My favourite place to relax is a quiet garden after the rain."
  02.wav   02.txt   "Please bring seven small boxes of fresh bread to the kitchen."
  03.wav   03.txt   "How much would it cost to visit three cities in one week?"
```

Sentences with many different sounds work best.

**Adapt.** Pick the stock voice closest to you (Mike or Sam for a male voice, Mary for a female
one):

```bat
py -m voiceforge adapt mike --recordings my_voice -o voices\me.vce --name "My Voice" --report me_report.json
```

This needs the original engine. VoiceForge renders Mike saying each transcript, aligns that render
with your recording, and estimates the parameters. For three sentences it takes a minute or two. The
console then prints the estimates and a before/after line per recording: your F0, Mike's, the adapted
voice's, and the cepstral distance to your recording, which should drop.

* `--strength 0.6` moves the voice only part of the way; use it when the full step sounds overdone.
* `--replace-units` also re-encodes the units you actually spoke from your own audio. It makes those
  sounds more like you and takes several minutes. Spans cut from continuous speech are imperfect
  (about 5 dB SNR), so compare both versions by ear.

Listen, then install it as in part 2:

```bat
py -m voiceforge speak voices\me.vce "This is my voice, more or less, in 1999." -o me.wav --play
```

**Fine-tune single sounds.** If one sound is off, find the unit a word uses and replace it with a
recording of just that sound:

```bat
py -m voiceforge units text voices\me.vce "keep"
py -m voiceforge replace-unit voices\me.vce IY1[3] my_ee.wav -o voices\me2.vce
```

*(Units: type a sentence under "units a sentence uses", click the unit, press Record, say the sound,
then press Replace unit. The A/B players compare the old and new unit.)*

---

## 4. An L&H character voice

The character voices (`lh:<language>:<gender>`) are Lernout & Hauspie TTS3000 voice fonts: one DLL per
voice, in 9 languages. VoiceForge edits a copy of the DLL. The language engine then loads that copy
instead of the original once it is installed.

**Look and listen.**

```bat
py -m voiceforge lh list
py -m voiceforge lh info lh:eng:male
py -m voiceforge lh speak lh:eng:male "#h@'loU 'wQld#" --phones -o peter.wav --play
```

Phone strings use the voice's own alphabet (`#` = pause, `'` = stress). Plain text works too when the
L&H language runtime is installed: `py -m voiceforge speak lh:eng:male "Good morning" -o gm.wav`.

**Design a younger, quicker character.**

```bat
py -m voiceforge lh design lh:eng:male --formant 1.15 --pitch-semitones 5 --speaker-rate 1 ^
    --vq tilt=0.85 -o voices\Engvm160_sprite.dll --preview
```

* `--formant 1.15` shortens the vocal tract. Every frame of all 2,353 segments is re-quantised,
  which takes about five seconds.
* `--pitch-semitones 5` raises every speaker preset.
* `--speaker-rate 1` makes preset 1 a little faster (the offset runs from -8 to 3; lower values are
  slower, and preset 1 starts at 0), and `--vq tilt=0.85` makes it brighter.
* `--preview` writes `Engvm160_sprite_preview.wav` and `Engvm160_sprite_original.wav`. Both are
  rendered by the real DLLs through the harness, so you can compare them directly.

*(L&H voices: open British English / male, move the sliders, edit preset 1 in the tables, then press
Preview to compare A and B. Build patched DLL downloads the result.)*

**Install it** (the original DLL is backed up once and can be restored at any time):

```bat
py -m voiceforge lh install voices\Engvm160_sprite.dll -o install_sprite.ps1
:: run install_sprite.ps1 as administrator; later, to undo:
py -m voiceforge lh restore eng/male -o restore_eng_male.ps1
```

Every MS Agent character that uses the British English male L&H voice now speaks with the edited
voice.

**Going deeper.** `py -m voiceforge lh decompile lh:eng:male -o peter_export --wavs first:20` exports
the tables (JSON) and every frame (NPZ). Edit them, for example the speaker presets in the JSON, then
rebuild with `py -m voiceforge lh build lh:eng:male peter_export -o voices\Engvm160_custom.dll`.

---

## 5. Character voices in the desktop program

The **Character Voices** page puts the L&H workflow on one screen, for both L&H engines: TTS3000 (the
pack's nine languages) and TruVoice (American English; the engine of Genie, Merlin, Peedy and Robby,
installed with the MS Agent speech components). Start the program with `VoiceForge.exe` and click
**Character Voices** on the left (or press Ctrl+9).

**A TruVoice wizard for Merlin.**

1. Under *1 Engine* choose **L&H TruVoice**. The tick and the word *ready* mean previews will use the
   installed engine; a cross says what is missing.
2. Click the preset **Old wizard**. It switches the voice to *Adult Male #4 (Douglas)* and sets pitch -1
   semitone, speed 0.8, breathiness 0.5 and some jitter and shimmer. Hover over any slider to read what it
   does; the changed ones are drawn in the accent colour.
3. Rename it in *Name*, for example `Merlin Wizard`. For TruVoice the name also becomes the voice's name
   in SAPI 4 and fixes its TTSModeID.
4. On the **4 Preview** tab type a line and press **Preview**. You hear B, the wizard; the A player has
   the stock Douglas voice for comparison, and the spectrograms show both.
5. Press **Save** (a small `.vfchar` file), then on **5 Build & install** press **Build**. The build
   folder now holds `Merlin_Wizard_tv_enua.dll`, a copy of the engine with the wizard in it and its own
   identity, plus `agent.json` with the MS Agent settings.
6. Press **Write install script...**, choose a folder, then **Copy run command** and paste it into
   PowerShell opened as administrator. The wizard is installed as an extra voice, *Merlin Wizard
   (VoiceForge)*, next to the ten stock TruVoice voices, which do not change.
7. On **6 Use in MS Agent** copy the TTSModeID, the Pitch and Speed (69 Hz, 120 words per minute for this
   preset) and the example script. Save the script as `wizard.vbs` and run
   `C:\Windows\SysWOW64\cscript.exe wizard.vbs`: Merlin appears and speaks as the wizard.

**A TTS3000 child voice in German.**

1. Choose **L&H TTS3000**, then the voice *Anna - German (female)*.
2. Click **Kid**. The summary under the sliders says *Patched voice*: the head-size change is built into
   a copy of the German female voice DLL.
3. Press **Preview**. The first preview of a head-size design takes 5-10 seconds while the patched voice
   is built and matched to the stock loudness; after that previews are quick.
4. **Build**, then **Write install script...** and run it as administrator. This replaces the stock German
   female voice for every program (the original is backed up; the uninstall script restores it), so
   every German female character now speaks as a child.

If you only move **Pitch** and **Speed** by whole engine steps, the summary says *Settings only*: nothing
is built or installed, and the **6 Use in MS Agent** tab gives the Pitch and Speed values (and a
`\Pit=..\ \Spd=..\` prefix) that make the stock voice sound like your character.

The manual inside the program explains every control: *Character voices with TTS3000*, *Character
voices with TruVoice* and *Using a character voice in MS Agent* (also in [manual/](manual/README.md)).
