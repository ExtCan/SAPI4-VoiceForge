# VoiceForge roadmap: round 3 (planned 2026-11-30, to build next session)

**Status on 2026-12-06:** round 3 is built, verified and shipped as VoiceForge 1.0.0. Sections A
to D are the plan as written before it was built; some figures there were superseded during the
build (for example the TruVoice crash rule and the adapt speed-up), and `voiceforge/limits.py`,
CHANGELOG.md and the docs hold the measured values. Round 4 is planned in section E.

## A. What you asked for

### A1. "Extreme values" mode
* One switch (View menu, CLI `--extreme`) that widens every slider and field past its recommended
  range to the engine's hard limits. A red EXTREME badge shows in the status bar and on each
  affected control. Saved designs and characters record that they use extreme values.
* Three levels of "too far":
  1. **Outside the recommended range.** The voice still loads and plays, but may clip, buzz or sound
     broken. Extreme mode allows this.
  2. **Non-deterministic in the engine.** Example: MS voice periods of 1024 samples or more. Extreme
     mode allows it, with a warning.
  3. **Known to crash the original engine.** Examples: TruVoice base speed below 50, TruVoice
     frication × formant above 1.72, an MS reverb preset outside 1..7. Previews run in a separate
     process, so a crash only kills that render. *Decision for tomorrow:* allow these for preview and
     WAV export only, and refuse them for install unless confirmed twice (recommended)? A crash
     inside MS Agent takes the whole app down.

### A2. Adapt: "use my recordings as units" is slow and sounds poor
Why it is slow:
* a per-unit closed-loop excitation search in plain Python loops;
* re-rendering the base voice for every pass;
* no parallelism.

Why it sounds poor:
* alignment from DTW over whole sentences;
* units cut from running speech that are not unit-shaped;
* audible joins between your units and the stock ones;
* noisy recordings.

Plan:
* **Speed:** vectorised codebook search (batched numpy), caching of engine renders and LPC
  analyses, multiprocessing across units, re-encoding only what changed. Target: about 10× faster.
* **Guided recording script:** VoiceForge chooses the prompts that cover the units MS Agent text
  uses most. For each prompt it already knows the engine's exact unit list and boundaries from the
  segment dump, so alignment is unit by unit instead of whole-sentence DTW.
* **Better pitch marks** (zero-frequency-filter epoch detection), a light noise gate, and level and
  tilt matching at every join.
* **Per-unit quality score** with "re-record this one". Units that score poorly fall back to the
  converted stock unit automatically. A **blend** slider runs from "converted stock" to "my
  recordings".
* **Stronger whole-voice conversion:** a per-phone-class LSF regression plus an excitation-spectrum
  mapping. The whole voice moves toward you, so there is less "Frankenstein" mixing.

### A3. New effects
**Where an effect can run decides how it can work.** The original engines' own effect slots are
few:
* MS: whisper, FIR, IIR, 7 reverbs and monotone.
* TruVoice: voice parameters only.
* TTS3000: voice parameters only (its built-in effects are not reachable from MS Agent).

Every new effect therefore lands in one or more of three places:

* **[E] Engine-native:** baked into the voice data, so it works live in MS Agent today.
* **[FX] FX engine (new, see B1):** a VoiceForge SAPI 4 wrapper engine that runs the original engine
  and processes its audio live, so it also works in MS Agent.
* **[R] Render:** offline in VoiceForge for WAV/LWV export, where we control every pitch and
  duration exactly. For MS voices this uses the bit-exact back end with our own pitch and duration
  targets.

