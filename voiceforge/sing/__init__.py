"""Singing: melodies, MIDI, lyrics and a singing renderer for the old voices (ARCHITECTURE.md section 13).

* :mod:`.melody`: :class:`Melody` / :class:`Note` (beats, tempo map, key), pitch helpers and the
  text notation (:func:`parse_notation`, ``"C4/4 D4/8 E4/8 F#4/2"``);
* :mod:`.midi`: a pure-Python Standard MIDI File reader (:func:`parse_midi`, :func:`midi_info`) and
  writer (:func:`melody_to_midi`);
* :mod:`.melodies`: public-domain tunes as note data only (:func:`melodies.get`);
* :mod:`.lyrics`: syllables and one-syllable-per-note assignment (:func:`assign_lyrics`);
* :mod:`.curve`: the pitch plan every path follows (glides centred on the beat, vibrato);
* :mod:`.render`: :func:`render` (voice, melody) -> (pcm, rate, timeline). Microsoft voices sing
  *exactly* through the bit-exact back end; TruVoice and TTS3000 through per-syllable PSOLA.
  :func:`verify` measures pitch and onsets from the audio.

Example::

    from voiceforge import sing
    mel = sing.melodies.get('twinkle')
    pcm, rate, tl = sing.render('sam', mel, text='la la la la la la la')
    report = sing.verify(pcm, rate, tl)          # measured F0 per note, in cents
"""
from __future__ import annotations

from . import melodies
from .curve import CurveNote, PitchCurve
from .lyrics import Syllable, assign_lyrics, syllabify
from .melody import (Melody, Note, cents, hz_to_midi, midi_to_hz, note_name, parse_key, parse_notation,
                     parse_pitch)
from .midi import melody_to_midi, midi_info, parse_midi, write_midi
from .render import (ENGINES, PARAMS, SingResult, SingTimeline, render, render_result, resolve_singer, tagged_text,
                     verify, voice_range)

__all__ = ['Melody', 'Note', 'parse_notation', 'parse_pitch', 'parse_key', 'midi_to_hz', 'hz_to_midi', 'note_name',
           'cents', 'parse_midi', 'midi_info', 'melody_to_midi', 'write_midi', 'melodies', 'assign_lyrics',
           'syllabify', 'Syllable', 'render', 'render_result', 'verify', 'voice_range', 'tagged_text',
           'resolve_singer', 'SingTimeline', 'SingResult', 'PARAMS', 'ENGINES', 'PitchCurve', 'CurveNote']
