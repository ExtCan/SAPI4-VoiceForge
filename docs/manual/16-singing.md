# Singing

The **Sing** page makes the old voices sing: a tune from the library, a MIDI file or notes you type, with your own words. Sam, Mary, Mike and the Microsoft voices you design sing **exactly**: VoiceForge sets the pitch and the length of every note itself, through the same back end the engine uses. The TruVoice speakers and the TTS3000 voices sing too: each word is spoken by the engine, then tuned and stretched to its notes. The presets of the [Wave Synth](22-wave-synth.md) make every note themselves.

To sing along with your own music in FL Studio, use the **VoiceForge Singer** plugin: see [FL Studio singer](23-fl-studio-singer.md).

The page has a **piano roll** at the top and the three steps below it, one under the other: **1 Melody**, **2 Lyrics** and **3 Voice & render**. **♪ Sing**, **Cancel** and the progress bar stay at the bottom of the window while you scroll.

## Choose a melody

On **1 Melody**, pick a tune in **From the library** (it loads at once; **Load** loads it again). Hover over the list to read where a tune comes from. The library holds note data only, no lyrics; the words are yours.

- **Dies irae (sequence chant)**: Gregorian chant, anonymous, 13th century; key D dorian, 80 bpm, about 16 s.
- **Frere Jacques (round)**: traditional French melody, 18th century; key F, 110 bpm, about 17 s.
- **Funeral March (Piano Sonata No. 2, third movement)**: Frederic Chopin, 1837; key Bbm, 54 bpm, about 19 s.
- **In the Hall of the Mountain King (Peer Gynt)**: Edvard Grieg, 1875; key Bm, 120 bpm, about 16 s.
- **Ode to Joy (Symphony No. 9, finale theme)**: Ludwig van Beethoven, 1824; key D, 110 bpm, about 35 s.
- **C major scale**: key C, 100 bpm, about 10 s.
- **Twinkle Twinkle (Ah! vous dirai-je, maman)**: traditional French melody, 1761; key C, 100 bpm, about 29 s.
- **Westminster Quarters (clock chimes)**: attributed to William Crotch, 1793; key E, 80 bpm, about 22 s.

The piano roll shows the melody: time from left to right (thin lines are beats, darker lines bars), pitch from bottom to top (the C notes are labelled). A long melody scrolls sideways.

### MIDI files

1. Press **Open MIDI…** and choose a Standard MIDI File (`.mid`, `.midi`, `.kar` or `.rmi`).
2. The track list shows every track with notes: its name, number of notes, channels, and whether it has lyrics. VoiceForge picks the track with the most melody notes; choose another if that is not the tune.
3. A track can hold several instruments: choose one **channel**, or **all channels**. Channel 10 is drums; it is only read when you choose it.
4. Press **Import**.

A singer sings one note at a time, so chords are reduced to their top note. The tempo (including tempo changes) and the key come from the file.

### Type the notes

The **Notes (text notation)** box always shows the current melody as text, and you can type your own:

```
T=100 K=C M=4/4 C4/4 C4/4 G4/4 G4/4 A4/4 A4/4 G4/2 R/4
```

- A note is its name and octave, then `/` and its length: `C4` is middle C, `F#4` and `Bb3` have sharps and flats; `/1` is a whole note, `/2` a half, `/4` a quarter, `/8` an eighth, and a `.` after the length makes it one and a half times longer (`D4/8.`).
- `R/4` is a quarter rest, `~` ties a note to the next one, `:la` gives a note its syllable, and `|` (a bar line) is ignored.
- `T=120` sets the tempo, `K=G` the key and `M=3/4` the time signature.

Press **Use notes**. A mistake is reported with the note that could not be read.

### Tempo and transposition

**Tempo** (beats per minute) speeds the melody up or slows it down; **Transpose** moves it up or down by semitones (+12 is an octave higher), and the key follows.

### The piano roll

Click a note to select it: the line above the roll shows its name, beat and length. **▲** and **▼** (or the Up and Down keys) move it a semitone; **Delete note** (or the Delete key) removes it, leaving a rest. The notation box follows every change.

## Lyrics

On **2 Lyrics**, type the words. Each note sings one syllable:

- `_` holds the previous syllable over the next note (a melisma);
- `%` leaves a note silent;
- `twin-kle` sets where a word is split for the display;
- spell sounds plainly, for example `dah` rather than `da`.

Leave the box empty to sing every note on the **Vowel** chosen under **3 Voice & render**.

The three lists decide what happens when the words and the notes do not match:

- **More syllables than notes**: `repeat` plays the melody again, `squeeze` splits the last note, `drop` leaves the extra words out.
- **More notes than syllables**: `stop` ends the song with the words, `rest` keeps the notes silent, `melisma` holds the last syllable, `repeat` sings the words again, `vowel` sings "ah".
- **Pronunciations from**: `auto` uses the original Microsoft engine when it is available, `engine` always does, `python` uses VoiceForge's offline front end.

Press **Show syllables** to see which syllable each note will sing: the table lists every note with its syllable and word, and the piano roll shows the syllables above the notes. Changing the words or the melody hides the preview again.

## Voice and range

On **3 Voice & render**, choose the **Singer**: Sam, Mary or Mike, a Microsoft voice open in VoiceForge (**Open .vce…** opens one), a TruVoice speaker, a TTS3000 voice or a Wave Synth preset.

The line under **Path** shows the voice's comfortable range and how the melody will be moved into it. Microsoft voices sing near their own pitch: every new period stays within half to double of the voice's stored period. Their comfortable ranges are about B1 to G3 for Sam, G2 to D#4 for Mary and D#2 to B3 for Mike. For a higher or lower singer, design a voice with another pitch on the **Designer**. TruVoice speakers sing around their own pitch too, but never below C2 (65 Hz): Adult Male #2 (Peedy's voice) has a base pitch of 50 Hz yet sounds much higher, and tunes moved down to it sounded about an octave and a half too low.