| Effect | How | Where |
|---|---|---|
| Monotone in a set key (choose the note, e.g. A3) | monotone CFG + base pitch = the note frequency; TruVoice intonation 0 + pitch; TTS3000 intonation remap 0 | E (all three engines) |
| Shouting | pitch up, brighter tilt, pressed voice (lower open quotient on TruVoice), more F1, louder, compression | E (approximate), FX (with saturation and compression) |
| Vibrato (depth and rate controls) | periodic pitch modulation | FX, R. Possibly E on TTS3000, which has a "flutter" generator to investigate |
| Autotune (key and scale, retune speed, hard "robot" setting) | pitch detection + PSOLA snapping to the scale | FX, R |
| Singing (melody + lyrics; different from autotune) | notes from a melody editor or MIDI file, syllables aligned to notes, exact durations and pitch per note | R (exact for MS voices), FX (later) |
| Bit-crushed (bits and sample-rate controls) | quantise + downsample | FX, R |
| Chorus (voices, depth, rate) | modulated delay lines | FX, R. A static "doubler" comb is possible as an MS FIR (E) |
| Hysterical (laughing while talking) | bursts of rapid pitch and amplitude tremolo, rising pitch, breathy "ha" inserts | R, FX. E-only gives a tremulous approximation |
| Crying (sobbing) | slower irregular tremolo, falling pitch, breathiness, sob/sniff inserts | R, FX |
| Old-Mac-style novelty voices | see below | mostly R and FX; a few E |

