# The FL Studio singer

VoiceForge can sing in FL Studio. You put the VoiceForge Singer plugin on a channel, draw notes in its piano roll
and type the words into the plugin: each syllable takes the next note. It sings with every VoiceForge voice:
Sam, Mary and Mike and your own .vce voices, TruVoice, TTS3000 and the Wave Synth's presets.

The plugin itself is small (C++, VST3, 64-bit). The singing is done by Python, in a separate process the
plugin starts: `python -m voiceforge.singer serve`. This page describes that singer: how it sings notes it has
not heard before, how it learns the song, and the messages between it and the plugin.

Status: the singer and the plugin are built and tested: against a simulated FL Studio, a small VST3 host that
plays songs through the plugin, and Steinberg's VST3 validator. Not released yet; installing it is up to you
(below, and the manual's "FL Studio singer" page).

## How it sings

A singer needs to know where a note ends before it gets there: the consonants that end a syllable, and the ones
that start the next, are sung before the next note's beat. So the plugin reports a **lookahead** to FL Studio
(its latency). FL Studio sends each note that much early and delays everything else to match, so you hear the
song in time. The lookahead is `auto` by default: the shortest of 0.5, 0.75, 1, 1.5 seconds that leaves room
for the longest run of consonants between two vowels of your words, and for rendering a note on this computer
two and a half times over (other programs, and FL Studio itself, take the processor too). To find the
consonants, the singer sings every word of the lyrics once, each syllable as a note long enough that nothing is
squeezed, as on a held note; it does that when the voice or the words change, and waits for FL Studio to stop
first. TruVoice and TTS3000 take their consonants from the spoken words, so they differ more from word to word:
TTS3000's male voice needs 0.71 s between the vowel of "star" and the beat of "how". On the computer it was
built on, with Twinkle Twinkle Little Star, the Wave Synth's lighter presets and TruVoice got 0.75 s, Sam, Mary
and TTS3000 1 or 1.5 s (it depends on how busy the computer is while it measures), and the Vocoder 1.5 s. After
a play with a note sung late it grows one step.

**The first time through** the singer meets each note as FL Studio plays it. It renders the note together with
the one before it (a *window*), the new note as long as a first guess, and puts that into what the plugin plays
from where the two agree (both silent, or the same vowel held, matched period to period, with a cross-fade). A
note held longer than the guess is sung on; one that ends sooner is ended. TruVoice and TTS3000 speak whole
words, so their windows go back to the start of the word.

**It learns the song.** Every note heard while FL Studio plays is kept with its place in the song (ticks, 960
to the quarter note), its pitch, velocity, length and tempo. A note that should have played and did not was
deleted or moved, and is forgotten. Notes with less than 0.3 s between them are a *phrase*. Each complete
phrase is rendered whole by a second process, so from the second time through the singer plays whole phrases,
sung as the Sing page would sing them. The learned notes are saved in your FL Studio project.

**Loops.** When FL Studio's loop jumps back, the singer sings straight on across the jump. The phrase that
ends at the loop's end counts as complete, so a looping pattern is sung from the learned phrase from its
second round.

**Chords** sing their top note. **Notes you play while FL Studio is stopped** sing a quarter of a second later
and are not learned. **Exports** (FL Studio rendering to a file) wait for the singer at every block: no note
is ever late, and learned phrases are rendered on the spot. An export sings the same every time: its plan does
not depend on how fast this computer renders (in real time it must).

**Speed.** The singer and its second process have no window, so Windows counts them as background work and may
slow them down to save power ("power throttling"): on an Intel processor with performance and efficiency cores
that made the singer render half as fast, and need a longer lookahead. They ask Windows not to
(`SetProcessInformation`, `ProcessPowerThrottling`).

## Trying it without FL Studio

```
python -m voiceforge.singer voices
python -m voiceforge.singer sing --melody twinkle --lyrics "twin-kle twin-kle lit-tle star" --voice ms:sam --passes 2
```

`sing` plays a song through the singer the way FL Studio would and writes each time through to a WAV
(`singer-1.wav`, `singer-2.wav`). `--offline` plays it as an export; a MIDI file can replace `--melody`.

In Python, `voiceforge.singer.host.simulate()` does the same (with loops, edits between plays and more), and
`voiceforge.singer.client.PluginClient` drives a real singer process over the plugin's messages.

## Messages

The plugin talks to the singer over the singer's standard input and output. Each message is a frame:

```
u32 header length | u32 payload length | header (JSON object, UTF-8) | payload
```

(little-endian). The header's `type` names the message. Only `edit` has a payload.

| From | Type | Fields | Meaning |
|---|---|---|---|
| plugin | `hello` | `v`, `rate`, `settings`, `state`, `session` | first message, and again for a new sample rate or a loaded project; `state` is what the plugin saved in the project |
| plugin | `settings` | `settings` | voice, lyrics, singing parameters, latency (any of them) |
| plugin | `block` | `session`, `t`, `n`, `playing`, `ppq`, `tempo`, `offline`, `events`, `loop` | every audio block (see below) |
| plugin | `forget` | | forget the learned notes |
| plugin | `get_state` | | the singer answers `state` |
| plugin | `voices` | `engines` | the singer answers `voices` (while FL Studio is stopped); with `engines`, twice (see below) |
| plugin | `bye` | | the singer stops |
| singer | `ready` | `v`, `latency`, `status`, `session` | the answer to `hello`: the lookahead to report (seconds) |
| singer | `edit` | `t0`, `fade`, `n`, `how` + `n` float32 samples | from sample `t0` the plugin plays the payload, then silence; the first `fade` samples cross-fade (raised cosine) from what was there |
| singer | `ack` | `t`, `session` | every edit for the block at `t` was sent (exports) |
| singer | `status` | `voice`, `notes`, `phrases`, `ready`, `syllables`, `late`, `problems`, `latency`, `auto`, `range`, `render_ms` | for the plugin's window (`range`: where the voice sings best, "C3 to G4"); a new `latency` is reported to FL Studio while it is stopped |
| singer | `state` | `state` | the learned notes, to save in the project: as soon as a play ends (in an export, before the last block's `ack`), and when they change while stopped |
| singer | `voices` | `voices` | `[{key, label, group}]` |
| singer | `error` | `text` | something went wrong (the singer goes on) |

A `block` gives the block's first sample `t` (counted from when the plugin started) and length `n`, whether FL
Studio plays, its song position `ppq` (quarter notes) and `tempo` (bpm) at `t`, `offline` while exporting, and
the block's note events as `[kind, offset, pitch, velocity]` (`kind` `"on"` or `"off"`, `offset` in samples
into the block). When FL Studio's loop wraps inside the block, `loop` is `[start, end]` (quarter notes).

**The voice list.** Listing the TruVoice and TTS3000 voices starts their engines, which takes seconds, and
FL Studio may start playing at any moment (the plugin asks for the list as soon as the singer is ready). So the
singer answers `voices` at once without them, and a separate process (`python -m voiceforge.singer voices
--json`) lists everything; its list follows as a second `voices`. The singing never waits for it.

**Sessions.** The plugin numbers its hellos (`session`: 1, 2, ...) and sends the number with every block; the
singer answers it in `ready` and `ack`. A new hello starts the count of samples again, so a block the plugin
sent before it heard the new `ready` is ignored (during an export it is still answered with `ack`, as the
plugin waits for it), and the plugin drops edits made for an older session. Without `session` (the Python
plugin of `client.py`) nothing is checked.

The plugin keeps what it will play in a buffer and applies each `edit` when it comes; the part of an edit
that is already in the past is skipped. While FL Studio plays, the plugin never waits. During an export it
sends the block, applies edits until the block's `ack`, then plays the block. When FL Studio stops, the plugin
and the singer both fade out over 10 ms and forget what was planned.

The singer's own log goes to the file given with `--log`; nothing but frames is ever written to its standard
output.

## The plugin

`tools/singer/` (C++17, the VST3 SDK 3.8.1, MSVC x64; build, install and test: `tools/singer/README.md`).
It is one VST3 class, **VoiceForge Singer** (*Instrument|Synth*): a note input, a stereo output (the voice on
both channels), no parameters FL Studio can automate.

* **Starting the singer.** A second after FL Studio switches the plugin on, it starts
  `python -m voiceforge.singer serve` hidden, in a job object (it ends with FL Studio), from the VoiceForge
  folder: `VOICEFORGE_HOME`, a folder above the plugin, or the one `install.cmd` wrote into
  `Contents\Resources\VoiceForge Singer.ini`. Python is found as `VoiceForge.exe` finds it
  (`VOICEFORGE_PYTHON` first). A plugin scan opens and closes the plugin within that second, so it never
  starts Python; an export starts it at once and waits for it. Its log, and the singer's, go to
  `%TEMP%\VoiceForge-singer.log` (**Open the log** in the window).
* **The audio thread never waits** while FL Studio plays: it hands each block to a writer thread through a
  lock-free queue, takes the edits a reader thread has read, and plays from its schedule (`schedule.cpp`, the
  C++ twin of `schedule.py`, sample for sample). Edits are made on the reader thread and freed on the writer
  thread, never on the audio thread. During an export it waits for each block's `ack`.
* **Latency.** The plugin reports the singer's lookahead to FL Studio; when the singer measures another one, the
  plugin tells FL Studio while it is stopped (`restartComponent`), so FL Studio stays in time.
* **Saved in the project:** `VFSG`, a version, and JSON: the settings (voice, lyrics, what happens when the
  words run out, the lookahead, the nine singing settings and the default vowel), the learned notes, the last
  lookahead and the singer's last status. A project loaded into a running plugin starts a new session.
* **The window** (Win32, scaled to the screen; a tooltip on every control): the voice, the lyrics (also in a
  larger window), what happens when the words run out, the lookahead, the singing settings, the status, and
  buttons to forget the song, restart the singer, open the log and the manual.

The plugin's tests are in `tests/test_singer_plugin.py`: the C++ schedule against the Python one, exports
through the plugin against `client.py` sample for sample, the saved state, a new sample rate, real-time timing,
a plugin scan, the window and the validator.

## Files

| Module | What it does |
|---|---|
| `voiceforge/singer/session.py` | the singing: notes in, edits out |
| `voiceforge/singer/score.py` | the learned notes, phrases, loop ends |
| `voiceforge/singer/lyrics.py` | the syllables the notes take |
| `voiceforge/singer/takes.py` | renders notes (a window or a phrase) with any voice |
| `voiceforge/singer/schedule.py` | what the plugin will play, and where a take goes in |
| `voiceforge/singer/worker.py` | the second process that renders learned phrases |
| `voiceforge/singer/voices.py` | the voices that can sing |
| `voiceforge/singer/protocol.py` | the message frames |
| `voiceforge/singer/server.py` | `python -m voiceforge.singer serve` |
| `voiceforge/singer/host.py` | a simulated FL Studio |
| `voiceforge/singer/client.py` | the plugin's side in Python |
| `tools/singer/` | the plugin (C++), its build and install scripts and its test host |

The tests are in `tests/test_singer.py` and `tests/test_singer_plugin.py`.
