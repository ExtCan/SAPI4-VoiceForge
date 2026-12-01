# Using a character voice in MS Agent

An MS Agent character speaks with a SAPI 4 voice. Three things decide what it sounds like:

1. **which voice** (the TTS mode, identified by a GUID: the *TTSModeID*);
2. the **pitch** and **speed** stored in the character file (`.acs`), which MS Agent passes to the engine;
3. any **tags** in the text the character speaks.

The **6 Use in MS Agent** tab of **Character Voices** shows all three for the current character, each with a **Copy** button, plus an example script. The values are computed from the current settings, so they are there before you build; after a build the tab says so.

## The fields

- **TTSModeID**: the GUID of the character's voice. It goes into `Character.TTSModeID` in a script, or is chosen as the character's voice in the character editor.
- **Voice (mode)**: the name SAPI 4 programs list for that voice, to find it in lists.
- **.acs Pitch / Speed**: the pitch and speed of the character, for the voice settings stored in the `.acs`.
- **Tag prefix**: the same pitch and speed as SAPI tags, for the start of every `Speak` text when you cannot change the `.acs`.

What the values mean depends on the engine:

- **TruVoice**: Pitch is in Hz (50 to 400) and Speed in words per minute (50 to 250). A character installed as a new engine has its own TTSModeID, and its Pitch and Speed are the defaults built into it, so a character file that uses those values gives exactly the designed voice.
- **TTS3000**: the TTSModeID is the one of the stock voice of that language and gender (a patched voice replaces it when installed). Pitch and Speed are SAPI values that the L&H wrapper turns into one of 9 steps each. For a patched voice they are the engine defaults: leave the character at those values, because pitch and speed are already built into the voice.

## Before you start

- A **settings-only** TTS3000 character needs nothing installed: it is the stock voice with other Pitch and Speed values.
- Any other character must be **installed** first: on **5 Build & install** press **Write install script...**, then run the script in PowerShell as administrator, and restart the programs that use MS Agent. The **Library** lists the installed SAPI 4 voices under *Installed SAPI 4 voices*; a TruVoice character installed as a new engine appears there as *<name> (VoiceForge)*.
- MS Agent itself must be installed (on current Windows, Double Agent can stand in for it; see [Building and installing](09-build-and-install.md#double-agent)).

## Set the voice in the character file

The Microsoft Agent Character Editor stores the voice of a character (its TTS mode), a speed and a pitch in the `.acs` file. Choose the character's voice there and enter the Pitch and Speed from the tab, then build the `.acs` again. Characters made this way speak with the voice wherever they are used, without any script changes. (VoiceForge has not been tested with the Character Editor itself; the values are the ones MS Agent passes to the engine.)

## Set the voice from a script

If you cannot or do not want to edit the `.acs`, set the voice when the character is loaded and put the tag prefix in front of what it says. The example on the tab does exactly that with Merlin:

```
Set agent = CreateObject("Agent.Control.2")
agent.Connected = True
agent.Characters.Load "Merlin", "merlin.acs"
Set ch = agent.Characters("Merlin")
ch.TTSModeID = "{...the TTSModeID from the tab...}"
ch.Show
ch.Speak "\Pit=69\ \Spd=120\ Hello! This is my new voice."
```

Copy it with **Copy script**, save it as a `.vbs` file and run it with the 32-bit script host, because MS Agent is a 32-bit component: `C:\Windows\SysWOW64\cscript.exe hello.vbs`. **Example script** switches between VBScript and JScript.

MS Agent's `Character.Pitch` and `Character.Speed` properties only report the values stored in the `.acs`; they cannot be changed from a script. Use the tags for that.

## Tags

SAPI 4 tags are control words between backslashes inside the spoken text:

- `\Pit=n\` sets the pitch, `\Spd=n\` the speed (in the units of the engine, see above);
- `\Rst\` sets everything back to normal;
- TruVoice also understands `\Pau=n\` (a pause of n milliseconds), `\Emp\` (stress the next word) and `\Vol=n\` (volume).

Put a **space between two tags**: `\Pit=180\ \Spd=152\ Hello`. The TTS3000 wrapper reads two tags written back to back with a doubled backslash, `\Pit=180\\Spd=152\`, as an escaped backslash and speaks "Spd=152" aloud. TruVoice accepts both forms (checked here by rendering both); the prefixes VoiceForge shows always work with their engine.

Prefer the `.acs` values: they give exactly the voice of the preview. Tags come close but are not identical:

- **TTS3000**: the tags select the same pitch and speed steps, but the engine times the sentence differently. In VoiceForge's measurements the length differed by up to about 5 % (Japanese) and typically by less than 3 % (French, German, Korean).
- **TruVoice**: a sentence has the same length, but the intonation differs slightly (about 3 Hz on average in VoiceForge's measurements).

## When it does not work

- **The character speaks with its old voice.** The TTSModeID is not set, has a typo, or the voice is not installed. Copy the GUID again from the tab, check the Library's installed voices and restart the program.
- **A TTS3000 character sounds like the stock voice.** A patched voice was built but not installed, or a settings-only character is used without its Pitch and Speed.
- **The character says "Spd" or "Pit" aloud.** Two tags are written back to back without a space (TTS3000).
- **Pitch changes only in big jumps (TTS3000).** The L&H wrapper knows 9 steps per voice. Build a patched voice for finer steps.
- **A TruVoice character is missing after the install.** The install script was not run as administrator, or the program was not restarted. Run the script again in an elevated PowerShell.
- **You want the stock voice back.** Run the `uninstall_<name>.ps1` script that was written next to the install script.

To hear a character speak with the voice before you write any script, see [Testing with an MS Agent character](21-ms-agent-testing.md). Words the engine says wrongly can be fixed in [the Dictionary](19-dictionary.md); TruVoice reads it for every character that uses TruVoice.

More help: [Character voices with TTS3000](10-character-voices-tts3000.md), [Character voices with TruVoice](11-character-voices-truvoice.md), [Troubleshooting](13-troubleshooting.md).
