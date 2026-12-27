# Changelog

All notable changes to VoiceForge are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

## [1.4.0] - 2026-12-27

The one-time setup builds better offline pronunciation data: it no longer misreads words, and it
learns everyday English words from the spelling dictionaries of other programs. Rebuild your data
once with `py -m voiceforge setup --force`.

### Changed

* **The offline pronunciations know everyday words.** The one-time setup took its words from text
  on your computer that is mostly technical (Python's documentation, VoiceForge's own), so everyday
  words like "pond", "kettle" or "ocean" were left to the letter-to-sound rules, which got about a
  third of them wrong. The setup now also reads the English spelling dictionaries that other
  programs installed (Adobe Acrobat and Reader, Firefox, Thunderbird, LibreOffice), lets the engine
  read their words and keeps them in the lexicon: about 68,000 words instead of 20,000. Of 582
  everyday words, 581 are now read exactly like the engine (391 before), and of 241 of their plural
  and other forms, 238 (180 before). The setup takes about 3.5 minutes instead of 2. Without such a
  dictionary it builds the data as before. `voiceforge setup --status` names the dictionaries it
  finds, `--dictionary FILE` uses another one and `--no-dictionary` none. Nothing of the
  dictionaries is copied, and the data stays on your computer as before; rebuild it once with
  `py -m voiceforge setup --force`.
* **Word forms sound more like the engine.** A word that is not in the lexicon but whose stem is
  ("plates", "hoped", "wandering", "handling", "gently", "kindness") is now built the way the engine
  says it: "-ness" is "nis", "-ly" after an L adds only "ee", the "-le" of "handle" and the "-er" of
  "wander" join the next syllable, a short stem prefers its "e" ("hoped" is "hope" + "d", not "hop"),
  and a plain "-s" comes before "-es" ("plates" is not "plat" + "es"). Of 14,000 such words, 86 % are
  now read exactly like the engine (69 % before).

### Fixed

* **The one-time setup no longer misreads words.** It gives the Microsoft engine its words in groups
  of 120, and the last word of each group stood right before a period: the engine read "ore." as
  "Oregon", "sat." as "Saturday" and "cont." as "continue", and after some words it read the period
  as "point" ("postpone point"). The engine also reads a few neighbours as one word: "no" got the
  sounds of "no one", and "one" was left out. Each group now ends with a word of its own, and a word
  read together with its neighbour, or as several words, is read again on its own; so are the words
  of a group whose render failed, instead of being lost. Two builds now give the same
  letter-to-sound rules, which used to come out a little different every time. **Data built with
  1.3.0 or earlier keeps the old mistakes:** rebuild it once with `py -m voiceforge setup --force`.

## [1.3.0] - 2026-12-20

The voices sing in FL Studio, with a plugin. A new voice engine, the Wave Synth, also live in MS
Agent. Long sounds loop smoothly. The known issues of 1.0.0 are fixed, and four problems found on
the way.

### Added

