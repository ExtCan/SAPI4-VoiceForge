# Testing with an MS Agent character

The real test of a voice is a real character saying a line. VoiceForge can make the Microsoft Agent installed on this computer show a character (Merlin, Genie, Peedy, Robby, or any other `.acs` in `C:\Windows\msagent\chars`) and let it speak, either with an installed voice or with a sound file that carries its own lip-sync. The Home page shows a tick next to *MS Agent (test with a character)* when this works here.

Running MS Agent this way installs nothing. VoiceForge starts the Agent server through a small helper (`tools\agentspeak`), the character appears for a moment, speaks and leaves. The Agent server itself may stay running afterwards and saves its own settings, as it always does; VoiceForge never writes the registry.

## Two ways to make a character speak

| Way | What happens |
|---|---|
| Text | The character speaks text with a SAPI 4 voice (its TTSModeID): a stock voice, a voice you installed, or a Fantasia X mode. The voice must be installed (see [Building and installing](09-build-and-install.md)). |
| LWV file | The character plays a sound you made in VoiceForge and moves its mouth to the phonemes stored in it. Nothing needs to be installed: any voice, effect, morph or song works. |

The second way is the quickest test: make the sound in VoiceForge, export it as an **LWV** file (a WAV with the words and phonemes inside, the format MS Agent itself uses for lip-synced audio), and let the character play it. Effects that only work offline (singing, prosody transfer, the speech editor's edits) reach a real character this way.

## In the program

- **Speech editor**: after making a line, *Speak in MS Agent* lets the chosen character say it with exact lip-sync, and *Export LWV* saves the file for your own Agent scripts. See [the speech editor](17-speech-editor.md).
- **Effects & Fantasia X** and **Sing**: export the result as LWV, or play it in a character, from those pages. See [Effects and Fantasia X](15-effects-and-fantasia-x.md) and [Singing](16-singing.md).
- **Build & Install** and **Character Voices** give the TTSModeID and a ready-made VBScript/JScript example for a voice you installed; see [Using a character voice in MS Agent](12-character-voice-in-ms-agent.md).

## On the command line

```
voiceforge agent chars
voiceforge agent speak Merlin --text "Hello there!"
voiceforge agent speak Genie --text "I speak with Sam." --tts-mode "{C5C35D60-DA44-11D1-B1F1-0000F803E456}" --language 1033
voiceforge timeline make mary "Hello there, how are you today?" --wav line.wav --lwv line.lwv
voiceforge agent speak Merlin --audio line.lwv
voiceforge agent lwv line.lwv
```

- `agent chars` lists the installed characters; `agent info NAME` shows a character's own voice, language and animations.
- `--tts-mode` is the mode GUID of the voice (Build & Install shows it). A voice must match the character's language: Merlin speaks British English (2057) by default, so a US English voice such as Sam needs `--language 1033`.
- `--pitch` and `--speed` are sent as `\Pit=\` and `\Spd=\` tags, the same values an `.acs` file stores.
- `--audio FILE.lwv` plays a lip-sync file; with a plain WAV the mouth follows the loudness only. Leave `--text` out to show the words stored in the LWV in the balloon.
- `agent lwv FILE` (or `agent lwv-info`) lists the words and phonemes inside an LWV; `agent make-lwv` turns any WAV plus its text into one.
- `--capture DIR` saves pictures of the character window while it speaks, and the output says how many different mouth shapes it showed: a quick way to check that the lip-sync moved the mouth.

## When nothing happens

- **The character does not appear**: MS Agent is not registered on this computer, or another program holds the Agent server in a modal dialog. Close other Agent programs and try again. Only one character speaks at a time.
- **The character appears but says nothing with your voice**: the voice is not installed, its TTSModeID is wrong, or its language does not match the character's (see `--language` above). An LWV file always plays.
- **New words from the Dictionary are not used**: programs read the dictionaries when they start. Close the Agent programs; the Agent server may keep running in the background for a while, so wait or sign out and in.
- **A voice with extreme values crashes the program**: values with a CRASH badge can end the speaking program; see [Extreme values mode](20-extreme-mode.md).

More help: [Troubleshooting](13-troubleshooting.md).
