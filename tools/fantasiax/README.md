# Fantasia X (`FantasiaX.dll`): the live-effects SAPI 4 engine

A 32-bit in-proc COM DLL that is a SAPI 4 text-to-speech engine. Each of its modes runs an
original engine (Microsoft msttssyn, L&H TruVoice, L&H TTS3000, any SAPI 4 engine) and processes
the audio with an effect chain (`fxdsp/`, the C twin of `voiceforge.fx`). Notifications pass
through with the chain's latency compensated. Format, protocol and how MS Agent finds engines:
`docs/formats/fantasiax.md`; user guide: `docs/FANTASIA_X.md`; Python side: `voiceforge.fantasiax`.

## Files

| File | What |
|---|---|
| `FantasiaX.cpp` | class factory, `ITTSEnumW`/`ITTSFindW` enumerator, `ITTSCentralW` wrapper, generic interface thunks, `IAudio`/`IAudioDest` proxy |
| `fxchain.h`, `fxchain.cpp` | effect-chain interface (mirrors `fxdsp/fxdsp.h`), built-in test effects, fxdsp bridge |
| `fxjson.h` | strict JSON reader (keeps each value's source span: the chain goes to fxdsp verbatim) |
| `sapi4x.h` | Fantasia X's CLSID `{813483B3-15BB-4B55-8875-EC61C5BBED83}`, base CLSIDs, ANSI IIDs; includes `../sapi4render/sapi4.h` |
| `FantasiaX.def`, `FantasiaX.rc` | exports, version resource |
| `build.cmd` | MSVC x86 build |
| `fxdsp/` | the effect library (builder D1): `fxdsp.h` + `fx_*.c`, compiled in by `build.cmd`; and the Wave Synth in C, `wsdsp.h` + `ws_*.c` (a port of `voiceforge/wavesynth/engine.py`) |
| `wshook.h`, `wshook.cpp` | Wave Synth modes: the in-memory detour on msttssyn.dll's `BackEnd::Segment` that copies the reader's phones, and how each utterance's phones are found (sum of samples and bookmarks) |
| `test/fxprobe.cpp`, `test/build_probe.cmd` | test client: enumeration semantics, multi-utterance, AudioReset, MS Agent's path through speech.dll |
| `test/wshook_test.cpp` | how `wshook.cpp` picks an utterance's phones, on synthetic queues (no engine; built by `build_probe.cmd` as `wshook_test.exe`, run by CI and `tests/test_wavesynth_live.py`) |
| `FantasiaX.json` | the starter set (20 modes, `voiceforge.fantasiax.STARTER_SET`); the DLL reads it when `FANTASIAX_CONFIG` is not set. Regenerate with `py -m voiceforge.fantasiax starter` |
| `test/fx_matrix.py` | integration matrix: every effect and preset through the DLL on Sam/Mary/Mike/TruVoice vs `voiceforge.fx.apply`, event positions, lip-sync energy alignment, pass-through |

## Build

```
build.cmd                  -> FantasiaX.dll
build.cmd FantasiaX_dev    -> FantasiaX_dev.dll (leaves a FantasiaX.dll that a program has loaded alone)
test\build_probe.cmd       -> test\fxprobe.exe and test\wshook_test.exe
```

`build.cmd` prints `using the fxdsp effect library` when `fxdsp\fxdsp.h` and `fxdsp\*.c` exist and
compiles every `fxdsp\*.c` (x86, `/MT /fp:precise`, the library's own flags: the parity with the
numpy reference needs unfused IEEE arithmetic) into `obj\<name>\fxdsp\`. If that fails it says so
and builds without fxdsp (then only `passthrough`, `latency_test` and `gain` run live).
`voiceforge.fantasiax.dll_info()['fxdsp']` tells which one you have, and `['wavesynth']` whether it has
the Wave Synth modes (FantasiaX 1.3.0; they need the library too). `fxdsp\build.cmd` builds the same
sources as a 64-bit `fxdsp64.dll` for the Python tests (`voiceforge.fx.native`,
`voiceforge.wavesynth.native`).

**Parity** with the numpy reference: the x86 build is sample-exact for every effect and preset except
near-ties of "Robot monotone in A" (fx_matrix, 4 voices: 2 to 9 differing samples per sentence;
the starter-set check on five sentences: up to 16 samples, at most 0.031 %). The cause is the 32-bit C
runtime: its `sin`/`cos`/`exp`/`pow`/`log10`/`tanh`/`log2` differ from the 64-bit runtime (which
numpy and `fxdsp64.dll` use) by 1 ulp (`log2`: 2) on 0.1 to 4 % of the arguments (measured over 2
million arguments with `/O2 /fp:precise`, `/MT` and `/MD`, with and without intrinsics), so a value
that sits exactly on a rounding boundary can round the other way. It is the library's code, not
the compiler flags.

The **live tolerance** (`voiceforge.fantasiax.live_parity_problem`, used by `tests/test_fantasiax.py`
and `test/fx_matrix.py`): at most 0.1 % of the samples differ, whatever the length of the text,
and each differing sample is off by 1 LSB (the final rounding to 16 bits) or is a flipped step of
a bitcrush quantizer of the chain (at most one step, `2^(16-bits) * mix`, in a run no longer than
the crusher's hold: TruVoice with "Robot monotone in A" has had 2 samples off by 128). The old
statement ("isolated samples, at most 0.01 %") was too tight: longer texts reached 0.013 %.

## Try it without installing anything

```
set FANTASIAX_CONFIG=C:\path\to\FantasiaX.json
sapi4render list   --engine-dll FantasiaX.dll --engine-clsid {813483B3-15BB-4B55-8875-EC61C5BBED83}
sapi4render render --engine-dll FantasiaX.dll --engine-clsid {813483B3-15BB-4B55-8875-EC61C5BBED83} ^
                   --voice "Sam (Fantasia X: Vibrato)" --text "Hello" --out x.wav --events x.json
```

`--engine-clsid` is needed because `DllGetClassObject` only answers Fantasia X's own CLSID.
`voiceforge.fantasiax.preview()` / `render()` do this for you (with a temporary FantasiaX.json).

Environment variables: `FANTASIAX_CONFIG` (configuration file instead of the one next to the DLL),
`FANTASIAX_LOG` (log file), `FANTASIAX_TRACE=1` (log every bookmark/UnClaim decision).

## Integration matrix

```
py -X utf8 tools/fantasiax/test/fx_matrix.py [--dll FantasiaX.dll] [--voices sam,mary,mike,truvoice_m1] [--only preset] [--out results.json]
```

About a minute and a half for the 200 renders (4 at a time). Exit code 0 when every render passes:
pass-through byte-identical, effects within the live tolerance above, every event at its dry
position. Last run (FantasiaX 1.1.0, fxdsp 1.1.0): 200/200, 180 of 184 effect renders
sample-exact, the other 4 are "Robot monotone in A" near-ties (3 to 9 samples of 1 LSB; TruVoice 2
samples of 128).

## fxprobe

```
fxprobe enum  --engine-dll DLL --engine-clsid {G}
fxprobe speak --engine-dll DLL --engine-clsid {G} --voice {MODE} --text-file a.txt --text-file b.txt [--reset-after N] [--reset-after-ms T] --out prefix
fxprobe agentsim --engine-dll FantasiaX.dll --engine-clsid {813483B3-...} --voice {MODE} --text-file a.txt [--sink custom|mm] [--speed N] [--pitch N]
```

`--reset-after N` calls `AudioReset` after N mouth events of the first text, `--reset-after-ms T` T ms
after its `TextData` (a whole-utterance chain, such as a Wave Synth mode, raises no mouth event
while it is still making the line). `agentsim` replays MS Agent 2.0's calls through speech.dll's own TTS enumerator. It registers the
engine's class object for its own process only (`CoRegisterClassObject`) and hooks speech.dll's
`RegEnumValueA` import in its own process to list only the probed engine, so nothing is
registered or written. `--sink mm` plays through the sound card (`MMAudioDest`), as Agent does.

fxprobe has no registry write guard (sapi4render has one): use it with the Microsoft and TruVoice
engines, which never write the registry. Base engines that do (none observed) belong in
sapi4render.

## Install for real programs

Only through the elevated PowerShell scripts that `voiceforge.fantasiax.plan_install()` /
`write_install_script()` write (registry layout: `docs/formats/fantasiax.md` section 4.3).
VoiceForge never runs them. Private base engines (`base.dll`) outside the Windows and Program Files
folders are copied into `<target>\bases\`, and base engines with values known to crash the original
engine need `confirm_crash=2` (same section).
