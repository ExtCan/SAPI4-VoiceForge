"""Command line of the Wave Synth: ``voiceforge wavesynth ACTION`` (= ``py -m voiceforge.wavesynth ACTION``).

    voiceforge wavesynth presets                       the presets
    voiceforge wavesynth presets Robot                 one preset in full
    voiceforge wavesynth settings                      every setting: range, unit, what it does
    voiceforge wavesynth speak "Hello there." --preset Robot -o hello.wav --lwv hello.lwv
    voiceforge wavesynth speak "Hi." --voice tin.wsv --set echo_on=on --set pitch=80 -o hi.wav
    voiceforge wavesynth save tin.wsv --preset Robot --set pitch=80 --name "Tin man"
    voiceforge wavesynth line "Hello there." -o hello.line.json      (the reader's phones, to speak again later)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
from typing import List, Optional

from ..errors import VoiceForgeError


def _parser() -> argparse.ArgumentParser:
    from . import PARAM, READERS
    ap = argparse.ArgumentParser(
        prog='voiceforge wavesynth', formatter_class=argparse.RawDescriptionHelpFormatter,
        description='The Wave Synth: VoiceForge\'s own voice engine, made of waveforms and noises. A Microsoft\n'
                    'voice (Sam, Mary or Mike) reads the text; the Wave Synth makes the sound, with the tools of a\n'
                    'voice and of a synthesizer (vibrato, LFOs, filter, chorus, echo...). See docs/WAVESYNTH.md.',
        epilog='Examples:\n'
               '  voiceforge wavesynth presets\n'
               '  voiceforge wavesynth speak "Hello there." --preset Robot -o hello.wav --lwv hello.lwv\n'
               '  voiceforge wavesynth save tin.wsv --preset Robot --set pitch=80 --set echo_on=on\n'
               '  voiceforge wavesynth settings')
    sub = ap.add_subparsers(dest='action', metavar='ACTION')
    sub.required = True

    t = sub.add_parser('presets', help='list the presets, or show one in full')
    t.add_argument('name', nargs='?', help='a preset to show in full')
    t.add_argument('--json', action='store_true', help='print JSON')

    t = sub.add_parser('settings', help='list every setting: its range, unit and what it does')
    t.add_argument('--json', action='store_true', help='print JSON')

    def voice_args(t):
        g = t.add_mutually_exclusive_group()
        g.add_argument('--preset', metavar='NAME', help='start from a preset (default Classic; see "presets")')
        g.add_argument('--voice', metavar='FILE.wsv', help='start from a voice file')
        t.add_argument('--set', action='append', default=[], metavar='KEY=VALUE',
                       help='change a setting (repeatable; see "settings"), e.g. --set pitch=80 --set echo_on=on')
        t.add_argument('--reader', choices=[r for r, _ in READERS],
                       help='the Microsoft voice that reads the text (default: the voice\'s, %s)'
                            % PARAM['reader'].default)

    def text_args(t):
        t.add_argument('text', nargs='?', help='the text ("-" = read stdin)')
        t.add_argument('--text-file', metavar='FILE', help='read the text from a file (UTF-8)')
        t.add_argument('--engine', default='auto', choices=('auto', 'engine', 'python'),
                       help='how the reader reads: the installed Microsoft engine (exact), VoiceForge\'s own front '
                            'end, or auto (the engine when it is there; default)')

    t = sub.add_parser('speak', help='say a text with a Wave Synth voice: WAV, and LWV for MS Agent\'s lip-sync')
    text_args(t)
    t.add_argument('--line', metavar='LINE.json', help='speak a phone line saved with "line" (no text needed)')
    voice_args(t)
    t.add_argument('-o', '--output', required=True, metavar='OUT.wav', help='the WAV to write')
    t.add_argument('--lwv', metavar='OUT.lwv', help='also write an LWV file: the sound with MS Agent\'s lip-sync')
    t.add_argument('--seed', type=int, default=None, metavar='N',
                   help='another take of the random parts (drift, shaky voice, glitch...; default 7)')
    t.add_argument('--play', action='store_true', help='play the WAV (Windows)')
    t.add_argument('--json', action='store_true', help='print JSON')

    t = sub.add_parser('save', help='write a voice file (.wsv) from a preset or a voice and changes')
    t.add_argument('output', metavar='OUT.wsv', help='the voice file to write')
    voice_args(t)
    t.add_argument('--name', help='the voice\'s name (default: the file\'s name)')
    t.add_argument('--json', action='store_true', help='print JSON')

    t = sub.add_parser('line', help='save how the reader reads a text (phones, times, pitch) as JSON')
    text_args(t)
    t.add_argument('--reader', choices=[r for r, _ in READERS], default=PARAM['reader'].default,
                   help='the Microsoft voice that reads it (default %(default)s)')
    t.add_argument('-o', '--output', required=True, metavar='LINE.json', help='the file to write')
    t.add_argument('--json', action='store_true', help='print JSON')
    return ap


def _text(a) -> str:
    if a.text_file:
        with open(a.text_file, encoding='utf-8-sig') as f:
            return f.read()
    if a.text == '-':
        return sys.stdin.read()
    return a.text or ''


def _voice(a) -> dict:
    from . import load_voice, preset, validate
    if a.voice:
        v, _ = load_voice(a.voice)
    else:
        v = preset(a.preset or 'Classic')
    changes = {}
    for item in a.set:
        key, sep, value = item.partition('=')
        if not sep or not key.strip():
            raise VoiceForgeError('--set needs KEY=VALUE (got %r)' % item)
        changes[key.strip()] = value.strip()
    if a.reader:
        changes['reader'] = a.reader
    return validate(dict(v, **changes), strict=True)


def _settings_rows() -> List[dict]:
    from . import PARAMS
    rows = []
    for p in PARAMS:
        r = {'key': p.key, 'label': p.label, 'kind': p.kind, 'default': p.default, 'group': p.group,
             'help': p.help}
        if p.kind in ('int', 'float'):
            r.update(min=p.lo, max=p.hi, unit=p.unit)
        if p.kind == 'choice':
            r['choices'] = [v for v, _ in p.choices]
        rows.append(r)
    return rows


def main(argv: Optional[List[str]] = None) -> int:
    from . import (GROUPS, PARAMS, PRESETS, PhoneLine, describe, find_preset, lwv_timeline, preset, read_line, render,
                   save_voice, SEED)
    a = _parser().parse_args(argv)
    try:
        if a.action == 'presets':
            if a.name:
                name = find_preset(a.name)
                if name is None:
                    raise VoiceForgeError('no preset called %r (there are: %s)' % (a.name, ', '.join(PRESETS)))
                v = preset(name)
                if a.json:
                    print(json.dumps({'name': name, 'settings': v}, indent=1))
                    return 0
                print('%s: %s' % (name, describe(v)))
                for g, title in GROUPS:
                    items = ['%s=%s' % (p.key, v[p.key]) for p in PARAMS if p.group == g]
                    print('  %s: %s' % (title, '\n    '.join(textwrap.wrap(', '.join(items), 96))))
                return 0
            rows = [{'name': n, 'description': describe(preset(n))} for n in PRESETS]
            if a.json:
                print(json.dumps(rows, indent=1))
                return 0
            for r in rows:
                print('%-16s %s' % (r['name'], r['description']))
            print('\nuse: voiceforge wavesynth speak "Hello." --preset "Old timer" -o hello.wav')
            return 0
        if a.action == 'settings':
            rows = _settings_rows()
            if a.json:
                print(json.dumps(rows, indent=1))
                return 0
            for g, title in GROUPS:
                print(title)
                for r in (r for r in rows if r['group'] == g):
                    if r['kind'] == 'choice':
                        rng = ' | '.join(map(str, r['choices']))
                    elif r['kind'] == 'bool':
                        rng = 'on | off'
                    else:
                        rng = '%g..%g %s' % (r['min'], r['max'], r['unit'])
                    print('  %-18s %s (default %s)' % (r['key'], rng.strip(), r['default']))
                    for ln in textwrap.wrap(r['help'], 92):
                        print('      ' + ln)
            return 0
        if a.action == 'save':
            v = _voice(a)
            name = a.name or os.path.splitext(os.path.basename(a.output))[0]
            path = save_voice(os.path.abspath(a.output), v, name)
            if a.json:
                print(json.dumps({'output': path, 'name': name, 'settings': v}, indent=1))
            else:
                print('wrote %s (%s: %s)' % (path, name, describe(v)))
            return 0
        if a.action == 'line':
            text = _text(a)
            line = read_line(text, {'reader': a.reader}, a.engine)
            path = os.path.abspath(a.output)
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                json.dump(line.to_dict(), f)
            info = {'output': path, 'phones': len(line.phones), 'words': len(line.words), 'seconds': line.seconds,
                    'reader': a.reader}
            print(json.dumps(info, indent=1) if a.json else 'wrote %s (%d phones, %.2f s, read by %s)' % (
                path, len(line.phones), line.seconds, a.reader))
            return 0
        # speak
        v = _voice(a)
        if a.line:
            with open(a.line, encoding='utf-8') as f:
                line = PhoneLine.from_dict(json.load(f))
        else:
            text = _text(a)
            if not text.strip():
                raise VoiceForgeError('give the text to say (or --text-file, or --line)')
            line = read_line(text, v, a.engine)
        pcm, rate = render(line, v, SEED if a.seed is None else a.seed)
        from ..wavio import write_wav
        out = os.path.abspath(a.output)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        write_wav(out, pcm, rate)
        info = {'output': out, 'seconds': round(len(pcm) / float(rate), 3), 'rate': rate,
                'voice': describe(v), 'reader': line.reader or v['reader']}
        if a.lwv:
            from ..agent import lwv
            lp = os.path.abspath(a.lwv)
            lwv.write_lwv(lp, pcm, rate, line.balloon_text(), lwv_timeline(line, v))
            info['lwv'] = lp
        if a.json:
            print(json.dumps(info, indent=1))
        else:
            print('wrote %s (%.2f s at %d Hz; %s)' % (out, info['seconds'], rate, info['voice']))
            if a.lwv:
                print('wrote %s (MS Agent lip-sync)' % info['lwv'])
        if a.play:
            if os.name != 'nt':
                raise VoiceForgeError('--play is available on Windows only; open %s in a player' % out)
            import winsound
            winsound.PlaySound(out, winsound.SND_FILENAME)
        return 0
    except (VoiceForgeError, ValueError, OSError) as e:
        print('error: %s' % e, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
