# Building and installing for MS Agent

MS Agent asks SAPI 4 for voices, and SAPI 4 lists the voice files that sit next to the registered Microsoft engine (`msttssyn.dll`). Installing a voice therefore means copying its `.vce` and `.cfg` into that folder and setting one registry value that makes SAPI 4 read its voice list again. VoiceForge prepares all of it; you run it as administrator. VoiceForge never installs anything on its own.

Before you start, the Microsoft engine must be installed once (run `MS Voices\vSamVoiceInstaller.exe` from the pack). The Home page shows *SAPI 4 runtime* with a tick when the speech runtime MS Agent uses is present.

## 1. Check and save

On **Build & Install**:

1. **Validate** checks the current voice against every rule the original engine relies on. Errors mean the engine would refuse or crash, and VoiceForge will not save or install such a voice. Warnings are advice.
2. **Save .vce...** writes the voice (and its `.cfg` when it has variants) where you choose.
3. **Save project...** writes an editable project folder (`<name>.vfvoice`) with the voice as text, tables and arrays; `voiceforge compile` turns it back into exactly the same voice.
4. **Export .zip...** packs the `.vce`, the `.cfg` and a README with the GUID, to give the voice to someone.

## 2. Install

1. Make sure the voice has its own GUID. A voice that still carries a stock GUID is refused (see [Identity and GUIDs](08-identity-and-guids.md)).
2. Tick **with variants** to install the `.cfg` too, so the effect variants appear as voices of their own.
3. Press **Write install script...** and choose a folder. VoiceForge plans the install and shows it: the modes SAPI 4 will list (name and GUID), each file that is copied, and any warnings. It writes `install_<name>.ps1` and `uninstall_<name>.ps1` there.
4. Press **Copy run command**. Open PowerShell **as administrator**, paste and press Enter. The script checks that it runs as administrator, verifies every file by its checksum, copies them, sets the registry value and records the install.
5. Restart every program that uses MS Agent.

**Open folder** shows the scripts in Explorer.

**Install now (admin)...** installs directly from VoiceForge. It only works when VoiceForge itself was started as administrator; otherwise it tells you to run the script. When it does work, it shows the plan and asks before changing anything.

**Values that crash the engine.** A voice made in [extreme values mode](20-extreme-mode.md) can contain values known to crash the original engine (a reverb preset outside 1 to 7, for example). Inside MS Agent such a crash closes the whole program that speaks, so the plan refuses them at first. VoiceForge then asks twice (*1 of 2*, *2 of 2*); only after two Yes answers does it write the scripts. On the command line the same is `voiceforge install VOICE.vce --confirm-crash 2`.

## 3. Make a character speak with it

Under *Use it in MS Agent*, choose the **Mode** (the voice or one of its variants). The **TTSModeID** box shows its GUID, and the example script loads Merlin and lets him speak with it:

```
Set agent = CreateObject("Agent.Control.2")
agent.Connected = True
agent.Characters.Load "Merlin", "merlin.acs"
Set ch = agent.Characters("Merlin")
ch.TTSModeID = "{...your GUID...}"
ch.Show
ch.Speak "Hello! I am speaking with a VoiceForge voice."
```

Save it as a `.vbs` file and run it with the 32-bit script host (`C:\Windows\SysWOW64\cscript.exe file.vbs`), because MS Agent is a 32-bit component. **VBScript / JScript** switches the language of the example. In your own program the one essential line is `TTSModeID = "{GUID}"`; without it MS Agent picks a voice by the character's language and gender.

SAPI 4 tags work inside the spoken text: `\Pit=150\` (pitch in Hz), `\Spd=200\` (words per minute), `\Rst\` (back to normal), `\Chr="Tag"\` (a variant's text tag).

## Double Agent

Double Agent (an open-source replacement for MS Agent on current Windows; its installer is in the Beginner Pack's `Programs` folder) uses the same `TTSModeID` property and the installed SAPI 4 voices, so a voice installed as above is expected to work there too. This has not been tested here. If Double Agent does not list the voice, check that the SAPI 4 runtime is installed and that the install script ran (it sets the registry value that refreshes the voice list).

## Uninstalling

Run `uninstall_<name>.ps1` the same way as the install script. It removes the files, restores anything the install replaced and refreshes the voice list. The list **Installed custom voices** shows what VoiceForge installed on this computer; select one and press **Write uninstall script...** to make a fresh uninstall script for it.

Everything an install changed is recorded in `%ProgramData%\VoiceForge\installed`, with backups in `%ProgramData%\VoiceForge\backup`.
