"""VoiceForge Singer: the singing behind the FL Studio plugin (round 4, item 6).

The plugin is an instrument (a VST3, ``tools/singer``). FL Studio sends it the notes of a piano roll, you type
the lyrics into it, and each note sings the next syllable with any VoiceForge voice: Sam, Mary, Mike and your
own Microsoft-engine voices, TruVoice, TTS3000 and the Wave Synth. The plugin itself only plays audio; this
package does the singing, in a VoiceForge process the plugin starts (``py -m voiceforge.singer serve``).

How the timing works (docs/SINGER.md has the whole story):

* The plugin reports a **lookahead** (latency) to FL Studio, and FL Studio plays everything else that much
  later. So a note reaches the singer that long before it must sound: time enough to sing its consonants
  *before* the beat, as a singer does, and to render it. It is set by itself for each voice and the words:
  0.75 to 1.5 s (:meth:`.session.Session.warm`).
* A note's length is known only when its key goes up. The first time new notes play, the singer sings each one
  as long as it guesses and corrects the guess when the note ends (:mod:`.session`).
* Every note heard while FL Studio plays is **learned**, with its place in the song (:mod:`.score`). Each
  learned phrase is then sung in one piece, exactly as the Sing page would sing it, so from the second time
  through (and in an export) every phrase is sung whole. The learned notes are saved in the FL Studio project.
  A looping pattern is learned too, and sung whole from its second round.
* Syllables follow the song: the n-th note of the song sings the n-th syllable, wherever playback starts.

Modules: :mod:`.voices` (what can sing), :mod:`.lyrics` (syllables for notes), :mod:`.score` (learned notes),
:mod:`.session` (the singing), :mod:`.takes` (rendering notes), :mod:`.schedule` (what the plugin plays and
where new audio goes in), :mod:`.worker` (the second process), :mod:`.protocol` and :mod:`.server` (the
plugin's VoiceForge process), :mod:`.host` (a stand-in for FL Studio: a song through the singer, for tests and
listening) and :mod:`.client` (the plugin's side, in Python).
"""
from __future__ import annotations

from .lyrics import Lyrics
from .score import Score, ScoreNote
from .session import Edit, Event, Session
from .voices import list_voices, resolve_voice

__all__ = ['Session', 'Event', 'Edit', 'Score', 'ScoreNote', 'Lyrics', 'list_voices', 'resolve_voice']
