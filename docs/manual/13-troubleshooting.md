# Troubleshooting

When something goes wrong, VoiceForge shows a message with one line about what happened. **Show details** opens the technical details, and **Copy details** copies everything for a bug report.

## Starting VoiceForge

**"VoiceForge needs Python 3.9 or newer with numpy"**: VoiceForge.exe looks for Python in the `VOICEFORGE_PYTHON` environment variable, a `VoiceForge.ini` next to the exe, the `py` launcher, the registry and the PATH. Install Python from python.org, then run `py -m pip install numpy` in a command prompt.

**"VoiceForge needs the numpy package"**: the message names the Python it found and the exact command that installs numpy for it.

**Python is installed somewhere unusual**: create `VoiceForge.ini` next to VoiceForge.exe with

```
[python]
path=C:\path\to\python.exe
```

**"VoiceForge stopped while starting"**: the message shows the last lines of `%TEMP%\VoiceForge-launch.log`. The same program can also be started from a command prompt in the VoiceForge folder with `py -m voiceforge gui`, which prints any error.

**"VoiceForge.exe must stay in the VoiceForge folder"**: the exe was copied somewhere else. Put it back next to the `voiceforge` folder and make a shortcut instead.

## Engines and previews

**The Home page shows a cross next to Microsoft engine**: previews then use the offline python path, which is close but not identical, and Adapt is not available. The engine bridge (`tools\sapi4render\sapi4render.exe`) needs Windows and either the installed Microsoft engine or the unpacked pack. Press **Check again** on Home after installing.

**The preview sounds different from MS Agent**: check that *Speak with* says *Best available* or *Original engine* and that the report names the `engine` or `hybrid` path. The python path uses VoiceForge's own intonation.

**A note says a rate or pitch request was ignored**: the engine accepts speeds from 30 words per minute to three times the base speed and pitches from half to double the base pitch; requests outside are ignored, as in MS Agent.

## Sound

**No sound**: check the Windows output device and volume. VoiceForge plays through the Windows default device.

**"No microphone or other recording device was found"**: plug in a microphone, or check *Settings > System > Sound > Input*. You can always record with another program and load the WAV file instead.

**"The recording is silent"**: the microphone is muted, unplugged or set to the wrong input. The level meter in the recorder should move while you speak.

**Very quiet takes**: move closer to the microphone or raise its level in the Windows sound settings; the recorder warns below about -30 dBFS.

## Saving and installing

**"has validation errors and was not saved"**: the voice breaks a rule of the engine. The message lists the problems; usually the last edit caused them. Close the voice without saving and start from the saved version, or report the details.

**"carries the GUID of the installed stock voice"**: give the voice its own GUID on **Identity** (tick *give it a new GUID*), then write the install script again.

**The voice does not appear in MS Agent**: run the install script as administrator (not just a file copy); restart the program that uses MS Agent; make sure the Microsoft engine is installed (`MS Voices\vSamVoiceInstaller.exe`).

**It appears twice, or the old voice speaks**: two installed voices share a GUID. Give one of them a new GUID and install it again; the install plan refuses duplicates it can see.

**"running scripts is disabled on this system"**: use the command from **Copy run command**; it includes `-ExecutionPolicy Bypass` for this one script.

**Mary or Mike is no longer the default voice**: your voice has a higher preference value; the install plan warns about it.

## Extreme values, words and MS Agent

**A red EXTREME badge in the status bar**: [extreme values mode](20-extreme-mode.md) is on (View > Extreme values). Sliders then reach past the normal limits; turn it off the same way.

**"the engine crashed for this text"** while previewing: the value has a CRASH badge and the original engine crashes on this sentence. Only that render ended; VoiceForge keeps running. Choose a value without the badge, or keep it for WAV export only.

**The install asks twice about values that crash the engine**: see [Building and installing](09-build-and-install.md#2-install). Answer No to keep the voice out of MS Agent.

**A word from the Dictionary is still said the old way**: the engine reads its dictionary when a program starts. For Microsoft voices run the install script as administrator after your edits; for TruVoice run the script once. Then close every program that speaks with the engine. See [the Dictionary](19-dictionary.md).

**A TTS3000 test is silent**: the pronunciation uses a code the engine does not know, and it silences the whole sentence. Start from **Look up** and change one sound at a time.

**The MS Agent character does not appear or does not speak**: see [Testing with an MS Agent character](21-ms-agent-testing.md#when-nothing-happens).

**A page says it is not part of this copy of VoiceForge yet**: that page's module is missing from this copy; the rest works, and the page names the command line equivalent.

## Cancelling and stuck jobs

**Cancel** in the status bar stops waiting for the running job. A step that runs inside the original engine finishes in the background and its result is thrown away. An MS Agent character that is speaking or singing stops and goes away within about two seconds. If the program seems stuck, wait for the job in the status bar; a formant change takes up to half a minute, adaptation about a minute or more.

## Where to look

- Settings and scratch files: `%LOCALAPPDATA%\VoiceForge` (`gui_settings.json` holds the theme and the recent list; deleting it resets them).
- A crash report from start-up: `%LOCALAPPDATA%\VoiceForge\gui_crash.log`.
- Install records and backups: `%ProgramData%\VoiceForge`.