* **The Wave Synth: VoiceForge's own voice engine**, made of waveforms and noises, like the speech
  chips of the 1980s, old game consoles and synthesizers. A Microsoft voice (Sam, Mary or Mike)
  reads the text and the Wave Synth makes the sound, so lines keep the engine's timing and MS
  Agent's lip-sync works. Nothing of the Microsoft or L&H engines is in its sound.
  * **16 presets**, approved by ear: Classic (the 1980s speech chip, the default), Classic higher,
    Smooth, Chip, Chip soft, Robot, Toy, Whisper, Vocoder, Vocoder octaves, Old timer, Alien,
    Radio, Arcade, Monster and Broken robot.
  * **A toolbox.** The vowels are made by formant filters, chip-style formant oscillators or a
    vocoder, with a choice of buzz wave, hiss, sample rate and bits. The tools are vibrato (with a
    delay), whole notes or glide, arpeggio, shaky voice, creak, growl, tremolo, two LFOs, a
    resonant filter, ring modulator, tin can, chorus, flanger, echo and glitch.
  * **The Wave Synth page** (a new sidebar section, *Synth voices*): presets, a tab per group of
    tools, tooltips on every control, voice files (`.wsv`), WAV and LWV export, and **Speak in MS
    Agent** with lip-sync. There is a new manual page. Every change is heard: a moment after a
    setting changes, the line is made again and played (**Play each change** turns the playing
    off), and **▶ Play** always plays the voice as it is set. Changing a setting of a tool that is
    off switches the tool on; settings that do nothing for the way the vowels are made are greyed
    out.
  * Command line: `voiceforge wavesynth presets|settings|speak|save|line`.
  * **Live in MS Agent.** **Live in MS Agent…** on the page makes the voice a Fantasia X voice
    (**Wave Synth: Robot (Sam)**, for example), so MS Agent characters and other SAPI 4 programs
    speak every line with it once Fantasia X is installed. The reader reads, Fantasia X follows
    its phones, and the Wave Synth speaks them with the reader's timing, so the mouth follows the
    words. Every preset and tool sounds as on the page, sample for sample (the Vocoder within 2
    steps of 32,767, which cannot be heard). MS Agent's speed and pitch for the character move it
    as they move the reader, and so do `\Pit=N\` and `\Rst\` tags, on the page too. **Edit its
    chain** on the Effects page opens such a voice on the Wave Synth page again, and the button
    then updates it, keeping its name and TTSModeID. Command line: `voiceforge fantasiax
    add-wavesynth PRESET|FILE.wsv`. It needs Microsoft Sam, Mary and Mike in their 1999 version
    (`msttssyn.dll` 4.0.4.2512) and Fantasia X 1.3.0 (below). The button, the install plan and
    **Test in MS Agent** say when either is missing.

* **Smoothness: long sounds without the "o-o-o-o"** (Microsoft voices). A sound stretched past what
  one recorded unit can hold used to be played as copies of the unit, and every copy started again
  with the unit's own way in, so a long "o" came out as "o-o-o-o" and a long "ng" got little gaps.
  Singing held long notes the same way and pulsed about five times a second with the default
  vibrato. Now the sound is played once: its beginning and end stay as recorded, and in between
  VoiceForge walks back and forth over the steadiest part of the recording, blending the tone and
  the loudness, so there is no join to hear.
  * **Smoothness** sliders, 0 to 100, in the Speech editor (next to **Long sounds**; saved with the
    line) and on the Sing page. Low numbers keep more of the sound's own movement, high numbers
    hold a shorter, steadier part. The default is 50.
  * **0 is the old loop**, sample for sample, for those who like it as an effect. A line saved by
    1.2.0 or earlier opens at 50.
  * Command line: `voiceforge timeline make|edit|render ... --smoothness N` and
    `voiceforge sing ... --smoothness N`.
  * TruVoice and TTS3000 are not affected: they never looped.

* **The Wave Synth sings.** Its 16 presets are singers on the Sing page, with a path of their own
  (**Wave Synth**): the reader reads the words and the Wave Synth makes every note itself, on pitch
  and on the beat. Command line: `voiceforge sing ... --voice wavesynth:Robot`.

* **VoiceForge Singer, a plugin for FL Studio** (VST3, 64-bit). Put it on a channel, draw notes in
  its piano roll and type the words into it. FL Studio sends the notes, and each note
  sings the next syllable with any VoiceForge voice: Sam, Mary, Mike and your own voices, TruVoice,
  TTS3000 and the Wave Synth. The first time new notes play, each is sung as it comes; the singer
  learns the song, and from the second time on sings every phrase in one piece, as the Sing page
  does. Loops, edits between plays, chords, notes played while FL Studio is stopped and exports all
  work. The lookahead the plugin asks FL Studio for is set by itself for each voice. Without FL
  Studio, `python -m voiceforge.singer sing SONG.mid --lyrics "..."` plays a song through the singer
  into WAV files. See docs/SINGER.md.
  * **The plugin** (`tools/singer/`, C++) plays what VoiceForge's singer sings and never makes
    FL Studio wait while it plays; an export waits for every note. Its window has the voice, the
    lyrics, what happens when the words run out, the lookahead, the singing settings (vibrato,
    glide, transpose, consonant length, smoothness, volume, tuning, default vowel) and the
    singer's status, with a tooltip on every control. Everything is saved in the FL Studio project,
    the learned song too.
  * **Install it** with `tools\singer\install.cmd`, run as administrator: it copies the plugin into
    the VST3 folder and tells it where VoiceForge is. A new manual page, *FL Studio singer*,
    explains installing it, using it, and what to do when it does not sing.
  * **The FL Studio singer page** (under *Perform*) says whether the plugin is installed and is this
    VoiceForge's, shows the install scripts and follows the install, and sings a library tune the
    way the plugin sings it in FL Studio, every time through, so you can hear it without FL Studio.
  * `VoiceForge.exe --manual TOPIC` opens the manual at a page (the plugin's **Manual** button
    uses it).

### Changed

* **Fantasia X 1.3.0** (`FantasiaX.dll`) has the Wave Synth voices. Install it again (**Write
  install scripts…**, then `Install-FantasiaX.ps1` as administrator) to use them. Everything else
  works as in 1.2.0.
* **The sidebar is a little tighter** (a pixel or two between its rows), so with the new page all
  17 pages and the Dark mode button still fit the smallest window.

### Fixed

* **A Wave Synth line shorter than its echo** no longer fails: a line between half and the whole
  echo delay long (with a long delay and a short word) stopped with an error instead of speaking.
* **A greyed-out slider looks greyed out.** Its knob stayed blue, as if it could be moved; now it is
  grey, like its value.
* **TruVoice lip-sync files from the Effects page close the mouth in pauses** (**Export LWV** and
  **Speak in MS Agent**; the voices of Merlin, Genie, Peedy and Robby). The engine's pauses are kept
  as closed-mouth sounds, and the sounds are put on the audio: TruVoice's lip-sync events come about
  0.13 s before the sound.
* **Cancel stops the MS Agent character.** Cancelling **Sing in MS Agent**, **Speak in MS Agent**
  (Effects page and Speech editor) or **Test in MS Agent** stops the character and hides it, in
  about two seconds. A second performance waits until the first has ended, so two never overlap.
  agentspeak 1.1 has a `--stop-event` option for this (exit code 7). An agentspeak.exe built before
  it is left to finish the line; rebuild it with `tools\agentspeak\build.cmd`.
* **TruVoice Adult Male #2 (Peedy's voice) sings in a usable range.** Automatic transpose put tunes
  about an octave and a half too low (the C major scale at C1 to C2), because the voice's base pitch
  of 50 Hz is far below how it sounds. The TruVoice singing range now has a floor of 65 Hz: the scale
  is sung at C2 to C3.
* **The Speech editor and Adapt fit a 1024 x 700 window.** The editor's word controls, down to
  **Reset everything**, and every result tab of Adapt are in view without scrolling:
  * a notebook is as tall as the tab that is shown, not its tallest tab (the editor's Export tab
    made the word tab tall);
  * the editor's **Long sounds** box moved to the top row, next to **Variant**, and **Reset word**
    and **Reset everything** moved up to the **Apply to** row;
  * on a short window the timeline gives up a little height (the waveform lane first), and the line
    under it is one line (hover over it for the details);
  * Adapt's **You**, **Before** and **After** players are the first tab of its results,
    **Before / after**.

  A page now also notices when a part of it grows (another tab, a label that wraps onto more lines)
  and shows its scroll bar; before, the lower part could be cut off until the window was resized.
* **The Fantasia X preview keeps the lip-sync of an emotion style.** With **Fantasia X DLL (exactly
  as live)** and a style that makes the line longer (laughs, sobs), the LWV mouth followed the
  loudness. The phones now move with the laughs and sobs, as on the other two routes.
* **Export LWV and Speak in MS Agent failed for Sam, Mary and Mike with an emotion style** (since
  1.1.0, *KeyError 'end'*). The Microsoft engine gives each word a start only, and moving the words
  with the laughs and sobs expected an end too.
* **Two UAC virtualization checks at the same moment** (two VoiceForge windows, or two test runs)
  could leave an empty `tv` folder in `%LOCALAPPDATA%\VirtualStore\Windows\lhsp`. The check now
  runs one at a time. The desktop program's tests no longer run it: they keep the dictionaries in a
  temporary folder.

## [1.2.0] - 2026-12-06

The Speech editor edits TruVoice and TTS3000 lines too, the Effects page has the effect chain and
the preview on one tab, and the Sing page is one page.

### Added

* **Speech editor: TruVoice and TTS3000 voices.** The Voice box lists them after the Microsoft
  voices. The L&H engines cannot be driven sound by sound, so their lines are edited on the engine's
  own recording: VoiceForge takes the words and sounds from the engine (TruVoice's lip-sync events,
  TTS3000's exact sound lengths) and measures the pitch. Untouched sounds play exactly as the engine
  said them; changed ones are re-timed and re-pitched from the recording (PSOLA). Every edit works,
  including "say it like I said it", WAV and LWV export and **exact sound** on the MS Agent tab (for
  TTS3000 the mouth follows the loudness). Not for these voices: variants, the long-sound loop,
  tagged text and **live voice + tags**; emphasis uses the model. A saved timeline keeps the voice
  and the text, and the engine speaks the line again when it is opened. New module
  `voiceforge.perform.source` (`SourceTimeline`, `speak`); `Timeline.from_json` opens these files
  too, and `VoiceChooser(extra=...)` adds choices to a voice box.

### Changed

* **Effects page: the effect chain and the preview are on one tab**, *1 Effects & preview*, so a change
  is heard without switching tabs. **▶ Preview**, **■ Stop** and **▶ A then B** stay at the bottom of
  the window while you scroll. The Fantasia X voices are now tab 2.
* **Sing page: one page instead of three tabs.** The piano roll, *1 Melody*, *2 Lyrics* and
  *3 Voice & render* are one under the other; **♪ Sing**, **Cancel** and the progress stay at the
  bottom of the window.

### Fixed

* **The GitHub CI fast tests failed since 1.0.0**, on all three Python versions. Twelve tests used the
  stock Microsoft voices (Sam, Mary, Mike) without checking for them: a PC with the Microsoft engine
  installed has them even without the pack, a clean runner has neither. They now skip there, and the
  Effects and Sing page tests, whose renders are mocked, use a stand-in for the voice
  (`tests.stand_in_stock_voices`). `run_tests.py` also writes every failure as a GitHub error
  annotation, which the run's summary page shows without a sign-in (the log needs one).
  The annotations then showed a second cause: the runner's screen is 1024 x 768, and Tk keeps a window
  within the screen, so the layout tests at 150 % text size (a 1500 x 930 window) measured the screen
  instead of the layout. They now lift that limit (`tests.size_window`); Windows then lets the window be
  bigger than the screen.

The known issues of 1.0.0 (below) are still open.

## [1.1.0] - 2026-12-06

New laughing, crying and deranged effects, live in MS Agent through Fantasia X, and two fixes
for how VoiceForge voices sound in MS Agent.

### Added

* **New laughing, crying and deranged effects.** In 1.0.0, Laughing, Hysterical, Crying and
  Deranged were a pitch and loudness wobble on the same speech. They now act it out over the whole
  line, with laughs, sobs, sniffles and breaths made from the voice's own syllables. A new
  **Laughter** effect and a **Style** choice on the other three give 12 styles:
  * Laughter: *between words*, *through words*, *belly laugh*.
  * Hysterical: *losing it*, *giggle fit*, *wheezing*.
  * Crying: *sobbing*, *tearful*, *bawling*.
  * Deranged: *unhinged*, *creepy*, *manic*.

  Each style has a preset, and **Intensity** goes from 0 to 150 %. The line gets longer.
  `fx.apply_ex` returns the position map that moves the word and mouth timings with it; the
  Effects page uses it for LWV export and Speak in MS Agent.
* **Fantasia X 1.2.0 plays the styles live.** A chain with a style holds each line until the
  engine has finished it, then plays it with the laughs and sobs. Bookmarks and mouth positions
  move with the words. Such a line starts 0.1 to 0.5 s later. The C library (fxdsp 1.2.0) has the
  styles and a whole-utterance API (`fx_chain_utterance`, `fx_chain_map_pos` and others); its
  output is within 1 LSB of the Python engine.
* **Syllable kits.** The first time a style is previewed or the Fantasia X install scripts are
  written, VoiceForge records the voice's "hah", "hee", "huh" and other syllables: 40 short renders
  through FantasiaX.dll, about ten seconds, once per voice. It keeps them in
  `<work>\fantasiax\kits`, and the Fantasia X install copies them to its `kits` folder. A mode can
  name its own kit (`kit` in FantasiaX.json). The fast and C previews use the same kit, so they
  sound like Fantasia X.

### Changed

* The presets **Laughing**, **Hysterical**, **Crying** and **Deranged** now play the new styles
  (between words, losing it, sobbing, unhinged).
  * The 1.0.0 sounds are kept as the presets **Laughing (1.0)**, **Hysterical (1.0)**,
    **Crying (1.0)** and **Deranged (1.0)**.
  * The 1.0.0 effects are kept as the **classic** style, so chains saved with 1.0.0 and installed
    Fantasia X voices sound as before.
  * The Fantasia X starter voices with these presets (Mary Laughing, Mike Deranged, Genie
    Hysterical) use the new styles. Their names and TTSModeIDs are unchanged.

### Fixed

* **MS Agent made every VoiceForge voice sound bitcrushed.** Agent plays a sound file with word marks
  through a fixed 16000 Hz player, and Windows converts other rates without a low-pass filter: an
  11025 Hz TruVoice file got mirror images of the voice at about -10 dB between 5.6 and 8 kHz, a
  22050 Hz Microsoft-voice file folded-back highs. LWV files with word marks are now written at
  16000 Hz with a clean band-limited resample (files without words at the nearest of Agent's player
  rates, 11025 / 16000 / 22050 Hz); measured through Agent, the images dropped from -12 dB to -78 dB.
  `lwv.build_lwv(..., out_rate=None)` keeps the input rate; `lwv.agent_rate` names the rule.
  `build_lwv` also no longer scales stereo integer input by 32768.
* **The TruVoice whisper effect lost its vowels.** The engine has almost no breath noise in vowels, so
  "voicing 0 + aspiration" left the vowels about 34 dB under the plain voice and only the consonants
  audible. The whisper effect now patches the character's engine copy so that a whispering mode's
  breath noise follows its voicing track (`TruVoiceDLL.set_whisper`, 41 bytes of the frame builder;
  other modes render bit-identically). The vowels keep their level as noise, and the per-voice
  whisper levels were measured again for 3 dB of headroom (`WHISPER_ASPIRATION`). With the whisper
  effect, Aspiration is now the whisper level; voicing level 0 without the effect gets a hint.

The known issues of 1.0.0 (below) are still open.

## [1.0.0] - 2026-12-06

The first public release. VoiceForge was built in three rounds before it was published; this entry
sums them up.

### Round 1: the toolkit (library, command line, Studio)

* **Pack unpacking**: all 20 installers of the MS Agent Beginner Pack, with a pure-Python CAB/LZX
  decoder (`voiceforge unpack`).
* **Microsoft SAPI 4 voices** (Sam, Mary, Mike, `msttssyn.dll` 4.0.4.2512):
  * OLE compound-file reader and writer; `Inventory`, `PhoneFile`, `TreeImage`, `Senone`,
    `AltUnits`, `VcHeader` and the `.cfg` effect variants, all with byte-exact round trips;
  * decompile a voice into an editable project folder (JSON, CSV, NPZ) and compile it back;
  * a synthesis back end that reproduces the engine's output bit for bit;
  * three speaking paths: `engine` (the original DLL), `hybrid` (engine front end + VoiceForge
    back end, identical output) and `python` (offline front end and prosody model);
  * voice design: pitch, tempo, vocal-tract length, formant warps, bandwidth, tilt, EQ,
    breathiness, roughness, loudness and identity, with 13 presets;
  * effect variants (whisper, FIR/IIR filters, the seven reverbs, monotone) as extra modes;
  * replace any acoustic unit with your own recording; adapt a voice to a few recorded sentences.
* **L&H TTS3000 voice fonts** (18 DLLs, 9 languages): decode and re-encode all 26,711 segments
  bit-exactly, formant, speaker-preset, voice-quality, pitch and volume edits, and patched DLLs that
  the original language engines load (PE section growth, relocations, checksum).
* **Engine bridges**: `tools/sapi4render` (renders any SAPI 4 voice, also unregistered voice files,
  with a read-only registry guard) and `tools/vfharness` (drives L&H voice DLLs directly).
* **Safe installs**: VoiceForge writes administrator PowerShell scripts (and undo scripts); it never
  installs anything itself.
* Command line `voiceforge ...` and **VoiceForge Studio**, an offline local web app.

### Round 2: the desktop program and character voices

* **The desktop program** (`VoiceForge.exe` or `voiceforge gui`): a native Tkinter program with
  Home, Library, Designer, Units, Adapt, Variants & Effects, Identity, Build & Install, Character
  Voices and Manual pages; a tooltip on every control; background jobs with progress and Cancel;
  light and dark themes; a built-in, searchable manual.
* `VoiceForge.exe`: a small native launcher (`tools/launcher`) that finds a suitable Python.
* **Character Voices**: L&H TTS3000 and L&H TruVoice voices for MS Agent characters, with presets,
  sliders, preview, build and MS Agent settings; TruVoice support (`voiceforge.tv`) with the engine's
  measured parameter limits; `tools/lhtext` speaks TTS3000 text through the pack's own runtime.

### Round 3: effects, Fantasia X, performance tools and the release

* **Effects** (`voiceforge.fx`, numpy) and the same effects in C (`tools/fantasiax/fxdsp`), with
  parity tests: pitch shift, vibrato, tremolo, autotune, monotone in a set key, chorus, harmony,
  bitcrush, ring modulation, shout, hysterical laughing, crying, rasp, whisper, echo, reverb, EQ,
  telephone, radio, underwater, boing, deranged and sing; 21 presets in the style of the old
  novelty voices (Laughing, Sheep, Underwater, Spring, Deranged, Alien trio, Ring-mod robot, Bell
  choir, Organ chant, Funeral singer, Victory singer, Cello song, Raspy old man, Whisper, Shouting,
  Crying, Hysterical, Autotune pop, Robot monotone in A, Chipmunk chorus, 8-bit).
* **Fantasia X**: a 32-bit SAPI 4 engine that runs an original voice and applies effects live, so
  MS Agent characters can use them, with word and mouth-shape events passed through. A starter set
  of 20 voices; previews without installing; administrator install scripts.
* **MS Agent lip-sync audio**: reads and writes the LWV format, so any rendered or sung line plays
  through a real Agent character with mouth movement; `tools/agentspeak` drives the installed
  MS Agent server ("Speak in MS Agent").
* **Singing**: melodies from a public-domain tune library, note notation or MIDI files, lyrics
  aligned to notes; exact pitch and timing for the Microsoft voices.
* **Speech editor**: a word-by-word timeline (pitch curves, timing, pauses, emphasis), "say it like
  I said it" prosody transfer from a recording, export to WAV, LWV and SAPI-tagged text.
* **Morph** between two Microsoft voices that share their unit tree (Mary and Mike, and voices made
  from them).
* **Pronunciation dictionaries** for the Microsoft engine, TruVoice and TTS3000.
* **Adapt overhaul**: faster unit encoding (measured 6-10 times faster than round 2 with 8 worker
  processes, 3-5 times of it from the workers alone), a guided recording script, unit-level
  alignment, per-unit quality scores with automatic fallback and a blend control.
* **Extreme values mode**: every slider can go past the recommended range up to the engines' hard
  limits; values known to crash an engine are allowed for previews and WAV export only, and an
  install with them needs a double confirmation.
* **First-run setup** (`voiceforge setup`, or **Build now** on the Home page): the offline front
  end's pronunciation data is no longer shipped; it is built on your computer from your own copy of
  the Microsoft engine (about 55,000
  words, including Windows' English message text and regular inflections for the letter-to-sound
  rules, and titles such as "Ms." read in front of a name).
* **Release**: MIT license, GitHub repository, CI on Windows (Python 3.9, 3.11 and 3.13),
  `tools/make_release.py` (the release zip, and `--check-repo`, which CI runs on the tracked files)
  and a legal audit of the repository content ([docs/LEGAL_AUDIT.md](docs/LEGAL_AUDIT.md)), which
  also lists the few small engine parameter tables in the source.

### Known issues

* LWV files made on the Effects page with a TruVoice voice (**Speak in MS Agent**, **Export LWV**)
  keep the character's mouth open through pauses. The Microsoft voices are not affected.
* Cancelling **Sing in MS Agent** or **Speak in MS Agent** stops VoiceForge's job but not the
  character, which finishes the line; pressing the button again meanwhile queues a second
  performance. Wait until the character has finished.
* When TruVoice Adult Male #2 (Peedy's voice) sings, automatic transpose can put the tune about an
  octave and a half too low. Set **Transpose** by hand.

[Unreleased]: https://github.com/ExtCan/SAPI4-VoiceForge/compare/v1.4.0...HEAD
[1.4.0]: https://github.com/ExtCan/SAPI4-VoiceForge/releases/tag/v1.4.0
[1.3.0]: https://github.com/ExtCan/SAPI4-VoiceForge/releases/tag/v1.3.0
[1.2.0]: https://github.com/ExtCan/SAPI4-VoiceForge/releases/tag/v1.2.0
[1.1.0]: https://github.com/ExtCan/SAPI4-VoiceForge/releases/tag/v1.1.0
[1.0.0]: https://github.com/ExtCan/SAPI4-VoiceForge/releases/tag/v1.0.0