**Fit to the voice** moves the melody into that range:

- **auto (whole octaves)**: by octaves, so the tune keeps its key (a children's song often lands two octaves lower for Sam);
- **fit (any semitones)**: by any number of semitones, to fit as many notes as possible;
- **as written, plus**: the notes as written, plus the semitones in the box next to it.

Notes that stay outside the range are sung as close as the voice allows and listed in the notes after the render.

**Path** chooses how the song is made:

- **auto**: exact for Microsoft voices, PSOLA for TruVoice and TTS3000, Wave Synth for Wave Synth voices;
- **exact** (Microsoft voices): VoiceForge sets every period and duration. The best quality and the most exact timing;
- **engine tags** (Microsoft voices): the original engine sings with pitch and speed tags. A word keeps one pitch (its later syllables keep the word's first note), and the engine cannot hold a vowel much longer than in speech, so pauses fill the rest. It also gives the tagged text for live singing (see below);
- **PSOLA** (any voice): each word is spoken, cut into syllables and tuned and stretched to its notes. Approximate; the only path for TruVoice and TTS3000.
- **Wave Synth** (Wave Synth voices): the Wave Synth makes every note itself, from its waves and noises, on pitch and on the beat. A Microsoft voice reads the words first, as on the Wave Synth page.

### The sliders

- **Vibrato depth**, **rate** and **delay**: a singer's wobble on long notes (0 = none, 20 to 40 cents sounds natural), its speed, and how long a note is held straight first.
- **Glide**: the slide from one note to the next. The slide starts on the beat, so with the default 0.03 s the new pitch is heard a little after the beat; 0 jumps straight to the note.
- **Smoothness** (Microsoft voices, exact path): how a long note holds its vowel. A recorded piece of a vowel is short, so a long note is made of several pieces. At **0** they are whole copies played in a row, which pulse about five times a second with the default vibrato (the way of VoiceForge 1.2.0 and earlier). Above 0 the vowel is played once, walking back and forth over its steadiest part with the joins blended; low numbers keep more of the sound's own movement, high numbers are steadier. The default is 50. The other paths do not use it, so it is greyed out for them.
- **Consonant length**: below 1 crisper, above 1 more articulated.
- **Volume**: above 1 may clip.
- **Lead-in** and **Tail**: silence before the first and after the last note.
- **Tuning (A4)**: 440 Hz is the modern standard, 415 Hz baroque pitch.
- **Vowel**: what notes without words sing (ah, ee, oo, oh...).

## Render

Press **♪ Sing**. The song renders in the background: the bar next to the button shows the progress and **Cancel** stops it. A 20 to 35 second song takes about 2 to 5 seconds on the exact path and up to about 12 seconds with PSOLA. When it is done it plays; **Song** has Play, Stop and Save… (a WAV file).

The box under the spectrogram lists what the singer did: the transposition, notes outside the range, the method used, and clipping. If it reports clipped samples, lower **Volume** until the message goes away.

**Measure accuracy** measures the pitch of every sung note and compares it with the melody, in cents (100 cents is a semitone). It takes the middle (median) pitch of each vowel, so glides and the ends of notes are not counted, and very short notes may be listed as too short to measure. On the exact path the median pitch of a note is usually within a few cents; the pitch of a period can only be a whole number of samples, so high notes are less exact than low ones.

Exports:

- **Export LWV…**: the song as an LWV lip-sync file: an MS Agent character plays it with its mouth following the sung phones, `Character.Speak "", "song.lwv"`;
- **Export MIDI…**: the melody as sung (after the transposition), with the syllables as MIDI lyrics;
- **Save timeline…**: every note, syllable, word and phone with its time, as JSON;
- **Copy tagged text**: after a render on the **engine tags** path, the song as SAPI 4 tagged text (`\Pit=\`, `\Spd=\`, `\Pau=\`).

## Sing in MS Agent

Choose a **Character** and press **♪ Sing in MS Agent**. VoiceForge renders the song when needed, writes it as an LWV file and lets the character sing it: the mouth follows the sung phones and the balloon shows the words. Nothing has to be installed besides MS Agent 2.0 itself; the character appears on the desktop while it sings. See also [Using a character voice in MS Agent](12-character-voice-in-ms-agent.md).

### Singing live in MS Agent

The LWV route plays a finished song. For a character that sings whatever text a program gives it, there are two live ways:

- **Fantasia X**: its sung presets (Funeral singer, Victory singer, Organ chant, Bell choir, Cello song) sing a library tune on any text, one note per syllable or word, live inside MS Agent. See [Effects and Fantasia X](15-effects-and-fantasia-x.md#fantasia-x-voices).
- **Tagged text**: render on the **engine tags** path, press **Copy tagged text** and give that text to `Character.Speak`. It sounds best with a voice variant that has the monotone effect (made on **Variants & Effects**), so the engine's own intonation does not fight the tune.

## Good to know

- Very long notes are made by repeating a steady part of the vowel and can sound a little mechanical; vibrato helps.
- Diphthongs (as in "my" or "go") are held on their first vowel.
- PSOLA singing (TruVoice and TTS3000) is approximate: a syllable can reach its note a few tens of milliseconds early or late, and the lip-sync follows the same timing.
- If the offline pronunciation data has not been built yet, run the [One-time setup](01-getting-started.md#one-time-setup) on the Home page, or choose **engine** under **Pronunciations from**.
- More help: [Troubleshooting](13-troubleshooting.md) and the [Glossary](14-glossary.md).
