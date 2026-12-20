# FL Studio singer

**VoiceForge Singer** is an instrument plugin for FL Studio (VST3, 64-bit). Put it on a channel, draw notes in its piano roll and type the words into the plugin: each syllable takes the next note. It sings with every VoiceForge voice: Sam, Mary and Mike, your own `.vce` voices and characters, the TruVoice speakers, the TTS3000 voices and the presets of the [Wave Synth](22-wave-synth.md).

The plugin itself is small. The singing is done by VoiceForge, which the plugin starts in the background (a hidden `python -m voiceforge.singer serve`): it sings each note the way the [Sing](16-singing.md) page would. The plugin works in any VST3 host that sends it notes; this page describes FL Studio. MS Agent characters do not sing through it: for that, see [Sing in MS Agent](16-singing.md#sing-in-ms-agent).

## Install it

1. On the **FL Studio singer** page (in the sidebar, under *Perform*), press **Install in FL Studio…**. The folder with **install.cmd** opens: right-click it and choose **Run as administrator** (installing into the VST3 folder needs it, and VoiceForge never takes those rights itself). Its window shows what it did, and the page says *ready for FL Studio* once it is done. The script copies **VoiceForge Singer.vst3** into the VST3 folder (`C:\Program Files\Common Files\VST3`) and writes down where VoiceForge is, so the plugin can find it. (Without VoiceForge open: in the VoiceForge folder, open `tools\singer` and do the same.)
2. In FL Studio, open **Options** > **Manage plugins**, make sure the VST3 folder is searched and press **Find installed plugins**. **VoiceForge Singer** appears under the instruments (**Generators**).
3. Add it to a channel: press **+** at the bottom of the Channel rack and choose **VoiceForge Singer** (if it is not in that menu, choose **More plugins…** and pick it there).

The plugin needs the Python that VoiceForge uses (3.9 or newer, with numpy). It finds it the way `VoiceForge.exe` does; if VoiceForge opens, the plugin can sing. If you move the VoiceForge folder, install it again. To remove the plugin, run **uninstall.cmd** the same way (**Uninstall…** on the page shows it).

## The FL Studio singer page

**The plugin** says whether this VoiceForge has the plugin, whether it is installed, and whether the installed plugin is this one and starts this VoiceForge. When it says *install it again*, press **Install again…** and run the script again (close FL Studio first, or take the plugin out of the projects you have open). **Copy run command** copies the command for a command prompt opened as administrator. When VoiceForge itself runs as administrator, **Install** and **Uninstall** run the scripts for you, after asking. **Open the plugin's folder** opens `tools\singer`; **Open the log** opens what the plugin and its singer wrote, for when it does not sing.

**Hear it without FL Studio** sings a tune from the library the way the plugin sings it in FL Studio: pick the **Tune**, type the **Words**, choose the **Voice** and press **♪ Sing it**. It plays every time through, one after the other: the first time the singer meets each note as it comes, and from the second time on it sings the phrases it learned. **Fit the voice** moves the tune by octaves into the voice's range (in FL Studio, draw the notes where the voice sings them); **As an export** sings it as FL Studio exports a song to a file. The line under the buttons says how it went: the lookahead, and how many notes came late on this computer. **▶ 1st time**, **▶ 2nd time** … play one time through; **Save WAVs…** saves each one. With **Sing each change** on, a change of a setting sings the tune again a moment later.

## Make it sing

1. Open the plugin's window and pick the **Voice**.
2. Type the words into **Lyrics**. Each note sings the next syllable, in order through the song.
3. Draw the notes in the channel's piano roll and press play.

The first time through, the singer meets each note as FL Studio plays it and sings it note by note. It **learns the song**: from the second time through it sings whole phrases (notes less than 0.3 seconds apart), as the Sing page would, so they sound smoother. The learned notes are saved in your FL Studio project. If you change the song a lot, press **Forget the song**.

The words follow the Sing page's rules:

- Separate words with spaces. A hyphen only shows where a word splits (`twin-kle`); VoiceForge splits words into syllables itself.
- `_` as a word of its own holds the last syllable over the next note.
- `%` as a word of its own leaves the next note silent.

**Chords** sing their top note: a singer sings one note at a time. **Notes you play on the keyboard** while FL Studio is stopped sing too, a moment later; they are not learned.

## The lookahead

A singer needs to know where a note ends before it gets there: the consonants at the end of a syllable, and at the start of the next one, are sung before the next note's beat. So the plugin asks FL Studio for a **lookahead** (it reports it as its latency). FL Studio sends each note that much early and delays the other channels to match, so the song stays in time. You notice the lookahead only as a short wait when you press play, and on notes you play live.

**Auto** picks the shortest lookahead that is safe for this voice, these words and this computer (0.5 to 1.5 seconds); after a play with a note sung late it grows one step. You can choose a fixed one instead. A new lookahead is used once FL Studio is stopped, so the song never shifts while it plays. FL Studio usually takes a new lookahead at once; if the window says it has not, stop playback and start it again, and if that does not help, save the project and open it again.

**Exports** (rendering the song to a file) wait for the singer at every step: no note is ever late in an export, and learned phrases are sung whole even the first time through.

## The window

Hover over any control to see what it does.

- The **status line** at the top says what the singer is doing: starting, ready, playing or exporting, or what went wrong.
- **Voice**: who sings. The list has Sam, Mary and Mike, your recent voices and characters from VoiceForge, TruVoice, TTS3000 and the Wave Synth's presets. **Voice file…** sings with a `.vce` voice, a Wave Synth voice (`.wsv`) or a character (`.vfchar`) that is not in the list. The line under it shows where the voice sings best. A new voice is heard from the next note.
- **Lyrics**: the words. They are taken a moment after you stop typing, or when you click elsewhere. If FL Studio takes your keys as shortcuts while you type, use **Edit in a window…**. The line under the box counts the syllables.
- **When the words run out**: what the notes sing when there are more notes than syllables: **start the lyrics again** (a looping pattern keeps singing), the default vowel, or nothing.
- **Lookahead**: **Auto** or a fixed time; the text next to it shows the lookahead in use.
- **Singing**: the same settings as the Sing page's sliders: **Vibrato depth**, **Vibrato rate**, **Vibrato delay**, **Glide**, **Transpose**, **Consonant length**, **Smoothness**, **Volume**, **Tuning (A4)** and the **Default vowel**. A change is heard from the next note; the learned phrases are sung again with it in the background. **Smoothness** works only for the Microsoft voices (Sam, Mary, Mike and your `.vce` voices): it is greyed out for the others.
- The **learned** line counts the notes the singer knows, its phrases (and how many are ready to sing whole) and the notes sung late.
- **Forget the song**: forget the learned notes. The next play learns them again.
- **Restart the singer**: stop the singer and start it again, if it stopped or seems stuck. The learned notes are kept.
- **Open the log**: the singer's log file, `VoiceForge-singer.log` in your temporary folder (`%TEMP%`).
- **Refresh voices**: read the voice list again (after you made or opened voices in VoiceForge).
- The box at the bottom lists recent problems.
- **Manual** opens this page.

## Good to know

- **Smart disable**: FL Studio can switch off plugins that are silent. The singer needs every moment of the song, also the silent ones, to sing the first notes in time: in the plugin's window open the menu at the top left (the small arrow) and make sure **Smart disable** is not ticked.
- **Several singers**: each VoiceForge Singer on its own channel runs its own singer, so two channels can sing a duet. Each takes memory and processor time.
- **Tempo changes** and FL Studio's **loop** are followed: when the loop jumps back, the singer sings straight on, and a looping pattern sings its learned phrase from its second round.
- The singer starts a second after FL Studio loads the plugin (a plugin scan does not start it). It stops when you remove the plugin or close FL Studio.

## When it does not sing

- **"The singer could not run"**: the status line says why. *VoiceForge was not found*: run **install.cmd** again from the VoiceForge folder. *No Python found*: install Python from python.org (with numpy: `py -m pip install numpy`), or make VoiceForge open first. The **log** has the details.
- **Silence**: check the voice (try **Wave Synth: Classic**), the channel's volume, the lyrics (`%` makes silent notes) and **Smart disable**.
- **Notes sung late** (the learned line counts them): choose a longer **Lookahead**, or close programs that keep the processor busy. Exports are never late.
- **The singer stopped**: press **Restart the singer**. The box at the bottom and the log say what happened.
- More help: [Troubleshooting](13-troubleshooting.md) and the [Glossary](14-glossary.md).
