# LWV: MS Agent's lip-sync sound files ("linguistically enhanced wave")

MS Agent 2.0 can make a character play a sound file instead of using text-to-speech:
`Character.Speak "text", "file.lwv"`. With a `.lwv` file the character's mouth follows phonemes
stored in the file, and the word balloon reveals the stored words in step with the sound. Any
effect, singing or edited performance that VoiceForge renders can be played by a real Agent
character this way, with correct mouth movement.

VoiceForge modules: `voiceforge.agent.lwv` (read/write/validate, tests `tests/test_agent_lwv.py`),
`voiceforge.agent.msagent` + `tools/agentspeak/` (play it in Agent, tests
`tests/test_agent_msagent.py`). This page is the curated version of the reverse-engineering
notes, which are kept outside the repository.

Status legend: **[C]** confirmed in the installed MS Agent with real characters (and in the
disassembly where an address is given); **[D]** disassembly only; **[H]** hypothesis.

---------------------------------------------------------------------------------------------------

## 1. Who reads the file

| Component | Role | Status |
|---|---|---|
| `AgentSvr.exe` | For `Speak(text, url)` it creates the LWV player with `CoCreateInstance({D45FD31C-5C6E-11D1-9EC1-00C04FD7081F}, IID {95A893C4-543A-11D0-AC45-00C04FD97575})` (0x412d06), gives it an `IAudio` object and registers an ordinary SAPI 4 `ITTSNotifySink` (`ITTSCentral::Register`, vtable +0x30). | [D] |
| `mslwvtts.dll` | "Microsoft Labelled Wave File TTS Engine" (`MSLwvTTS 2.0 Engine Class`). A SAPI 4-style engine whose "text" is the sound file. It opens the file with `mmioOpenA` (0x67f72924; ANSI path), parses it (0x67f73165), streams the audio through ACM to Agent's audio object and raises `ITTSNotifySink::Visual` events with one IPA phoneme per 1/30 s (0x67f71540). | [D], behaviour [C] |
| `AgentDPv.dll` | Maps each IPA phoneme to one of the character's 7 mouth overlays (table built at 0x67faa24f, §5). | [D], mapping [C] |

The file is used for both `.lwv` and plain `.wav`; a WAV is simply an LWV without marks.

## 2. File layout [D, C]

```
RIFF <n> 'WAVE'                  an ordinary WAV: 'fmt ' + 'data' (16-bit PCM mono is what we write)
  'fmt ' WAVEFORMATEX
  'data' samples
LIST <m> 'WPMK'                  word/phoneme marks, a SIBLING of the RIFF chunk (outside it)
  LIST 'WMRK'                    word marks
    record*                       packed, no sub-chunks
  LIST 'PMRK'                    phoneme marks
    record*
```

* The RIFF size covers only the WAVE part. The player finds the marks with
  `mmioSeek(0)` + `mmioDescend(MMIO_FINDLIST, fccType 'WPMK')` without a parent (0x67f733b4),
  which skips the whole RIFF chunk, and the wave with `MMIO_FINDRIFF 'WAVE'` (0x67f73288). Every
  WAV player still plays an LWV file.
* `WMRK` and `PMRK` are found inside `WPMK` with `MMIO_FINDLIST` (either order; the first
  sub-list of a kind is used).
* Several top-level `WPMK` lists [D, C]: the player reads words and phones separately. For each
  kind it calls its reader (0x67f73361) once per `WPMK` list in file order and keeps the **last**
  list it read, but it **stops at the first `WPMK` list where that kind is missing or empty** (the
  reader then returns nothing; loop at 0x67f731b2 / 0x67f731fe). Confirmed on Merlin with captured
  frames: `m`-marks then moving marks → the mouth moves; moving then `m` → it stays closed; moving,
  a list without `PMRK`, then `m` → it moves; `m`, a list without `PMRK`, then moving → it stays
  closed. `read_lwv` picks the marks the same way and reports `mark_lists`, `word_list` and
  `phone_list` (`lwv-info` prints them when there is more than one list).
* Record (reader 0x67f73361, 0x18-byte node per record):

| Offset | Type | Meaning |
|---|---|---|
| 0 | uint64 | start: **byte** offset into the `data` chunk (block-aligned) |
| 8 | uint64 | end: byte offset (exclusive) |
| 16 | uint32 | `len`: bytes that follow, **including** the terminating NUL |
| 20 | char[len] | label, ANSI, NUL-terminated (read into a buffer of exactly `len` bytes and used as a C string) |

  The list body (list size − 4) must be an exact run of records. Chunks are word-aligned (a pad
  byte after an odd-sized list).

