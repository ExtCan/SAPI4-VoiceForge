# Identity and GUIDs

Programs see a voice through a few header fields: its name, gender, age, a speaker and a style description, its base pitch and speed, and its **mode GUID**. The [Identity](page:identity) page edits them for the current voice.

## Editing

1. Change the fields.
2. Press **Apply**. VoiceForge checks every value first; if the voice would become invalid, nothing changes and a message says why. **Revert** shows the voice's current values again.
3. The box on the right lists every field that changed, with its old and new value, and the voice the change went to (a stock voice is copied first, with new GUIDs). Save the voice to keep it.

| Field | Meaning |
|---|---|
| Name | The mode name SAPI 4 and MS Agent list. Up to 261 characters that the Windows ANSI code page can represent. |
| Gender | male, female or neutral. Programs can choose a voice by gender; the sound does not change. |
| Age | The SAPI 4 age value: 1 baby, 3 toddler, 6 child, 14 adolescent, 30 adult, 70 elderly (any number 0 to 200 works). |
| Speaker, Style | Free descriptions. |
| Base pitch | The default pitch in Hz (30 to 1000). The engine scales the whole intonation from it. |
| Base speed | A reference speed in words per minute; see below. |
| Mode GUID | The voice's identity for MS Agent. |

## Base pitch

Changing the base pitch makes the voice speak higher or lower by default. MS Agent's pitch setting and the `\Pit=...\` tag are relative to it. For changes of more than about a third of an octave, use the Designer's **Pitch** slider instead: it also rescales the recorded pitch periods so the engine can reach the new pitch cleanly.

## Base speed and "retime"

The base speed is a reference: the engine compares requested speeds with it. On its own, changing it does **not** change how fast the voice normally talks; it changes how absolute speed requests (`\Spd=...\`, a character's speed) are understood. Tick **retime** to really change the tempo: every sound's planned duration is scaled so that the voice speaks at the new speed, and the base speed is set to the speed actually reached.

## GUIDs

Every voice and every variant with a mode of its own has a GUID, a number such as `{70B34BD6-FDAE-4C7A-A370-E355CB36074D}`. MS Agent picks a voice by it (`Character.TTSModeID`), and SAPI 4 can only list one voice per GUID.

- Voices made in the Designer, by Adapt or with Duplicate always get fresh GUIDs.
- The stock voices are never changed: the first edit of Sam, Mary or Mike makes a copy named `<Name> Custom` with fresh GUIDs.
- Tick **give it a new GUID** when you want two versions of a voice installed side by side, for example an older and a newer Kiddo. The variants get new GUIDs too.

**Copy** puts the GUID on the clipboard. [Build & Install](page:build) shows the GUID of every mode, with example scripts.
