# lhtext: L&H TTS3000 text to speech without SAPI, registry or installation

A small 32-bit console program that runs the **original L&H TTS3000 front end** (TTS manager
`ttsmgr32.dll`, language core `<LNG>CT160.dll`, G2P `<Lng>g2p60.dll`, text pre-processing
`<Lng>txt60.dll` / `<Lng>eml60.dll`, user dictionary `ttsdct32.dll`) and any voice DLL, straight
from the pack's extracted language folder. The TTS3000 modules find each other through the
registry. lhtext answers those reads from a **virtual registry file** instead, so:

* nothing has to be installed, and the real registry is neither written nor (for the L&H keys)
  read;
* any voice DLL can stand in for a stock voice, for example a patched one from
  `voiceforge.lh.design`;
* the PCM is **bit-identical** to the installed engine's SAPI 4 output: 44 of 44 renders matched,
  covering all 9 languages, both genders and 2-3 sentences each (`docs/formats/lh-truvoice.md`
  §13).

The Python front end is `voiceforge.engines.lhharness.render_text_direct`. The virtual registry is
written by `voiceforge.lh.runtime.LanguageRuntime.registry_text`.

## Build

```
build.cmd                 (or: cmd /c build.cmd from Git Bash)  -> lhtext.exe
build.cmd lhtext_dev      builds lhtext_dev.exe instead
```

The x86 toolchain comes from `%VCVARS32%`, else vswhere, else the Visual Studio 18 default path.

## Usage

```
lhtext render --reg REG.txt --mgr <folder>\ttsmgr32.dll --text-file T.txt --out F.wav
       [--engine N] [--voice N] [--volume 0-9] [--speaker 1-9] [--speed 1-9] [--pitch 1-9]
       [--silence 0-9] [--codepage CP] [--dll-dir D] [--dump-p2tic] [--tracks 5|7] [--trace-reg]
       [--max-seconds N]
lhtext list   --reg REG.txt --mgr <folder>\ttsmgr32.dll
```

The text file is UTF-8. lhtext converts it to the language's ANSI code page (`--codepage`:
1252, 1251 for Russian, 932 for Japanese, 949 for Korean). L&H inline commands pass through, for
example `ESC I 7` (pitch step 7) and `ESC R 3` (speed step 3). A pitch step is 2 semitones, and 3 in
the Japanese voices (docs/formats/lh-truvoice.md 13.4).

`--dump-p2tic` wraps the voice's `vfP2Tic` (through a `GetProcAddress` hook in the manager) and
reports exactly what the core hands the voice:

* the tracks a1..a5 (a6/a7 for Japanese);
* the phones;
* the durations and the total.

Feeding the same tracks to `tools/vfharness` reproduces the durations.

The output is a JSON summary on stdout with these fields:

* `ok` and `error`;
* `mode` (volume, speaker, speed, pitch, silence);
* `samples`, `rate` and `pcm_fnv1a`;
* `regguard_blocked` (refused registry writes);
* `modules` (every DLL loaded);
* `p2tic` and `reg_trace` when requested.
* `truncated: true` when the audio reached `--max-seconds` (default 600, at most 3600) and was cut.
  `voiceforge.engines.lhharness.render_text_direct` turns that into an error unless it is called with
  `allow_truncated=True`.

Exit codes: 0 ok, 1 usage, 2 error, 3 crash (caught).

## Call sequence (recorded from LHSAPI30 with a debugger on the installed engine)

```
TtsInitialize(&ch, 0, &sysinfo)          ch = 6000 + slot
TtsSetFreq(ch, 11)                       11 kHz
TtsSelectEngine(ch, language, 1)         1-based, order of ...\TTS\V6.0\Engines values
TtsSelectVoice(ch, voice)                1-based, voice-name values of ...\Voice\<KEY>
TtsSetSpeechMode(ch, 1, vol, spk, speed, pitch, sil, -1)    -1 = unchanged (LHSAPI30 uses vol 9)
TtsGenPcmBuf(ch, text, len, 0, 1 /*ANSI*/, 1000, buf, &got, &flag)
TtsGenNextPcmBuf(ch, 4000, buf, 0, &got, &flag)   ... until it returns -100
TtsUninitialize(ch)
```

## Virtual registry file

One item per line; `#` starts a comment:

```
ROOT  HKLM\SOFTWARE\L&H                  everything below is virtual (never read from the real registry)
KEY   HKLM\SOFTWARE\L&H\TTS\V6.0\Engines start a key (parents are created implicitly)
VAL   British English=C:\x\ENGCT160.dll  REG_SZ value of the current key ("@" = default value)
DWORD Name=123                           REG_DWORD value
```

`HKLM\SOFTWARE\Classes\...` is the same as `HKCR\...`. The keys a language needs:

* `Engines`;
* `Voice\<KEY>`, `TPP\<KEY>` (`\PARSER` for Japanese) and `G2P\<G2P-KEY>\V3.00`;
* `System`;
* `TTS3000\*`;
* `HKCR\CLSID\{voice, TPP}\MiscInfo`.

They are listed in `lh-truvoice.md` §13.2.

## Safety

* Every non-system module gets its ADVAPI32 registry imports patched (IAT). Keys inside a ROOT
  come from the file; other keys are read from the real registry, read-only.
* Writes are refused and counted, and `RegCreateKey*` becomes a read-only open.
* The user dictionary steps of LHSAPI30 (`TtsGenUsrDict` / `TtsLoadUsrDict`) would write files
  to `%WINDIR%\LHSP`, so lhtext does not call them. The dictionary is empty, so the output does not
  change.
* The process ends with `TerminateProcess`, because the L&H modules leave threads behind.
