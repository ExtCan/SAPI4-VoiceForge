# Effects and Fantasia X

The **Effects & Fantasia X** page puts effects on any of the old voices: vibrato, autotune, chorus, a ring-modulator robot, laughing, crying, singing a tune and more. You can hear them on Sam, Mary, Mike, your own Microsoft voices, the TruVoice speakers and the TTS3000 voices; let an MS Agent character say the result with a moving mouth; and make **Fantasia X** voices, which run the effects live inside MS Agent.

The page has three tabs, in the order you use them: **1 Effect chain**, **2 Preview & MS Agent** and **3 Fantasia X voices**.

> **Tip:** These are effects on the *sound* of a voice. The engine's own effect modes of a Microsoft voice (whisper, hall, telephone, robot) are made on the **Variants & Effects** page and are described in [Variants and effects](07-variants-and-effects.md); they work in MS Agent without anything extra installed.

## Presets

The top of **1 Effect chain** shows the presets: ready-made chains, including voices in the style of the old Macintosh novelty voices (under generic names). Hover over a preset to read what it does, which effects it uses and whether it works better with the engine's word timings. Click it to load its chain; then change anything you like.

| Preset | What it does |
|---|---|
| Laughing | Laughs all the way through: ha-ha pitch and loudness pulses with breath. *Effects: Hysterical.* |
| Sheep | Bleating: a fast, wide vibrato locked to a tremolo, nasal and a little higher. *Effects: Pitch shift, Vibrato, Tremolo, Equalizer.* |
| Underwater | Muffled and gurgling, wavering pitch, with bubbles. *Effects: Underwater.* |
| Spring | Boing: every word bounces on a spring. *Effects: Boing, Echo.* |
| Deranged | Wild random pitch jumps and wobbles. *Effects: Deranged, Tremolo.* |
| Alien trio | Three detuned, half-flattened voices with a metallic edge. *Effects: Monotone, Harmony, Ring modulator.* |
| Ring-mod robot | Flat robotic monotone through a ring modulator. *Effects: Monotone, Ring modulator.* |
| Bell choir | Sings a chime tune in octaves with a bell-like metallic ring. *Effects: Sing, Harmony, Ring modulator, Reverb.* |
| Organ chant | Chants the Dies Irae in parallel fourths and octaves in a big church. *Effects: Sing, Harmony, Chorus, Reverb.* |
| Funeral singer | Sings Chopin's funeral march, slow vibrato, in a hall. *Effects: Sing, Reverb.* |
| Victory singer | Sings a triumphant march tune, bright and strong. *Effects: Sing, Shout, Reverb.* |
| Cello song | Sings In the Hall of the Mountain King low and bowed. *Effects: Sing, Rasp, Equalizer, Reverb.* |
| Raspy old man | Low, rough, creaky and breathy, with an old man's tremor. *Effects: Pitch shift, Rasp, Tremolo, Equalizer.* |
| Whisper | A breathy whisper with the same words. *Effects: Whisper.* |
| Shouting | Raised, bright, strained and compressed: shouting. *Effects: Shout.* |
| Crying | Sobbing: shaky falling pitch, catches in the voice and gasps. *Effects: Crying.* |
| Hysterical | Talking while trying not to laugh: giggle bursts between words. *Effects: Hysterical.* |
| Autotune pop | Hard-snapped to C major, doubled and shiny. *Effects: Autotune, Chorus, Reverb.* |
| Robot monotone in A | Dead flat on the note A (nearest octave), slightly digital. *Effects: Monotone, Bitcrush.* |
| Chipmunk chorus | Three tiny high voices singing along in a chord. *Effects: Pitch shift, Harmony, Chorus.* |
| 8-bit | Chiptune: pitch stepped to semitones and crushed to a few bits. *Effects: Autotune, Bitcrush.* |

The sung presets use public-domain tunes from the melody library (see [Singing](16-singing.md)); the tune can be changed in the **Sing** effect's **Melody** box.

## Build a chain

A chain is a list of effects. The voice goes through the first effect, then the second, and so on.

1. Pick an effect in **Add effect** and press **+ Add**. It is added after the selected effect (or at the end), with its default settings.
2. Click an effect in the list to edit it. Its settings appear below the list: a slider for numbers, a check box for on/off settings and a list for choices. Every control has a tooltip with its range, unit and default; the ↺ button next to a slider resets it.
3. **▲ Up** and **▼ Down** change the order, **On / off** switches an effect off without removing it (a quick way to hear what it adds), **Remove** deletes it (or press Delete) and **Clear** empties the chain.
4. The line under the settings says whether the chain is valid, and how far Fantasia X looks ahead when it runs the chain live (pitch effects about 71 ms; Fantasia X compensates for it, so the mouth stays in sync).

