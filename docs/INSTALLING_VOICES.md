# Installing VoiceForge voices for MS Agent (and other SAPI 4 programs)

A voice you build with VoiceForge is a normal SAPI 4 voice of the original 1999 engines:

* a **Microsoft voice** is a `.vce` file (plus an optional `.cfg` with character variants such as
  "in Hall" or "Whisper") that the original `msttssyn.dll` loads;
* an **L&H TTS3000 voice** is a modified voice-font DLL (`Engvm160.dll`, ...) that replaces an
  installed one.

You do **not** need to install anything to listen to a voice: VoiceForge renders it with the original
engine straight from its file (section 1). You only install it when MS Agent characters (or another
SAPI 4 program) should speak with it (sections 2 to 5).

Installing needs administrator rights, because the voice goes into the engine's folder under
`Program Files` and SAPI 4's voice cache lives in `HKEY_LOCAL_MACHINE`. VoiceForge never does that
silently. It writes a PowerShell script that you read and run yourself, or it installs from Python
only when you call `apply(plan, confirm=True)` in an elevated process.

---------------------------------------------------------------------------------------------------

## 0. Prerequisites

From the pack, in the order of `_READ ME BEFORE YOU DO ANYTHING.txt`:

1. `Programs\MASH and MSAgent Installer.exe`: MS Agent itself and the SAPI 4 runtime (speech.dll)
   that MS Agent uses to find voices.
2. `Voices\MS Voices\vSamVoiceInstaller.exe` (or Mary/Mike): installs the Microsoft engine
   `msttssyn.dll`. A custom Microsoft voice needs this engine; it does not need Sam, Mary or Mike.
3. For L&H voices: the language installer from `Voices\Character Voices (Run These First)\`, then
   the matching `AgtX....exe` from `Voices\DLL Installers for Character Voices (Run these after)\`
   (MS Agent's user interface in that language; MS Agent needs it before a character can speak
   that language).

Check what is there with Python:

```python
from voiceforge import paths, install
paths.installed_ms_engine_dir()      # folder of the registered msttssyn.dll, or None
paths.sapi4_runtime_dll()            # speech.dll of the SAPI 4 runtime, or None
install.list_custom_installed()      # custom voices already installed
```

---------------------------------------------------------------------------------------------------

## 1. Listen first, without installing

```python
from voiceforge.engines import sapi4
r = sapi4.render('Hello, I am Bob.', voice_file='bob.vce', out_wav='bob.wav')
r = sapi4.render('Hello.', voice_file='bob.vce', voice='Bob in Hall')    # a variant from bob.cfg
r = sapi4.render_voice_file(my_msvoice, 'Hello.')                       # an in-memory MSVoice
```

or `tools\sapi4render\sapi4render.exe render --voice-file bob.vce --text "Hello" --out bob.wav`.

This loads `msttssyn.dll` directly and points it at the folder of `bob.vce`. Nothing is registered
or copied, and the registry is never written. It works **without the SAPI 4 runtime**: when no engine
is installed, the copy of `msttssyn.dll` inside the unpacked pack is used
(`docs/formats/sapi4.md` §3). The audio is exactly what MS Agent would play after the install.
L&H voice DLLs can be auditioned the same way with
`sapi4.render(text, voice='Adult Male #1 British English (L&H)', lh_voice_dll={'{227A0E41-A92A-11D1-B17B-0020AFED142E}': 'my_Engvm160.dll'})`.

---------------------------------------------------------------------------------------------------

## 2. Installing a Microsoft voice

### 2.1 Plan

```python
from voiceforge import install
plan = install.plan_install_ms('bob.vce')          # also takes bob.cfg if it sits next to it
print(plan.describe())
```

`plan_install_ms` changes nothing. It checks the voice against the voices already installed:

| Check | Why |
|---|---|
| every mode GUID (voice and variants) is new, non-null and unique | the engine lists duplicates twice and always selects the first one, so your voice would be unreachable |
| the file name is not a stock file (`sam.vce`, `female.vce`, `male.vce`, `*.cfg`, ...) | stock voices are never overwritten |
| a file with the same name holds the same voice (re-install, see below) or `replace=True` (backup + replace) | protects other custom voices |
| the target path is representable in the ANSI code page | the engine opens voices with ANSI file APIs |
| every `.cfg` variant has its base voice | a variant whose base GUID is not enumerated is silently dropped |
| PREFERRED changes | a voice whose `preference` rank beats Mary/Mike becomes the default voice of its gender for programs that ask for "a female/male voice" |
| display-name clashes | MS Agent selects by GUID, other programs may select by name |

`plan.errors` must be empty; `plan.warnings` are for information. `plan.modes` lists the TTS modes
that will appear, with their GUIDs. An `MSVoice` object can be passed instead of a path: it is saved
to a staging folder in the VoiceForge work directory first. Always give a new voice fresh GUIDs:
`MSVoice.clone()` does that by default, and so does the "give the voice a new GUID" box on the
Identity page of VoiceForge Studio. A project decompiled from Sam/Mary/Mike keeps the stock GUIDs,
so the plan refuses it until it has new ones.

**Re-installing** a voice (same mode GUID, so the same install record) replaces the earlier install
instead of stacking on top of it:

* the files the first install put there are VoiceForge's own copies: they are replaced without a
  backup, and the backup of a file that the *first* install replaced is kept (it stays the original);
* files of the earlier install that the new one does not bring (a `.cfg` left out with `cfg=False`
  / `--no-cfg`, or a renamed file) are removed, or the original they had replaced is put back;
* so the uninstall afterwards always returns the engine folder to the state before the first
  install.

File names are compared case-insensitively, like Windows does: installing `casevoice.vce` over an
existing `CaseVoice.vce` writes (and later restores) `CaseVoice.vce`.

### 2.2 Install with the generated script (recommended)

```python
install.write_install_script(plan, 'install_bob.ps1')
install.write_uninstall_script(plan, 'uninstall_bob.ps1')     # keep it: it removes the voice again
```

Open **PowerShell as administrator** and run

```
powershell -NoProfile -ExecutionPolicy Bypass -File .\install_bob.ps1
```

The script starts with `#Requires -RunAsAdministrator` and checks the administrator role again. It
then:

1. backs up any file it is about to replace that VoiceForge did not install itself to
   `%ProgramData%\VoiceForge\backup\<id>\` (an existing backup there is never overwritten);
2. checks the SHA-256 of `bob.vce` (and `bob.cfg`) against the plan, copies them into the engine's
   folder (normally `C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS`) and
   checks the copies;
3. sets `HKLM\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine\{E0725551-286F-11d0-8E73-00A0C9083363}\Dirty = 1`.
   SAPI 4 caches the engine's voice list and only rebuilds it when `Dirty` is set, so without this
   step the new voice stays invisible to MS Agent;
4. records what it did in `%ProgramData%\VoiceForge\installed\<id>.json`.

It stops at the first error. Every path and name in it is a single-quoted literal you can read
before running it; quote characters in them (including the typographic `’` `‘` `‚` `‛`, which
PowerShell also treats as quotes) are escaped. A name or path with control or invisible formatting
characters is embedded base64-encoded instead, and shown as `\uXXXX` in the comments.

### 2.3 Or from Python

In an **elevated** Python:

```python
install.apply(plan, confirm=True)
```

`apply` refuses without `confirm=True`, refuses in a non-elevated process, refuses plans with errors,
and, if a step fails, puts every file it had changed so far back as it was (it keeps a copy of each
file before overwriting or deleting it). The VoiceForge CLI follows the same rule:
`voiceforge install bob.vce` writes the script, and only `--apply` installs directly.

### 2.4 Check

After a restart of the program that should use it (MS Agent caches voices per process):

```
tools\sapi4render\sapi4render.exe list            (the new modes appear among the Microsoft ones)
```

---------------------------------------------------------------------------------------------------

## 3. Making an MS Agent character speak with it

MS Agent selects a character's voice by **TTS mode GUID**. Set `TTSModeID` to the GUID that
`plan.describe()` printed (`install.ms_agent_snippet(guid)` writes the code for you):

```vbscript
Set agent = CreateObject("Agent.Control.2")
agent.Connected = True
agent.Characters.Load "Merlin", "merlin.acs"
Set ch = agent.Characters("Merlin")
ch.TTSModeID = "{874889B5-203F-4883-9823-5EE533437B38}"
ch.Show
ch.Speak "Hello! I am speaking with a VoiceForge voice."
```

```javascript
var ch = agent.Characters("Merlin");
ch.TTSModeID = "{874889B5-203F-4883-9823-5EE533437B38}";
```

* A variant (e.g. "Bob in Hall") has its own GUID; set that one to get the effect.
* Without `TTSModeID` MS Agent picks a voice from the character's language and gender (the default
  is stored in the `.acs` file). All Microsoft voices are US English (LANGID 0x0409), so the
  character's `LanguageID` must be US English. A voice with a high `preference` becomes the voice
  those characters get.
* SAPI 4 tags work inside `Speak` text: `ch.Speak "\Pit=150\ High \Spd=220\ and fast \Rst\ normal"`.
* Scripting tools that list "TTS modes" (MASH and others in `Programs\`) show the voice by name once
  `Dirty` has been refreshed and the tool restarted.

### Double Agent

Double Agent (`Programs\DoubleAgent_x86_Installer.msi`, an open-source MS Agent replacement for
modern Windows) also speaks with SAPI 4 voices through the installed SAPI 4 runtime, and it uses the
same `TTSModeID` property. So a voice installed as above is expected to work there as well. This has
not been tested with Double Agent on this machine. If Double Agent does not list the voice, check that
the SAPI 4 runtime is installed (`paths.sapi4_runtime_dll()`) and that `Dirty` was set. Double Agent
also supports SAPI 5 voices; VoiceForge voices are SAPI 4 only.

---------------------------------------------------------------------------------------------------

## 4. Uninstalling a Microsoft voice

Run the `uninstall_bob.ps1` written next to the install script (as administrator), or plan it from
the install record:

```python
plan = install.plan_uninstall_ms('Bob')          # name, GUID, file name or record id
install.write_install_script(plan, 'uninstall_bob.ps1')
```

The uninstall deletes the installed files, puts back any file the install had replaced (and then
deletes that backup), sets `Dirty` again and removes the install record. Stock files are never
deleted. The `uninstall_bob.ps1` written next to an install script undoes the voice as a whole, so
after a re-install it is the newest one that counts. A voice that was copied
in by hand, without a record, is found by `list_custom_installed()` and can be removed the same way.

---------------------------------------------------------------------------------------------------

## 5. Replacing an L&H TTS3000 voice DLL

L&H voices are fixed registry entries: each voice CLSID (`HKCR\CLSID\{...}\MiscInfo\Name`) points
at a voice DLL in `%WINDIR%\Lhsp\Voice`. A modified voice (from `voiceforge.lh.voicefont.VoiceFont.save()`)
therefore **replaces** that file:

```python
plan = install.plan_install_lh('my_Engvm160.dll', voice='eng/male')   # or a CLSID / mode name
print(plan.describe())
install.write_install_script(plan, 'install_lh.ps1')
install.write_uninstall_script(plan, 'restore_lh.ps1')
```

* The plan checks that the new DLL is a 32-bit DLL with the voice-font exports **and the same
  export ordinals** as the original; the L&H TTS manager imports them by ordinal.
* It also reads the DLL's registration block (voice CLSID, language, gender) and refuses a voice
  of another language or gender: the German front end driving an English voice font speaks
  garbled German. `force=True` installs it anyway (with a warning). Without `voice=` the target
  voice is the one the registration block names, so the file can be called anything.
  `install.lh_dll_identity(dll)` shows what a DLL says it is.
* The original DLL is backed up once to `%ProgramData%\VoiceForge\backup\lh-eng-male\`. A later
  replacement keeps that first backup, so it always stays the pristine original.
* Close every program that speaks with L&H voices first: a loaded DLL cannot be replaced.
* `install.plan_restore_lh('eng/male')` puts the original back.

The mode keeps its name and GUID ("Adult Male #1 British English (L&H)"), so characters that already
use it simply sound different. No `Dirty` refresh is needed.

---------------------------------------------------------------------------------------------------

## 6. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| The voice does not appear in MS Agent | `Dirty` not set (run the script, not just a file copy); the program was not restarted; the voice went into another folder than the registered `msttssyn.dll` (check `paths.installed_ms_engine_dir()`) |
| It appears twice / the old voice speaks | duplicate mode GUID: clone with fresh GUIDs (`MSVoice.clone()`, or Studio's Identity page "give the voice a new GUID"); the plan refuses duplicates |
| An L&H voice speaks gibberish after a replacement | a voice DLL of another language was installed with `force=True`; restore the original (`plan_restore_lh`) |
| A variant is missing | its `.cfg` base GUID does not match the `.vce` (the plan warns), or its `version` is not 1 |
| Mary or Mike is no longer the default | your voice has a higher `preference` (the plan warns); set it to 0 |
| "running scripts is disabled" | use `-ExecutionPolicy Bypass` as shown, from an elevated PowerShell |
| L&H copy fails with "file in use" | close MS Agent applications (and any SAPI 4 program) and run the script again |
| Paths with special characters | the engine is ANSI inside; keep voice folders and file names representable in the system code page |

Everything an install changed is listed in `%ProgramData%\VoiceForge\installed\*.json`, with the
backups next to it in `%ProgramData%\VoiceForge\backup\`.