Old Macintosh speech-style imitations. These use generic names rather than Apple's voice names;
the melodies are public-domain classical pieces, and lyrics are supplied by you:
* "Laughing" (Hysterical style);
* "Sheep" (bleating vibrato);
* "Underwater" (bubbly gurgle);
* "Spring" (boinging pitch);
* "Deranged" (wild random pitch);
* "Alien trio" (three detuned voices);
* "Ring-mod robot" (Zarvox style);
* "Bell choir";
* "Organ chant" (Dies Irae);
* "Funeral singer" (Chopin's march);
* "Victory singer" (Pomp and Circumstance style);
* "Cello song" (Hall of the Mountain King);
* "Whisper" (exists);
* "Raspy old man" (an Albert-like voice, E via roughness and breathiness).

## B. More ideas worth adding (my suggestions, roughly in order of value)

1. **VoiceForge FX engine (SAPI 4 wrapper).** A small 32-bit COM engine (C++; we already
   reconstructed the SAPI 4 interfaces and wrote a working audio sink). It lists modes such as
   "Sam + Vibrato" or "Mary Child + Chorus", runs the original engine underneath, processes the
   audio, and forwards word and lip-sync events. This is the only way to get autotune, vibrato,
   chorus, bit-crush and so on **live in MS Agent**, for all three engines. It needs one admin
   install.
2. **Morph between two voices.** Mary and Mike share identical trees, so unit #k is the same sound
   in both. A slider can blend 0-100 % between them frame by frame (and between any two voices that
   share Mary/Mike's tree, such as your designs). Sam has his own tree, so his morphs would go
   through the adapt-style conversion.
3. **Prosody transfer ("say it like I said it").** Record a line. VoiceForge takes your timing and
   intonation and makes Sam, Mary or Mike say it with exactly that melody and rhythm, using the
   bit-exact back end. Also the basis for natural-sounding singing and acting.
4. **Speech editor.** A visual per-word and per-phone timeline: drag pitch curves, stretch phones,
   insert pauses and emphasis. It exports the WAV and also the closest SAPI-tagged text (`\Pit=`
   `\Spd=` `\Emp\` `\Pau=`) for live use in Agent apps.
5. **MS Agent lip-sync audio export (LWV).** MS Agent can play a WAV with a character's speech and
   animate the mouth from embedded phoneme timing (the .lwv format; needs format research). That
   lets any [R] effect, singing included, be used by a real Agent character with correct mouth
   movement.
6. **Custom pronunciations.** The MS engine has a user lexicon ("MSTTSUSERLEXVER100"; the voice
   installers ship `delttsul.exe` to delete it) and TruVoice has `english.dic` plus a Pronunciation
   Manager. An editor would add names and words with exact pronunciations; needs format research.
7. **Use the old voices in modern programs (SAPI 5 bridge).** An optional SAPI 5 engine that hosts
   Sam, Mary, Mike, TruVoice and TTS3000, so 32-bit SAPI 5 programs (Balabolka, screen readers,
   games) can use them and your custom voices on Windows 11. Admin install.
8. **"Test in MS Agent" button.** After installing a voice, make a character (Merlin, Genie...)
   speak a line with it through the installed MS Agent or Double Agent. Both are on this PC.
9. **Voice packages for sharing.** One file (.vfpack) holding the voice, its variants, a readme and
   the install and uninstall scripts. "Import package" in the app; optional double-click file
   associations (per-user, no admin).
10. **More engines and voices:**
    * Brazilian Portuguese TTS3000 is installed on this PC (`PTBvm160` / `PTBvf160`) and can be
      supported.
    * The MS voice installer names other voices of the same engine family (freddy, brutus, malew,
      femalew, female8). They would load as-is if you find them.
    * TruVoice with more than 10 speakers in one DLL (needs a code patch; 16 is the hard ceiling).
11. **Fully exact offline mode.** Decompile the MS engine's front end (text normalisation, lexicon,
    intonation), so the "python" path matches the real engine sample for sample on any OS. Today it
    is close but not exact.
12. **Standalone VoiceForge.exe that needs no Python.** Needs PyInstaller (a download, so it needs
    your OK). Plus a proper installer with Start-menu shortcuts.
13. **Quality-of-life:**
    * undo/redo history;
    * autosave and recent projects;
    * a "surprise me" random voice generator;
    * a vowel chart (F1/F2 plot) and pitch histogram for each voice;
    * keyboard shortcuts;
    * a batch "text file to WAVs" exporter.

## D. Decided 2026-11-30, at night (the build starts next session)

**Round 3 scope:**
1. Everything in section A:
   * extreme mode;
   * adapt speed and quality;
   * all the new effects, the Mac-style ones included.
2. **"Fantasia X"**, the FX engine (B1). Its job is live effects in MS Agent, so the name appears in
   the SAPI 4 mode names, e.g. "Sam (Fantasia X: Vibrato)".
3. **Extreme mode** as recommended:
   * values known to crash the engine are allowed for previews and WAV export only;
   * they are refused for installs unless confirmed twice.
4. Ideas 1 to 5 as listed in chat:
   1. the Mary↔Mike morph (B2);
   2. "say it like I said it" (B3);
   3. the speech editor (B4);
   4. MS Agent lip-sync audio export, LWV (B5);
   5. the custom pronunciation dictionary (B6).
5. B7-B13 come after you have played with round 3.

**GitHub repository release.** Also prepare VoiceForge for a public GitHub release:
* `git init` and a clean history;
* `.gitignore`, LICENSE, README with screenshots, CONTRIBUTING and CHANGELOG;
* a release zip containing `VoiceForge.exe`;
* optional GitHub Actions CI running the fast tests on Windows.

**Legal care for the release:** the repo must **not** contain Microsoft's or L&H's files. That
excludes:
* the installers;
* extracted DLLs and voices (`Decompiled/extracted`, `streams`);
* copies of engine DLLs;
* reference renders and demo WAVs of the original voices.

VoiceForge reads all of these from the user's own copy at run time. Also review before publishing:
* the test fixtures derived from engine output (`tests/data/ms_cart`);
* the engine-derived lexicon and prosody data;
* the hunspell-stems note.

*Ask the user:*
* which license (MIT is the common choice);
* their GitHub user and repo name. Publishing and pushing are the user's step, or need their
  explicit go-ahead.

**MS Agent on this PC (for LWV and "Test in MS Agent"):**
* the server and its DLLs are in `C:\Windows\msagent` (AgentSvr.exe, AgentCtl.dll, AgentDPv.dll,
  AgentAnm.dll, ...);
* about 25 characters are in `C:\Windows\msagent\chars` (Merlin, Genie, Peedy, Robby, Clippy,
  Bonzi, Rover, ...);
* the Agent Character Editor is at `C:\Program Files (x86)\Microsoft Agent\Tools\ace.exe`;
* Double Agent is at `C:\Program Files\Double Agent`.

## C. Decisions (asked 2026-11-30; answered in section D)
1. Effects that must work live in MS Agent need the FX engine (B1), which takes one admin install.
   Build it (recommended), or keep those effects to VoiceForge renders and exports only?
2. Extreme mode and values known to crash the engine: preview/export only (recommended), or
   allowed everywhere behind a double confirm?
3. Which of B2-B13 to include in round 3.

## E. Round 4 (requested 2026-12-02, after hands-on testing of 1.0.0)

**Rule for this round:** an effect is done only when it sounds right. Short WAV candidates go to
the user, who judges them by ear before the rest is built. Measurements alone are not enough.

1. **Speech Editor: add TruVoice.** The editor lists only the Microsoft voices.
   **Done 2026-12-06:** the Voice box lists the TruVoice and the TTS3000 voices after the Microsoft
   ones. Their lines are edited on the engine's own recording (`voiceforge/perform/source.py`,
   `SourceTimeline`): untouched sounds are copied exactly, changed ones are re-timed and re-pitched
   with PSOLA. Released in 1.2.0.
2. **Effects page:** the effect chain and the preview on one tab.
   **Done 2026-12-06:** tab 1 *Effects & preview* holds both, with the preview buttons in the page's
   action bar. The user also asked for the Sing page's three tabs on one page: done the same day.
   Released in 1.2.0.
3. **Redo Hysterical, Laughter, Crying and Deranged.** Today they sound like a tremolo on the same
   speech. Rebuild them from real laughing and sobbing sounds, breaths, rhythm and intonation.
   **Done 2026-12-06:** 12 styles (three per effect, plus *classic* = the 1.0.0 sound), each
   approved by ear. They are in Python (`voiceforge/fx/emotion/`), in C (fxdsp 1.2.0) and live in
   Fantasia X 1.2.0, with laughs and sobs made from each voice's own syllables (kits). Released in
   1.1.0.
4. **MS Agent characters sound bitcrushed.** The cause is unknown. Reproduce it first, then check:
   * the LWV path;
   * sample-rate and bit-depth conversion;
   * whether plain text-to-speech through Agent does it too.
   **Done, released in 1.1.0** (CHANGELOG.md, Fixed: LWV files are written at 16000 Hz).
5. **Character Voices: the whisper effect is broken.** Reproduce it first. The likely place is the
   TruVoice `EFFECTS` whisper in `voiceforge/tv/backend.py`, which is not confirmed; check
   TTS3000 too.
   **Done, released in 1.1.0** (CHANGELOG.md, Fixed: the whisper patch of the engine copy).
6. **A VST plugin for FL Studio**, so the voices can sing songs with instrumentals.
   **Scope (the user's choice, 13 December):** an instrument on a piano-roll track. FL Studio
   sends the notes, the lyrics are typed into the plugin, and each syllable takes the next note.
   It sings with every engine: Sam, Mary, Mike and the user's own voices, TruVoice, TTS3000 and
   the new engine (7). FL Studio is 64-bit and the original engines are 32-bit, so TruVoice and
   TTS3000 need a helper process.
   * **The singer: built 20 December, not released yet** (`voiceforge/singer/`, docs/SINGER.md,
     tests/test_singer.py). It runs as `python -m voiceforge.singer serve`, which the plugin
     starts. It sings each note the first time FL Studio plays it, learns the song, and from the
     second time sings whole phrases rendered in a second process. It handles loops, edits
     between plays, chords, notes played while stopped and exports. The lookahead is automatic,
     measured on the voice and the words: 0.75 to 1.5 s on the user's computer.
     Without FL Studio, `python -m voiceforge.singer sing` plays a song through it into WAVs.
   * **The plugin: built 20 December, not released yet** (`tools/singer/`, C++, VST3, 64-bit,
     with Steinberg's VST3 SDK 3.8.1, MIT, downloaded with the user's go-ahead). It passes
     Steinberg's validator; `tests/test_singer_plugin.py` plays songs through it with a small test
     host and compares them with the Python model sample for sample. It has an install script
     (`install.cmd`, run by the user as administrator) and a manual page (*FL Studio singer*).
     The **FL Studio singer** page in the program shows whether it is installed, opens the install
     script for the user and follows the install, and sings a library tune the way the plugin does.
     Still to do: the user's ears, on the samples and in FL Studio.
7. **A new VoiceForge engine** that makes voices by synthesizing waveforms and noises.
   **Scope (13 December):** a toolbox with presets (among them a classic 1980s formant voice and
   chip-style voices) that also speaks live in MS Agent, as a SAPI 4 engine of its own with an
   install script the user runs.
   * **Approved by ear (13 December), in three rounds of samples:**
     * the nine first presets; Classic is the default;
     * the tools. The user asked for "things that a voice would have and also a computerized sound
       system would have";
     * the shaky voice and creak, redone after the second round, at 50 % by default.
   * **Built in, not released yet** (CHANGELOG.md, [Unreleased], Added):
     * the package `voiceforge/wavesynth/` (docs/WAVESYNTH.md), with 16 presets and 15 tools;
     * the Wave Synth page in the program, with a manual page;
     * `voiceforge wavesynth` on the command line;
     * LWV export and Speak in MS Agent with lip-sync.

     The package gives exactly the approved prototype's samples (all presets, 25 tool settings).
   * **Live in MS Agent: built 13 December, not released yet.** The Wave Synth is ported to C
     (`tools/fantasiax/fxdsp/ws_*.c`) and runs inside Fantasia X 1.3.0 as Wave Synth voices. The
     reader (Sam, Mary or Mike) reads; Fantasia X copies its phones (`tools/fantasiax/wshook.cpp`,
     in memory) and the Wave Synth speaks them with the reader's timing, so lip-sync works. Every
     preset sounds as on the page, sample for sample; the vocoder is within 2 of 32768. MS Agent's
     speed and pitch and `\Pit\` tags work. **Live in MS Agent…** on the page, or `voiceforge
     fantasiax add-wavesynth`, adds a voice. The install script is the user's to run, as for every
     Fantasia X voice.
8. **Smoother phoneme loops**, as an option such as a smoothness slider, not a fixed change.
   **Done, not released yet** (CHANGELOG.md, [Unreleased], Added). The user listened to the
   prototype's samples on 13 December: "you can hardly hear the loop"; 25 and 50 both sounded
   excellent; make it adjustable; Sing gets a slider too; nothing sounded wrong. Built in as
   `voiceforge/ms/smoothloop.py`: a **Smoothness** slider (0 to 100, default 50) in the Speech
   Editor, saved with the line, and in Sing; 0 is the old loop, sample for sample.
   * **Where looping happens:**
     * the Speech Editor's "Long sounds: loop" (`voiceforge/perform/timeline.py`,
       `long_phones='loop'`);
     * probably also long sung notes (`voiceforge/sing/render.py`).
   * **Untested idea:**
     * loop only the steady middle of the vowel;
     * join the loop where the waveform lines up;
     * crossfade in step with the pitch;
     * vary each repeat slightly.

     Keep the harsh loop available as an effect.

9. **Known issues of 1.0.0** (from the release review; CHANGELOG.md lists them):
   * TruVoice LWVs from the Effects page keep the mouth open through pauses: the dry timeline
     drops the engine's silence mouth events (keep them as `_` phones; TruVoice's mouth events also
     lead the audio by about 130 ms). Add a test with a `\Pau=1000\` pause.
   * Cancelling Sing/Speak in MS Agent does not stop the character (`msagent.speak` has no cancel);
     never let two Agent performances overlap.
   * Auto-transpose for TruVoice Adult Male #2 sings about 1.5 octaves too low (its base pitch of
     50 Hz is far below its measured speaking pitch of about 76 Hz); put a floor of about 65 Hz under
     the TruVoice singing range.
   * At 1024 x 700 the lower word controls of the Speech editor and Adapt's results still need
     scrolling (the main buttons stay in view; Sing has a fixed action bar).
   * Also (RECOVERED_PLANS.md, not listed here before): two UAC virtualization probes at the same
     moment can leave an empty `tv` folder in `%LOCALAPPDATA%\VirtualStore\Windows\lhsp`; the GUI
     tests should not run the probe against the real VirtualStore.

   **Done, not released yet** (CHANGELOG.md, [Unreleased]), all five, with tests. Found and fixed on
   the way: the Fantasia X preview route gave an emotion style's longer line the loudness mouth; LWV
   export and Speak in MS Agent failed for the Microsoft voices with a style (*KeyError 'end'*, since
   1.1.0); a page's scroll frame missed content that grew after it was laid out.

**Suggested order:** bugs 4 and 5 first; then 1, 2 and 8; then 3, with listening tests. Plan the
scope of 6 and 7 with the user before building them (done on 13 December; see 6 and 7). Fold the
known issues (9) in where they touch the same pages.
