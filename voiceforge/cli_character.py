r"""``voiceforge character ...``: the character-voice workflow on the command line (:mod:`voiceforge.character`).

::

    voiceforge character presets [--lang ged]                       ready-made characters
    voiceforge character voices                                     base voices of every engine
    voiceforge character params eng/male                            the editable parameters of a voice
    voiceforge character new "Grumpy wizard" --preset wizard -o wizard.vfchar
    voiceforge character new Robo --voice ged/male --pitch -2 --set intonation=0 -o robo.vfchar
    voiceforge character edit wizard.vfchar --pitch -4 --set vq_shimmer=0.3
    voiceforge character show wizard.vfchar                         settings + how it will be built
    voiceforge character preview wizard.vfchar "You shall not pass!" -o line.wav --play
    voiceforge character build wizard.vfchar -o build/wizard       patched voice DLL (if needed) + agent.json
    voiceforge character install build/wizard -o install_wizard.ps1 admin script (or --apply when elevated)
    voiceforge character agent wizard.vfchar --language jscript     MS Agent settings and example code
    voiceforge character list [DIR]                                 saved characters

``cli.py`` calls :func:`register` with its sub-parser collection.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import character as C
from .cli import add_confirm_crash_option, cli_wording, crash_confirmed_warning, expand_confirm_crash
from .errors import ValidationError, VoiceForgeError

_FIELDS = {'pitch': 'pitch_semitones', 'speed': 'speed', 'formant': 'formant_shift', 'breathiness': 'breathiness'}


class _Fmt(argparse.RawDescriptionHelpFormatter):
    def __init__(self, prog):
        super().__init__(prog, max_help_position=30, width=100)


def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    g = p.add_argument_group('output')
    g.add_argument('-v', '--verbose', action='store_true', default=argparse.SUPPRESS,
                   help='show log messages (and the traceback of a failure)')
    g.add_argument('-q', '--quiet', action='store_true', default=argparse.SUPPRESS, help='print only errors')
    g.add_argument('--json', action='store_true', default=argparse.SUPPRESS, help='print the result as JSON')
    return p


def _out(args, *parts: Any) -> None:
    if not getattr(args, 'quiet', False) and not getattr(args, 'json', False):
        print(*parts)


def _data(obj: Any) -> None:
    def default(o):
        if isinstance(o, C.CharacterVoice):
            return o.to_dict()
        if hasattr(o, 'tolist'):
            return o.tolist()
        return str(o)
    print(json.dumps(obj, indent=1, ensure_ascii=False, default=default))


def _parse_value(s: str) -> Any:
    """KEY=VALUE values: JSON when it parses (numbers, true/false, null, "strings"), else the raw string."""
    try:
        return json.loads(s)
    except ValueError:
        return s


def _apply_edits(cv: C.CharacterVoice, args) -> C.CharacterVoice:
    changes: dict = {}
    for opt, field in _FIELDS.items():
        v = getattr(args, opt, None)
        if v is not None:
            changes[field] = float(v)
    for opt in ('name', 'voice', 'description'):
        v = getattr(args, opt, None)
        if v is not None:
            changes[opt] = v
    if getattr(args, 'text', None) is not None:
        changes['text_sample'] = args.text
    if getattr(args, 'effect', None) is not None:
        changes['effect'] = args.effect or None
    params = dict(cv.params)
    for kv in getattr(args, 'set', None) or []:
        if '=' not in kv:
            raise ValidationError('--set needs KEY=VALUE (got %r)' % kv)
        k, v = kv.split('=', 1)
        k = k.strip()
        if k in _FIELDS.values() or k in ('effect', 'text_sample', 'description', 'name', 'voice'):
            changes[k] = _parse_value(v) if k not in ('text_sample', 'description', 'name', 'voice') else v
        else:
            params[k] = _parse_value(v)
    for k in getattr(args, 'unset', None) or []:
        params.pop(k, None)
    changes['params'] = params
    return cv.copy(**changes)


def _check(cv: C.CharacterVoice, strict: bool = True) -> None:
    p = C.validate(cv)
    if p and strict:
        raise ValidationError('invalid character: ' + '; '.join(p), p)


def _summary(cv: C.CharacterVoice) -> list[str]:
    lines = ['%s  (%s, %s)' % (cv.name, cv.engine, cv.voice)]
    if cv.description:
        lines.append('  ' + cv.description)
    lines.append('  pitch %+.2f st, speed %.2f, formant %.2f, breathiness %+.2f%s' % (
        cv.pitch_semitones, cv.speed, cv.formant_shift, cv.breathiness, ', effect %s' % cv.effect if cv.effect else ''))
    if cv.params:
        lines.append('  params: ' + ', '.join('%s=%s' % kv for kv in sorted(cv.params.items())))
    if cv.text_sample:
        lines.append('  sample: %s' % cv.text_sample)
    return lines


# ------------------------------------------------------------------------------------------------ commands
def cmd_presets(args) -> int:
    rows = []
    # strict: an unknown --lang / --voice / --engine is an error (exit 1), not an empty list
    for p in C.presets(args.engine, args.voice or args.lang, strict=True):
        cv = p['character']
        rows.append({'id': p['id'], 'label': p['label'], 'voice': cv.voice, 'engine': cv.engine,
                     'description': p['description'], 'character': cv.to_dict()})
    if getattr(args, 'json', False):
        _data(rows)
        return 0
    if not rows:
        _out(args, 'no presets (is the engine available? see "voiceforge character voices")')
    for r in rows:
        _out(args, '%-18s %-12s %s' % (r['id'], r['voice'], r['description']))
    return 0


def cmd_voices(args) -> int:
    rows = []
    for name, b in sorted(C.backends().items()):
        if args.engine and name != args.engine:
            continue
        av = b.available()
        try:
            rows += [dict(v, engine=name) for v in b.voices()]
        except VoiceForgeError as e:
            av = dict(av, why='%s (%s)' % (av.get('why', ''), e))
        if not getattr(args, 'json', False):
            _out(args, '[%s] %s' % (name, av.get('why', '')))
    if getattr(args, 'json', False):
        _data(rows)
        return 0
    for v in rows:
        hz = v.get('default_pitch_hz')
        _out(args, '  %-14s %-40s %s' % (v['id'], v.get('label', ''), '%.0f Hz' % hz if hz else ''))
    for eng, why in C.backend_errors().items():
        _out(args, '[%s] not available: %s' % (eng, why))
    return 0


def cmd_params(args) -> int:
    b = C.get_backend(args.engine)
    rows = b.parameters(args.voice)
    if getattr(args, 'json', False):
        _data(rows)
        return 0
    for p in rows:
        rng = '%s..%s' % (p['min'], p['max']) if 'min' in p else ', '.join(str(c['value']) for c in p.get('choices', []))
        _out(args, '%-18s %-14s default %-8s %s' % (p['key'], rng, p.get('default'), p.get('unit', '')))
        _out(args, '    %s' % p.get('help', ''))
    return 0


def _new_character(args) -> C.CharacterVoice:
    if args.preset:
        hits = [p for p in C.presets(args.engine, args.voice, strict=True)
                if p['id'] == args.preset or p['id'].split('/')[-1] == args.preset]
        if not hits:
            names = sorted({p['id'].split('/')[-1] for p in C.presets(args.engine)})
            raise ValidationError('unknown preset %r%s (known: %s)' % (
                args.preset, ' for voice %s' % args.voice if args.voice else '', ', '.join(names)))
        cv = hits[0]['character'].copy(name=args.name)
        if args.voice:
            cv = cv.copy(voice=args.voice)
    else:
        if not args.voice:
            raise ValidationError('pick a base voice with --voice (see "voiceforge character voices") or a --preset')
        cv = C.CharacterVoice(name=args.name, engine=args.engine, voice=args.voice)
    return _apply_edits(cv, args)


def cmd_new(args) -> int:
    cv = _new_character(args)
    _check(cv, strict=not args.no_check)
    out = args.output or C.slug(cv.name) + C.EXTENSION
    if os.path.exists(out) and not args.force:
        raise ValidationError('%s exists (use --force to overwrite)' % out)
    path = C.save_character(cv, out)
    if getattr(args, 'json', False):
        _data({'path': path, 'character': cv.to_dict()})
    else:
        _out(args, 'wrote %s' % path)
        for line in _summary(cv):
            _out(args, line)
    return 0


def cmd_edit(args) -> int:
    cv = C.load_character(args.file)
    new = _apply_edits(cv, args)
    _check(new, strict=not args.no_check)
    path = C.save_character(new, args.output or args.file)
    if getattr(args, 'json', False):
        _data({'path': path, 'character': new.to_dict()})
    else:
        _out(args, 'wrote %s' % path)
        for line in _summary(new):
            _out(args, line)
    return 0


def cmd_show(args) -> int:
    cv = C.load_character(args.file)
    problems = C.validate(cv)
    info: dict = {'character': cv.to_dict(), 'problems': problems}
    b = C.backends().get(cv.engine)
    if b is not None and not problems and callable(getattr(b, 'plan', None)):
        pl = b.plan(cv)
        info['plan'] = {k: v for k, v in pl.items() if k != 'info'}
        info['agent'] = C.agent_settings(cv)
    if getattr(args, 'json', False):
        _data(info)
        return 0 if not problems else 1
    for line in _summary(cv):
        _out(args, line)
    for p in problems:
        _out(args, '  problem: %s' % p)
    if 'plan' in info:
        _out(args, '  builds as: %s%s' % (info['plan']['mode'], '' if info['plan']['mode'] == 'dll' else
                                         ' (no DLL; MS Agent pitch/speed only)'))
        for n in info['plan'].get('notes', []):
            _out(args, '  note: %s' % n)
    return 0 if not problems else 1


def cmd_preview(args) -> int:
    from .wavio import write_wav
    cv = C.load_character(args.file)
    text = args.text or cv.text_sample or C.default_text(cv)
    _out(args, 'rendering %r with %s ...' % (text[:60], cv.name))
    pcm, rate = C.preview(cv, text)
    out = args.output
    if not out:
        import tempfile
        out = os.path.join(tempfile.gettempdir(), 'vf_%s_preview.wav' % C.slug(cv.name))
    write_wav(out, pcm, rate)
    if getattr(args, 'json', False):
        _data({'wav': out, 'samples': int(len(pcm)), 'rate': rate, 'seconds': round(len(pcm) / float(rate), 3)})
    else:
        _out(args, 'wrote %s (%.2f s)' % (out, len(pcm) / float(rate)))
    if args.play:
        if os.name != 'nt':
            raise ValidationError('--play is available on Windows only; open %s in a player' % out)
        import winsound
        winsound.PlaySound(out, winsound.SND_FILENAME)
    return 0


def cmd_build(args) -> int:
    cv = C.load_character(args.file)
    out_dir = args.output or os.path.join(os.path.dirname(os.path.abspath(args.file)), C.slug(cv.name) + '_build')
    _out(args, 'building %s into %s ...' % (cv.name, out_dir))
    built = C.build(cv, out_dir)
    if getattr(args, 'json', False):
        _data(built)
        return 0
    for f in built['files']:
        _out(args, '  %s' % f)
    for n in built.get('notes', []):
        _out(args, '  note: %s' % n)
    ag = built['agent']
    _out(args, 'MS Agent: TTSModeID %s  Pitch %s  Speed %s%s' % (ag.get('TTSModeID'), ag.get('Pitch'), ag.get('Speed'),
                                                             '  tags %s' % ag['tags'] if ag.get('tags') else ''))
    return 0


def _resolve_built_paths(built: dict, folder: str) -> dict:
    """``built`` with its file paths made absolute.  Builds of older versions could store paths relative to the
    folder the build ran in; such a path is taken from the build folder itself (same file name)."""
    folder = os.path.abspath(folder)

    def fix(p):
        if not isinstance(p, str) or not p or os.path.isabs(p):
            return p
        return os.path.join(folder, os.path.basename(p))
    out = dict(built)
    if 'dll' in out:
        out['dll'] = fix(out['dll'])
    if isinstance(out.get('files'), list):
        out['files'] = [fix(p) for p in out['files']]
    return out


def _load_built(path: str) -> tuple[C.CharacterVoice, dict]:
    """(character, build result) from a build folder (build.json) or a .vfchar (built into a temp folder)."""
    if os.path.isdir(path):
        bj = os.path.join(path, C.BUILD_FILE)
        if not os.path.isfile(bj):
            raise ValidationError('%s is not a character build folder (no %s); run "voiceforge character build" '
                                  'first' % (path, C.BUILD_FILE))
        try:
            with open(bj, 'r', encoding='utf-8') as f:
                built = json.load(f)
        except (OSError, ValueError) as e:
            raise ValidationError('cannot read %s: %s' % (bj, e)) from e
        if not isinstance(built, dict) or not built.get('character_file'):
            raise ValidationError('%s is not a VoiceForge build result (no character_file)' % bj)
        cv = C.load_character(os.path.join(path, built['character_file']))
        return cv, _resolve_built_paths(built, path)
    cv = C.load_character(path)
    out_dir = os.path.join(os.path.dirname(os.path.abspath(path)), C.slug(cv.name) + '_build')
    return cv, C.build(cv, out_dir)


def cmd_install(args) -> int:
    from . import install
    cv, built = _load_built(args.source)
    plan = C.install_plan(cv, built, confirm_crash=getattr(args, 'confirm_crash', 0) or 0)
    if plan is None:
        ag = built.get('agent') or C.agent_settings(cv, built)
        if getattr(args, 'json', False):
            _data({'install': None, 'agent': ag})
        else:
            _out(args, '%s needs no installation (settings-only character). In MS Agent use:' % cv.name)
            _out(args, '  TTSModeID %s, Pitch %s, Speed %s' % (ag.get('TTSModeID'), ag.get('Pitch'), ag.get('Speed')))
        return 0
    if plan.errors:
        errs = [cli_wording(e, args) for e in plan.errors]
        raise ValidationError('cannot install %s: %s' % (cv.name, '; '.join(errs)), errs)
    # a TruVoice character installed as a new engine also needs registry entries, which only its own
    # script writer knows (voiceforge.tv.install); the generic writer and apply() handle files only
    engine_plan = callable(getattr(plan, 'write_script', None))
    if args.apply and engine_plan:
        raise VoiceForgeError('%s is installed as a new TruVoice engine, which also creates registry entries: '
                              'write the script (without --apply) and run it as administrator' % cv.name)
    warn = crash_confirmed_warning(args, plan)
    if warn and not getattr(args, 'quiet', False):
        print(warn, file=sys.stderr)
    if args.apply:
        done = install.apply(plan, confirm=True)
        if getattr(args, 'json', False):
            _data({'applied': done})
        else:
            for d in done:
                _out(args, '  %s' % d)
        return 0
    script = args.output or os.path.join(os.path.dirname(os.path.abspath(built['files'][0])) if built.get('files')
                                         else '.', 'install_%s.ps1' % C.slug(cv.name))
    if cv.engine == 'truvoice' or engine_plan:
        from .tv import install as tv_install          # handles both TruVoice plan kinds
        path = tv_install.write_install_script(plan, script)
    else:
        path = install.write_install_script(plan, script)
    if getattr(args, 'json', False):
        _data({'script': path, 'warnings': list(plan.warnings)})
    else:
        _out(args, 'wrote %s' % path)
        for w in plan.warnings:
            _out(args, '  warning: %s' % w)
        _out(args, 'Run it in an elevated PowerShell to install (it backs up the original voice).')
    return 0


def cmd_agent(args) -> int:
    cv = C.load_character(args.file)
    built = None
    if args.build_dir:
        _, built = _load_built(args.build_dir)
    ag = C.agent_settings(cv, built)
    if getattr(args, 'json', False):
        _data(ag)
        return 0
    _out(args, 'TTSModeID: %s  (%s)' % (ag.get('TTSModeID'), ag.get('mode_name') or ''))
    _out(args, 'Pitch: %s   Speed: %s' % (ag.get('Pitch'), ag.get('Speed')))
    if ag.get('tags'):
        _out(args, 'tag prefix: %s' % ag['tags'])
    for n in ag.get('notes', []):
        _out(args, 'note: %s' % n)
    code = ag.get(args.language)
    if code:
        _out(args, '')
        _out(args, code)
    return 0


def cmd_list(args) -> int:
    folders = args.folders or ['.', os.path.join(_characters_dir())]
    rows = []
    for d in folders:
        rows += C.list_characters(d)
    if getattr(args, 'json', False):
        _data(rows)
        return 0
    if not rows:
        _out(args, 'no .vfchar files in %s' % ', '.join(folders))
    for r in rows:
        if 'error' in r:
            _out(args, '%-24s ERROR %s' % (r['name'], r['error']))
        else:
            _out(args, '%-24s %-9s %-12s %s' % (r['name'], r['engine'], r['voice'], r['path']))
    return 0


def _characters_dir() -> str:
    from . import paths
    return os.path.join(paths.work_dir(), 'characters')


# ------------------------------------------------------------------------------------------------ parser
def _edit_options(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group('voice settings')
    g.add_argument('--voice', help="base voice, e.g. eng/male, ged/female (tts3000) or 'Adult Male #1' (truvoice)")
    g.add_argument('--pitch', type=float, metavar='ST', help='pitch in semitones relative to the base voice')
    g.add_argument('--speed', type=float, metavar='X', help='speed factor (1.2 = 20%% faster)')
    g.add_argument('--formant', type=float, metavar='X', help='vocal-tract scaling (>1 smaller head, <1 bigger)')
    g.add_argument('--breathiness', type=float, metavar='X', help='-1..1 (1 = whispery)')
    g.add_argument('--effect', metavar='NAME', help='engine effect (empty string = none)')
    g.add_argument('--set', action='append', metavar='KEY=VALUE',
                   help='an engine parameter (see "character params"), e.g. --set intonation=0 --set speaker=3')
    g.add_argument('--text', help='sample line used for previews')
    g.add_argument('--description', help='free description')
    g.add_argument('--no-check', action='store_true', help='save even when the engine is not available here')


def register(subparsers) -> argparse.ArgumentParser:
    """Add ``voiceforge character ...`` to the CLI's sub-parser collection.  Returns the parser."""
    common = _common()
    p = subparsers.add_parser(
        'character', help='character voices for MS Agent (L&H TTS3000 / TruVoice): presets, preview, build, install',
        description='Make MS Agent character voices: pick a base voice or a preset, adjust it, preview, save '
                    '(.vfchar), build (patched voice DLL when needed) and install.',
        formatter_class=_Fmt, parents=[common],
        epilog='Examples:\n'
               '  voiceforge character presets\n'
               '  voiceforge character new "Grumpy wizard" --preset wizard -o wizard.vfchar\n'
               '  voiceforge character preview wizard.vfchar "You shall not pass!" --play\n'
               '  voiceforge character build wizard.vfchar -o build/wizard\n'
               '  voiceforge character install build/wizard')
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])
    sub = p.add_subparsers(dest='ccmd', metavar='ACTION')

    def cmd(name, func, help_, **kw):
        sp = sub.add_parser(name, help=help_, description=help_, parents=[common], formatter_class=_Fmt, **kw)
        sp.set_defaults(func=func)
        return sp

    s = cmd('presets', cmd_presets, 'list the ready-made characters')
    s.add_argument('--engine', help='only this engine (tts3000, truvoice)')
    s.add_argument('--voice', help='presets for this base voice (e.g. ged/male)')
    s.add_argument('--lang', help='presets for this language (eng, ged, frf, spe, iti, dun, rur, kok, jpj)')

    s = cmd('voices', cmd_voices, 'list the base voices of every engine')
    s.add_argument('--engine', help='only this engine')

    s = cmd('params', cmd_params, 'list the editable parameters of a base voice')
    s.add_argument('voice', help='base voice, e.g. eng/male')
    s.add_argument('--engine', default='tts3000', help='engine (default tts3000)')

    s = cmd('new', cmd_new, 'create a character (.vfchar)')
    s.add_argument('name', help='character name')
    s.add_argument('-o', '--output', metavar='FILE', help='file to write (default <name>.vfchar)')
    s.add_argument('--engine', default='tts3000', help='engine (default tts3000)')
    s.add_argument('--preset', help='start from a preset (robot, wizard, kid, ...; see "character presets")')
    s.add_argument('--force', action='store_true', help='overwrite an existing file')
    _edit_options(s)

    s = cmd('edit', cmd_edit, 'change a saved character')
    s.add_argument('file', help='.vfchar file')
    s.add_argument('-o', '--output', metavar='FILE', help='write to another file (default: in place)')
    s.add_argument('--name', help='rename the character')
    s.add_argument('--unset', action='append', metavar='KEY', help='remove an engine parameter')
    _edit_options(s)

    s = cmd('show', cmd_show, 'show a character and how it will be built')
    s.add_argument('file', help='.vfchar file')

    s = cmd('preview', cmd_preview, 'render a line with the character (through the original engine)')
    s.add_argument('file', help='.vfchar file')
    s.add_argument('text', nargs='?', help='what to say (default: the sample line)')
    s.add_argument('-o', '--output', metavar='WAV', help='WAV file to write (default: a temporary file)')
    s.add_argument('--play', action='store_true', help='play the result (Windows)')

    s = cmd('build', cmd_build, 'build the character: patched voice DLL when needed + MS Agent settings')
    s.add_argument('file', help='.vfchar file')
    s.add_argument('-o', '--output', metavar='DIR', help='output folder (default <name>_build next to the file)')

    s = cmd('install', cmd_install, 'install a built character (writes an elevated PowerShell script)')
    s.add_argument('source', help='a build folder (from "character build") or a .vfchar file (built first)')
    s.add_argument('-o', '--output', metavar='PS1', help='script to write (default install_<name>.ps1)')
    s.add_argument('--apply', action='store_true', help='install now instead (needs an elevated prompt)')
    add_confirm_crash_option(s)                   # counted: give it twice, as "voiceforge install" takes it

    s = cmd('agent', cmd_agent, 'MS Agent settings and example code for a character')
    s.add_argument('file', help='.vfchar file')
    s.add_argument('--build-dir', metavar='DIR', help='use the build result in DIR')
    s.add_argument('--language', choices=('vbscript', 'jscript'), default='vbscript', help='example language')

    s = cmd('list', cmd_list, 'list saved characters')
    s.add_argument('folders', nargs='*', help='folders to search (default: . and the VoiceForge characters folder)')
    return p


def main(argv=None) -> int:
    """Stand-alone entry (``python -m voiceforge.cli_character ...``) for testing without cli.py."""
    parser = argparse.ArgumentParser(prog='voiceforge')
    register(parser.add_subparsers(dest='command'))
    args = parser.parse_args(expand_confirm_crash(sys.argv[1:] if argv is None else argv))
    func = getattr(args, 'func', None)
    if func is None:
        parser.print_help()
        return 2
    try:
        return int(func(args) or 0)
    except VoiceForgeError as e:
        print('error: %s' % cli_wording(e, args), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
