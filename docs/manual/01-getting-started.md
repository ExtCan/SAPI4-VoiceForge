# Getting started

VoiceForge makes new voices for the speech engines of 1999 that Microsoft Agent characters (Merlin, Genie, Peedy, Robby and your own) talk with. A voice made here is a real engine voice: the original engine loads it, so once it is installed, any MS Agent character can speak with it.

There are two families of voices:

- **Microsoft voices** (Sam, Mary and Mike, engine `msttssyn.dll`). VoiceForge can take them completely apart, change anything and build new voices with their own name and GUID. Most pages of this program are about them.
- **L&H voices** (TTS3000 in nine languages, and TruVoice, the American English engine behind Genie, Merlin, Peedy and Robby). These are edited on the **Character Voices** page.

VoiceForge also has a voice engine of its own, the **Wave Synth** (under **Synth voices**): robots, game consoles, vocoders and other voices made of waveforms and noises. See [Wave Synth](22-wave-synth.md).

> **Tip:** Hover over any button, slider or box for a moment: every control has a tooltip that says what it does, its range and a typical value. The **?** button in the top right corner of each page opens the part of this manual that belongs to it (F1 does the same).

## One-time setup

VoiceForge does not ship the original engines' word lists or pronunciations. The *offline pronunciation data* (how the Microsoft engine reads English words, numbers and abbreviations) is therefore built once, on your computer, from your own copy of the Microsoft engine. It takes a few minutes and installs nothing. To know everyday words, it also uses the English spelling dictionary of another program when one is installed (Adobe Acrobat or Reader, Firefox, Thunderbird or LibreOffice): the engine reads its words, and the dictionary itself is not copied. Without one it still works, with fewer words.

While the data is missing, the **Home** page shows a **One-time setup** box at the top and the *Offline python path* line under *On this computer* has a ✗. Press **Build now**: the progress bar shows each stage and **Cancel** stops it without writing anything. When it is done the box disappears.

What needs the data: the offline (python) speaking path, the lyrics of the [Sing](16-singing.md) page with *Pronunciations from: python*, the [Speech editor](17-speech-editor.md)'s offline mode and the guided sentences of [Adapt](06-adapting.md). Everything that uses the original engines works without it.

On the command line the same step is `voiceforge setup` (`voiceforge setup --status` only reports what is there). If you built the data with VoiceForge 1.3.0 or earlier, build it again once with `voiceforge setup --force`: that setup misread a few words (for example "ore" as "Oregon" and "no" as "no one") and knew fewer everyday words.

## Your first ten minutes

1. Look at the **Home** page: the list *On this computer* shows which engines VoiceForge found. A tick next to *Microsoft engine* means previews are made by the original 1999 engine and sound exactly like MS Agent will.
2. Open the **Library**, select **Mary** and press **Listen**.
3. Go to the **Designer**, choose the preset **child**, press **Load preset**, then **Preview A/B**. You hear Mary (A) and the new voice (B).
4. Follow [Your first voice in five minutes](02-first-voice.md) to save it and make an MS Agent character speak with it.

## The pages

The left column groups the pages: the start pages, the pages for Microsoft voices, the L&H character voices, the performance tools and the dictionaries.

| Page | What it is for |
|---|---|
| Home | Quick links, engines found, recent voices |
| Library | Every voice: open, listen, duplicate, close |
| Designer | A new voice from a base voice, presets and sliders, with an A/B preview |
| Units | The recorded sound pieces of a voice: look, listen, replace with your own recording |
| Adapt | Make a voice sound like you from sentences you record, with a guided sentence list ([Adapting a voice](06-adapting.md)) |
| Morph | A voice anywhere between two voices that share their unit tree, such as Mary and Mike ([Morph](18-morph.md)) |
| Variants & Effects | Extra modes of a voice: whisper, hall, telephone, robot |
| Identity | Name, gender, age, base pitch and speed, the mode GUID |
| Build & Install | Check, save, install for MS Agent, get the TTSModeID |
| Character Voices | L&H TTS3000 and TruVoice voices for characters |
| Effects & Fantasia X | Effects for any voice (autotune, chorus, laughing, singing presets...) and Fantasia X, which plays them live in MS Agent ([Effects and Fantasia X](15-effects-and-fantasia-x.md)) |
| Sing | A voice sings a melody (a library tune, notation or a MIDI file) with your lyrics ([Singing](16-singing.md)) |
| Speech editor | Direct a line word by word, copy the melody of your own recording, export lip-sync files, speak in MS Agent ([Speech editor](17-speech-editor.md)) |
| Dictionary | Teach the engines how to say names and new words ([the Dictionary](19-dictionary.md)) |
| Manual | This manual |

