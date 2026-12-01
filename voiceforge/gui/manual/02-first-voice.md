# Your first voice in five minutes

This walk-through makes a child's voice from Mary, saves it, installs it and lets Merlin speak with it. Every step uses only the mouse.

## 1. Design it

1. Open the [Designer](page:designer).
2. In **Preset**, choose `child` and press **Load preset**. Because *use the preset's base voice* is ticked, the base voice switches to Mary, and the sliders move: pitch x1.70, vocal tract 1.22, a little faster and brighter.
3. Type a name in **New name**, for example `Kiddo`.
4. Press **Preview A/B**. The status bar shows the job; the vocal-tract change takes about half a minute. When it is done you hear the new voice. **A** plays Mary, **B** plays Kiddo.
5. Not quite right? Move a slider (try **Pitch** 1.5 or **Vocal tract** 1.15) and press **Preview A/B** again. The design is applied again (the vocal-tract part takes its half minute each time); A, the unchanged base voice, is remembered.
6. Press **Keep as new voice**. Kiddo is now open (with a star: not saved yet) and is the current voice of the other pages.

> **Tip:** The report under the players lists what the design changed. A line in orange is a warning, for example a value outside the recommended range; the voice still works.

## 2. Check its identity

Open [Identity](page:identity). The name is Kiddo and the **Mode GUID** is new: designed voices always get fresh GUIDs, so Kiddo can live next to Mary. You can set the speaker and style text here; they do not change the sound.

## 3. Save it

Open [Build & Install](page:build), press **Validate** (it should say OK), then **Save .vce...** and choose where to save `Kiddo.vce`, for example in your Documents. VoiceForge writes `Kiddo.vce` and `Kiddo.cfg` (the `.cfg` holds the effect variants Kiddo inherited from Mary, renamed and with new GUIDs).

## 4. Install it

Installing copies the files next to the Microsoft engine and tells SAPI 4 to read its voice list again. That needs administrator rights, so VoiceForge writes a script and you run it.

1. On Build & Install, leave *with variants* ticked and press **Write install script...**. Choose a folder; VoiceForge writes `install_Kiddo.ps1` and `uninstall_Kiddo.ps1`, and the plan appears in the box: the modes SAPI 4 will list and every step.
2. Press **Copy run command**.
3. Open PowerShell **as administrator** (right-click the Start button, *Terminal (Admin)*), paste the command and press Enter.
4. Restart any program that uses MS Agent; it reads the voice list when it starts.

Keep `uninstall_Kiddo.ps1`: running it the same way removes Kiddo again and puts everything back.

## 5. Let Merlin speak with it

1. In the box *Use it in MS Agent* on Build & Install, the **TTSModeID** is Kiddo's GUID. Press **Copy script** to copy the example.
2. Paste it into Notepad and save it as `kiddo.vbs`.
3. Run it with the 32-bit script host, because MS Agent is a 32-bit component: `C:\Windows\SysWOW64\cscript.exe kiddo.vbs`.

Merlin appears and says his line with Kiddo's voice. In your own programs, the one line that matters is `Character.TTSModeID = "{...}"` with the GUID from Build & Install.

## What next

- [Designing voices](designing) explains every slider.
- [Variants and effects](variants-and-effects) adds a whisper or a radio version of Kiddo.
- [Adapting a voice to your own](adapting) makes a voice that sounds like you.
