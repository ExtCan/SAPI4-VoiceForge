# L&H TruVoice American English (`tv_enua.dll` 6.0.0.10)

TruVoice is the engine behind the MS Agent characters Genie, Merlin, Peedy and Robby ("Adult Male #1"
.. "#8", "Adult Female #1" .. "#2"). It is **not** in the Beginner Pack; it is installed by the
`tv_enua.exe` download as `%WINDIR%\lhsp\tv\tv_enua.dll` (+ `tvenuax.dll`, an ActiveX wrapper that the
engine does not need). This page describes what VoiceForge reads and patches. The reverse-engineering
notes with every address and the raw measurements are in `Decompiled/notes/truvoice.md`.

Code: `voiceforge/tv/` (`engine.py` reads/patches the DLL, `render.py` speaks with the original engine,
`install.py` makes install scripts, `backend.py` is the `'truvoice'` character backend).

Status legend: **[C]** confirmed by patching a copy and rendering it with the original engine;
**[D]** read from the disassembly; **[H]** hypothesis.

## 1. What kind of synthesizer it is

* **Rule-based formant synthesis (Klatt-style cascade/parallel)** [D, C]. There is no recorded speech in
  the DLL. A front end (text normalisation, a compressed pronunciation dictionary, letter-to-sound
  rules) produces phonemes and prosody. A parameter generator then writes **22 parameter tracks**, one
  byte each per frame (voicing and aspiration amplitudes, F0, F1-F4, B1-B3, frication amplitudes,
  flags...). A frame builder turns each frame into resonator coefficients, and a fixed-point
  synthesizer (second-order resonators `y = A*x + B*y1 + C*y2` in Q15, LFSR noise, table-driven
  glottal pulse) renders them.
* Output: 11025 Hz 16-bit mono. Each mode has a "Phone Optimized" twin that renders at 8000 Hz with
  its own coefficient tables [C].
* The large `.data` section holds the dictionary and the rule tables, not voice recordings, so a
  "voice" is just a set of numbers (§3).

## 2. Modes

| slot | mode name (szModeName) | speaker | gender | mode GUID |
|---|---|---|---|---|
| 0 | Adult Male #1, American English (TruVoice) | Peter | M | {CA141FD0-AC7F-11D1-97A3-006008273000} |
| 1 | Adult Male #2, ... | Sidney | M | ...273001 |
| 2 | Adult Male #3 | Eddie | M | ...273002 |
| 3 | Adult Male #4 | Douglas | M | ...273003 |
| 4 | Adult Male #5 | Biff | M | ...273004 |
| 5 | Adult Male #6 | Amos | M | ...273005 |
| 6 | Adult Male #7 | Melvin | M | ...273006 |
| 7 | Adult Male #8 | Alex | M | ...273007 |
| 8 | Adult Female #1 | Wanda | F | ...273008 |
| 9 | Adult Female #2 | Julia | F | ...273009 |

* Engine CLSID `{CA141FD0-AC7F-11D1-97A3-0060082730FF}`. **A mode GUID is the engine CLSID with the
  last byte replaced by the mode index** [D, C]. `ITTSEnum::Select` compares the first 15 bytes of
  the requested GUID with the CLSID and uses the last byte as the index (it must be below the mode
  count).
* The mode list is built in code: count 10 (an immediate), `index % 10` = speaker,
  `index / 10` = "Phone Optimized". The mode-info array has 20 slots, so setting the count to 20
  lists the ten 8 kHz twins `...27300A`..`...273013` as "<name> (Phone Optimized)" [C].
