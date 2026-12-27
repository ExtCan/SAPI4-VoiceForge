# VoiceForge

[![CI](https://github.com/ExtCan/SAPI4-VoiceForge/actions/workflows/ci.yml/badge.svg)](https://github.com/ExtCan/SAPI4-VoiceForge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Make your own voices for the 1999 text-to-speech engines that MS Agent characters speak with.**

VoiceForge takes apart the classic SAPI 4 voices of the MS Agent era (Microsoft's **Sam**, **Mary**
and **Mike**, **L&H TruVoice** and **L&H TTS3000**) and lets you build new ones that the
**original engines** load and speak. A voice you make here works in any SAPI 4 program, so Merlin,
Genie, Peedy, Robby or your own Agent character can talk with it. VoiceForge also adds effects,
singing, a speech editor and lip-synced audio, and with **Fantasia X** it plays effects live inside
MS Agent.

Nothing is emulated where it matters. The file formats are read and written stream for stream, the
Microsoft synthesis back end is reproduced bit for bit, and the final word on every voice belongs to
the real 1999 engine, driven by small helper programs that never touch the registry.

> **No Microsoft or L&H software is included.** VoiceForge works with **your own copy** of the
> engines and voices (for example the installers of the MS Agent Beginner Pack). See
> [Legal](#legal).

![The VoiceForge desktop program: Home page](docs/images/home.png)

## Contents

* [The engines it works with](#the-engines-it-works-with)
* [Feature tour](#feature-tour)
* [Requirements](#requirements)
* [Quick start](#quick-start)
* [Using your voices in MS Agent](#using-your-voices-in-ms-agent)
* [Fantasia X: live effects in MS Agent](#fantasia-x-live-effects-in-ms-agent)
* [Command line](#command-line)
* [Documentation](#documentation)
* [What is verified, and known limits](#what-is-verified-and-known-limits)
* [Building from source and contributing](#building-from-source-and-contributing)
* [Legal](#legal)

## The engines it works with

| Engine | Voices | What VoiceForge can do |
|---|---|---|
| Microsoft SAPI 4 TTS (`msttssyn.dll` 4.0.4.2512) | Sam, Mary, Mike (`.vce` + `.cfg`) | decompile to an editable project and back (byte-identical), design new voices, replace sound units with your recordings, adapt a voice to your speech, morph Mary and Mike, effect variants, exact singing and prosody, pronunciation dictionary, install scripts |
| L&H TruVoice (`tv_enua.dll`, American English) | Adult Male #1-8, Adult Female #1-2: the voices of Genie, Merlin, Peedy and Robby | character voices from the engine's own parameters (pitch, speed, head size, breathiness, voice character), presets, pronunciation dictionary |
| L&H TTS3000 voice fonts | male and female voices in 9 languages (British English, Dutch, French, German, Italian, Japanese, Korean, Russian, Spanish) | decode and re-encode every segment bit-exactly, formant, speaker-preset, voice-quality, pitch and volume edits, patched voice DLLs that the original engine loads |
| MS Agent 2.0 | any character (`.acs`) | test a voice with a real character, play lip-synced audio (LWV), live effects through Fantasia X |

## Feature tour

The desktop program (`VoiceForge.exe`) has a page for each job. Every control has a tooltip,
long jobs run in the background with a progress bar and Cancel, a built-in manual opens with **?**
or F1 on every page, and it has light and dark themes.

### Design a Microsoft voice

Start from Sam, Mary or Mike (or one of your voices), pick one of 13 presets (child, giant, elder,
robot, whisper, telephone, radio, chipmunk, deep narrator, alien, ghost, monster, cartoon) and
move the sliders: pitch, tempo, vocal-tract length, formant warps, bandwidth, brightness,
breathiness, roughness, loudness, durations per sound class and identity. **Preview A/B** renders
the base voice and the new voice with the original engine.

![Designer](docs/images/designer.png)

### Effects, and Fantasia X for live effects

23 effects: pitch shift, vibrato, tremolo, autotune, monotone in a set key, chorus, harmony,
bitcrush, ring modulation, shout, hysterical laughing, crying, rasp, whisper, echo, reverb, EQ,
telephone, radio, underwater, boing, deranged and sing. 21 presets in the spirit of the old
novelty voices: Laughing, Sheep, Underwater, Spring, Deranged, Alien trio, Ring-mod robot, Bell
choir, Organ chant, Funeral singer, Victory singer, Cello song, Raspy old man, Whisper, Shouting,
Crying, Hysterical, Autotune pop, Robot monotone in A, Chipmunk chorus and 8-bit. Use them on any
voice in VoiceForge, or turn them into Fantasia X voices that MS Agent characters speak with live.

![Effects](docs/images/effects.png)

![Fantasia X voices](docs/images/fantasia-x.png)

### Sing

Pick a public-domain tune from the library (Twinkle Twinkle, Ode to Joy, Frère Jacques, In the Hall
of the Mountain King, Chopin's funeral march, Dies irae, the Westminster chimes, a scale), type
notes, or open a MIDI file; add your lyrics; render. Microsoft voices sing with exact pitch and
timing from the bit-exact back end; TruVoice and TTS3000 are pitch-corrected. Export WAV or a
lip-synced LWV and let an Agent character sing it.

![Sing](docs/images/sing.png)

### Sing in FL Studio

**VoiceForge Singer** is a plugin for FL Studio (VST3, 64-bit). Put it on a channel, draw the notes
in its piano roll and type the words into its window: each syllable takes the next note, sung by any
VoiceForge voice (Sam, Mary, Mike and your own, TruVoice, TTS3000, the Wave Synth). It learns the
song as FL Studio plays it, and sings whole phrases from the second time through. Install it from
the **FL Studio singer** page ([manual](docs/manual/23-fl-studio-singer.md), [how it works](docs/SINGER.md)).

### Wave Synth

VoiceForge's own voice engine, made of waveforms and noises: the speech chip of the 1980s, a game
console, a robot, a vocoder, an old man, a monster. Start from one of 16 presets and change any tool:
the way the vowels are made, the buzz and the hiss, vibrato, whole notes or glide, arpeggio, shaky
voice, creak, growl, tremolo, two LFOs, a resonant filter, ring modulator, chorus, flanger, echo and
glitch. Sam, Mary or Mike reads the text, so the lip-sync is right. Export WAV or LWV, let an
Agent character say it, or make it a voice MS Agent speaks with live (through Fantasia X).

### Speech editor

Direct a line word by word: drag word and sound edges, draw the pitch curve, insert pauses, add
emphasis and volume. **Say it like I said it** copies the timing and melody of your own recording.
Export a WAV, a lip-synced LWV for MS Agent, or the closest SAPI-tagged text (`\Pit=`, `\Spd=`,
`\Emp\`, `\Pau=`) for live use; **Speak in MS Agent** plays it through a real character.

![Speech editor](docs/images/speech-editor.png)

### Morph

Mary and Mike share their unit tree, so every unit is the same sound in both. The Morph page blends
them (and any voices made from them) frame by frame into a new voice anywhere in between.

![Morph](docs/images/morph.png)

### Adapt: "sounds like me"

Record the sentences of a guided script (chosen to cover the sounds MS Agent text uses most),
and VoiceForge moves a stock voice towards your voice. It can also use your recordings as the
voice's own sound units, scoring each one and falling back to the converted stock unit when a take
is poor.

![Adapt](docs/images/adapt.png)

### Character voices (L&H TruVoice and TTS3000)

Make Agent character voices from the L&H engines with presets (robot, wizard, kid, parrot, giant,
old sage, alien, ghost) and sliders, preview them A/B, then build and use them in MS Agent.

![Character voices](docs/images/character-voices.png)

### Pronunciation dictionary

Teach each engine how to say names and new words, in ARPAbet, TruVoice phoneme letters, L&H codes
or IPA, test them, and back them up. The page explains where each engine keeps its words and what
MS Agent needs to use them.

![Dictionary](docs/images/dictionary.png)

### And more

* **Library**: every voice on the computer, stock, yours and installed, in one list.
  ![Library](docs/images/library.png)
* **Units**: see, hear and replace the 3,000+ recorded sound units of a Microsoft voice.
* **Variants & Effects**: the Microsoft engine's built-in effect modes (whisper, filters, seven
  reverbs, monotone) as extra voices with their own GUID.
* **Identity** and **Build & Install**: name, gender, age, mode GUID; validate, save and write the
  administrator install script.
* **Extreme mode** (View menu or `--extreme`): every slider goes past its recommended range up to
  the engines' hard limits, with a red EXTREME badge. Values known to crash an engine are allowed for
  previews and WAV export only; installing them needs a double confirmation.

## Requirements

* **Windows 10 or 11.** The original engines are 32-bit Windows DLLs (they run fine on 64-bit
  Windows). The file-format code, the effects and the offline speaking path also run on other
  systems, without the engines.
* **Python 3.9 or newer with numpy** (`py -m pip install numpy`). The python.org installer includes
  Tkinter, which the desktop program uses. Nothing else is needed.
* **Your own copy of the voices and engines**, for example the MS Agent Beginner Pack installers
  (`MS Voices`, `Character Voices`), or the Microsoft voices, TruVoice and TTS3000 already installed.
  VoiceForge unpacks the installers itself (pure Python); it does not need them to be installed.
* For MS Agent features: MS Agent 2.0 installed (`C:\Windows\msagent`).
* For the FL Studio plugin: FL Studio (64-bit), or another VST3 host that sends notes.
* Optional: Visual Studio with the C++ tools, only to build the helper programs from source (the
  release zip includes them).

## Quick start

### 1. Get VoiceForge

**Release zip** (recommended): download `VoiceForge-1.3.0-win.zip` from the
[releases page](https://github.com/ExtCan/SAPI4-VoiceForge/releases) and unzip it. Put the
`VoiceForge-1.3.0` folder **inside the folder that holds your pack** (next to `MS Voices`), or
anywhere else and set the environment variable `VOICEFORGE_PACK` to your pack folder. Then open a
command prompt in that folder: VoiceForge is not installed with pip, so the `py -m voiceforge ...`
commands below work only from inside it.

```bat
cd VoiceForge-1.3.0
py -m pip install numpy
```

**From source**:

```bat
git clone https://github.com/ExtCan/SAPI4-VoiceForge.git VoiceForge
cd VoiceForge
py -m pip install numpy
```

The helper programs in `tools/` are built automatically the first time they are needed when
Visual Studio is installed, or by hand with each tool's `build.cmd`.

### 2. First run: build the pronunciation data from your engine

```bat
py -m voiceforge setup
```

Run it from the `VoiceForge-1.3.0` folder (or from your clone). VoiceForge's offline speaking
path, the singing lyrics aligner and the speech editor's offline mode need to know how the Microsoft
engine pronounces English words. That data is not distributed: this step builds it in a few minutes
**from your own Microsoft engine** (`voiceforge setup --status` shows what is there). It lets the
engine read about 100,000 words: the 20,000 most frequent words of the text on your computer and the
everyday words of an English spelling dictionary that another program installed (Adobe Acrobat or
Reader, Firefox, Thunderbird or LibreOffice; 40,000 to 50,000 more) become the lexicon, and all of them
train the letter-to-sound rules for unknown words. Without such a dictionary the lexicon has only
the first 20,000.

You can also start the program first (step 3): while the data is missing, its Home page shows a
**One-time setup** box, and **Build now** does the same.

### 3. Start

* Double-click **`VoiceForge.exe`** (release zip), or
* `py -m voiceforge gui` (works from source too), or
* use the command line: `py -m voiceforge --help`.

`VoiceForge.exe` finds Python through `VOICEFORGE_PYTHON`, a `VoiceForge.ini`, the `py` launcher, the
registry or the PATH, and says what is missing if it cannot start
([tools/launcher/README.md](tools/launcher/README.md)). `pip install -e .` adds `voiceforge` and
`voiceforge-gui` commands.

## Using your voices in MS Agent

1. Make a voice (Designer, Adapt, Morph, Character Voices...) and save it.
2. On **Build & Install**, write the install script. VoiceForge **never installs anything by
   itself**: it writes an administrator PowerShell script (and an undo script) that copies your
   voice next to the registered engine. Read it, then run it as administrator.
3. Give your character the voice's **TTSModeID**:

   ```vb
   Set agent = CreateObject("Agent.Control.2")
   agent.Connected = True
   agent.Characters.Load "Merlin", "merlin.acs"
   Set ch = agent.Characters("Merlin")
   ch.TTSModeID = "{C77C5170-2867-11D0-847B-444553540000}"   ' your voice's mode GUID
   ch.Show
   ch.Speak "Hello! I am speaking with a VoiceForge voice."
   ```

   `py -m voiceforge snippet <voice>` prints this code for any voice.
4. **Test in MS Agent** (Effects, Sing and Speech editor pages, or `py -m voiceforge agent speak
   Merlin --text "Hello"`) makes a real character say a line.
5. **Lip-synced audio**: anything VoiceForge renders (effects, singing, edited lines) can be saved
   as an `.lwv` file, which MS Agent plays with mouth movement: `ch.Speak "Hello", "hello.lwv"`.

## Fantasia X: live effects in MS Agent

The original engines only have a few built-in effects. **Fantasia X** is a small SAPI 4 engine
(`tools/fantasiax`) that runs an original voice underneath and applies a VoiceForge effect chain to
its sound **while it plays**, passing word and mouth-shape events through so the character's lips
stay in sync. Its voices appear in every SAPI 4 voice list with names like
**Sam (Fantasia X: Vibrato)** or **TruVoice Male #3 (Fantasia X: Raspy old man)**.

* A starter set of 20 voices: effect versions of Sam, Mary and Mike, and of the TruVoice voices that
  Genie, Peedy, Merlin and Robby use. Make your own on the **Effects & Fantasia X** page.
* Preview any Fantasia X voice without installing anything (`py -m voiceforge fantasiax say
  "Mary (Fantasia X: Chipmunk chorus)" "Hello there!" -o hello.wav`).
* For MS Agent, install it once with the administrator script VoiceForge writes
  (`py -m voiceforge fantasiax install-script`), then use the voice's TTSModeID as above.

Details: [docs/FANTASIA_X.md](docs/FANTASIA_X.md).

## Command line

```bat
py -m voiceforge list                                    :: what is available here
py -m voiceforge speak mary "Hello! I am Mary." -o hello.wav
py -m voiceforge design --preset child -o kiddo.vce --preview
py -m voiceforge install kiddo.vce                       :: writes install_kiddo.ps1, installs nothing
py -m voiceforge fx say mary "Ha ha, very funny." --preset Laughing -o laugh.wav
py -m voiceforge sing --melody ode_to_joy --voice mary --text "Joy to all of you today" -o song.wav
py -m voiceforge morph mary mike --t 0.5 -o MaryMike.vce
py -m voiceforge character presets
py -m voiceforge lexicon list microsoft
py -m voiceforge engines                                 :: which engines and tools were found
```

Every command has `--help`. The local web app from the first version is still there
(`py -m voiceforge studio`).

## Documentation

* [The manual](docs/manual/README.md): the desktop program, task by task (also built into the program).
* [Tutorial](docs/TUTORIAL.md): your first voice in five minutes, then MS Agent.
* [User guide](docs/USER_GUIDE.md): every command.
* [Voice design](docs/VOICE_DESIGN.md), [Effects](docs/EFFECTS.md), [Fantasia X](docs/FANTASIA_X.md),
  [Singing](docs/SINGING.md), [The FL Studio singer](docs/SINGER.md), [Performance tools](docs/PERFORMANCE.md),
  [Wave Synth](docs/WAVESYNTH.md), [Installing voices](docs/INSTALLING_VOICES.md).
* [File formats](docs/FORMATS.md) and the specifications in [docs/formats/](docs/formats/).
* [ARCHITECTURE.md](ARCHITECTURE.md): how the code fits together.
* [CHANGELOG.md](CHANGELOG.md).

## What is verified, and known limits

Verified with the real engines: Sam, Mary and Mike re-serialise to byte-identical streams; voices
written entirely by VoiceForge render PCM-identical to the stock voices; the back end reproduces the
engine's output bit for bit; designed voices, presets, variants and replaced units load and play in
the real engine; rebuilt L&H DLLs render bit-identically to the originals; Fantasia X runs the
original voices with effects through the same calls MS Agent makes.

Known limits:

* The Microsoft front end (text to phones and intonation) is not decompiled. Exact speech comes
  from the engine; the offline `python` path uses a model of it (built locally by
  `voiceforge setup`).
* Units encoded from your recordings sound close to the recording, not identical (the engine's
  codebooks limit them).
* Morphing needs two voices that share a unit tree (Mary, Mike and voices made from them; not Sam).
* Fantasia X has been tested with the exact sequence of calls MS Agent makes, but VoiceForge never
  installs it itself, so the final test inside MS Agent is yours.
* Effects were tuned from measurements; tastes differ, so every parameter is adjustable.
* VoiceForge has a few known issues (lip-sync of TruVoice LWVs from the Effects page, cancelling a
  performance in MS Agent, the singing range of TruVoice Adult Male #2); the
  [changelog](CHANGELOG.md#known-issues) lists them with workarounds.

## Building from source and contributing

```bat
py -X utf8 run_tests.py --fast     :: the quick test suite (engine tests skip)
py -X utf8 tools\make_release.py   :: builds dist\VoiceForge-<version>-win.zip
```

The helper programs are C/C++ (MSVC, x86): `tools/sapi4render` (renders any SAPI 4 voice, even
unregistered ones), `tools/vfharness` and `tools/lhtext` (L&H engines), `tools/agentspeak` (drives
MS Agent), `tools/fantasiax` (the Fantasia X engine and its effect library) and `tools/launcher`
(`VoiceForge.exe`). The FL Studio plugin, `tools/singer`, is C++ for x64 and needs Steinberg's VST3
SDK (MIT licence; [tools/singer/README.md](tools/singer/README.md)). See [CONTRIBUTING.md](CONTRIBUTING.md),
including the rules about what must never be added to the repository.

## Legal

VoiceForge is an independent project. It is **not affiliated with, endorsed by or sponsored by
Microsoft Corporation, Lernout & Hauspie, or any later owner of their speech technology**.
Microsoft, Windows, MS Agent and SAPI are trademarks of Microsoft Corporation; Lernout & Hauspie,
L&H and TruVoice are trademarks of their respective owners; character names such as Merlin, Genie,
Peedy and Robby belong to their owners. They are used here only to describe what VoiceForge works
with.

VoiceForge is the result of **interoperability research**: it documents and implements file
formats and behaviour so that new voices and tools can work with the original engines. The
repository and the release contain only VoiceForge's own code, documentation and the binaries
built from that code. They contain **no** Microsoft or L&H software, voice data, extracted files,
recordings or renders of the original voices, disassembly, or engine-derived word lists; the
pronunciation data that VoiceForge needs is built on your computer from your own engine. The only
engine data in the source are a few small parameter tables needed to interoperate (for example the
stock settings of the ten TruVoice speakers), about 630 numbers in all.
[docs/LEGAL_AUDIT.md](docs/LEGAL_AUDIT.md) lists them, and what was excluded and why.

**You must own the software you use VoiceForge with**, and follow its licence terms. Voices made
with VoiceForge are derived from the original voices; think about those terms before you
distribute voice files or recordings made with them.

VoiceForge itself is released under the [MIT License](LICENSE). Copyright (c) 2026 ExtCan.