* `fmt `: any format ACM can convert (`acmStreamOpen`, `acmFormatSuggest`); VoiceForge writes 16-bit
  PCM mono and verified 8000, 11025, 16000, 22050 and 44100 Hz in Agent [C]. "Plays" is not "sounds
  right", though: the next section explains why VoiceForge writes 16000 Hz.

**Sample rate: Agent's three players** (round 4) [D, C]. `AgentSvr.exe` creates three LWV players
(0x412bbd: `CLSID_MMAudioDest` on WAVE_MAPPER, `WaveFormatSet`, then `mslwvtts`), 16-bit mono at **16000,
11025 and 22050 Hz** (table 0x412f10). A file **with word marks always goes to the 16000 Hz player**: the
rate chooser (0x41280c..0x41290a) runs only for files without words (`cmp [ebp-0x18], 0; jne 0x4129fa` at
0x412803). `mslwvtts` asks the player for its format (`IAudio::WaveFormatGet`) and converts every chunk
with ACM (`acmStreamOpen`, fallback `acmFormatSuggest`). Windows' PCM converter resamples without a
low-pass filter, so an 11025 Hz TruVoice file came out of Agent with mirror images of the voice at
-8..-12 dB between 5.6 and 8 kHz, and a 22050 Hz Microsoft-voice file with folded-back highs: the
"bitcrushed" sound of round 3 [C: per-process loopback capture of AgentSvr.exe, Merlin with a TruVoice
LWV and with Sam's]. Plain TTS through Agent and `PlaySound` of the same files were clean [C].
`lwv.build_lwv` therefore writes a file with word marks at 16000 Hz, resampled by VoiceForge with a
band-limited (Kaiser-windowed sinc) filter, and a file without words at the nearest player rate at or
above its own (`lwv.agent_rate`; `out_rate=None` keeps the input rate). Measured through Agent: the
TruVoice images in 5.6-7.9 kHz went from -11.7 dB to -78 dB [C]. The cost for the 22050 Hz voices: with
word marks Agent can only play 8 kHz of bandwidth; a file without word marks keeps 22050 Hz (but the
balloon is then not in step with the words).

## 3. Phoneme marks (PMRK) [D, C]

* The label is an IPA code point as a C number: `"0x0251"` (ɑ). Parsed with `strtoul(label, &end, 0)`
  (0x67f7446d), so decimal also works.
* Several code points joined with `+` share the phone's duration evenly: `"0x0074+0x0283"` (tʃ),
  `"0x0061+0x028a"` (aʊ). The player copies them into a 26-entry stack array without a bound check;
  VoiceForge writes at most 8.
* Codes U+02A3..U+02A8 (the affricate ligatures ʣ ʤ ʥ ʦ ʧ ʨ) are replaced by the matching pair at
  load time (0x67f73257, table 0x67f788d8). Other codes are kept as they are.
* Playback cuts the audio into slots of `nSamplesPerSec / 30 * nBlockAlign` bytes of the output
  format (0x67f726f6) and fills one code per slot from the phone that covers it; slots before the
  first phone, in gaps and after the last phone get `'_'` (0x5F, silence = mouth closed). A gap is
  labelled with the *next* phone on the first chunk (0x67f7536d), so VoiceForge writes contiguous
  phones from sample 0 to the end, filling gaps with `0x005f`.
* Each slot becomes one `Visual` event, time-stamped with the audio device position (`IAudio::PosnGet`),
  so the mouth follows the real playback.

## 4. Word marks (WMRK) [D, C]

* The label is one word of the text as shown in the balloon, e.g. `Hello`, `there,` (punctuation
  kept).
* `Speak "", "file.lwv"` (no text): the balloon shows the stored words, revealed word by word in
  step with the sound [C, screenshots].
* `Speak "same words", "file.lwv"`: the player matches each word of the text with the next word mark
  (`LCMapStringA(0x409, LCMAP_LOWERCASE|LCMAP_HIRAGANA|LCMAP_HALFWIDTH)` + `lstrcmpA`, 0x67f73640) and
  streams the audio up to that word's end, so the balloon stays in step [C, with whitespace tokens
  including punctuation].
