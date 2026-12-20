"""``python -m voiceforge.singer``: the singer of the FL Studio plugin.

* ``serve [--log FILE] [--worker process|inline|none]``: what the plugin starts (it talks
  :mod:`voiceforge.singer.protocol` on standard input and output).
* ``voices [--json] [--no-engines]``: the voices it sings with.
* ``sing (MIDI | --melody NAME) --lyrics TEXT [--voice KEY] [--passes N] [--offline] [--latency S|auto]
  [--transpose N] [--tempo BPM] [--out PREFIX]``: plays a song through the singer the way FL Studio would and
  writes each time through to a WAV (PREFIX-1.wav, PREFIX-2.wav...), to hear it without FL Studio.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import List, Optional


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='python -m voiceforge.singer',
                                description='The singer of the VoiceForge FL Studio plugin.')
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('serve', help='serve the plugin on standard input and output')
    s.add_argument('--log', help='append the log to this file')
    s.add_argument('--worker', choices=('process', 'inline', 'none'), default='process',
                   help='who renders learned phrases (default: a second process)')
    v = sub.add_parser('voices', help='list the voices that can sing')
    v.add_argument('--json', action='store_true', help='as JSON')
    v.add_argument('--no-engines', action='store_true', help='skip TruVoice and TTS3000 (faster)')
    g = sub.add_parser('sing', help='play a song through the singer as FL Studio would, into WAV files')
    g.add_argument('midi', nargs='?', help='a MIDI file (or use --melody)')
    g.add_argument('--melody', help='a built-in melody (python -m voiceforge sing --list-melodies)')
    g.add_argument('--lyrics', required=True, help='the words (hyphens split syllables: twin-kle)')
    g.add_argument('--voice', default=None, help='a voice key from "voices" (default: the Wave Synth\'s Classic)')
    g.add_argument('--passes', type=int, default=2, help='times through the song (default 2)')
    g.add_argument('--offline', action='store_true', help='as FL Studio exports (the plugin waits for the singer)')
    g.add_argument('--latency', default='auto', help="lookahead in seconds, or 'auto' (default)")
    g.add_argument('--transpose', type=int, default=0, help='move the notes by semitones')
    g.add_argument('--tempo', type=float, default=None, help='play at this tempo (bpm)')
    g.add_argument('--out', default='singer', help='WAV name prefix (default: singer)')
    g.add_argument('--rate', type=int, default=48000, help='sample rate (default 48000)')
    return p


def _voices(a: argparse.Namespace) -> int:
    from .voices import list_voices
    vs = list_voices(include_engines=not a.no_engines)
    if a.json:
        print(json.dumps(vs, indent=1))
    else:
        group = None
        for v in vs:
            if v['group'] != group:
                group = v['group']
                print('%s:' % group)
            print('  %-34s %s' % (v['key'], v['label']))
    return 0


def _sing(a: argparse.Namespace) -> int:
    import numpy as np
    from ..errors import VoiceForgeError
    from ..wavio import write_wav
    from .host import simulate, song_from_melody
    from .voices import DEFAULT_VOICE
    try:
        if a.midi:
            from ..sing.midi import parse_midi
            mel = parse_midi(a.midi)
        elif a.melody:
            from ..sing import melodies
            mel = melodies.get(a.melody)
        else:
            print('give a MIDI file or --melody', file=sys.stderr)
            return 2
    except (VoiceForgeError, OSError, KeyError) as e:
        print('cannot read the song: %s' % e, file=sys.stderr)
        return 1
    notes, tempo = song_from_melody(mel)
    for n in notes:
        n.pitch += a.transpose
    if a.tempo:
        tempo = float(a.tempo)
    settings = {'voice': a.voice or DEFAULT_VOICE, 'lyrics': a.lyrics, 'latency': a.latency}
    results, session = simulate(notes, tempo, settings, passes=max(1, a.passes), rate=a.rate,
                                mode='offline' if a.offline else 'realtime')
    for p in session.problems:
        print('problem: %s' % p, file=sys.stderr)
    for k, r in enumerate(results):
        path = '%s-%d.wav' % (a.out, k + 1)
        write_wav(path, (np.clip(r.audio, -1.0, 1.0) * 32767).astype(np.int16), a.rate)
        st = r.stats
        print('%s: pass %d, %d windows, %d learned phrases, %d late notes' % (
            path, k + 1, st.get('windows', 0), st.get('phrases_used', 0), st.get('late', 0)))
    print('lookahead %.2f s' % session.latency_s)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    a = _parser().parse_args(argv)
    if a.cmd == 'serve':
        from .server import serve
        return serve(a.log, a.worker)
    logging.basicConfig(level=logging.WARNING)
    if a.cmd == 'voices':
        return _voices(a)
    return _sing(a)


if __name__ == '__main__':
    sys.exit(main())
