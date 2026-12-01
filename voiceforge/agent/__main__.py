"""Command line for MS Agent support: ``python -m voiceforge.agent <command>``.

Commands:
  chars                         list the installed Agent characters
  info CHARACTER                load a character and print its details (voice, size, animations)
  lwv-info FILE                 describe an LWV/WAV file (words, phones, mouth track, problems)
  make-lwv OUT --text T (--voice V | --wav IN [--timeline JSON])
                                write an LWV with lip-sync data
  speak CHARACTER [--text T] [--audio FILE] [--tts-mode GUID] [--pitch HZ] [--speed WPM] [--capture DIR]
                                make a character speak (the "Test in MS Agent" feature; the
                                timeout grows with the sound's length)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Optional

from . import lwv, msagent


def _cmd_chars(a: argparse.Namespace) -> int:
    for c in msagent.characters(a.folder):
        print('%-14s %8d  %s' % (c['name'], c['size'], c['path']))
    return 0


def _cmd_info(a: argparse.Namespace) -> int:
    print(json.dumps(msagent.character_info(a.character), indent=1, ensure_ascii=False))
    return 0


def _cmd_lwv_info(a: argparse.Namespace) -> int:
    info = lwv.read_lwv(a.file)
    out = {'rate': info.rate, 'channels': info.channels, 'bits': info.bits, 'seconds': round(info.seconds, 3),
           'has_marks': info.has_marks, 'text': info.text, 'words': len(info.words), 'phones': len(info.phones),
           'problems': lwv.validate_lwv(info)}
    if info.mark_lists > 1:
        # several WPMK lists: say which ones MS Agent takes the words and phones from (0-based)
        out['mark_lists'] = info.mark_lists
        out['marks_used_from'] = {'words': info.word_list, 'phones': info.phone_list}
    if a.verbose:
        out['word_marks'] = [[w.start, w.end, w.text] for w in info.words]
        out['phone_marks'] = [[p.start, p.end, p.label, p.ipa] for p in info.phones]
        out['mouth_track'] = ''.join(str(m) for m in info.mouth_track())
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0 if not out['problems'] or not info.has_marks else 1


def _cmd_make_lwv(a: argparse.Namespace) -> int:
    if a.voice:
        from ..engines import sapi4
        r = sapi4.render(a.text, voice=a.voice, events=True, dump_segments=True if a.voice in ('Sam', 'Mary', 'Mike') else False)
        pcm, sr, tl = r.pcm, r.rate, lwv.timeline_from_render(r)
    elif a.wav:
        from .. import wavio
        x, sr = wavio.read_wav(a.wav)
        pcm = wavio.float_to_int16(x)
        tl = None
        if a.timeline:
            with open(a.timeline, encoding='utf-8') as f:
                tl = json.load(f)
    else:
        print('make-lwv needs --voice or --wav', file=sys.stderr)
        return 2
    info = lwv.write_lwv(a.out, pcm, sr, a.text, tl)
    print('%s: %.2f s, %d phones, %d words' % (a.out, info.seconds, len(info.phones), len(info.words)))
    return 0


def _cmd_speak(a: argparse.Namespace) -> int:
    pos = tuple(int(v) for v in a.position.split(',')) if a.position else None
    pad = tuple(int(v) for v in a.capture_pad.split(',')) if a.capture_pad else None
    r = msagent.speak(a.character, a.text, a.audio, a.tts_mode, a.pitch, a.speed, language=a.language,
                      position=pos, capture_dir=a.capture, capture_ms=a.capture_ms, capture_pad=pad,
                      hold_ms=a.hold_ms, timeout=a.timeout)
    out = {'ok': r.ok, 'error': r.error, 'speak_ms': round(r.speak_ms), 'captures': len(r.captures),
           'timeout_s': round(r.timeout_s)}
    if a.capture and r.captures:
        act = msagent.mouth_activity(r)
        out['mouth'] = {k: act[k] for k in ('frames', 'changed_frames', 'distinct', 'region')}
    print(json.dumps(out))
    return 0 if r.ok else 1


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog='python -m voiceforge.agent', description='MS Agent lip-sync audio (LWV) and Agent test driver.')
    p.add_argument('-v', '--verbose', action='store_true', help='more output (and debug logging)')
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('chars', help='list the installed Agent characters')
    s.add_argument('--folder', help='characters folder (default: %%WINDIR%%\\msagent\\chars)')
    s = sub.add_parser('info', help='details of one character (loads it, does not show it)')
    s.add_argument('character', help='character name or .acs path')
    s = sub.add_parser('lwv-info', help='describe an LWV or WAV file')
    s.add_argument('file', help='the .lwv/.wav file')
    s = sub.add_parser('make-lwv', help='write an LWV file with lip-sync data')
    s.add_argument('out', help='output .lwv path')
    s.add_argument('--text', required=True, help='the words spoken (stored for the word balloon)')
    s.add_argument('--voice', help='render the text with this SAPI 4 voice and use its exact phone timings')
    s.add_argument('--wav', help='use this recording instead (mouth from --timeline, else from loudness)')
    s.add_argument('--timeline', help='JSON file {phones: [...], words: [...]} for --wav')
    s = sub.add_parser('speak', help='make a character speak in MS Agent')
    s.add_argument('character', help='character name or .acs path')
    s.add_argument('--text', help=msagent.PARAMS['text']['help'])
    s.add_argument('--audio', help=msagent.PARAMS['audio']['help'])
    s.add_argument('--tts-mode', help=msagent.PARAMS['tts_mode_guid']['help'])
    s.add_argument('--pitch', type=int, help=msagent.PARAMS['pitch']['help'])
    s.add_argument('--speed', type=int, help=msagent.PARAMS['speed']['help'])
    s.add_argument('--language', type=int, help=msagent.PARAMS['language']['help'])
    s.add_argument('--position', help='X,Y screen position')
    s.add_argument('--capture', help=msagent.PARAMS['capture_dir']['help'])
    s.add_argument('--capture-ms', type=int, default=50, help=msagent.PARAMS['capture_ms']['help'])
    s.add_argument('--capture-pad', metavar='L,T,R,B', help=msagent.PARAMS['capture_pad']['help'])
    s.add_argument('--hold-ms', type=int, default=300, help=msagent.PARAMS['hold_ms']['help'])
    s.add_argument('--timeout', type=float, default=60.0, help=msagent.PARAMS['timeout']['help'])
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.WARNING, format='%(levelname)s %(name)s: %(message)s')
    return {'chars': _cmd_chars, 'info': _cmd_info, 'lwv-info': _cmd_lwv_info, 'make-lwv': _cmd_make_lwv,
            'speak': _cmd_speak}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
