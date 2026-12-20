"""Command line for singing: ``py -m voiceforge.sing --voice sam --melody twinkle --text "..." -o out.wav``.

See docs/SINGING.md. Every option has a help text; ``--list`` shows the melody library.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import List, Optional

from ..errors import VoiceForgeError

log = logging.getLogger('voiceforge.sing.cli')


def _default(key: str):
    from .render import PARAMS
    return next(p['default'] for p in PARAMS if p['key'] == key)


def _parser() -> argparse.ArgumentParser:
    from .render import ENGINES
    ap = argparse.ArgumentParser(prog='python -m voiceforge.sing', description='Make an old voice sing a melody.')
    src = ap.add_mutually_exclusive_group()
    src.add_argument('--melody', help='library melody name (see --list)')
    src.add_argument('--midi', help='a MIDI file (.mid / .kar / .rmi)')
    src.add_argument('--notes', help='melody in text notation, e.g. "T=100 C4/4 D4 E4/2"')
    ap.add_argument('--list', action='store_true', help='list the melody library and exit')
    ap.add_argument('--voice', default='sam',
                    help="sam | mary | mike | a .vce file | truvoice[:mode] | tts3000[:lang/gender] | "
                         "wavesynth[:PRESET] or a .wsv file (default sam)")
    ap.add_argument('--text', help='lyrics: one syllable per note; "_" holds a syllable, "%%" leaves a note silent')
    ap.add_argument('--engine', default='auto', choices=ENGINES,
                    help='auto (exact for MS voices, psola for L&H, wavesynth for Wave Synth voices), exact, psola, '
                         'engine (original MS engine) or wavesynth')
    ap.add_argument('--track', type=int, help='MIDI track index (default: the one with most notes)')
    ap.add_argument('--channel', type=int, help='MIDI channel 1..16 to keep (default: all)')
    ap.add_argument('--tempo', type=float, help='tempo in quarter notes per minute (overrides the melody)')
    ap.add_argument('--transpose', default='auto', help="'auto' (octaves), 'fit' (semitones) or a number of semitones")
    ap.add_argument('--vibrato', type=float, default=None,
                    help='vibrato depth in cents on long notes (0-100; default %s; 20-40 is natural, 0 = none)'
                    % _default('vibrato_cents'))
    ap.add_argument('--vibrato-rate', type=float, default=None, help='vibrato speed in Hz (2-9; default %s)'
                    % _default('vibrato_rate'))
    ap.add_argument('--glide', type=float, default=None,
                    help='slide between joined notes, seconds, centred on the beat (0-0.2; default %s)'
                    % _default('glide'))
    ap.add_argument('--smoothness', type=float, default=None,
                    help='how a long note holds its vowel, Microsoft voices (0-100; default %s; 0 = copies of the '
                         'recorded piece in a row, the old way)' % int(_default('smoothness')))
    ap.add_argument('--consonants', type=float, default=1.0, help='consonant length factor (0.3-2)')
    ap.add_argument('--volume', type=float, default=1.0,
                    help='loudness factor (0-2); when samples clip, the output names the volume that avoids it')
    ap.add_argument('--vowel', default='AA1', help='vowel for notes without lyrics (AA1 ah, IY1 ee, UW1 oo, OW1 oh)')
    ap.add_argument('--variant', help='CFG variant of a Microsoft voice (name or GUID)')
    ap.add_argument('-o', '--out', help='output WAV file')
    ap.add_argument('--timeline', help='also write the timeline as JSON to this file')
    ap.add_argument('--midi-out', help='also write the melody (as sung, with lyrics) as a MIDI file')
    ap.add_argument('-v', '--verbose', action='store_true', help='log progress')
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = _parser()
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING, format='%(levelname)s %(message)s')
    from . import melodies
    from .melody import parse_notation
    from .midi import parse_midi, write_midi
    from .render import render_result, verify
    if a.list:
        for d in melodies.catalog():
            print('%-15s %-55s %5.1f s  %s' % (d['name'], d['title'][:55], d['seconds'], d['license']))
        return 0
    if not a.out:
        ap.error('give -o OUT.wav (or --list)')
    try:
        if a.midi:
            mel = parse_midi(a.midi, track=a.track, channel=(a.channel - 1) if a.channel else None)
        elif a.notes:
            mel = parse_notation(a.notes)
        else:
            mel = melodies.get(a.melody or 'twinkle')
        if a.tempo:
            mel = mel.with_tempo(a.tempo)
        tr = a.transpose if a.transpose in ('auto', 'fit') else int(a.transpose)
        r = render_result(a.voice, mel, engine=a.engine, text=a.text, transpose=tr, vibrato_cents=a.vibrato,
                          vibrato_rate=a.vibrato_rate, glide=a.glide, smoothness=a.smoothness, consonant_scale=a.consonants, volume=a.volume,
                          vowel=a.vowel, variant=a.variant)
        from ..wavio import write_wav
        write_wav(a.out, r.pcm, r.rate)
        if a.timeline:
            with open(a.timeline, 'w', encoding='utf-8') as f:
                f.write(r.timeline.to_json())
        if a.midi_out and r.timeline.melody is not None:
            write_midi(r.timeline.melody, a.midi_out)
        rep = verify(r.pcm, r.rate, r.timeline)
        for m in r.timeline.messages:
            print('note:', m)
        print(json.dumps({'out': a.out, 'seconds': round(r.seconds, 2), 'engine': r.timeline.engine,
                          'transpose': r.timeline.transpose, 'notes': len(r.timeline.notes),
                          'max_abs_cents': rep['max_abs_cents'], 'max_abs_spread_cents': rep['max_abs_spread_cents'],
                          'onsets_measured': rep['n_onsets'], 'max_abs_onset_ms': rep['max_abs_onset_ms'],
                          'mean_onset_ms': rep['mean_onset_ms'], 'clamped_periods': rep.get('clamped_periods'),
                          'peak': r.timeline.peak, 'safe_volume': r.timeline.safe_volume}))
        return 0
    except (VoiceForgeError, ValueError, OSError) as e:
        print('error: %s' % e, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