To hear any of it in a real MS Agent character, see [Testing with an MS Agent character](21-ms-agent-testing.md). For values past the normal limits, see [Extreme values mode](20-extreme-mode.md).

Keyboard: **Ctrl+1** to **Ctrl+0** switch to the first ten pages in this order (Home to Character Voices), **F1** opens help for the current page, **Ctrl+O** opens a voice file (on Character Voices: a character), **Ctrl+S** saves the current voice (on Character Voices: the character), **Esc** cancels a running job, **Ctrl+Q** quits. **Tab** moves between the controls; the one that has the keyboard shows a ring (a slider shows a ring around its knob and then moves with the arrow keys).

On a small screen, or with large text in Windows (125 % or 150 %), the window opens at a size that fits above the taskbar. When a page needs more room than the window has, scroll bars appear on the page instead of squeezing its controls; the mouse wheel scrolls it (Shift + wheel scrolls sideways).

## Open voices and the current voice

Everything you change happens on a copy that lives inside VoiceForge until you save it. A voice with unsaved changes shows a star (`Kiddo *`) in every voice list, and the window title starts with a star while anything is unsaved. Closing VoiceForge asks before throwing unsaved voices away.

The **current voice** is the one the Units, Variants & Effects, Identity and Build & Install pages work on. Each of those pages has a *Voice* box at the top; changing it there changes it everywhere. The Designer and Adapt pages have their own *Base voice* box instead, because they make a new voice from it and never change the base.

The stock voices (Sam, Mary, Mike) are never modified. The first time you edit one, VoiceForge makes a copy called, for example, `Mary Custom` with fresh GUIDs, so your voice can be installed next to the original.

## The Library

The Library lists, in groups:

- **Open in VoiceForge**: the voices open now (the current one is marked).
- **Stock Microsoft voices**: Sam, Mary and Mike from the pack.
- **Voice projects**: editable project folders (`*.vfvoice`) found in the usual places.
- **L&H TTS3000 voices** and **TruVoice voices**: these open in Character Voices.
- **Installed SAPI 4 voices**: what programs such as MS Agent can use right now, including voices you installed with VoiceForge.

Select a voice to see what is inside it on the right. **Open** makes it the current voice. **Listen** speaks the sentence in the *Say* box. **Duplicate** makes an independent copy with new GUIDs under the name in *Copy name*. **Close** removes a voice from the open list (it asks first if there are unsaved changes).

To work on a `.vce` file from somewhere else, use **Open file** (or **File > Open voice file**). Its `.cfg` file with the effect variants is loaded with it when it sits next to it with the same name.

## The status bar

The bottom line shows which engines are available (hover over it for details), the last message, and the running job with a progress bar. Long jobs, such as designing with a formant change or adapting, run in the background: you can keep working, and **Cancel** stops waiting for them. A step that runs inside the original engine finishes on its own in the background, and its result is discarded.

## Light and dark

The button at the bottom of the left column switches between the light and the dark look. **View > Follow Windows theme** uses the Windows setting (*Settings > Personalization > Colors*).

## Where files go

Nothing is written to disk until you save or build. VoiceForge keeps its own scratch files and settings in `%LOCALAPPDATA%\VoiceForge` (a different folder can be chosen with `VoiceForge.exe --work-dir`, or the `VOICEFORGE_WORK` environment variable). Installing for MS Agent is always a separate, deliberate step; see [Building and installing](09-build-and-install.md).

## Using the manual

The left column of the Manual page lists every topic and its sections. Type one or more words in the search box (for example *record microphone*) and press Enter: the topics that contain all of the words are listed first, best match on top, and when no topic has them all the list shows the topics with some of them. Words also find longer forms (*record* finds *recording*). Every hit is highlighted, and pressing Enter again (or **Next hit**) jumps to the next one. **Back** returns to the previous topic, **Contents** shows the full list again. Blue underlined text is a link: some lead to other topics, some open a page of the program.
