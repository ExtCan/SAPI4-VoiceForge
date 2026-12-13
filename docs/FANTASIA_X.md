# Fantasia X: live voice effects for MS Agent

Fantasia X is a small add-on text-to-speech engine. It lets any program that speaks through the
old SAPI 4 voices (MS Agent characters such as Merlin, Genie, Peedy and Robby, Double Agent, and
other SAPI 4 programs) use **effect voices**: "Sam with vibrato", "Mary in a chorus", "TruVoice
through a telephone", "Mike singing", and so on.

It does not replace or change the original voices. Each Fantasia X voice runs an original voice
(Sam, Mary, Mike or any Microsoft voice you made with VoiceForge, an L&H TruVoice voice or an L&H
TTS3000 voice) and changes its sound while it plays. The character's mouth keeps moving in time
with the words.

Fantasia X voices show up in voice lists under names like **Sam (Fantasia X: Vibrato)**.

---------------------------------------------------------------------------------------------------

## 1. What you need

* Windows (Fantasia X is a 32-bit engine, like the voices it uses; it works on 64-bit Windows).
* The original voices you want to use, installed (the SAPI 4 runtime, the Microsoft voices,
  TruVoice and/or TTS3000). For trying voices out without installing anything, the Microsoft
  voices from the unpacked Beginner Pack are enough.
* For using the voices in MS Agent: administrator rights once, to install Fantasia X.

## 2. Make Fantasia X voices

A Fantasia X voice is: **a base voice + a list of effects**. You keep them in your Fantasia X
voice list (`FantasiaX.json` in your VoiceForge work folder). The VoiceForge program's
"Effects & Fantasia X" page edits it; the same can be done from Python:

```python
from voiceforge import fantasiax

cfg = fantasiax.load_config()                        # your voice list (the starter set the first time)
cfg.add_mode('sam', preset='Chipmunk chorus')        # a ready-made effect preset
cfg.add_mode('mary', chain=[{'effect': 'vibrato', 'depth': 60, 'rate': 5.5}])
cfg.add_mode('truvoice_m1', chain=[{'effect': 'telephone'}], name='Peter on the phone (Fantasia X)')
fantasiax.save_config(cfg)
```

* Base voices: `sam`, `mary`, `mike`, `truvoice_m1` … `truvoice_m8`, `truvoice_f1`,
  `truvoice_f2`, `lh_eng_m`, `lh_eng_f` and the other L&H languages (`fantasiax.STOCK_BASES`
  lists them). Any other SAPI 4 voice works through its engine CLSID and mode GUID.
* Effects: every effect marked "live" in the effects list (`fantasiax.live_effects()`), with the
  same settings as the Effects page and every ready-made preset. An effect that can only work in
  renders would be refused for Fantasia X voices.
* Each voice gets a **mode GUID** (its TTSModeID). It is derived from the base voice and the name,
  so the same voice made again gets the same GUID, also on another PC.
* Names must be unique; VoiceForge checks everything when you save.

### The starter set

Until you save your own list, VoiceForge starts you with twenty ready-made voices: the most fun
presets on Sam, Mary and Mike, plus effect versions of the TruVoice voices that MS Agent's Genie,
Peedy, Merlin and Robby speak with (their character files name those voices). The same list ships
next to the engine as `tools/fantasiax/FantasiaX.json`, so it is also what you get when you try the
engine directly with `sapi4render --engine-dll` (section 3).

