# Glossary

**A/B preview**: the Designer's comparison: A is the base voice, B the new voice, both saying the same sentence.

**Adaptation**: moving a voice towards a speaker's recordings ([Adapting a voice](06-adapting.md)).

**Base pitch, base speed**: the default pitch (Hz) and the reference speed (words per minute) in a voice's header ([Identity](08-identity-and-guids.md)).

**Blend**: in adaptation, how much of your own recorded unit goes into the voice: 0 keeps the converted stock unit, 1 uses yours ([Adapting a voice](06-adapting.md#the-settings)).

**CFG variant**: an extra mode of a Microsoft voice stored in its `.cfg` file: the voice with engine effects applied, with its own name and GUID or a text tag ([Variants and effects](07-variants-and-effects.md)).

**Codebook**: a table of reusable building blocks inside a Microsoft voice. A unit does not store its filters and pulses directly but as numbers pointing into the codebooks. VoiceForge edits codebooks where that gives an exact change.

**CRASH, UNSTABLE, EXTREME badges**: red marks on a control whose value is past the normal limits, renders unpredictably, or is known to crash the original engine ([Extreme values mode](20-extreme-mode.md)).

**Decision tree**: the part of a voice that chooses which unit to use for a sound, given its neighbouring sounds and its place in the word.

**Dictionary (lexicon)**: an engine's list of words with their pronunciations. Words you add there are said your way ([the Dictionary](19-dictionary.md)).

**Engine**: the program that turns text into speech. Here: the original Microsoft engine `msttssyn.dll` (Sam, Mary, Mike), L&H TTS3000 and L&H TruVoice. VoiceForge drives them through small helper programs in `tools\` that never change the registry.

**Extreme values mode**: View > Extreme values: sliders reach the engines' hard limits instead of the normal ranges ([Extreme values mode](20-extreme-mode.md)).

**Formant**: a resonance of the vocal tract, a band of frequencies the mouth and throat make louder. The pattern of formants makes vowels recognisable; their overall position makes a voice sound big or small.

**Frame**: one slice of a unit. In voiced sounds one frame is one pitch period, with its own filter, gain and pulse.

**GUID / mode GUID**: a unique number such as `{C77C5170-2867-11D0-847B-444553540000}` that identifies a voice or variant to SAPI 4 and MS Agent.

**Guided script**: sentences VoiceForge picks for adaptation so that the units typical text uses most are recorded first ([Adapting a voice](06-adapting.md#guided-sentences)).

**Hybrid path**: speaking with the engine's text analysis and VoiceForge's own, bit-exact sound generation. It sounds exactly like the engine path.

**IPA**: the International Phonetic Alphabet. The Dictionary accepts IPA (`təˈmɑːtoʊ`) and converts it to an engine's own notation.

**L&H**: Lernout & Hauspie, maker of the TTS3000 and TruVoice engines used by many MS Agent characters.

**LSF (line spectral frequencies)**: a way to store a vocal-tract filter as a list of frequencies (20 per frame here). Two LSFs close together mark a formant. The Units page draws them as tracks.

**LWV**: a WAV file with the words and phonemes of the speech inside, the format MS Agent plays with lip-sync. VoiceForge writes LWV files so any sound it makes can be spoken by a character with a moving mouth ([Testing with an MS Agent character](21-ms-agent-testing.md)).

**Mode**: one entry in SAPI 4's voice list: a voice or one of its variants, with a name and a GUID.

**MS Agent**: Microsoft's animated-character technology (Merlin, Genie, Peedy, Robby). A character speaks with the SAPI 4 voice named by its `TTSModeID`.

**Offline python path**: VoiceForge's own text analysis, intonation and sound generation; works without the original engine, close but not identical.

**Phone**: a speech sound, written like `AA1` (the vowel in "father", stressed), `S`, `SH`. The digit marks stress (0 unstressed, 1 stressed).

**Preset**: a ready-made Designer setting ([Presets](04-presets.md)).

**Project folder** (`.vfvoice`): a voice taken apart into editable files (JSON, CSV, arrays). It rebuilds into exactly the same voice.

**SAPI 4**: Microsoft Speech API version 4, the interface MS Agent uses to talk to speech engines.

**Senone**: the statistics the engine keeps per unit: planned duration and energy. Changing durations means changing senones.

**Spectrogram**: a picture of sound: time from left to right, frequency from bottom to top, brightness for loudness.

**TTSModeID**: the MS Agent character property that selects the voice by its mode GUID.

**Unit**: one recorded piece of speech, a single phone in a particular context. A Microsoft voice has about 3,300 to 4,500 of them ([Editing units](05-units-and-recording.md)).

**Vocal tract**: the mouth, throat and nose, which shape the sound of the voice. Its length sets where the formants are: a shorter tract (child) has higher formants.

**Voice font**: an L&H voice DLL holding the recorded segments and settings of one L&H voice.

**Voiced / unvoiced**: whether the vocal folds vibrate (vowels, M, L, Z) or not (S, F, T, whispering).