* Other text: the balloon shows that text at once; the audio and the lip-sync still play in full [C].

## 5. IPA → mouth (Agent's 7 mouth overlays) [D, C]

AgentDPv.dll builds this table at 0x67faa24f (116 entries; extracted by emulating the init code,
`voiceforge.agent.lwv.IPA_MOUTH`). Mouth names follow the order of the character's mouth overlays;
the order closed → wide1 → wide2 → wide3 → wide4 → medium → narrow was confirmed on Merlin, Genie,
Robby and Peedy with a calibration file (§7).

| Mouth | IPA |
|---|---|
| 0 closed | `_` (and U+0000, space) b m p ɓ ɸ ʘ β |
| 1 wide1 | f i n v ɨ ɩ ɪ ɯ ɱ ʇ ʋ |
| 2 wide2 | c d e k l q s t z ð ŋ ɖ ɗ ɘ ɟ ɡ ɢ ɬ ɭ ɮ ɲ ɳ ɺ ɽ ɾ ɿ ʂ ʈ ʐ ʔ ʗ ʣ ʥ ʦ ʨ θ |
| 3 wide3 | j x ç ɑ ə ɛ ɠ ɣ ɥ ɧ ɰ ɴ ʀ ʁ ʆ ʌ ʎ ʓ χ |
| 4 wide4 | a h æ ħ ɜ ɦ ʕ ʖ |
| 5 medium | œ ɒ ɔ ɕ ɚ ɝ ɞ ɤ ɫ ɶ ɹ ɻ ʃ ʄ ʅ ʑ ʒ ʤ ʧ |
| 6 narrow | o r u w y ø ɵ ɷ ɼ ʉ ʊ ʍ ʏ |

Note: ASCII `g` is not in the table (IPA ɡ U+0261 is); VoiceForge maps `g` to ɡ on write.

**Codes missing from the table show the closed mouth** [C: Merlin kept its mouth closed over loud
audio for files whose phones were all U+4E00, or all ʝ U+029D]. So `write_lwv` never writes such a
code: `lwv.nearest_ipa` replaces it with the nearest symbol the table knows: the base letter
(`ã` → `a`), else the letter its Unicode name points to (`ʝ` → `j`, `ʙ` → `b`, Greek `α` → `ɑ`,
Cyrillic `а` → `a`, clicks → `ʗ`, any bilabial → `b`), else `ə` (a neutral open mouth). Modifier
signs (`ʰ ʲ ʷ ˤ`, tone letters, the rhotic hook) are dropped unless the phone has nothing else;
digits and punctuation are left out. Each replacement is logged once. Files written by VoiceForge
therefore always pass `validate_lwv`, which still reports unknown codes in files from elsewhere.
`lwv.player_mouth(code)` is the mouth Agent shows for a stored code (closed when unknown);
`mouth_track()` uses it.

## 6. Plain WAV (no marks) [D, C]

Without `PMRK` every slot carries code 0 and the Visual event picks a phoneme from a **loudness
byte** of that slot (0x67f71540): `< 0x10` → `b` (closed), `< 0x30` → `f` (wide1), `< 0x50` → `e`
(wide2), `< 0x70` → `ɑ` (wide3), else `ɜ` (wide4). On real speech and on a steady tone the result
is a lip-flap between the closed mouth and one or two open mouths following the loudness envelope
[C: Merlin showed 2–3 distinct mouth images for a tremolo tone, against 7 for the LWV]. An LWV
whose `WPMK` list has word marks but no `PMRK` behaves the same way: the mouth follows loudness
[C]. With `PMRK` the loudness is ignored: an LWV whose phones are all `m` keeps the mouth closed
over loud audio [C].

## 7. Verification (MS Agent 2.0 on Windows 11, `tools/agentspeak/evidence.py`)

Frames of the character window captured every 30 ms (`agentspeak --capture`, PrintWindow, no
desktop pixels), mouth region found automatically (`msagent.mouth_activity`):

| Test | Distinct mouth images while speaking | Result |
|---|---|---|
| Merlin, own TTS voice | 8 | stock lip-sync works through the helper |
| Genie with Microsoft Sam's mode + `\Pit=\ \Spd=\` | 7 | TTSModeID switching works |
| Merlin + calibration LWV (7 phones × 0.5 s, one per mouth, over a steady tone) | 8 | mouths appear in table order, each 500 ms, about 150 ms after the scheduled time relative to RequestStart (the playback start latency) |
| Robby + the same tone with every phone `m` | 0 changed frames | phones override loudness |
| Merlin + the same tone as plain WAV | 3 | loudness lip-flap |
| Merlin + Sam's render with the engine's own phone/word timings | 8 | natural speech lip-sync; balloon in step |
| Peedy + TruVoice render (11025 Hz) | 7 | |

