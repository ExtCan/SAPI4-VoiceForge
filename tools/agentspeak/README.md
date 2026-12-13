# agentspeak — drive the MS Agent 2.0 server from the command line

A small 32-bit Windows console program that talks to the installed Microsoft Agent server
(`AgentSvr.exe`) over COM. It loads a character, shows it, makes it speak text with any SAPI 4 TTS
mode or play a `.wav` / `.lwv` sound file (see `docs/formats/lwv.md`), waits until Agent reports the
request complete, can capture the character as PNG frames while it talks, then hides and unloads it.
The Python package uses it through `voiceforge.agent.msagent` (the "Test in MS Agent" feature).

It never writes the registry. Starting the Agent server may make Agent update its own per-user
settings, which is normal Agent behaviour.

## Files

| File | What |
|---|---|
| `agentspeak.cpp` | The program. Agent interfaces declared in vtable order from the type library inside AgentSvr.exe (IAgentEx, IAgentCharacterEx, IAgentNotifySinkEx, IAgentBalloonEx). |
| `build.cmd` | Builds `agentspeak.exe` with MSVC x86 (`vcvars32.bat`). |
| `evidence.py` | Developer script: runs a fixed set of lip-sync tests in Agent and writes a summary plus contact sheets (needs Pillow for the sheets). |

## Build

```
build.cmd                     (from Git Bash: cmd //c build.cmd, or PowerShell: cmd /c build.cmd)
build.cmd agentspeak_dev      builds agentspeak_dev.exe instead (leaves a running agentspeak.exe alone)
```

`voiceforge.paths.tool_exe('agentspeak')` builds it on demand when MSVC is installed.
`%VOICEFORGE_AGENTSPEAK%` points the Python side at another build.

## Usage

```
agentspeak version
agentspeak info  --char Merlin
agentspeak speak --char Merlin --text "Hello!"
agentspeak speak --char Genie  --text "Hi" --tts-mode {C5C35D60-DA44-11D1-B1F1-0000F803E456} --language 1033 --pitch 120 --speed 160
agentspeak speak --char Peedy  --audio hello.lwv --capture frames --capture-ms 30
```

| Option | Meaning |
|---|---|
| `--char NAME\|PATH` | a character in `%WINDIR%\msagent\chars` (".acs" optional) or an .acs path |
| `--text T`, `--text-file F` | what to say (UTF-8 file); with `--audio` the balloon text (empty: Agent shows the words stored in an LWV) |
| `--audio FILE` | `.wav` / `.lwv` (the full path is passed to Agent as is; the LWV player opens it with the ANSI API inside AgentSvr.exe, so it must fit the ANSI code page and be visible outside a packaged host. `msagent.speak` takes care of both, see `docs/formats/lwv.md` §9) |
| `--tts-mode {GUID}` | SAPI 4 TTS mode for the text (`IAgentCharacterEx::SetTTSModeID`) |
| `--language ID` | character language (needed when the mode's language differs, e.g. 1033) |
| `--pitch HZ`, `--speed WPM` | prepended as `\Pit=n\` / `\Spd=n\` tags (TTS only) |
| `--x X --y Y` | screen position of the character |
| `--fast-show`, `--anim NAME` | show without the Showing animation; play an animation before speaking |
| `--keep` | leave the character loaded and visible |
| `--no-sound-fx`, `--balloon-off` | character sound effects off; word balloon off |
| `--pre-ms N`, `--hold-ms N` | pause after Show (default 300) and after speaking (default 300) |
| `--capture DIR` | save `frame_NNNN.png` of the character every `--capture-ms` (default 50) ms, at most `--capture-max` (400) frames, in phases pre/speak/post |
| `--capture-pad L,T,R,B` / `--capture-screen` | grab a screen rectangle grown by the pads (e.g. to include the balloon) instead of the character window. Screen captures contain whatever is behind the character. |
| `--timeout S` | stop the Speak request (`StopAll`, exit code 6) after S seconds (default 60). `msagent.speak` raises it to the sound's length + a margin, so long audio is not cut off |
| `--clsid {GUID}` | another Agent-compatible server |
| `--stop-event NAME` | a named Windows event (made by the caller). Once it is set, agentspeak stops the character (`StopAll`), hides it and exits with code 7. VoiceForge's Cancel button uses it (version 1.1 and later) |

Default capture renders the character's own window with `PrintWindow(PW_RENDERFULLCONTENT)` (found
as the visible AgentSvr.exe top-level window with the character's rectangle), so the frames show the
character on black and nothing from the desktop. Frames are kept in memory while the character talks
and written afterwards. The character rectangle is read once after Show and then follows the
server's Move/Size notifications (the server can block calls for over a second while it streams an
LWV).

Output: JSON lines on stdout. Events: `loaded`, `character` (name, description, guid, tts_mode,
tts_speed, tts_pitch, size, language, animations), `speak`, Agent notifications `RequestStart`,
`RequestComplete` (with hr), `VisibleState`, `BalloonVisibleState`, `BookMark`, and `capture`
(`t_ms`, phase, file, rect, `diff` = mean absolute RGB change from the previous frame). The last line
is the summary: `ok`, `speak_req`, `hr`, `show_ms`, `speak_ms`, `captures`, `capture_source`,
`capture_failures`, `bookmarks`, `character`. Times are milliseconds since the program started.

Exit codes: 0 ok, 2 usage, 3 Agent server unavailable, 4 character load failed, 5 request failed,
6 timeout, 7 stopped through `--stop-event`.

## Verified (MS Agent 2.0, Windows 11)

Merlin, Genie, Robby and Peedy; stock TTS, Microsoft Sam via `--tts-mode`, TruVoice, generated LWV
files at 8000–44100 Hz and plain WAV. `evidence.py` results are summarised in `docs/formats/lwv.md` §7.
