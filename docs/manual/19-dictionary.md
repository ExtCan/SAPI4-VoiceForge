# Dictionary: teaching the engines new words

The **Dictionary** page teaches the original engines how to say names and words they get wrong: your character's name, a made-up word, a place, a different way to say *tomato*. Each engine has its own dictionary, in its own place and its own notation, so the page has one tab per engine: **Microsoft** (Sam, Mary, Mike and every Microsoft voice you made), **L&H TruVoice** (the voices of Genie, Merlin, Peedy and Robby) and **L&H TTS3000**.

> **Tip:** Read the box *Where your words live* at the top of each tab first. It says where that engine keeps the words on this computer, who sees them, and what it takes before MS Agent uses them.

## Where the words live

| Engine | Words kept | MS Agent uses them |
|---|---|---|
| Microsoft | per Windows user | yes, after an admin script |
| TruVoice | per computer | yes, after a one-time script |
| TTS3000 | by VoiceForge | no |

- **Microsoft**: a text file per Windows user in the engine's `Lex` folder. That folder needs administrator rights, so VoiceForge keeps your edits in its own copy and writes a script that you run as administrator, after each batch of edits. Every program that speaks with a Microsoft voice then uses the words.
- **TruVoice**: one `english.dic` for the computer, or the file the registry names. Run the script once (no administrator rights): it points TruVoice at VoiceForge's copy for your Windows user. Every program that speaks with TruVoice then uses the words.
- **TTS3000**: the engine forgets added words when the voice closes, so VoiceForge keeps its own list and applies it to its previews and WAV exports. MS Agent does not see these words.

The badges at the top of each tab say the same: *Per Windows user* or *Whole computer*, a red **ADMIN STEP** badge when an administrator step is needed, and whether MS Agent uses the words. When the `VOICEFORGE_LEXICON_DIR` environment variable points VoiceForge at a test folder, every tab says *A file you chose* and *MS Agent does not see these words (test folder)*: the words are kept there, not where the engines look.

A few rules that save surprises:

- **Programs read the words once, when they start.** Close every program that speaks with that engine (MS Agent programs, VoiceForge previews are fine) and start it again to hear new words.
- **Uninstalling a Microsoft voice deletes its `Lex` folder** with your words. Press **Export CSV...** first.
- **VoiceForge never runs the scripts itself.** It writes them; you run them.
- **One bad line can make the Microsoft engine ignore the whole file.** VoiceForge never writes such a line, and **Check** finds them in a file that came from elsewhere.

## Add a word

1. Pick the engine's tab.
2. Type the **Word** as it is written in text.
3. Press **Look up**: the engine says how it pronounces the word now, and that goes into **Say it as** as a starting point.
4. Change **Say it as**. Use the engine's notation (below) or tick **this is IPA** and type IPA, for example `təˈmɑːtoʊ`. The **Symbols** list adds one sound at a time and shows an example word for each.
5. Press **▶ Test**. The original engine says the word (or the **Test sentence**, which should contain it) with your pronunciation. Nothing is saved yet; under the player you see what was said, and for Microsoft voices the exact phones the engine used.
6. Happy? Press **Add / update**. The word appears in the list (an existing word is replaced). A backup of the dictionary is made first. If the last **Test** of this word and pronunciation was silent (TTS3000 and TruVoice skip the whole sentence when they meet a code they do not know), VoiceForge asks before it saves it.
7. For Microsoft and TruVoice, when the tab says *The engine does not use your latest edits yet*, press **Make the engine use these words...** and run the script (see [Making the engine use the words](#making-the-engine-use-the-words)).

Select a word in the list to edit it; **Remove** deletes it (after asking, and after a backup). The **Search** box filters the list by word or pronunciation.

## The notations

- **Microsoft**: ARPAbet phones separated by spaces, with a stress digit on every vowel: 1 stressed, 0 unstressed. *Zorbly* = `Z AO1 R B L IY0`, *tomato* = `T AH0 M AA1 T OW0`. Words may contain letters, `-`, `'` and `.`. The engine uses words of up to 593 letters; longer ones are saved but spelled out or dropped when it speaks. It also skips a word written with ten or more copies of the same letter at the start (`CCCCCCCCCCD`). **Add / update** asks before it saves such a word.
- **TruVoice**: one letter or symbol per sound, from the engine's own table (the Symbols list shows each with an example word). Words: letters only, under 40 characters; at most 5000 words.
- **TTS3000**: the L&H phonetic codes the engine itself writes: `'` before the stressed syllable, `.` between syllables, `&` joining a diphthong. *hello* = `hE.'lo&U`. There is no IPA conversion for TTS3000: start from **Look up**. The engine does not check these codes; a wrong one can silence the whole sentence, so always **Test** first (the page warns when the engine said nothing).

IPA typed with **this is IPA** is converted to the engine's notation when you add or test the word, so the same IPA works for Microsoft and TruVoice.

## Import and export

**Export CSV...** writes every word with its pronunciation and IPA. **Import CSV...** adds the words of such a file; rows exported from another engine come in through their IPA column, so a list made for Microsoft voices can be imported into TruVoice. With **replace all words** ticked the file's words replace the whole dictionary. VoiceForge first works out what that would do and asks, naming the words that would be removed and the rows that cannot be used; **Yes** imports exactly that. It refuses a file that has no row this dictionary can use, so a wrong file cannot empty your dictionary. When adding (not replacing), rows that cannot be used are listed after the import.

## Backups

Before every change VoiceForge copies the dictionary into its backup folder. The **Backups** list at the bottom right shows them, newest first (the newest 30 are kept). Select one and press **Restore** to go back to it; the current dictionary is backed up first. A backup with entries the engine would reject is not restored as it is (one bad line can make the Microsoft engine ignore the whole file): VoiceForge lists the bad entries and offers to restore only the entries the engine can read. A backup with no readable entry is refused. **Open folder** shows the files.

## Check and Repair

**Check** looks for entries the engine would reject or that would make it ignore the file. **Repair** fixes or drops them, after a backup.

## Making the engine use the words

- **Microsoft**: the engine's dictionary sits in a folder only an administrator can change. **Make the engine use these words...** writes a `.cmd` script and puts its path on the clipboard; right-click the script and choose *Run as administrator*. Do it again after each batch of edits. **Undo script...** writes the script that puts the previous file back.
- **TruVoice**: run the script once (a double-click, no administrator rights). From then on TruVoice reads VoiceForge's copy for your Windows user, and later edits need no script. **Undo script...** makes TruVoice use its default dictionary again.
- **TTS3000**: nothing to do; the words apply to VoiceForge's own renders.

Then restart the programs that speak with the engine. To hear a word in a real MS Agent character, see [Testing with an MS Agent character](21-ms-agent-testing.md).

## On the command line

The same work, for scripts and batch jobs:

```
voiceforge lexicon where
voiceforge lexicon add microsoft Zorbly "Z AO1 R B L IY0"
voiceforge lexicon add truvoice tomato "təˈmɑːtoʊ" --ipa
voiceforge lexicon test microsoft Zorbly --text "Hello Zorbly"
voiceforge lexicon export microsoft words.csv
voiceforge lexicon install-script microsoft
```

`voiceforge lexicon --help` lists every action.