* Any count from 1 to 20 works [C]: the engine lists modes `0..count-1`, and `Select` refuses a mode
  index at or above the count. **Count 1 is a one-mode engine** that lists only slot 0: `sapi4render
  list` shows one mode, its render is bit-identical to slot 0 of the same copy with count 10, and a
  request for slot 3 is refused. The phone twin of slot 0 (index 10) needs count 11, so slots 0-9 are
  listed before it. The other slots stay in the file, unused. `\Vce=Gender=Male\` / `Female\` in a
  one-mode engine renders without error [C]; which internal speaker it switches to was not examined.
* Mode names are `sprintf("%s (TruVoice)")` of an ASCII base name. The speaker names are UTF-16
  strings. Both are referenced by `push`/`mov edi` immediates, one pair per slot. Gender: slots greater
  than 7 report female (one `cmp eax, 7`).

## 3. Speaker definitions (the voice parameters)

Each slot (speaker) has **a 15-value int32 row** at VA `0x100cc368 + 60*slot` and an entry in **seven
per-speaker int32[10] tables**. Everything was measured by patching one value in a copy and rendering
it with the original engine (`tests/test_tv_render.py` repeats the measurements).

| key | where | range (enforced) | effect (measured on Adult Male #1 unless noted) |
|---|---|---|---|
| `base_pitch` | table 0x100cc618 | 50..400 Hz | default pitch (the SAPI pitch attribute). 85 → 150 moved the median F0 of a sentence from 109 to 171 Hz [C] |
| `base_speed` | table 0x100cc668 | 50..250 wpm | default rate: 50 → 16.1 s, 75 → 12.0 s, 150 → 6.7 s, 250 → 3.4 s for one test text [C]. **40 crashes the engine.** |
| `intonation` | table 0x100cc6e0 | 0..65535 (32766 = normal) | accent / contour range: median F0 85 / 100 / 116 / 135 / 150 Hz at 0 / 16000 / 32766 / 49000 / 65535 [C] |
| `f1_scale` | row[0] | -40..60 % | scales the coded F1 (F1 = 4 Hz x code): +30 % gave +31 % F1 [C] |
| `b1_scale` | row[1] | -50..150 % | F1 bandwidth: +100 % gave B1 106 → 206 Hz [C] |
| `f2_scale` | row[2] | -40..60 % | coded F2 (F2 = 504 Hz + 8 Hz x code): +30 % moved F2 by about 30 % of (F2 - 504) [C] |
| `b2_scale` | row[3] | -50..150 % | B2 112 → 232 Hz at +100 % [C] |
| `f3_scale` | row[4] | -40..45 % | F3 (16 Hz x code): +20 % gave +20 % [C]. F4 is kept at least F3 + 320 Hz |
| `b3_scale` | row[5] | -50..150 % | B3 185 → 354 Hz at +100 % [C] |
| `f4_scale` | row[6] | -40..45 % | F4: +15 % gave +16.5 % (kept below Nyquist by the engine) [C] |
| `b4_hz` | row[7] | 40..1400 Hz | fixed F4 bandwidth (Male #1 300, Female #1 600) [D, change C] |
| `f5_hz` | row[8] | 2500..6000 Hz | fixed F5 = max(value, F4 + 400 Hz). Above Nyquist (5512 Hz) the resonator is bypassed; Female #1, Male #2 and #7 use 5970-6000 [D]. 3970 → 4800 moved F5 to 4805 Hz [C]. **Just below Nyquist a narrow F5 boosts the output**: with B5 200 on Male #1/#2 the peak rose from -9 to -1 dBFS at 4900 Hz, and 5100-5500 Hz clipped by thousands of samples; 5520 (bypassed) was normal; Female #1 (B5 400) was unaffected [C] |
| `b5_hz` | row[9] | 40..1400 Hz | fixed F5 bandwidth [D, change C] |
| `jitter` | row[10] | 0..15 | random period-to-period F0 perturbation: local jitter 3.7 / 4.9 / 9.8 / 55 % at 0 / 4 / 8 / 15 [C] |
| `shimmer` | row[11] | 0..15 | random amplitude perturbation: local shimmer 5 / 11 / 21 / 26 % at 0 / 4 / 8 / 15 [C] |
| `aspiration` | row[12] | 0..70 | added to the aspiration-noise track (steep level table; the sum is capped at 107, 0x100372c2) [D]. Up to about 40 it adds breath to /h/, onsets and transitions (+5 dB on a sentence at 40); steady vowels change little until 45. At 50 the vowel is 17 dB louder, all noise, and clips [C]. With the whisper patch (§6) a negative value marks a whispering mode and holds its whisper level [D, C] |
| `pulse_shape` | row[13] | 0..31 | glottal pulse shape (table 0x100a2c08): level / spectral tilt 56 dB / -24.6 dB at 1, 65 / -19.0 at 17 (Male #1), 72 / -19.2 at 22, 67 / -6.1 at 31 (buzzy). Low = soft and dark, high = pressed and bright [C] |
| `open_quotient` | row[14] | 1..16 | glottal open phase (gain table 0x100ccd98): H1-H2 = -6.6 / -0.5 / 1.1 / 4.0 / 7.1 dB at 2 / 6 / 8 / 10 / 16 (lax, breathy). 0 and 17+ silence the voicing [C] |
| `voice_gain` | table 0x100cc6b8 | 0..32767 | level of the voiced source: 0 removes voicing (vowels 29 dB quieter); 30000 is +4 dB [C]. Voicing 0 plus aspiration is **not** a whisper: the vowels stay about 22 dB under the consonants at any aspiration (§6, whisper patch) [C] |
| `tilt` | table 0x100cc5c0 | -100..100 % | output filter `y = (x - tilt/100 * x[n-1]) * gain` [D]: -100 / +100 differ by more than 10 dB above 3 kHz [C] |
| `fric_scale` | table 0x101287c8 | -12000..12000 | scales the frication (consonant noise) resonance targets by (1 + v/32768). **Skipped by the engine for slot 0** [D, C]. ±6000 gave +3.7 / -6.3 dB above 3 kHz on Male #2 [C] |
| `fric_fmax` | table 0x100cc690 | 1000..5000 Hz | ceiling of the highest frication resonance (4090 for all stock voices); 2500 made consonants duller: 3-5.5 kHz band -3.8 dB on Male #2 [C]. **Largely ignored in slot 0**: -0.4 dB there [D, C] |

Stock rows (row fields 0..14):

```
Peter    0   0   0   0   0   0   0 300 3970 200 0 0  0 17  8
Sidney  20   9   7  10  -4  -4   0 400 5970 200 1 2 15 17 10
Eddie   24  12  25  13  15  14   7 290 4100 280 1 1  7 10  9
Douglas -18 -19 -25 -25 -22 -22 -18 280 3500 230 1 1  5 11 10
Biff   -30 -30 -24 -25 -29 -29 -25 300 3770 200 1 1  5 16 10
Amos    -8  -8  -8  -7  -7  -8  -5 300 3800 200 5 3  6 10  9
Melvin  24 -14  12   0  10   0   0 437 5970 200 2 2  0  4  8
Alex    -8   8  -9  10  -8  12   0 300 3970 200 2 2 12  5 11
Wanda   32  37  36  37  25  38   8 600 6000 400 1 1 15  4 15
Julia   19  19  27  14  21  18   8 586 4900 500 1 2 13  1 14
```

Tables: pitch 85 50 125 73 129 89 117 203 208 152; speed 150 (Amos 120); intonation 32766;
voice gain 17368 (Douglas 30000, Amos and Melvin 24000, Julia 20000); tilt 0 2 -80 -22 11 -42 26 -85 -85 -36;
fric_scale 0; fric_fmax 4090.

Per-speaker values with no audible effect in our renders, so not exposed: `0x100cc640` (13; Amos 9,
copied into the voice state but never used audibly); `0x100cc5e8` / `0x100cc5f8` (byte defaults of the
two source tracks, always overridden by `pulse_shape` / `open_quotient`); `0x100cc608` and `0x101287f0`
(byte flags OR-ed into tracks 20/21; changing them changed nothing).

**Crash limits found** [C] (kept in `voiceforge/limits.py`; `voiceforge limits truvoice` lists them
with the evidence):

* `base_speed` of 45 words/min or less crashes on every text. Above 250 the engine computes broken
  segment durations, and words ending in b/d/g + s ("needs", "jobs") then crash it at most speeds, so
  251 and more count as crashing too.
* `f1_scale` from +653 %: the F1 code then indexes the frication amplitude table (0x100cf2e8) past the
  next table (the first crash measured was at +668 %).
* **The F3-F2 gap** (rule `truvoice.f3_gap`): for every frame with consonant noise the engine indexes
  a 118-entry table (0x100cf4d0) with the distance between the F3 and F2 codes, and nothing bounds it.
  A raised F3, a lowered F2 and brighter consonant noise (`fric_scale`) all widen that distance. With
  the stock F2, F3 alone first crashes at +55 to +60 % depending on the slot, and from +77 % on every
  text; F2 at -150 % crashes Adult Male #3 and both female voices, -300 % every voice. This rule
  replaces the earlier estimate `(1 + fric_scale/32768) * (1 + max(f3_scale, f4_scale)/100) > 1.72`,
  which missed crashes such as F3 +22 % with `fric_scale` 6000. F4 feeds only clamped lookups and
  never crashes.

Every other parameter was rendered at both ends of its range, alone and all together, on slots 0, 1,
8 and the 8 kHz twin, without a crash. `TruVoiceDLL.validate()` applies these limits through
`voiceforge.limits`; in extreme mode crash-tier values are allowed for previews, and installing them
needs a double confirmation.

**Slot 0 is special** (Adult Male #1, and the character slot of a one-mode engine):

* The frication code compares the speaker index with 0 (`cmp eax, ebx; je 0x10059541` at 0x10059482,
  `ebx` = 0 since 0x1005924f). For slot 0 it jumps over 0x1005948a..0x1005953b, which holds the four
  `fric_scale` reads **and** the first `fric_fmax` ceiling (0x10059530). Only the conditional second
  ceiling at 0x1005f71e remains. So `fric_scale` has no effect in slot 0 and `fric_fmax` very little
  (-0.4 dB instead of -3.8 dB in the measurement above) [D, C].
* **Slot 0's `aspiration` leaks into every voice** [C]: patching only slot 0's aspiration (15 or 40)
  changes the first 0.13-0.2 s of each utterance of slots 1, 3 and 8, and nothing after that (every
  other slot-0 field left the other slots bit-identical). The leading frames apparently carry speaker
  number 0 (frame builder 0x10037181: speaker = `(p21 >> 4) & 15`) [H for the mechanism]. Consequences:
  `copy_mode` into slots 1..9 is bit-identical to the source, but into slot 0 it is not (consonant
  noise, breath at the start); and replacing slot 0's aspiration in the installed engine gives all
  TruVoice voices a slightly different breath at the start of each utterance (`plan_replace` warns).

**Levels and clicks** [C]. The engine has no output limiter, and three things can drive it into
clipping (measured on five calibration sentences, `voiceforge.tv.backend.CALIBRATION_TEXTS`):

* aspiration: near the top the noise rises about 1 dB per step, and a few steps more clip. Where that
  happens depends on the voice: with voicing off, Male #1 clips from 31, Male #3 from 27,
  Male #2 and #4 only at 36. VoiceForge's breathiness and hoarse use per-voice limits
  (`BREATH_ASPIRATION_MAX` in `voiceforge/tv/backend.py`), and its whisper per-voice whisper levels for the
  patched engine (`WHISPER_ASPIRATION`, §6), with about 3 dB headroom;
* jitter together with a lax glottis produces clicks (single full-scale samples). The boundary is
  irregular: on Male #3 jitter 8 clicks at open quotient 12, jitter 7 at 13 and jitter 6 at 14; on
  Female #2 jitter 8 at 13 and 7 at 14; Female #1 needs jitter 10 below open quotient 16. Open quotient
  16 can click even with jitter 4 (Male #1, Male #3). At open quotient 10, jitter up to 10 was clean on
  Male #1, Male #3 and both female voices. The hoarse effect therefore keeps the open quotient at 10 or
  below, and VoiceForge notes "jitter 7+ with open quotient 13+" as a click risk (a rule of thumb);
* voicing: stock Male #8 already peaks at -0.4 dBFS on these sentences; with open quotient 14 or more
  it clicks even at its stock aspiration, and aspiration 32 clips. Breathiness therefore stops at open
  quotient 13 and aspiration 26 on Male #8 (`BREATH_MAX_OPEN_QUOTIENT`). Shimmer 8 and jitter 9
  (hoarse) clipped Male #3, #6, #8 and Female #1 even with open quotient 10, and the hard robot pulse
  clipped Male #3: lowering the voicing level by 2-4 dB removed it (lower jitter did not, on Male #3).
  So hoarse and robot lower `voice_gain` per voice (`HOARSE_VOICE_TRIM_DB`, `ROBOT_VOICE_TRIM_DB`), and
  hoarse keeps its aspiration two steps under the breath limit (Male #3 reached -0.1 dBFS at the limit).

* head size: a larger head (formant shift above 1) raises the resonator gains, the noise peak by 2-6 dB
  at 1.08 and 4-9 dB at 1.15, the voicing peak by up to 5 dB. The noise limits drop by 40 aspiration
  steps per unit of shift, and the hoarse / robot voicing trims grow by 20 dB per unit. Scaling F5 is
  the other trap (see `f5_hz`): the backend keeps a bypassed F5 bypassed, and an F5 that a larger
  head would raise above 4300 Hz is bypassed (set to 6000) instead, because Male #2 and #7 at head
  size 0.88 used to put F5 at about 5250 Hz and clipped, and because the engine also raises F5 to
  F4 + 400 Hz. The head-size slider stops at 1.25 (Male #1 clipped at 1.30). With these rules every
  voice at head sizes from its lower limit to its upper limit, and every voice at head size 1.15 and
  pitch +4 semitones with whisper, hoarse, full breathiness or robot, rendered the five sentences
  without clipping (research/build_scripts/truvoice_measurements/t_fsplain.py, t_combo2.py).

These limits come from five sentences and from the slider combinations that were tried; other texts
and extreme combinations can still peak higher. `TruVoiceBackend.level_report(cv)` measures a
character, and `settings()['notes']` names raw values that are known to clip or click.

## 4. Pitch, speed and volume at run time

* SAPI `ITTSAttributes`: `PitchSet` accepts **50..400 Hz** (rejects anything else), `SpeedSet` **50..250
  words/min**, and `VolumeSet` 0..0xFFFFFFFF (two 16-bit channels; the output scales roughly with the
  square root, about -3 dB at half). The defaults come from `base_pitch` / `base_speed` of the mode [D, C].
* Tags in the text: `\Pit=Hz\`, `\Spd=wpm\`, `\Vol=n\`, `\Pau=ms\`, `\Mrk=n\`, `\Rst\`, `\Emp\`
  (+0.11 s), `\RmS=1\` (spell), `\Vce=Gender=Female\` (switches a male mode to the female voice).
  `\Chr=` and `\Prn=` do nothing (notes/sapi4-oracle.md §7).
* MS Agent passes the character's (.acs) Pitch and Speed to `PitchSet` / `SpeedSet` [H: from the MS Agent
  documentation of the character's voice settings; MS Agent itself was not run in this work]. So a
  character voice needs its Pitch (Hz) and Speed (wpm) in the .acs, or the tags at the start of every
  `Speak`.
* The tags reproduce the attribute values only approximately [C]. `\Pit=85\ \Spd=100\` before the text
  gives the same length as `PitchSet(85)` / `SpeedSet(100)` on Adult Male #2 (base pitch 50), but the
  intonation differs from 0.2 s on (frame-wise F0 differences around 10 Hz, mean F0 about 3 Hz apart). On
  Adult Female #1 with 230 Hz / 160 wpm the two were bit-identical. The joined form `\Pit=85\\Spd=100\`
  and the spaced form render identically; VoiceForge prints the spaced form, which the L&H TTS3000
  wrapper also needs.
* "TruVoice Advanced Controls" (the `ITTSDialogs` property page) moves the same speed, pitch and
  volume attributes live; it does not persist anything.
* "Reading Styles" (read each letter, punctuation, each digit, spaces, entire number, only essential
  words) are stored as REG_SZ "on"/"off" under
  `HKCU\Software\L&H\TruVoice\TextToSpeech\TransSwitch` (`AlphPron`, `PuncPron`, `DigitPron`, `SpacePron`,
  `FullNumPron`, `FastScan`). `HKCU\...\Control\English` `PreFormat` / `TextIn` ("off" disables them),
  `HKCU\...\Phoneme` `CertificationTags` (DWORD), and `HKCU\...\Dictionary` `ENGLISH` (user dictionary
  path, default `english.dic` next to the engine) are read at start-up. None of these affects the voice.

## 5. Rendering a patched copy without installing anything

`tools/sapi4render/sapi4render.exe --engine-dll COPY.dll --voice {mode GUID}` loads the copy through
`DllGetClassObject`. The SAPI 4 runtime is not needed. The tool's registry guard blocks every write
(the engine only reads the HKCU settings above, its Help path, and its own `InprocServer32` path to find
`english.dic`); no read overlay is needed [C]. A copy with a new identity needs
`--engine-clsid {its CLSID}`. `--rebase` (added for TruVoice) reserves the DLL's preferred base first, so
Windows relocates the copy; that is how the tests prove that patched copies also work at another
address [C].

An unmodified copy renders **bit-identically** to the installed engine and to the reference renders
(all 10 voices) [C].

## 6. What can be patched (`voiceforge.tv.engine.TruVoiceDLL`)

* every parameter of §3, for every slot (in place, `.data`);
* mode names, speaker names and the " (TruVoice)" suffix: the new strings go into an added section
  `.vftv`, and the `push`/`mov` immediates are re-pointed. The immediates keep their base relocations,
  so the copy also works when it is relocated [C];
* the identity: engine CLSID (16 bytes in `.rdata`, used by DllGetClassObject, the mode list and Select),
  hence ten new mode GUIDs; the registry value name `TruVoiceAmEnglish` (in place, at most 19 characters);
* the mode count (1..20: one mode only, the ten stock slots, or with the phone twins; §2) and the
  gender split;
* the **whisper patch** (round 4, `TruVoiceDLL.set_whisper`), the only change to the synthesis code; below.

**Whisper patch.** The frame builder (0x100370a0) copies the frame's 22 track bytes to the stack
(`[esp+0x2c]` = voicing amplitude AV, `[esp+0x30]` = frication, `[esp+0x34]` = aspiration AH, ...), adds
the speaker's `aspiration` (row[12]) to AH, caps the sum at 107 and later looks it up in the level table
at 0x100cf134 (0x100375cd); AV uses the same table 35 entries further on (0x100cf1c0, 0x1003747d) [D].
The aspiration track is high in /h/, onsets and transitions and nearly empty in steady vowels, so with
the voicing level at 0 the vowels stay about 22 dB under the consonants at every aspiration from 28 to 70
(Female #2, two sentences; at 70 the consonants are 22 dB above the plain voice and clip) [C]: the whisper
of rounds 2-3 (voicing 0 + aspiration 23-34) was hissing consonants with the vowels 34 dB under the plain
voice [C]. The patch rewrites the 41 bytes at 0x100372b1:

```
mov edx, [edi+0x30]      ; row[12]
mov eax, [esp+0x34]      ; AH
test edx, edx / jns add  ; row[12] >= 0: the stock path
mov ecx, [esp+0x2c]      ; AV
jecxz none               ; unvoiced frame: AH as it is
sub ecx, edx             ; AV + whisper level
cmp eax, ecx / jge none / mov eax, ecx   ; AH = max(AH, AV + level)
none: xor edx, edx       ; no offset
add: add eax, edx
cmp eax, 0x6b / jle +3 / push 0x6b / pop eax
mov [esp+0x34], eax
```

So a speaker whose row[12] is negative (minus the whisper level) gets breath noise that follows its voicing
contour; the other speakers compute exactly what the stock code computes. The stock block also copied the
pulse shape and the open quotient (row[13], row[14]) to `[esp+0x74]` / `[esp+0x78]`; the patch drops those
copies and changes their four readers (0x100373e3, 0x10037425, 0x10037472, 0x1003749f) to read
`[edi+0x34]` / `[edi+0x38]` directly (edi holds the speaker row from 0x10037198 until 0x100376bd, and no
branch enters the block or jumps back over it) [D]. Measured [C]: Female #2 with voicing 0 and level 20 has
its vowels 1.4 dB under the plain voice and 3.4 dB above the consonants, vowel periodicity 0.28 (plain 0.73),
silence -59 dB, peak -3.6 dBFS; the level rises about 1 dB per step. `WHISPER_ASPIRATION` in
`voiceforge/tv/backend.py` holds the level per stock voice with 3 dB of headroom on the five calibration
sentences (Male #3 12, Female #2 20, up to 27). A copy whose slot 0 whispers renders slots 1 and 8
bit-identically to the stock engine (the slot-0 leak above concerns the aspiration offset, which the
whisper path sets to 0 in unvoiced frames). The code uses only registers and stack slots, so it needs no
relocation. A loaded DLL is accepted only with the stock block or exactly this patch.

**New modes.** A copy with a new identity installs **next to** the stock engine as an additional SAPI 4
engine with fresh GUIDs. This is the way to add voices; several such copies can coexist. A VoiceForge
character engine lists **one mode** by default (`engine_modes='single'`): the character sits in slot 0
and the count is 1 (11 for the telephone effect, whose twin index is 10; the other listed slots are
then renamed "<character> spare N - <stock voice>"). So each installed character adds exactly one entry
to the voice lists, and its TTSModeID ends in `00` (`0A` for the telephone twin). The price is slot 0's
behaviour (§3): `fric_scale` / `fric_fmax` hardly matter there. `engine_modes='all'` lists ten modes
instead, with the character in the chosen slot and the other nine renamed spares.
More than 10 independent speakers inside **one** DLL is not implemented. It would need the seven
per-speaker tables moved (they are packed back to back) and the hard-coded name switch in the mode list
rewritten; the speaker index itself is a 4-bit field, so at most 16.

## 7. Installing

* **New engine** (recommended; `voiceforge.tv.install.plan_add_engine`): copy to
  `%WINDIR%\lhsp\tv\vf_<key>.dll` and create, in the 32-bit registry view,
  `HKLM\SOFTWARE\Classes\CLSID\{clsid}` (description), `...\InprocServer32` (path, `ThreadingModel=Apartment`)
  and `HKLM\SOFTWARE\Voice\TextToSpeech\Engine` value `<key>` = `{clsid}`. That is exactly what the
  engine's own DllRegisterServer writes, apart from the shared help path. The script first checks
  (read only) that neither the CLSID nor the engine name is registered for another DLL. Uninstall
  removes those entries and the file. **Never run the engine's DllUnregisterServer on a copy**: it
  deletes `HKLM\Software\L&H\TruVoice`, which the stock engine shares. The plan
  (`TruVoiceEnginePlan`) can only be carried out by its own script: its first step is that registry
  check, which the generic `voiceforge.install.apply()` does not know, so `apply()` stops there before
  it changes anything. The plan and the script name the character's mode as the MS Agent TTSModeID.
* **Replace** (`plan_replace`): back up the installed tv_enua.dll once (kept in
  `%ProgramData%\VoiceForge\backup\tv-enua`) and overwrite it. The copy must keep the stock CLSID and
  list at least the ten stock modes. Every character using a changed slot changes (and every voice's
  onset when slot 0's aspiration changes, §3). `plan_restore` puts the original back.

Both produce elevated PowerShell scripts (SHA-256 checked); VoiceForge never runs them itself.