| Voice name | Effects | Agent character with this base voice | TTSModeID |
|---|---|---|---|
| Sam (Fantasia X: Robot monotone in A) | monotone, bitcrush |  | `{6EA2B482-BEC3-5851-A6CB-F6E69BB5E42A}` |
| Sam (Fantasia X: Ring-mod robot) | monotone, ring_mod |  | `{3686ED34-85C4-5770-AB5B-EB2347288A8B}` |
| Sam (Fantasia X: 8-bit) | autotune, bitcrush |  | `{9317DE67-BF4F-58F5-814C-2183448FEF2A}` |
| Sam (Fantasia X: Alien trio) | monotone, harmony, ring_mod |  | `{63ED5A93-8B35-594F-809E-486B139EDB81}` |
| Sam (Fantasia X: Funeral singer) | sing, reverb |  | `{94A764CA-59B0-5BCB-8C12-E563EF43197A}` |
| Mary (Fantasia X: Autotune pop) | autotune, chorus, reverb |  | `{CAF6612E-A8C6-5BC4-AB7E-DD4F0E987437}` |
| Mary (Fantasia X: Chipmunk chorus) | pitch_shift, harmony, chorus |  | `{0BDB775F-0262-524B-B776-D2E230AE4A2D}` |
| Mary (Fantasia X: Whisper) | whisperize |  | `{3E1A62D4-FC11-5CDE-B266-1C38CA339BE4}` |
| Mary (Fantasia X: Underwater) | underwater |  | `{372EAE2F-0A76-54DE-BED1-7FBBD0DCCC30}` |
| Mary (Fantasia X: Laughing) | hysterical |  | `{4B9C5D04-2E48-58CF-A349-9B1168CC35F5}` |
| Mike (Fantasia X: Raspy old man) | pitch_shift, rasp, tremolo, eq |  | `{253303DD-28B6-564A-A713-0F78DA252783}` |
| Mike (Fantasia X: Shouting) | shout |  | `{6FBA10E6-2270-5E94-95A7-06504EDFA657}` |
| Mike (Fantasia X: Deranged) | deranged, tremolo |  | `{4A870550-D295-5FDF-B434-8719DF48B18E}` |
| Mike (Fantasia X: Spring) | boing, echo |  | `{1FF3B79E-B49D-528D-9C80-402A09131F18}` |
| Mike (Fantasia X: Victory singer) | sing, shout, reverb |  | `{657B1782-166A-5B67-8D95-10C1F064E3D9}` |
| TruVoice Male #1 (Fantasia X: Hysterical) | hysterical | Genie | `{266D116D-1374-5316-B967-3B5A46AB4AAD}` |
| TruVoice Male #2 (Fantasia X: Chipmunk chorus) | pitch_shift, harmony, chorus | Peedy | `{3B2C617B-5F52-5333-9DE1-F8670089A20F}` |
| TruVoice Male #3 (Fantasia X: Raspy old man) | pitch_shift, rasp, tremolo, eq | Merlin | `{F32F7395-6CF9-5E21-9990-6C26BD29F3EF}` |
| TruVoice Male #3 (Fantasia X: Organ chant) | sing, harmony, chorus, reverb | Merlin | `{817BACF0-C5C5-5380-9DD6-6843A80E3FA6}` |
| TruVoice Male #7 (Fantasia X: Ring-mod robot) | monotone, ring_mod | Robby | `{55C32518-4835-5700-A450-A0F94EB3CED2}` |

The TTSModeIDs are the same on every PC (they are derived from the base voice and the name).
Remove the ones you do not want before installing (`cfg.remove_mode(name)`), or start empty with
`fantasiax.load_config(starter=False)`. `fantasiax.starter_config()` rebuilds the list and
`py -m voiceforge.fantasiax starter --out FILE` writes it.

### Wave Synth voices

A Fantasia X voice can also be a [Wave Synth](WAVESYNTH.md) voice: Sam, Mary or Mike reads each line,
and the Wave Synth, VoiceForge's own voice engine, speaks it with the reader's timing, so the mouth
follows the words. Every preset and tool works, and the sound is the Wave Synth page's (FantasiaX 1.3.0
or newer). The Wave Synth page's **Live in MS Agent…** adds one; so do:

```python
cfg.add_wavesynth(wavesynth.preset('Robot'), 'Robot')           # 'Wave Synth: Robot (Sam)'
cfg.add_wavesynth(dict(wavesynth.preset('Smooth'), reader='mary'), 'Smooth')
```

and `voiceforge fantasiax add-wavesynth Robot` (or a `.wsv` voice file). The chain of such a voice
holds one `wavesynth` element, nothing else; its base voice is its reader. MS Agent's speed and pitch
for the character and `\Pit=N\` tags move it as they move the reader. It needs the 1999 build of
the Microsoft voices' engine (`msttssyn.dll` 4.0.4.2512); `fantasiax.wavesynth_reader_problem()` says
when another one is installed. With another build, that voice speaks with the reader's own voice.

### Your own Microsoft voices

Point the base at a folder that holds a copy of `msttssyn.dll` and your `.vce` file:

```python
cfg.add_mode({'kind': 'msttssyn', 'dll': r'C:\MyVoices\msttssyn.dll',
              'mode_guid': '{...the GUID of your voice...}'},
             chain=[{'effect': 'chorus'}], name='Bob (Fantasia X: Chorus)')
