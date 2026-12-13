# Adapting a voice to your own

The [Adapt](page:adapt) page makes a voice that sounds more like you. You read sentences into the microphone; VoiceForge lets the base voice say the same sentences, compares the two and moves the whole voice towards yours. It can also cut your recordings into the engine's own sound units and put them into the voice.

It needs the original Microsoft engine (the Home page shows a tick next to *Microsoft engine*), because the base voice has to say exactly your sentences.

## Step by step

1. Choose the **Base voice** closest to yours: Mike or Sam for a male voice, Mary for a female voice.
2. Get the sentences to read. The list starts with eight starter sentences. Better: set the number of sentences (20 is a good start) and press **Make guided script** (see [Guided sentences](#guided-sentences)).
3. Record. Select a sentence and press **Record...** (or double-click it). In the recorder press **Record**, read the sentence exactly as written, press **Stop**, listen with **Play** and press **Use this take**. The next sentence without a take is selected for you. The *Take* column shows the length of each take; **Re-record...** replaces a take.
4. Press **Save takes...** now and then: it writes every take as a WAV with its sentence in a `.txt` next to it, so you can come back later with **Load folder...**. Takes that were never saved are listed when you close VoiceForge.
5. Optionally type a **New name** (default `<base> Adapted`) and change the settings.
6. Press **Adapt**. The progress bar and the line under it show each stage; **Cancel** (or Esc) stops it without changing anything. A cancel waits for the engine step that is running (up to about ten seconds); the line says *cancelling…* until then.
7. Listen on the **Before / after** tab: **You** is your take, **Before** the base voice and **After** the adapted voice, all saying the sentence in the box above them. Choose or type another sentence and press **Render** to compare that one.
8. Look at the **Units** and **Record again** tabs, record the weak sentences again and press **Adapt** once more. The adapted voice is open and current; save it on [Build & Install](page:build).

## Guided sentences

**Make guided script** picks sentences for the base voice so that the sound units MS Agent text uses most are covered first. VoiceForge knows, for every candidate sentence, exactly which units the engine uses for it, so later it can cut your recordings unit by unit instead of guessing.

- The first time for a voice it renders a few thousand sentences with the engine (one to two minutes, longer on a busy computer); after that it is cached and takes a second.
- Sam has his own unit tree; Mary, Mike and voices designed from them share another one. A script made for one family does not fit the other: when you change the base voice to the other family, the page says so; make a new script then.
- The line under the list gives a rough figure for how much of typical text the sentences cover. More sentences cover more: about 55 % with 20, 75 % with 40 and close to 90 % with 80.
- Takes you already recorded stay in the list when you make a new script.

Your own sentences work too: **Own sentence...** records anything you like (type exactly what you said as the transcript).

## Recordings from files

**Add WAV files...** adds existing recordings. When a `.txt` file with the same name sits next to a WAV (`hello.wav` and `hello.txt`), its text becomes the transcript; a recording whose transcript is one of the listed sentences fills that sentence. **Load folder...** adds every such pair from a folder (the layout **Save takes...** writes and `voiceforge adapt --recordings` reads). For a recording without a transcript, select it, type exactly what is said in **Transcript** and press **Set** (or Enter).

The transcript must match the recording word for word: VoiceForge lines up your recording with the base voice saying the same text. With **Check the transcripts** ticked (the default), Adapt compares each take with the base voice saying its transcript and leaves out a take that seems to say other words: none of its sounds are used, and it appears under **Record again** with the reason *Does not say its transcript*. The check is not perfect (about one wrong take in five still gets through), so correct a transcript as soon as you notice a slip, or record the sentence again.

## The settings

Every setting has a tooltip with its range.

- **Strength**: how far the whole voice moves: 1 goes all the way to the estimate, 0.5 half way, up to 2 exaggerates (up to 4 with **View > Extreme values**: a caricature).
- **Blend**: for the units you recorded: 0 keeps the converted stock unit, 1 uses your own unit, in between mixes them.
- **Quality threshold** (default 0.70): recorded units that score below it are not used; the converted stock unit stays and the sentence is listed under Record again.
- **Use my recordings as units**: cut your takes into the engine's units and put them into the voice. Slower: a few minutes for 20 sentences the first time.
- **Match each kind of sound**: shift the spectrum of every class of sounds (vowels, nasals, fricatives...) towards you. Needs recordings at 16 kHz or more.
- **Match my speaking rate / loudness**: make the voice as fast and as loud as you are in the recordings.
- **Reduce background noise**: lightly reduce steady noise (fan, hiss) before measuring; clean recordings pass unchanged.
- **Smooth the joins**: match level and tilt at the edges of your units to the stock units around them, so the joins are less audible.
- **Check the transcripts**: leave out a take that does not seem to say its transcript (a misread or a wrong file), so it cannot pull the estimates or the units off. Untick it only for takes you know are right but that the check keeps refusing (a strong accent, for example).
- **Workers**: processes that encode units in parallel (0 = automatic).

Changing only **Blend** or the **Quality threshold** and pressing Adapt again is much quicker than the first run, because the renders and encodings are kept.

## What is changed

Adaptation estimates, from the comparison:

- your typical pitch and pitch range;
- your vocal-tract size (formant scale);
- the brightness of your voice (spectral tilt);
- your speaking rate and level;
- per class of sounds, the average spectral shape.

It applies them to a copy of the base voice (the base itself is never changed). With **Use my recordings as units** it then encodes every unit of your takes, scores it and puts the good ones into the voice.

## Reading the result

- **Before / after**: your take, the base voice and the adapted voice saying the same sentence (see step 7 above).
- **Summary**: the estimates; for each measured sentence, the sentence in quotes followed by its figures (your pitch, the base voice's and the adapted voice's, and how far the spectrum moved); how many of your units were used and how many fell back to the stock unit; the takes left out for their transcript; warnings and the time each stage took.
- **Units**: every unit cut from your takes, worst first, with its score (0 to 1) and whether it was used. Hover over the list to see what the score is made of (alignment, duration, level, noise, fidelity, spectrum, voicing). **Play this bit** plays the part of your take that became the selected unit.
- **Record again**: the takes to record again, worst first. The **Why** column (and the line under the list for the selected take) says what went wrong:
  - *Does not say its transcript*: the take was left out completely. Check the transcript against what you said; fix it with **Transcript** / **Set**, or record the sentence again.
  - *N unit(s) scored below 0.70* (the threshold): some sounds were noisy, clipped, mumbled or too short. Record the sentence again, closer to the microphone and a little slower.

  Select one and press **Re-record...**; the new take replaces the old one. The list on the left marks these sentences with ⟳.

## Good recordings

- A quiet room and a close microphone. Background noise and room echo pull the estimates away from your voice.
- Speak the way you want the voice to sound, at a natural speed, and read each sentence exactly as written.
- Leave half a second of silence at both ends; only the speech is measured.
- Recordings below 16 kHz (old telephone-quality files) are used for pitch, timing and level, but not for the spectral estimates; the report warns about them.
- Silent takes (a muted microphone) are refused with a message.

## Limits

Adaptation moves a voice towards yours; it does not clone it. The result keeps the engine's way of speaking with your pitch, size, colour and pace, plus your own sounds where you recorded them well. How close it gets depends on how similar your voice is to the base voice; try both male bases (or Mary with and without Strength above 1) and keep the one you like.

On the command line the same work is `voiceforge adapt-script BASE -n 20 --text sentences.txt` (the guided sentences) and `voiceforge adapt BASE --recordings DIR --replace-units --blend 0.8 -o mine.vce`.