Frame-by-frame check (a development script, not in the repository): Merlin's mouth in each frame of the
`lwv_sam` run was classified against the 7 reference mouths from the calibration run and compared
with the mouth the file predicts for that moment (`LwvFile.mouth_track()`, 30 slots/s): **83 % of
frames match the predicted slot exactly and 95 % within ±1 slot (33 ms)** once the frames are
shifted by the playback start latency, which was 130 ms after RequestStart in that run [C]. The
latency is steady within one setup but not a global constant: an independent check measured a
phone-onset delay of about 62 ms (Peedy, 8 kHz file), 135 ms (Merlin, Sam speech at 22 kHz) and
169–184 ms (Genie / Merlin, 22 kHz calibration files), so it depends on the character and the
sample rate.

## 8. Writing LWV files with VoiceForge

```python
from voiceforge.agent import lwv
from voiceforge.engines import sapi4
r = sapi4.render('Hello there!', voice='Sam', events=True, dump_segments=True)
lwv.write_lwv('hello.lwv', r.pcm, r.rate, 'Hello there!', lwv.timeline_from_render(r))
# a recording or effect render without timings: the mouth follows loudness (approximate)
lwv.write_lwv('song.lwv', pcm, sr, 'la la la')
```

Timeline shapes accepted by `write_lwv` (`lwv.normalize_timeline`): `{'phones': [...], 'words':
[...]}`, a list of phones, or an object with `phones`/`words` (or `to_lwv_timeline()`). Phone keys:
`start`/`end` (samples) or `start_s`/`end_s`/`start_ms`; `ipa`, `phone`/`name` (PhoneFile/ARPAbet,
stress digits ignored) or `mouth` (0..6). Word keys: `word`/`text` + the same time keys (a missing end
runs to the end of the word's last phone). Phones sharing one start (TruVoice) share the span.
Without word timings the words of `text` are spread over the speech by letter count (approximate;
the balloon then reveals them at roughly the right moments).

## 9. Handing a file to Agent (`msagent.speak`)

The sound file is opened by `AgentSvr.exe`, a separate process that COM starts outside VoiceForge,
with the ANSI file API (`mmioOpenA` after `WideCharToMultiByte(CP_ACP)`, 0x67f728d8).
`msagent.agent_path` prepares the path:

1. **Real location.** When VoiceForge runs inside a packaged (MSIX) host, files it writes under
   `%LOCALAPPDATA%` are redirected to `%LOCALAPPDATA%\Packages\<app>\LocalCache\Local\...`. The
   usual name only works inside the package; Agent then fails with 0x80070002/0x80070003 [C, in
   the Claude desktop app]. `msagent.real_path` asks Windows for the file's final path
   (`GetFinalPathNameByHandleW`) and hands Agent that one [C: plays].
2. **ANSI form.** The path as is or its 8.3 short form, when the ANSI code page can hold it and it
   fits MAX_PATH (paths of 250 characters played fine [C]).
3. **Staged copy.** Otherwise a copy with a unique name (`vf_speak_*.lwv`) goes to the first usable
   folder of `%TEMP%\VoiceForge\agent` and `<work dir>\agent` (`VOICEFORGE_WORK`), checked through
   steps 1 and 2. It is deleted when `speak` returns; copies older than an hour (still open by
   Agent, or left by a crash) are swept the next time. When no folder works, `speak` raises
   `EngineError` naming the folders tried and what to do (move the file, or set
   `VOICEFORGE_WORK`).

When Agent still cannot open the file, `SpeakResult.error` names the file and the reason
("could not open the sound file ... (path not found, hr 0x80070003)").

**Timeout.** agentspeak stops the Speak request when `--timeout` runs out (`StopAll`, exit code 6).
`speak(timeout=60)` therefore raises the timeout to the sound's length × 1.1 + 15 s (and for text
alone to an estimate at 100 words per minute + 15 s), so long songs and effect renders play to the
end [C: a 10 s LWV with `timeout=5` plays fully]. `SpeakResult.timeout_s` is the value used.