```

The original engine scans its own folder, so your voice does not even have to be installed.
A TruVoice engine copy made by VoiceForge works the same way (`'kind': 'truvoice'`, `'dll'` and the
copy's own `'clsid'`). A relative `dll` is taken from the folder of the `FantasiaX.json`.

## 3. Listen before you install

```python
pcm, rate = fantasiax.preview(cfg, 'Hello! This is my effect voice.', mode='Mary (Fantasia X: Vibrato)')
```

The preview runs the real Fantasia X engine with the real original voice, exactly as MS Agent
will, but without installing or registering anything. `fantasiax.render(...)` also returns the
word, mouth-shape and bookmark timings. From a command prompt in the VoiceForge folder:

```
py -m voiceforge.fantasiax modes
py -m voiceforge.fantasiax say "Mary (Fantasia X: Chipmunk chorus)" "Hello there!" --out hello.wav
```

## 4. Install Fantasia X for MS Agent and other programs

Installing copies `FantasiaX.dll` and your voice list to
`C:\Program Files (x86)\VoiceForge\FantasiaX` and registers the engine (four registry entries,
listed in `docs/formats/fantasiax.md` section 4.3). **VoiceForge never does this itself**: it
writes a PowerShell script that you look at and run as administrator.

```python
plan = fantasiax.plan_install(cfg)
print(plan.describe())                                # what will happen, and any problems
fantasiax.write_install_script(plan, 'install_fantasiax.ps1')
fantasiax.write_uninstall_script(plan, 'uninstall_fantasiax.ps1')
```

or, in one step, `fantasiax.write_scripts(cfg)`, or from a command prompt:

```
py -m voiceforge.fantasiax install-script
```

which writes `Install-FantasiaX.ps1` and `Uninstall-FantasiaX.ps1` into the `fantasiax` folder of
your VoiceForge work folder (`%LOCALAPPDATA%\VoiceForge\fantasiax` by default) and prints the plan.
Then, in PowerShell started with **Run as administrator**:

```
powershell -NoProfile -ExecutionPolicy Bypass -File "%LOCALAPPDATA%\VoiceForge\fantasiax\Install-FantasiaX.ps1"
```

The script carries the SHA-256 of the `FantasiaX.dll` it was written for: after rebuilding the DLL,
write the script again.

The script stops if Fantasia X's CLSID or engine name is registered for something else, checks
the DLL's SHA-256 before and after copying, and prints the new voices with their TTSModeIDs.

**Voices with their own engine copy (`dll`).** Every program on the computer that speaks with
SAPI 4, including programs run as administrator, will load that DLL. So the install copies a base
DLL that is not in the Windows or Program Files folders into the install folder
(`...\FantasiaX\bases\<code>\`, together with the `.vce`/`.cfg` voices next to a private
`msttssyn.dll`), checks each file's SHA-256 before and after copying, and writes the installed
voice list so that it names the copies. Your own files stay where they are, and changing them later
does not change the installed voice. A DLL already in the Windows or Program Files folders is used
where it is (its SHA-256 is checked). A `'kind': 'clsid'` engine outside those folders is refused,
because VoiceForge cannot know which other files it needs: install that engine first. The plan
lists every copy. After changing a base DLL, write the script again.

**Values that crash the original engine.** If a base engine copy holds settings known to crash
the original engine (for example a TruVoice copy made in extreme mode with a very high F3), the
plan reports an error and no script is written, because a crash inside MS Agent closes the whole
program. Previews and WAV export still work. To install it anyway you must confirm twice:
`fantasiax.plan_install(cfg, confirm_crash=2)` (also `write_scripts(..., confirm_crash=2)`), or
`py -m voiceforge.fantasiax install-script --confirm-crash 2`. `fantasiax.crash_findings(cfg)`
lists what was found. Effect values never crash an engine.

**After the install, restart the programs that use SAPI 4 voices** (close every MS Agent program;
the Agent server closes when the last one does).

To change the voice list later, install again (the script replaces the voice list) or edit
`FantasiaX.json` in the install folder: Fantasia X reads it every time a program starts speech.

## 5. Use a Fantasia X voice in MS Agent

MS Agent uses the voice named by the character's **TTSModeID**.

* **From a program or script** (VBScript, JScript, VB, ...): set `Character.TTSModeID`.
  `fantasiax.agent_snippet(mode)` writes the code, for example:

  ```vbscript
  Set agent = CreateObject("Agent.Control.2")
  agent.Connected = True
  agent.Characters.Load "Merlin", "merlin.acs"
  Set ch = agent.Characters("Merlin")
  ch.TTSModeID = "{E73EE051-8694-510C-BD9C-47B30D003365}"
  ch.Show
  ch.Speak "Hello! I am speaking with Fantasia X."
  ```

* **In a character file**: the Agent Character Editor
  (`C:\Program Files (x86)\Microsoft Agent\Tools\ace.exe`) sets a character's voice; Fantasia X
  voices are in its list once installed. Save a copy of the character rather than changing the
  originals.
* The starter set has effect versions of the characters' own voices: Genie speaks TruVoice
  Male #1, Peedy Male #2, Merlin Male #3 and Robby Male #7, so for example
  `ch.TTSModeID = "{F32F7395-6CF9-5E21-9990-6C26BD29F3EF}"` makes Merlin a raspy old man and
  `"{55C32518-4835-5700-A450-A0F94EB3CED2}"` turns Robby into a ring-modulated robot.
* Characters that do not name a TTSModeID keep their normal voice: Fantasia X voices are never
  the "preferred" voice and have their own style, so Agent's automatic choice by language and
  gender does not pick them.

Pitch and speed settings of the character still work (they go to the original voice), and so do
the speech tags (`\Pit=`, `\Spd=`, `\Vol=`, `\Pau=`, `\Mrk=`) and Agent's Stop.

## 6. Uninstall

Run `uninstall_fantasiax.ps1` as administrator (or write one any time with
`fantasiax.write_uninstall_script(None, 'uninstall_fantasiax.ps1')`, which uses the install record).
It first checks that no program has Fantasia X loaded and stops, without changing anything, if
one does (close the programs that use speech and run it again). Then it deletes `FantasiaX.dll`,
`FantasiaX.json` and the base-engine copies (`bases`), then the registry entries and the install
record, and finally the folders the install made (`...\VoiceForge\FantasiaX`, and
`...\VoiceForge` and `%ProgramData%\VoiceForge\installed` when they are empty). It deletes nothing
outside the install folder, and it only reports what it actually removed. The original voices are
not touched.

## 7. Troubleshooting

| Problem | What to check |
|---|---|
| A Fantasia X voice is missing from the voice list | Its base voice must be installed (a mode whose base cannot be loaded is hidden). Check the voice list with `fantasiax.load_config(path).problems()`. Restart the program. |
| The voice speaks without the effects | `fantasiax.dll_info()['fxdsp']` must be True (the DLL must be built with the effect library `tools/fantasiax/fxdsp`). Write a log (below). |
| "This voice cannot be used" / MS Agent stays silent | `fantasiax.agent_problem(mode)` says whether Fantasia X is installed at all and whether the installed `FantasiaX.json` lists the mode. Run the install script again as administrator; restart all Agent programs. Write a log. |
| A Wave Synth voice speaks with Sam's (Mary's, Mike's) own voice | The installed `FantasiaX.dll` must be 1.3.0 or newer (`fantasiax.dll_info(path)['wavesynth']`; `agent_problem` says so), and `msttssyn.dll` the 1999 build (`fantasiax.wavesynth_reader_problem()`). The log names each line that fell back, and why. |
| Something else | Set the environment variable `FANTASIAX_LOG` to a file path (and `FANTASIAX_TRACE=1` for detail) for the program, then try again: Fantasia X writes what it loaded, skipped and why. |

## 8. Good to know

* Fantasia X adds a small, constant delay inside the effects (needed by pitch effects); it holds
  each mouth-shape and word event back by exactly that much, so the mouth matches the sound.
* Effects that react to words (laughing, sobbing, boing, deranged, sing) follow their own rhythm
  in Fantasia X, because the original engines only announce words while they play them. In
  VoiceForge's renders and WAV/LWV exports they follow the words exactly.
* Extreme effect values are allowed in previews and exports. Values that are known to crash an
  original engine concern the engines' own settings, not Fantasia X effects: they can only come
  with a base engine copy (`dll`), and installing one needs two confirmations (section 4).
* Voices that pick "the nearest octave" (Robot monotone in A, Ring-mod robot, Alien trio and the
  singers) decide it from the first 0.3 s of real voicing of each sentence, because a live effect
  cannot hear the rest of the sentence yet. Short "voiced" blips at the start of words such as
  "Check" or "Shall" are ignored. A sentence that starts high and then falls a long way (TruVoice
  does that) can therefore stay an octave above where the whole sentence would put it; it never
  jumps by octaves in the middle.
* Technical details: `docs/formats/fantasiax.md`.

## 9. Verified

Measured on this project's reference PC with the original engines, without installing anything
(`tools/fantasiax/test/fx_matrix.py` repeats it; `tests/test_fantasiax.py` checks a subset):

* **Every effect and every preset runs live** (FantasiaX 1.1.0). All 23 effects (with audible
  settings), two combined chains and all 21 presets were spoken through `FantasiaX.dll` with Sam,
  Mary, Mike and TruVoice Adult Male #1: 184 renders. 180 are sample-for-sample identical to
  VoiceForge's own offline effect code applied to the plain voice; the other four are one preset
  ("Robot monotone in A") where a value sits exactly on a rounding step at a handful of samples (2
  to 9 samples per sentence; on Sam, Mary and Mike they differ by 1 of 32768, on TruVoice 2 samples
  differ by half a crusher step). The reason: the 32-bit engine uses the 32-bit C runtime, whose
  sine, exponential and power functions differ from the 64-bit ones in the last binary digit for
  about 0.1 to 4 % of their inputs (measured). Inaudible. The tolerance the checks apply: at most
  0.1 % of the samples differ, each by 1 of 32768 or by one crusher step (the longest sentence
  measured reached 0.031 %).
* **The mouth stays in sync.** In all 184 renders every mouth-shape (Visual), word and bookmark
  event arrives at exactly the same audio position as with the plain voice. Measured on the audio
  itself, the sound around each phone start lines up with the plain voice: the median offset per
  render is between -6 and +16 ms (the non-zero ones are effects that smear sound in time
  themselves, such as chorus and reverb). Without Fantasia X's compensation the same measure shows
  the effect delay (10, 46, 71 or 81 ms) in 139 of 144 renders that have one.
* **No effect means no change.** Pass-through voices (no effects, the built-in pass-through and
  delays of 777 and 1563 samples) give byte-identical audio and identical events on all four voices.
* **The starter set** loads from `tools/fantasiax/FantasiaX.json` (20 voices listed), and every
  voice speaks with its effects (identical to the offline effect code except the crusher case
  above, events unchanged): 100 live renders, every starter voice on five sentences, four of them
  starting with "Ch", "Sh", "S" sounds.
* **The nearest octave holds.** "Sam (Fantasia X: Robot monotone in A)" says "Check the settings
  first." on A2 (110 Hz), Sam's own register; version 1.0 locked onto a 434 Hz blip at the "Ch" and
  said the whole sentence two octaves up (428 Hz). Over 672 offline renders (8 nearest-octave
  presets, 12 sentences, Sam, Mary, Mike and the TruVoice voices of Genie, Peedy, Merlin and Robby)
  no voice lands two octaves away any more. Where one lands an octave away from the octave the
  whole sentence would suggest (120 of 672, mostly TruVoice, whose sentences rise and fall a lot),
  the first 0.3 s of the sentence are in that octave (86), the voice sits within 1.5 semitones of
  the half-way point (21), or the nearer note would be below 60 Hz (Peedy's very low voice gets A2,
  110 Hz, not A1, 55 Hz); the rest were measurement errors on chords and on Peedy's creaky voice.
* **MS Agent's way of calling a voice** (speech.dll's voice list, the ANSI attribute interface
  Agent needs, speed and pitch set by Agent, buffer notifications) was replayed with starter voices
  on Sam, Mary and TruVoice Male #3 and #7: speech completes, events are identical to the plain
  voice on the same path and the audio equals the offline effect.
* **Wave Synth voices** (FantasiaX 1.3.0): all 16 presets and the tools, read by Sam, Mary and Mike,
  spoken through `FantasiaX.dll` on MS Agent's way of calling a voice and on one central with
  several lines, are identical to the Wave Synth page's sound for the same line
  (`tests/test_wavesynth_live.py`; the vocoder is within 2 of 32768). Their events are at the
  places the reader's events map to. Lines after a stop in the middle of a line, at 0 to 200 ms,
  are still the Wave Synth's. MS Agent's speed and pitch for the character, and pitch tags in and
  across lines, give the expected pitch (measured: Classic at Agent pitch 70 and 150 speaks at 75 and
  160 Hz, its own pitch being 105 Hz).
* Not tested: the real MS Agent server with an installed Fantasia X, because that needs the
  administrator install, which VoiceForge never performs itself.