**Save chain…** writes the chain as JSON, with every setting written out and the notes of a sung melody included: the format the effect library and Fantasia X read. **Open chain…** loads such a file (or a chain copied from a `FantasiaX.json`), and **Copy JSON** puts it on the clipboard.

Good to know:

- Put pitch effects (pitch shift, vibrato, autotune, monotone, sing) **first**. A whisper before a pitch effect leaves it nothing to change, because a whisper has no pitch.
- Effects never make the sound longer. An echo or reverb is cut off where the speech ends; end the line with a pause tag such as `\Pau=800\` (Microsoft voices and TruVoice) to give the tail room.
- Some effects follow the engine's **word timings**: Sing moves to the next note on each syllable or word, Boing bounces on each word, Deranged jumps on word starts, and Hysterical and Crying place their bursts on words. Without timings they use their own clock or the start of each voiced sound.
- **Variation** (on the Preview tab) is the random seed of the effects: laughs, rasp, deranged jumps and bubbles follow it. The same number gives the same result every time, also live in Fantasia X.
- **Monotone** and **Sing** move their note by octaves to stay near the voice's own pitch (**Nearest octave** / **Fit octave**). If a sentence suddenly comes out an octave too high, switch that off and set the note you want directly.

### The effects

| Effect | What it does |
|---|---|
| Pitch shift | Moves the voice up or down while keeping its vowels (PSOLA). *Settings: Semitones, Fine tune, Formant shift.* |
| Vibrato | Periodic pitch wobble with exact depth and rate. *Settings: Depth, Rate.* |
| Tremolo | Periodic loudness wobble. *Settings: Depth, Rate.* |
| Autotune | Snaps the voice to the notes of a key and scale. *Settings: Key, Scale, Retune speed, Amount.* |
| Monotone | Flattens the voice onto one note. *Settings: Note, Nearest octave, Amount.* |
| Chorus | Several slightly delayed, wobbling copies: a classic ensemble chorus. *Settings: Voices, Depth, Rate, Mix, Delay.* |
| Bitcrush | Lo-fi digital grit: fewer bits and a lower sample rate. *Settings: Bits, Target rate, Mix.* |
| Ring modulator | Multiplies the voice by a tone: the classic metallic robot. *Settings: Frequency, Mix, Waveform.* |
| Shout | Shouting: higher, brighter, pressed, saturated and compressed. *Settings: Drive, Brightness, Pitch lift, Compression.* |
| Hysterical | Laughing while talking: bursts of "ha-ha" pitch and loudness pulses with breath. Follows word timings. *Settings: Intensity, Laugh rate.* |
| Crying | Sobbing: shaky falling pitch, catches in the voice and gasps. Follows word timings. *Settings: Intensity, Sob rate.* |
| Rasp | Rough, raspy, old voice: period jitter, shimmer, creak and breath noise. *Settings: Jitter, Shimmer, Breath noise, Creak.* |
| Whisper | Turns voiced speech into a whisper (noise with the same vowels). *Settings: Amount, Low cut, Smoothing.* |
| Echo | Repeating echo with feedback. *Settings: Delay, Feedback, Damping, Mix.* |
| Reverb | Room reverberation (Schroeder/Freeverb-style). *Settings: Room size, Damping, Mix, Pre-delay.* |
| Equalizer | Three-band tone control with optional low and high cut. *Settings: Bass, Mid, Mid frequency, Mid width (Q), Treble, Low cut, High cut.* |
| Telephone | Narrow telephone band with a little line distortion. *Settings: Low edge, High edge, Distortion, Line noise.* |
| Radio | Old AM radio: band-limited, squashed, with static. *Settings: Low edge, High edge, Distortion, Static, Compression.* |
| Underwater | Muffled, warbling, gurgling voice with bubbles. *Settings: Depth, Warble, Gurgle, Bubbles.* |
| Sing | Sings a melody: each syllable or word gets the next note. Follows word timings. *Settings: Melody, Notes follow, Transpose, Fit octave, Glide, Amount, Vibrato depth, Vibrato rate, Tempo, Loop.* |
| Boing | Springy bouncing pitch on every word. Follows word timings. *Settings: Bounce, Spring rate, Decay, Clock.* |
| Deranged | Wild random pitch jumps and wobbles. Follows word timings. *Settings: Range, Glide, Wobble, Clock.* |
| Harmony | Adds one or two extra voices at fixed intervals (detuned trio, organum, choir). *Settings: Extra voices, Interval 1, Interval 2, Level, Detune.* |

## Preview on any voice

On **2 Preview & MS Agent**:

1. Choose the **Voice**: Sam, Mary or Mike (stock), any Microsoft voice open in VoiceForge (use **Open .vce…** for a voice file you saved), one of the ten **TruVoice** speakers (Merlin, Genie, Peedy and Robby use TruVoice voices) or a **TTS3000** voice.
2. Type the line in **What the voice says**.
3. Choose where the effects run in **Effects run in**:
   - **VoiceForge effects (fast)**: the effects run in VoiceForge on the engine's recording. Fast, and the default. The event-driven presets (Laughing, Hysterical, Crying, Spring, Deranged and the singing ones) sound different here than in MS Agent: here they follow the words of the recording, live they run on their own clock. Use **Fantasia X DLL** for an exact preview of those.
   - **fxdsp C library (the live code)**: the same effects in the C library that is built into Fantasia X.
   - **Fantasia X DLL (exactly as live)**: the real `FantasiaX.dll` speaks the line, with the original engine running underneath, exactly as MS Agent will hear it after the install. Nothing is installed for this. A Microsoft voice you designed is copied into a private folder for the preview.
4. Press **▶ Preview**. **A** is the voice without effects, **B** with them; each has its own Play and Save… buttons and a spectrogram. **▶ A then B** plays both with a short pause between them.

When you change the chain, the voice, the line or the variation afterwards, B no longer matches: its spectrogram says *B is out of date: press Preview* and its Play and Save… buttons are greyed out until the next Preview. **▶ A then B** renders B again first, so it always plays the chain you see.

The box under the spectrograms says how the preview was made. The Microsoft engine and TruVoice report where every word and phone starts; TTS3000 and the offline python path do not, so word-driven effects use their own clock there.

> **Note:** the event-driven effects (sing, laughing, boing, deranged, crying) follow the words in the first two kinds of preview, but run on their own clock or on voiced onsets live in Fantasia X, because the engine reports a word only when it is played. Choose **Fantasia X DLL** to hear exactly what MS Agent will play.

The first Microsoft preview of a voice takes a second or two; after that A is reused while the voice and the line stay the same, so changing the chain only renders B again.

## Speak in MS Agent

The **MS Agent and lip-sync files** box at the bottom of the Preview tab works without installing anything:

- **Speak in MS Agent** renders B when needed, writes it as an **LWV** file (the sound plus the word and mouth timings) and lets the chosen **Character** say it. The character appears on the desktop, speaks with its mouth following the phones and goes away again; it takes the length of the line plus about three seconds. Only one character speaks at a time.
- **Export LWV…** saves the same file for your own programs: `Character.Speak "Hello there", "C:\Sounds\hello.lwv"`. With an empty text, `Character.Speak "", "hello.lwv"`, the balloon shows the words stored in the file.

With the Microsoft engine and TruVoice the mouth follows the engine's phones. With TTS3000 and the offline python path there are no phone timings, so the mouth follows the loudness instead (approximate).

This needs Microsoft Agent 2.0 (`C:\Windows\msagent`) and its characters (`C:\Windows\msagent\chars`). Double Agent is not supported for this button. More about characters, voices and tags: [Using a character voice in MS Agent](12-character-voice-in-ms-agent.md).

## Fantasia X voices

**Fantasia X** is a SAPI 4 speech engine made by VoiceForge. Each of its voices (a *mode*) is a **base voice** (one of the original voices), an **effect chain** and a **name**. When a program speaks with that voice, Fantasia X lets the base voice speak and applies the chain to the sound as it plays, and passes the word and mouth positions through, shifted by the chain's delay. So MS Agent characters can speak with autotune, chorus or a robot voice live, with any text.

The list on **3 Fantasia X voices** starts with 20 starter voices: playful presets on Sam, Mary and Mike, and some on the TruVoice voices of Genie, Peedy, Merlin and Robby. Names follow the pattern `Sam (Fantasia X: Robot monotone in A)`.

To make your own:

1. Build a chain on **1 Effect chain** (or load a preset).
2. On **3 Fantasia X voices**, choose the **Base voice** under *Selected voice* and press **+ New from chain**. The voice is named after the base and the chain, and gets its **TTSModeID**.
3. Change the **Name**, **Gender**, **Description** or **Variation** and press **Apply changes**.
4. To change its effects, press **Edit its chain** (the chain opens on tab 1), change it, come back and press **Use chain from tab 1**.
5. **▶ Preview voice** speaks the Preview tab's line with the selected voice through `FantasiaX.dll`, without installing it.
6. Press **Save FantasiaX.json**. VoiceForge keeps its working copy in `fantasiax\FantasiaX.json` inside the work folder; nothing is installed by saving.

Good to know:

- The TTSModeID is made from the base voice and the first name, so the same voice gets the same TTSModeID on every computer. **Renaming keeps it**, so programs that use the voice keep working.
- **Base voice** lists Sam, Mary, Mike, the ten TruVoice speakers, the TTS3000 voices (these need the L&H engine installed on the computer) and the Microsoft voices open in VoiceForge. A voice of your own must be installed first ([Building and installing](09-build-and-install.md)), so the engine can find it.
- **Add starter voices** puts back the starter voices you removed; **Start empty** removes all voices; **Revert** throws away unsaved changes.
- Voices, names and TTSModeIDs are checked as you go: the line under the list shows any problem.

## Install Fantasia X

Fantasia X needs **one** administrator install, which VoiceForge never runs itself:

1. Press **Write install scripts…** and choose a folder. VoiceForge saves the voices and writes `Install-FantasiaX.ps1` and `Uninstall-FantasiaX.ps1` there; the box under the buttons shows the plan: the files, the registry values and every voice with its TTSModeID.
2. Open PowerShell **as administrator** and run the install script:

```
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\path\to\Install-FantasiaX.ps1"
```

3. Restart the programs that use MS Agent.

The script copies `FantasiaX.dll` and your `FantasiaX.json` into `Program Files (x86)\VoiceForge\FantasiaX`, registers the engine and checks the DLL's fingerprint (SHA-256). The original engines are not changed. To change the voices later, save them, write the scripts again and run the install script again. Write the scripts again too after `FantasiaX.dll` is rebuilt, because they carry its fingerprint. The uninstall script removes Fantasia X again.

The first line on the tab says which `FantasiaX.dll` VoiceForge uses, whether it has the effect library built in, and whether Fantasia X is installed on this computer (read from the registry, never written).

### Use a Fantasia X voice in MS Agent

Select the voice. **TTSModeID** shows its GUID (**Copy** copies it) and the box under **Use in MS Agent** shows an example script, in VBScript or JScript, for the chosen **Character**. For a TruVoice voice the character that uses that base voice is chosen for you. The script sets `Character.TTSModeID`:

```
Set agent = CreateObject("Agent.Control.2")
agent.Connected = True
agent.Characters.Load "Merlin", "merlin.acs"
Set ch = agent.Characters("Merlin")
ch.TTSModeID = "{...the TTSModeID...}"
ch.Show
ch.Speak "Hello! I am speaking with Fantasia X."
```

Save it as a `.vbs` file and run it with the 32-bit script host, `C:\Windows\SysWOW64\cscript.exe`. After the install, **Test in MS Agent** lets the character say the Preview tab's line with the selected voice. The character editor can also store the TTSModeID in the `.acs` file, as for any other voice.

## Extreme values

With **View > Extreme values** on, the effect sliders reach past their recommended ranges to the hard limits of the effect library (for example vibrato up to 1200 cents, an echo of 3 seconds). A red **EXTREME** badge marks a value outside the recommended range.

- Previews and exports (WAV, LWV) always play such values, even with the mode off.
- **Save FantasiaX.json** and **Write install scripts…** accept them only while extreme values mode is on, and ask once. Effect values cannot crash an engine (the effect library keeps them within its hard limits), but a voice installed with them can clip or sound broken in every MS Agent program.
- A **base voice** can crash its engine: a base from a private engine copy (a TruVoice copy, an L&H voice, or Microsoft voices next to their own engine file) made with values known to crash the original engine. **Write install scripts…** then asks twice, in two separate dialogs, and writes the scripts only after two yeses (as Character Voices and Build & Install do). Previews and WAV export of such a voice are always safe, because the engine runs in a separate process there.
- Turning the mode off brings the sliders back to the normal range: the effect on screen gets the nearest allowed value, and any other effect with such a value shows a problem until you change it.

## When something goes wrong

- **"The chain has problems"**: the list under the settings names each one, for example a value outside its range. Fix it, or turn on extreme values mode for values past the recommended range.
- **Fantasia X DLL previews fail with "FantasiaX.dll is missing"**: the DLL is built from `tools\fantasiax` with Visual Studio's C++ tools, the first time a preview or an install script needs it (about a minute).
- **A TTS3000 voice under Fantasia X fails**: Fantasia X runs the installed TTS3000 engine; previews with the other two choices of **Effects run in** work without it.
- **Speak in MS Agent is greyed out**: MS Agent 2.0 is not installed on this computer; **Export LWV…** still works.
- **Test in MS Agent says Fantasia X is not installed**: MS Agent can only use a Fantasia X voice after the install. Press **Save FantasiaX.json**, then **Write install scripts…** and run `Install-FantasiaX.ps1` once as administrator. Previews never need the install.
- **Test in MS Agent fails although Fantasia X is installed**: the voice is probably not in the installed `FantasiaX.json` yet (you added or renamed it after the install). Save, write the install scripts again and run the install once more.
- More help: [Troubleshooting](13-troubleshooting.md).
