"""VoiceForge command line: ``python -m voiceforge <command> ...`` (or the ``voiceforge`` script).

Voices are named the same way everywhere:

* Microsoft voices: ``sam``, ``mary``, ``mike`` (aliases ``female``, ``male``) from the pack, a
  ``.vce`` file (its same-stem ``.cfg`` is loaded too) or a project folder (``*.vfvoice``);
* L&H TTS3000 voices: ``lh:eng:male``, ``lh:ged:female`` ... (``lh:<language code>:<gender>``, also
  ``lh:eng/male``, ``lh:engvm160``) or a voice ``.dll`` file.

Exit codes: 0 success, 1 error (bad input, invalid voice, engine failure), 2 usage error, 130
interrupted. ``--verbose`` shows log messages and the traceback of a failure.

The helpers at the top (voice resolution, unit search, design options, L&H designs) are shared with
the Studio web app (:mod:`voiceforge.studio.server`).
"""
from __future__ import annotations

import argparse
import dataclasses
import glob
import json
import logging
import math
import os
import re
import sys
import textwrap
import traceback
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import __version__, limits, paths
from .errors import EngineError, FormatError, InstallError, ValidationError, VoiceForgeError

log = logging.getLogger('voiceforge.cli')

STOCK_MS = ('sam', 'mary', 'mike')
STOCK_ALIASES = {'female': 'mary', 'male': 'mike'}
LH_EFFECTS = ('normal', 'calm', 'flat', 'whisper', 'monotone', 'robot', 'excited', 'wide')
LH_GENDERS = {'m': 'male', 'male': 'male', 'vm': 'male', 'f': 'female', 'female': 'female', 'vf': 'female'}
DEFAULT_TEXT = 'Hello! This is a preview of my new voice, made with VoiceForge.'
LH_DEFAULT_PHONES = {'eng': "#h@'loU 'wQld#"}      # voice-alphabet bytes only (':' is not one of them)
LH_FALLBACK_PHONES = "#'mama#"


class CLIError(VoiceForgeError):
    """A user error with a message that is shown as is (no traceback)."""


# =============================================================================================
# installing values known to crash an engine: the double confirmation on the command line
# =============================================================================================
#: the option; giving it twice is the double confirmation (``confirm_crash=2`` in the library)
CONFIRM_CRASH_OPTION = '--confirm-crash'
#: what to type
CONFIRM_CRASH_TWICE = ' '.join([CONFIRM_CRASH_OPTION] * limits.CRASH_CONFIRMATIONS)
#: the warning printed when an install with such values goes ahead
CRASH_CONFIRMED_WARNING = ('WARNING: you confirmed twice (%s) that values known to crash the original engine may be '
                           'installed. If the engine crashes while an MS Agent character speaks, the whole program '
                           'that speaks closes, and unsaved work in it is lost.' % CONFIRM_CRASH_TWICE)


def add_confirm_crash_option(p: argparse.ArgumentParser) -> None:
    """``--confirm-crash`` on an install command: counted, so giving it twice is the double confirmation
    (ROADMAP.md D.3). The older ``--confirm-crash 2`` is read as the option given twice
    (:func:`expand_confirm_crash`)."""
    p.add_argument(CONFIRM_CRASH_OPTION, action='count', default=0, dest='confirm_crash',
                   help='install values known to crash the original engine anyway: give this option twice to '
                        'confirm twice (%s). A crash inside MS Agent closes the whole program that speaks; '
                        'previews and WAV export need no confirmation' % CONFIRM_CRASH_TWICE)


def expand_confirm_crash(argv: Sequence[str]) -> List[str]:
    """The command line with the older ``--confirm-crash N`` / ``--confirm-crash=N`` written as the option
    given N times (at most :data:`voiceforge.limits.CRASH_CONFIRMATIONS`), so ``--confirm-crash 2`` and
    ``--confirm-crash --confirm-crash`` mean the same. Words after ``--`` are left alone."""
    out: List[str] = []
    argv = list(argv)
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--':
            out += argv[i:]
            break
        n = None
        if a.startswith(CONFIRM_CRASH_OPTION + '=') and a.split('=', 1)[1].isdigit():
            n, step = int(a.split('=', 1)[1]), 1
        elif a == CONFIRM_CRASH_OPTION and i + 1 < len(argv) and re.fullmatch(r'[0-9]{1,3}', argv[i + 1]):
            n, step = int(argv[i + 1]), 2
        if n is None:
            out.append(a)
            i += 1
            continue
        out += [CONFIRM_CRASH_OPTION] * min(n, limits.CRASH_CONFIRMATIONS)
        i += step
    return out


_CRASH_HOW = re.compile(r'confirm twice \(confirm_crash=\d+\)')
_CRASH_ARG = re.compile(r'\bconfirm_crash=\d+')


def cli_wording(text: Any, args: Any = None) -> str:
    """A library message in command-line words: the Python arguments it names (``confirm_crash=2``,
    ``replace=True``, ``force=True``, ``target_dir``, ``apply()``) become the options that set them.
    ``args`` (the parsed command line) says how often ``--confirm-crash`` was given and which command
    runs."""
    s = str(text)
    if 'confirm_crash' in s:
        given = int(getattr(args, 'confirm_crash', 0) or 0) if args is not None else 0
        how = 'confirm twice by giving %s two times (%s)' % (CONFIRM_CRASH_OPTION, CONFIRM_CRASH_TWICE)
        if given == 1:
            how += '; it was given only once'
        s = _CRASH_HOW.sub(how, s)
        s = _CRASH_ARG.sub(CONFIRM_CRASH_TWICE, s)
    target = '--target' if hasattr(args, 'target') and not hasattr(args, 'target_dir') else '--target-dir'
    for old, new in (('pass replace=True', 'add --replace'), ('pass force=True', 'add --force'),
                     ('installed anyway: force=True', 'installed anyway: --force'),
                     ('; pass target_dir', '; give the install folder with %s' % target),
                     ('apply() needs an elevated (administrator) process', '--apply needs an elevated (administrator) '
                                                                           'prompt')):
        s = s.replace(old, new)
    return s


def crash_confirmed_warning(args: Any, plan: Any, undo: Optional[str] = None) -> Optional[str]:
    """The warning to print when ``plan`` installs values known to crash the engine because
    ``--confirm-crash`` was given twice (None otherwise)."""
    if not limits.confirm_crash_ok(int(getattr(args, 'confirm_crash', 0) or 0)):
        return None
    found = [w for w in (getattr(plan, 'warnings', None) or []) if 'known to crash' in str(w)]
    if not found:
        return None
    msg = CRASH_CONFIRMED_WARNING
    if undo:
        msg += ' To take it out again, run %s as administrator.' % undo
    return msg


# =============================================================================================
# shared helpers (also used by the Studio)
# =============================================================================================
def slug(name: str, default: str = 'voice') -> str:
    """A file-name-safe version of ``name`` (ASCII letters, digits, '_', '-', '.')."""
    s = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(name or '')).strip('._')
    return s or default


def is_lh_spec(spec: Any) -> bool:
    """True for 'lh:...' names and for .dll files."""
    if not isinstance(spec, (str, os.PathLike)):
        return False
    s = os.fspath(spec).strip()
    return s.lower().startswith('lh:') or s.lower().endswith('.dll')


def lh_voices() -> Dict[str, dict]:
    """{'eng': {'male': path, 'female': path, 'lang': 'British English'}, ...} of the pack."""
    try:
        return paths.lh_voice_dlls()
    except OSError as e:                       # pragma: no cover - unreadable pack
        log.warning('cannot list the L&H voices: %s', e)
        return {}


def lh_dll_path(spec: Any) -> str:
    """Path of the L&H voice DLL named by ``spec`` ('lh:eng:male', 'lh:eng/f', 'lh:engvm160', a path)."""
    s = os.fspath(spec).strip()
    if s.lower().endswith('.dll') and not s.lower().startswith('lh:'):
        if not os.path.isfile(s):
            raise CLIError('voice DLL not found: %s' % s)
        return os.path.abspath(s)
    body = s[3:] if s.lower().startswith('lh:') else s
    body = body.strip().lower().replace('/', ':').replace('-', ':').replace('_', ':')
    m = re.fullmatch(r'([a-z]{3})v([mf])160(?:\.dll)?', body)
    if m:
        code, gender = m.group(1), LH_GENDERS[m.group(2)]
    else:
        parts = [p for p in body.split(':') if p]
        if not parts:
            raise CLIError('empty L&H voice name; use lh:<language>:<male|female>, e.g. lh:eng:male')
        code = parts[0]
        gender = LH_GENDERS.get(parts[1], None) if len(parts) > 1 else 'male'
        if gender is None:
            raise CLIError('unknown gender %r in %r (use male or female)' % (parts[1], s))
    voices = lh_voices()
    known = getattr(paths, '_LH_LANGS', {})
    if not voices and known and code not in known:      # a typo is a typo, pack or no pack
        raise CLIError('unknown L&H language %r; the L&H languages are: %s' % (
            code, ', '.join('%s (%s)' % (c, n) for c, n in sorted(known.items()))))
    if not voices:
        raise CLIError('no L&H voices found: the pack ("Character Voices (Run These First)") is not '
                       'unpacked (run "voiceforge unpack") or set VOICEFORGE_PACK')
    ent = voices.get(code)
    if ent is None:
        raise CLIError('unknown L&H language %r; available: %s' % (
            code, ', '.join('%s (%s)' % (c, e['lang']) for c, e in sorted(voices.items()))))
    if gender not in ent:
        raise CLIError('the %s pack has no %s voice' % (ent['lang'], gender))
    return ent[gender]


def lh_spec_name(dll: str) -> str:
    """'lh:eng:male' for a pack DLL path (else the file name)."""
    for code, ent in lh_voices().items():
        for g in ('male', 'female'):
            if ent.get(g) and os.path.normcase(os.path.abspath(ent[g])) == os.path.normcase(os.path.abspath(dll)):
                return 'lh:%s:%s' % (code, g)
    return os.path.basename(dll)


def load_lh(spec: Any):
    """A :class:`voiceforge.lh.voicefont.VoiceFont` for an L&H voice spec."""
    from .lh.voicefont import VoiceFont
    return VoiceFont.load(lh_dll_path(spec))


def load_ms_voice(spec: Any, cfg: Any = True):
    """An :class:`~voiceforge.ms.voice.MSVoice` for a stock name, a ``.vce`` or a project folder."""
    from .ms.voice import MSVoice
    from .ms import project
    if isinstance(spec, MSVoice):
        return spec
    if spec is None:
        raise CLIError('no voice given')
    s = os.fspath(spec).strip()
    if is_lh_spec(s):
        raise CLIError('%s is an L&H voice; this command works on Microsoft voices (use "voiceforge lh ...")' % s)
    if os.path.isdir(s):
        if project.is_project(s):
            return project.load_project(s)
        vces = sorted(glob.glob(os.path.join(s, '*.vce')))
        if len(vces) == 1:
            return MSVoice.load(vces[0], cfg=cfg)
        raise CLIError('%s is neither a VoiceForge project (no voice.json) nor a folder with exactly one .vce' % s)
    if os.path.isfile(s):
        low = s.lower()
        if low.endswith('.cfg'):
            vce = os.path.splitext(s)[0] + '.vce'
            if os.path.isfile(vce):
                return MSVoice.load(vce, cfg=s)
            raise CLIError('%s is a variants file; give the .vce it belongs to' % s)
        if low.endswith('.json') and os.path.basename(low) == 'voice.json':
            return project.load_project(os.path.dirname(os.path.abspath(s)))
        return MSVoice.load(s, cfg=cfg)
    key = STOCK_ALIASES.get(s.lower(), s.lower())
    if key not in STOCK_MS and (s.lower().endswith(('.vce', '.cfg', '.vfvoice')) or '/' in s or os.sep in s):
        raise CLIError('file not found: %s' % s)
    if key in STOCK_MS:
        try:
            return MSVoice.stock(key)
        except (FileNotFoundError, KeyError) as e:
            raise CLIError('stock voice %r is not available: %s. Unpack the pack ("voiceforge unpack") or '
                           'set VOICEFORGE_PACK / VOICEFORGE_EXTRACTED' % (s, e.args[0] if e.args else e)) from None
    raise CLIError('unknown voice %r: not a .vce file, a project folder or a stock voice (%s)'
                   % (s, ', '.join(STOCK_MS)))


def voice_kind(spec: Any) -> str:
    return 'lh' if is_lh_spec(spec) else 'ms'


def project_dir_for(voice, out: str) -> str:
    """``out`` itself when it ends in .vfvoice, else ``out/<name>.vfvoice``."""
    out = os.fspath(out)
    if out.lower().rstrip('\\/').endswith('.vfvoice'):
        return out
    return os.path.join(out, slug(voice.name) + '.vfvoice')


def find_projects(extra_dirs: Iterable[str] = ()) -> List[str]:
    """Project folders (*.vfvoice with a voice.json) in the usual places plus ``extra_dirs``."""
    from .ms import project
    dirs = list(extra_dirs) + [os.getcwd(), os.path.join(paths.work_dir(), 'projects')]
    pack = paths.pack_root()
    if pack:
        dirs.append(os.path.join(pack, 'Decompiled', 'projects'))
    seen, out = set(), []
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        cands = [d] if project.is_project(d) else sorted(glob.glob(os.path.join(d, '*.vfvoice')))
        for c in cands:
            k = os.path.normcase(os.path.abspath(c))
            if k not in seen and project.is_project(c):
                seen.add(k)
                out.append(os.path.abspath(c))
    return out


def stock_guid_reused(voice) -> bool:
    from .ms import header as hdr
    return voice.guid.strip('{}').lower() in hdr.STOCK_MODES


def ensure_own_guid(voice, name: Optional[str] = None) -> Tuple[Any, bool]:
    """(voice, cloned): a voice that still carries a stock GUID is cloned with fresh GUIDs (and, unless
    ``name`` is given, renamed '<Name> Custom' like the encoder does), so the result can never collide
    with the installed Sam/Mary/Mike."""
    if stock_guid_reused(voice):
        return voice.clone(name=name or '%s Custom' % voice.name, new_guid=True), True
    if name:
        voice.name = name
    return voice, False


def identity_problem(field: str, value: Any) -> Optional[str]:
    """Why ``value`` cannot be the voice's ``field`` ('name', 'speaker' or 'style'), or None.

    The header holds them as WCHAR[262] (261 characters); the name and the speaker must also fit the
    ANSI code page, because the engine and MS Agent handle them as ANSI strings (a non-ANSI style is
    only a validation warning)."""
    from .ms import header as hdr
    s = str(value)
    if field == 'name' and not s.strip():
        return 'the voice name cannot be empty'
    n = len(s.encode('utf-16le', 'surrogatepass')) // 2
    if n > hdr.WSTR_CHARS - 1:
        return '%s is too long: %d characters, at most %d' % (field, n, hdr.WSTR_CHARS - 1)
    if field in ('name', 'speaker'):
        bad = hdr.ansi_problem(s)
        if bad:
            return ('%s %r has characters outside the ANSI code page (%s) that the engine and MS Agent use: %r'
                    % (field, s, hdr.ANSI_CODEPAGE, bad))
    return None


def retime_voice(voice, new_wpm: float) -> Tuple[int, dict]:
    """Change the voice's tempo so that it really speaks at ``new_wpm`` (relative to its current
    ``base_speed_wpm``): every Senone duration is scaled by old/new, as ``design --speed`` does, and
    the base speed becomes old / (achieved mean factor). Returns (new base speed, scale report)."""
    from .ms import transform
    old = float(voice.base_speed_wpm or 0)
    if old <= 0:
        raise CLIError('the voice has no base speed to retime from')
    factor = old / float(new_wpm)
    lo, hi = transform.RANGES['speed_scale'][:2]
    if not lo <= factor <= hi:
        raise CLIError('changing the tempo from %d to %d wpm is a duration factor of %.3g, outside %g..%g'
                       % (old, new_wpm, factor, lo, hi))
    rep = transform.scale_durations(voice, factor)
    eff = rep['mean_scale'] or factor
    return max(30, min(0xFFFE, int(round(old / eff)))), rep


def set_identity(voice, name=None, gender=None, age=None, speaker=None, style=None, base_pitch_hz=None,
                 base_speed_wpm=None, new_guid: bool = False, retime: bool = False) -> List[str]:
    """Edit identity fields in place; returns notes. Every value is checked before anything is
    changed (CLIError, voice untouched). Pitch and rate are also written to the .cfg header that the
    variants inherit from (Sam's stock .cfg carries Mike's 113 Hz / 170 wpm, so the property setters
    alone would not move the variants).

    ``base_speed_wpm`` is a reference value: the engine scales durations by base / requested speed,
    so on its own it does not change the default tempo, only how absolute speed requests (``\\Spd``,
    an MS Agent character's speed) are read. ``retime=True`` also scales every phone duration so the
    voice really speaks at the new speed (as ``design --speed`` does)."""
    from .ms import header as hdr
    notes: List[str] = []
    # ---- check everything first
    if name is not None:
        name = str(name).strip()
    for field, value in (('name', name), ('speaker', speaker), ('style', style)):
        if value is not None:
            why = identity_problem(field, value)
            if why:
                raise CLIError(why)
    if gender is not None and gender not in ('male', 'female', 'neutral'):
        raise CLIError("gender must be male, female or neutral")
    if age is not None:
        try:
            age = int(age)
        except (TypeError, ValueError):
            raise CLIError('age must be a whole number (TTSAGE, e.g. 30)') from None
        a_lo, a_hi = (int(x) for x in limits.bounds('ms.age'))          # 0..200; 0..65535 in extreme mode
        if not a_lo <= age <= a_hi:
            raise CLIError('Age must be between %d and %d (got %d).' % (a_lo, a_hi, age))
    nums = {}
    p_lo, p_hi = limits.bounds('ms.base_pitch_hz')                       # 30..1000; 10..4000 in extreme mode
    for field, value, lo, hi, label, unit in (
            ('base_pitch_hz', base_pitch_hz, int(math.ceil(p_lo)), int(p_hi), 'Base pitch', 'Hz'),
            ('base_speed_wpm', base_speed_wpm, 30, 0xFFFE, 'Base speed', 'words per minute')):
        if value is None:
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise CLIError('%s must be a number (%s).' % (label, unit)) from None
        if not math.isfinite(value) or not lo <= int(round(value)) <= hi:
            raise CLIError('%s must be between %d and %d %s (got %g).' % (label, lo, hi, unit, value))
        nums[field] = int(round(value))
    if retime and nums.get('base_speed_wpm', voice.base_speed_wpm) != voice.base_speed_wpm:
        from .ms import transform
        factor = float(voice.base_speed_wpm or 0) / nums['base_speed_wpm']
        lo, hi = transform.RANGES['speed_scale'][:2]
        if not lo <= factor <= hi:
            raise CLIError('changing the tempo from %d to %d wpm is a duration factor of %.3g, outside %g..%g'
                           % (voice.base_speed_wpm, nums['base_speed_wpm'], factor, lo, hi))
    # ---- apply
    if new_guid:
        old = (voice.header.get('mode_guid') or '').lower()
        g = hdr.new_guid()
        voice.guid = g
        for var in voice.variants + voice.embedded_variants:
            if (var.get('mode_guid') or '').lower() == old:
                var['mode_guid'] = g
            if (var.get('new_mode_guid') or hdr.NULL_GUID).lower() != hdr.NULL_GUID:
                var['new_mode_guid'] = hdr.new_guid()
        voice.preference = 0
        notes.append('new mode GUID %s (variants re-GUIDed)' % voice.guid)
    if name is not None:
        if voice.cfg_header is not None and voice.cfg_header.get('mode_name') == voice.name:
            voice.cfg_header['mode_name'] = name
        voice.name = name
    if gender is not None:
        voice.gender = gender
    if age is not None:
        voice.age = age
    if speaker is not None:
        voice.speaker = str(speaker)
    if style is not None:
        voice.style = str(style)
    wpm = nums.get('base_speed_wpm')
    if wpm is not None and wpm != voice.base_speed_wpm:
        if retime:
            asked = wpm
            wpm, rep = retime_voice(voice, wpm)
            nums['base_speed_wpm'] = wpm
            notes.append('tempo changed: every phone duration x%.3f%s; base speed %d wpm'
                         % (rep['mean_scale'], ' (%d units clamped at the stretch limit)' % rep['clamped']
                            if rep['clamped'] else '', wpm))
            if wpm != asked:
                notes.append('base speed set to %d wpm, the tempo actually reached (asked for %d)' % (wpm, asked))
        else:
            notes.append('base speed is a reference value: the default tempo is unchanged; absolute speed requests '
                         '(\\Spd, an MS Agent character\'s speed) now sound %s. To change the tempo itself, retime '
                         'the voice or use design --speed' % ('slower' if wpm > voice.base_speed_wpm else 'faster'))
    for field, value in nums.items():
        setattr(voice, field, value)
        if voice.cfg_header is not None and voice.cfg_header.get(field) != value:
            voice.cfg_header[field] = value
            notes.append('%s also written to the .cfg header (inherited by the variants)' % field)
    return notes


# --------------------------------------------------------------------------------------------- units
def unit_rows(voice) -> List[dict]:
    """One row per Inventory unit: unit, label ('AA1[3]'), phone, frames, ms, voiced_pct, dur_mean_ms, gain."""
    inv = voice.inventory
    by = voice.senones.by_phone()
    pf, tree = voice.phones, voice.trees
    ranges = []
    for p in range(min(pf.n_base, tree.nph)):
        lo = tree.offsets[p] - pf.n_base + 1
        ranges.append((lo, lo + tree.n_senones(p), pf.names[p]))
    ranges.sort()
    rows = []
    sr = float(inv.sample_rate)
    j = 0
    for uid in range(1, inv.n_units + 1):
        while j < len(ranges) and ranges[j][1] <= uid:
            j += 1
        ph = None
        if j < len(ranges) and ranges[j][0] <= uid < ranges[j][1]:
            ph = (ranges[j][2], uid - ranges[j][0])
        else:
            for lo, hi, nm in ranges:
                if lo <= uid < hi:
                    ph = (nm, uid - lo)
                    break
        if ph:
            label = '%s[%d]' % (ph[0], ph[1] + 1)
        else:
            try:
                label = voice.unit_label(uid)
            except KeyError:
                label = 'unit%d' % uid
        u = inv.units[uid]
        rec = by.get(ph[0], {}).get(ph[1]) if ph else None
        if u is not None:
            nf = u.n_frames
            ns = u.n_samples
            vpct = round(100.0 * float((u.period > 0).sum()) / nf, 1) if nf else 0.0
        else:
            nf = ns = 0
            vpct = 0.0
        rows.append(dict(unit=uid, label=label, phone=ph[0] if ph else None, frames=nf, ms=round(ns / sr * 1000.0, 1),
                         voiced_pct=vpct, dur_mean_ms=None if rec is None else round(float(rec.dur_mean), 2),
                         gain=None if rec is None else round(float(rec.gain), 4)))
    return rows


def find_units(rows: List[dict], query: str) -> List[dict]:
    """Rows matching ``query``: '' = all; '123' / '#123' = unit 123; 'AA1[3]' = that label;
    'AA1' = every unit of the phone; 'AA' = AA0 and AA1; wildcards '*' and '?' match labels."""
    q = (query or '').strip()
    if not q:
        return list(rows)
    if re.fullmatch(r'#?\d+', q):
        n = int(q.lstrip('#'))
        return [r for r in rows if r['unit'] == n]
    if '*' in q or '?' in q:
        rx = re.compile('^' + ''.join('.*' if c == '*' else '.' if c == '?' else re.escape(c) for c in q) + '$', re.I)
        return [r for r in rows if rx.match(r['label']) or (r['phone'] and rx.match(r['phone']))]
    qu = q.upper()
    if '[' in q or '@' in q:
        return [r for r in rows if r['label'].upper() == qu]
    return [r for r in rows if r['phone'] and (r['phone'].upper() == qu or r['phone'].upper().rstrip('012') == qu)
            or r['label'].upper().startswith(qu + '@')]


def parse_unit(voice, spec: Any) -> int:
    """Unit number from '123', '#123' or a label such as 'AA1[3]'."""
    s = str(spec).strip()
    if re.fullmatch(r'#?\d+', s):
        uid = int(s.lstrip('#'))
    else:
        hits = [r for r in unit_rows(voice) if r['label'].upper() == s.upper()]
        if not hits:
            raise CLIError('no unit labelled %r (labels look like AA1[3]; try "voiceforge units search VOICE %s")'
                           % (s, s.split('[')[0]))
        uid = hits[0]['unit']
    if not 1 <= uid <= voice.inventory.n_units:
        raise CLIError('unit %d does not exist (1..%d)' % (uid, voice.inventory.n_units))
    if voice.inventory.units[uid] is None:
        raise CLIError('unit %d is empty' % uid)
    return uid


# --------------------------------------------------------------------------------------------- designs
def parse_pairs(text: Optional[str], what: str) -> List[Tuple[float, float]]:
    """'500:800,1500:1300' -> [(500.0, 800.0), (1500.0, 1300.0)]."""
    if text is None or not str(text).strip():
        return []
    out = []
    for part in re.split(r'[,;\s]+', str(text).strip()):
        if not part:
            continue
        a, sep, b = part.partition(':')
        if not sep:
            a, sep, b = part.partition('=')
        try:
            out.append((float(a), float(b)))
        except ValueError:
            raise CLIError('bad %s point %r (expected X:Y, e.g. 500:800)' % (what, part)) from None
    return out


def parse_variant_spec(text: str) -> dict:
    """'NAME=effect,effect' -> {'name': NAME, 'effects': [...]} ('{name}' = the voice name)."""
    name, sep, effs = str(text).partition('=')
    if not sep:
        name, effs = '{name} %s' % text.strip(), text
    effects = [e.strip() for e in effs.split(',') if e.strip()]
    if not effects:
        raise CLIError('variant %r has no effects (NAME=effect,effect; see "voiceforge variants effects")' % text)
    return {'name': name.strip() or '{name} Variant', 'effects': effects}


def read_json_file(path: str) -> Any:
    try:
        with open(path, encoding='utf-8-sig') as f:
            return json.load(f)
    except OSError as e:
        raise CLIError('cannot read %s: %s' % (path, e.strerror or e)) from None
    except ValueError as e:
        raise CLIError('%s is not valid JSON: %s' % (path, e)) from None


def design_file_info(path: str) -> Tuple[dict, dict]:
    """(design dict, wrapper info) from a JSON file: a plain design object, or {'design': {...}, 'base',
    'name', 'mode', ...} as ``presets NAME --json`` writes it (the info dict then holds those keys)."""
    d = read_json_file(path)
    info: dict = {}
    if isinstance(d, dict) and isinstance(d.get('design'), dict):
        info = {k: v for k, v in d.items() if k != 'design'}
        d = d['design']
    if not isinstance(d, dict):
        raise CLIError('%s does not hold a design object' % path)
    return d, info


def design_dict_from_file(path: str) -> dict:
    """A VoiceDesign dict from a JSON file (plain, or {'design': {...}} as 'presets --json' writes)."""
    return design_file_info(path)[0]


def check_design(design, sample_rate: int = 22050) -> List[str]:
    """:func:`voiceforge.ms.transform.validate_design` plus the checks it leaves to apply time
    ('error: ...' / 'warning: ...' messages)."""
    from .ms import transform
    msgs = list(transform.validate_design(design, sample_rate))
    seed = getattr(design, 'seed', 1)
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        if not any(m.startswith('error: seed') for m in msgs):
            msgs.append('error: seed must be a whole number >= 0 (got %r)' % (seed,))
    return msgs


DESIGN_OPTIONS = [
    # (option, dest field, type, metavar, help)
    ('--name', 'name', str, 'NAME', 'name of the new voice (default "<base> Design" or the preset name)'),
    ('--gender', 'gender', str, 'G', 'male, female or neutral'),
    ('--age', 'age', int, 'N', 'TTSAGE (1 baby, 3 toddler, 6 child, 14 adolescent, 30 adult, 70 elderly)'),
    ('--speaker', 'speaker', str, 'TEXT', 'speaker description'),
    ('--style', 'style', str, 'TEXT', 'style description'),
    ('--base-pitch', 'base_pitch_hz', float, 'HZ', 'absolute base pitch in Hz (before --pitch)'),
    ('--pitch', 'pitch_scale', float, 'X', 'pitch factor (0.25..4; 1 = unchanged)'),
    ('--period-scale', 'period_scale', float, 'X', 'rescale stored pitch periods (default: automatic)'),
    ('--speed', 'speed_scale', float, 'X', 'duration factor (2 = half as fast; 0.33..3)'),
    ('--formant-shift', 'formant_shift', float, 'X', 'vocal-tract scale, >1 smaller/younger (0.6..1.6)'),
    ('--formant-warp', 'formant_warp', 'pairs', 'HZ:HZ,...', 'piecewise-linear frequency map, e.g. 500:800,1500:1300'),
    ('--formant-method', 'formant_method', str, 'M', "'envelope' (default) or 'lsf' (exact, small shifts only)"),
    ('--bandwidth', 'bandwidth_scale', float, 'X', 'formant bandwidth (<1 sharper, >1 softer; 0.25..4)'),
    ('--tilt', 'tilt_db_per_oct', float, 'DB', 'excitation tilt in dB/octave (>0 brighter; -12..12)'),
    ('--eq', 'excitation_eq', 'pairs', 'HZ:DB,...', 'excitation EQ points, e.g. 250:-6,2500:6'),
    ('--breathiness', 'breathiness', float, 'A', 'breath noise in voiced sounds (0..1)'),
    ('--roughness', 'roughness', float, 'A', 'shimmer / creak (0..1)'),
    ('--loudness', 'loudness_db', float, 'DB', 'loudness change in dB (-30..20)'),
    ('--seed', 'seed', int, 'N', 'random seed of the breathiness/roughness edits'),
]


def add_design_options(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group('design parameters (override the preset / design file)')
    for opt, dest, typ, metavar, hlp in DESIGN_OPTIONS:
        g.add_argument(opt, dest='d_' + dest, type=str if typ == 'pairs' else typ, metavar=metavar, default=None,
                       help=hlp)
    g.add_argument('--duration-class', dest='d_duration_scale_by_class', action='append', default=None,
                   metavar='CLASS=X', help="per-class duration factor (vowel, consonant, stop, fricative, affricate, "
                                           "nasal, liquid, glide, or a phone such as S); repeatable")
    g.add_argument('--variant', dest='d_variants', action='append', default=None, metavar='NAME=EFFECT,...',
                   help='add a CFG variant, e.g. "{name} on the Phone=telephone,gain:3"; repeatable '
                        '(effects: "voiceforge variants effects")')
    g.add_argument('--drop-variants', dest='d_keep_variants', action='store_false', default=None,
                   help="do not keep the base voice's variants")
    g.add_argument('--no-level-compensation', dest='d_level_compensation', action='store_false', default=None,
                   help='do not keep frame levels under formant/EQ edits')


def preset_key(name: str) -> str:
    """Normalised preset name ('Deep Narrator' -> 'deep-narrator')."""
    return str(name).strip().lower().replace('_', '-').replace(' ', '-')


def design_from_args(args) -> Tuple[Any, Optional[str]]:
    """(VoiceDesign, preset base voice or None) from --preset / --design and the parameter options."""
    spec = design_spec_from_args(args)
    return spec['design'], spec['base']


def design_spec_from_args(args) -> dict:
    """{'design': VoiceDesign, 'base': base voice hint or None, 'preset': preset name or None,
    'mode': the preset's mode or None} from --preset / --design and the parameter options. A
    ``presets NAME --json`` file given to --design brings its base voice, name and mode along."""
    from .ms import presets, transform
    base_hint = preset_name = mode = None
    if getattr(args, 'design', None):
        d, info = design_file_info(args.design)
        if isinstance(info.get('base'), str) and info['base'].strip():
            base_hint = info['base'].strip()
        if isinstance(info.get('name'), str) and info['name'].strip():
            preset_name = info['name'].strip()
        if isinstance(info.get('mode'), str):
            mode = info['mode']
    elif getattr(args, 'preset', None):
        d = transform.design_to_dict(presets.get(args.preset))
        preset_name = args.preset
        base_hint = presets.PRESET_INFO[preset_key(args.preset)]['base']
        mode = presets.PRESET_INFO[preset_key(args.preset)].get('mode')
    else:
        d = {}
    if getattr(args, 'design', None) and getattr(args, 'preset', None):
        log.warning('--design and --preset given: the design file wins')
    for opt, dest, typ, metavar, hlp in DESIGN_OPTIONS:
        v = getattr(args, 'd_' + dest, None)
        if v is None:
            continue
        d[dest] = parse_pairs(v, opt.lstrip('-')) if typ == 'pairs' else v
    if getattr(args, 'd_duration_scale_by_class', None):
        by = dict(d.get('duration_scale_by_class') or {})
        for item in args.d_duration_scale_by_class:
            k, sep, x = item.partition('=')
            if not sep:
                raise CLIError('bad --duration-class %r (expected CLASS=X, e.g. vowel=1.2)' % item)
            try:
                by[k.strip()] = float(x)
            except ValueError:
                raise CLIError('bad --duration-class factor in %r' % item) from None
        d['duration_scale_by_class'] = by
    if getattr(args, 'd_variants', None):
        d['variants'] = list(d.get('variants') or []) + [parse_variant_spec(s) for s in args.d_variants]
    for k in ('keep_variants', 'level_compensation'):
        v = getattr(args, 'd_' + k, None)
        if v is not None:
            d[k] = v
    try:
        design = transform.design_from_dict(d)
    except (TypeError, ValueError) as e:
        raise CLIError('bad design: %s' % e) from None
    return {'design': design, 'base': base_hint, 'preset': preset_name, 'mode': mode}


# --------------------------------------------------------------------------------------------- recordings
AUDIO_EXT = ('.wav',)
SILENCE_DBFS = -60.0             # an RMS level below this is a muted / unplugged microphone, not a take


def silent_level(pcm) -> Optional[float]:
    """The RMS level in dBFS when an int16 recording is effectively silent (below SILENCE_DBFS), else None."""
    import numpy as np
    x = np.asarray(pcm, np.float64).ravel()
    rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
    db = 20.0 * math.log10(rms / 32768.0) if rms > 0 else float('-inf')
    return db if db < SILENCE_DBFS else None


def silent_message(what: str, db: float) -> str:
    level = 'digital silence' if db == float('-inf') else 'level %.0f dBFS' % db
    return ('%s is silent (%s): check that the microphone is not muted or unplugged, then record again'
            % (what, level))


def read_recordings(directory: str) -> List[Tuple[Any, int, str, str]]:
    """[(int16 pcm, rate, text, path)] for every WAV in ``directory`` with a same-name .txt transcript."""
    import numpy as np
    from .wavio import read_wav
    if not os.path.isdir(directory):
        raise CLIError('recordings folder not found: %s' % directory)
    out, missing = [], []
    for wav in sorted(glob.glob(os.path.join(directory, '*'))):
        if not wav.lower().endswith(AUDIO_EXT):
            continue
        txt = os.path.splitext(wav)[0] + '.txt'
        if not os.path.isfile(txt):
            missing.append(os.path.basename(wav))
            continue
        with open(txt, encoding='utf-8-sig') as f:
            text = ' '.join(f.read().split())
        if not text:
            missing.append(os.path.basename(wav))
            continue
        try:
            pcm, rate = read_wav(wav, dtype=np.int16)
        except (FormatError, OSError) as e:
            raise CLIError('cannot read %s: %s' % (wav, e)) from None
        db = silent_level(pcm)
        if db is not None:
            raise CLIError(silent_message(wav, db))
        out.append((pcm, int(rate), text, wav))
    if missing:
        log.warning('skipped %d recording(s) without a transcript: %s', len(missing), ', '.join(missing[:5]))
    if not out:
        raise CLIError('no recordings in %s: put WAV files there with a same-name .txt transcript '
                       '(hello.wav + hello.txt)' % directory)
    return out


# --------------------------------------------------------------------------------------------- L&H designs
LH_DESIGN_KEYS = ('formant_shift', 'formant_method', 'pitch_semitones', 'pitch_table', 'breathiness', 'gain_db',
                  'volume_table', 'speakers', 'voice_quality', 'name')


LH_FORMANT_METHODS = ('auto', 'lsf', 'spectral')
# Field: (lo, hi), checked before any edit is made. gain_db and pitch_semitones mirror the limits
# voiceforge.lh.transform enforces (GAIN_DB_RANGE, PITCH_SEMITONES_LIMIT). If they were wider, the
# CLI/Studio would accept a design that only fails later, inside a background build.
LH_GAIN_DB_RANGE = (-24.0, 12.0)
LH_PITCH_SEMITONES_LIMIT = 24.0
LH_SCALAR_RANGES = {
    'formant_shift': (0.5, 2.0), 'breathiness': (-1.0, 1.0), 'gain_db': LH_GAIN_DB_RANGE,
    'pitch_semitones': (-LH_PITCH_SEMITONES_LIMIT, LH_PITCH_SEMITONES_LIMIT),
    'pitch_table': (0.1, 10.0), 'volume_table': (0.05, 20.0),
}


def lh_check_design(d: dict) -> dict:
    """Type- and range-check an L&H design dict without running any transform (cheap). Returns a
    copy with the scalar fields as floats; raises CLIError naming the bad field."""
    if not isinstance(d, dict):
        raise CLIError('an L&H design is a JSON object (keys: %s)' % ', '.join(LH_DESIGN_KEYS))
    bad = sorted(set(d) - set(LH_DESIGN_KEYS))
    if bad:
        raise CLIError('unknown L&H design field(s): %s (valid: %s)' % (', '.join(bad), ', '.join(LH_DESIGN_KEYS)))
    out = dict(d)
    for k, (lo, hi) in LH_SCALAR_RANGES.items():
        v = d.get(k)
        if v is None:
            continue
        if isinstance(v, bool):
            raise CLIError('%s must be a number, not %r' % (k, v))
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise CLIError('%s must be a number (got %r)' % (k, v)) from None
        if not math.isfinite(f) or not lo <= f <= hi:
            raise CLIError('%s %g outside %g..%g' % (k, f, lo, hi))
        out[k] = f
    m = d.get('formant_method')
    if m is not None and m not in LH_FORMANT_METHODS:
        raise CLIError('formant_method must be %s (got %r)' % (', '.join(LH_FORMANT_METHODS), m))
    if d.get('name') is not None and not isinstance(d['name'], str):
        raise CLIError('name must be text')
    from .lh.voicefont import VQ_FIELDS
    for key, fields in (('speakers', ('rate', 'pitch')), ('voice_quality', tuple(VQ_FIELDS))):
        items = d.get(key)
        if items is None:
            continue
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise CLIError('%s must be a list of objects such as {"index": 1, ...}' % key)
        for it in items:
            for f, val in it.items():
                if val is None:
                    continue
                if f not in ('index',) + fields:
                    raise CLIError('unknown %s field %r (valid: index, %s)' % (key, f, ', '.join(fields)))
                whole = f == 'index' or key == 'speakers'
                try:
                    if isinstance(val, bool):
                        raise TypeError
                    x = float(val)
                except (TypeError, ValueError):
                    raise CLIError('%s %s must be a number (got %r)' % (key, f, val)) from None
                if not math.isfinite(x) or (whole and x != int(x)):
                    raise CLIError('%s %s must be a %s (got %r)' % (key, f, 'whole number' if whole else 'finite number', val))
    return out


def lh_apply_design(vf, d: dict) -> List[str]:
    """Apply an L&H design dict IN PLACE on ``vf`` (use ``vf.copy()`` first). Keys (all optional):
    ``speakers`` [{index, rate, pitch}], ``voice_quality`` [{index, <VQ field>: value}],
    ``pitch_semitones`` (all presets), ``pitch_table`` (F0 factor), ``volume_table`` (factor),
    ``formant_shift`` (+ ``formant_method`` auto|lsf|spectral), ``breathiness`` (-1..1), ``gain_db``.
    Returns a list of what was done."""
    from .lh import transform as LT
    d = lh_check_design(d)
    done = []
    for sp in d.get('speakers') or []:
        idx = int(sp.get('index', 1))
        rate, pitch = sp.get('rate'), sp.get('pitch')
        if rate is None and pitch is None:
            continue
        old = dict(vf.speakers[idx - 1]) if 1 <= idx <= len(vf.speakers) else None
        LT.set_speaker(vf, idx, rate=None if rate is None else int(rate), pitch=None if pitch is None else int(pitch))
        if old != vf.speakers[idx - 1]:
            done.append('speaker %d: %s -> %s' % (idx, old, vf.speakers[idx - 1]))
    for q in d.get('voice_quality') or []:
        q = dict(q)
        idx = int(q.pop('index', 1))
        fields = {k: float(v) for k, v in q.items() if v is not None}
        if fields:
            if vf.voice_quality is not None and 1 <= idx <= len(vf.voice_quality):
                cur = vf.voice_quality[idx - 1]
                fields = {k: v for k, v in fields.items() if k not in cur or abs(float(cur[k]) - v) > 1e-7}
            if fields:
                LT.set_voice_quality(vf, idx, **fields)
                done.append('voice quality %d: %s' % (idx, ', '.join('%s=%g' % kv for kv in sorted(fields.items()))))
    if d.get('pitch_semitones'):
        LT.shift_pitch(vf, float(d['pitch_semitones']))
        done.append('pitch %+g semitones (all presets)' % float(d['pitch_semitones']))
    if d.get('pitch_table') not in (None, 1, 1.0):
        LT.scale_pitch_table(vf, float(d['pitch_table']))
        done.append('pitch table x%g' % float(d['pitch_table']))
    if d.get('volume_table') not in (None, 1, 1.0):
        LT.scale_volume_table(vf, float(d['volume_table']))
        done.append('volume table x%g' % float(d['volume_table']))
    if d.get('formant_shift') not in (None, 1, 1.0):
        f = float(d['formant_shift'])
        if not 0.5 <= f <= 2.0:
            raise CLIError('formant_shift %g outside 0.5..2' % f)
        LT.formant_shift(vf, f, method=d.get('formant_method') or 'auto')
        done.append('formant shift x%g (%s)' % (f, d.get('formant_method') or 'auto'))
    if d.get('breathiness'):
        a = float(d['breathiness'])
        if not -1 <= a <= 1:
            raise CLIError('breathiness %g outside -1..1' % a)
        LT.breathiness(vf, a)
        done.append('breathiness %+g' % a)
    if d.get('gain_db'):
        LT.gain(vf, float(d['gain_db']))
        done.append('gain %+g dB' % float(d['gain_db']))
    problems = [p for p in vf.validate() if not p.lower().startswith('warning')]
    if problems:
        raise ValidationError('the edited voice font is invalid: %s' % problems[0], problems)
    return done


def lh_effect_code(e: Any) -> Optional[int]:
    if e is None or e == '':
        return None
    s = str(e).strip().lower()
    if s.isdigit():
        n = int(s)
    elif s in LH_EFFECTS:
        n = LH_EFFECTS.index(s)
    else:
        raise CLIError('unknown L&H effect %r (choose %s or 0..7)' % (e, ', '.join(LH_EFFECTS)))
    if not 0 <= n <= 7:
        raise CLIError('L&H effect must be 0..7')
    return n


def lh_default_phones(vf) -> str:
    return LH_DEFAULT_PHONES.get(getattr(vf, 'lang', ''), LH_FALLBACK_PHONES)


# --------------------------------------------------------------------------------------------- output
def write_json(path: str, obj: Any) -> str:
    """Write ``obj`` as indented JSON (parent folders created); returns the absolute path."""
    path = os.path.abspath(os.fspath(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=1, default=_json_default)
    return path


def write_wav_file(path: str, pcm, rate: int) -> str:
    import numpy as np
    from .wavio import write_wav
    path = os.path.abspath(os.fspath(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_wav(path, np.asarray(pcm, np.int16), int(rate))
    return path


def play_wav(path: str) -> None:
    if os.name != 'nt':
        raise CLIError('--play is available on Windows only; open %s in a player' % path)
    import winsound
    winsound.PlaySound(path, winsound.SND_FILENAME)


class Out:
    """Console output that honours --quiet / --json."""

    def __init__(self, args):
        self.quiet = bool(getattr(args, 'quiet', False))
        self.json = bool(getattr(args, 'json', False))

    def __call__(self, *parts: Any) -> None:
        if not self.quiet and not self.json:
            print(*parts)

    def data(self, obj: Any) -> None:
        print(json.dumps(obj, indent=1, ensure_ascii=False, default=_json_default))


def _json_default(o: Any):
    try:
        import numpy as np
        if isinstance(o, np.generic):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist()
    except ImportError:                     # pragma: no cover
        pass
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    if isinstance(o, (set, tuple)):
        return list(o)
    if isinstance(o, bytes):
        return o.hex()
    return str(o)


def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return '%.4g' % v
    if isinstance(v, (list, tuple)) and len(v) > 6:
        return '[%s, ... (%d)]' % (', '.join(_fmt(x) for x in v[:4]), len(v))
    if isinstance(v, dict):
        return '{%s}' % ', '.join('%s: %s' % (k, _fmt(x)) for k, x in list(v.items())[:6])
    return str(v)


def print_report(out: Out, report: dict, indent: str = '  ') -> None:
    for k, v in report.items():
        if isinstance(v, dict):
            out('%s%s: %s' % (indent, k, ', '.join('%s=%s' % (a, _fmt(b)) for a, b in list(v.items())[:8]
                                                  if not isinstance(b, (list, dict)) or len(str(b)) < 60)))
        elif not isinstance(v, list) or len(str(v)) < 120:
            out('%s%s: %s' % (indent, k, _fmt(v)))


def describe_ms_lines(d: dict) -> List[str]:
    lines = ['%s  %s' % (d['name'], d['guid']),
             '  gender %s, age %s, speaker %r, style %r' % (d['gender'], d['age'], d.get('speaker'), d.get('style')),
             '  base pitch %s Hz, base speed %s wpm, preference %s, language 0x%04x, format %s'
             % (d['base_pitch_hz'], d['base_speed_wpm'], d['preference'], d.get('language_id') or 0, d['format']),
             '  %d phones, %d senones, %d tree nodes, %d units (%d frames, %.1f s of speech), %d AltUnits entries'
             % (d['phones'], d['senones'], d['tree_nodes'], d['units'], d['frames'], d['seconds_of_speech'], d['altunits']),
             '  sample rate %d Hz; streams: %s' % (d['sample_rate'], ', '.join('%s %d' % kv for kv in d['streams'].items()))]
    if d.get('source_path'):
        lines.append('  file: %s' % d['source_path'])
    if d['variants']:
        lines.append('  variants (%d):' % len(d['variants']))
        for i, v in enumerate(d['variants'], 1):
            lines.append('    %d. %-28s %s%s%s' % (i, v['name'], 'hidden (tag %s only)' % (v['chr_tag'] or '-') if v['hidden'] else v['guid'],
                                                  '  [%s]' % '; '.join(v['effects']) if v['effects'] else '',
                                                  '  %s' % v['overrides'] if v['overrides'] else ''))
    else:
        lines.append('  no variants')
    return lines


def lh_summary(vf) -> dict:
    d = vf.describe()
    keep = ('file', 'lang', 'language', 'gender', 'name', 'clsid', 'build', 'codec', 'image_base', 'nseg',
            'present_segments', 'named_segments', 'rms_limit', 'rms_usable', 'speakers', 'voice_quality',
            'volume_table', 'pitch_table_len', 'version')
    out = {k: d.get(k) for k in keep}
    out['path'] = vf.path
    out['default_f0_hz'] = round(vf.default_f0(1), 1)
    return out


def lh_lines(s: dict) -> List[str]:
    lines = ['%s (%s %s)  %s' % (s.get('name') or s.get('file'), s.get('language'), s.get('gender'), s.get('clsid')),
             '  file %s, %s build, codec %s, image base %s' % (s.get('path'), s.get('build'), s.get('codec'), s.get('image_base')),
             '  %s segment ids, %s present, %s named; RMS levels %s usable; speaker-1 F0 ~%s Hz'
             % (s.get('nseg'), s.get('present_segments'), s.get('named_segments'), s.get('rms_usable'), s.get('default_f0_hz')),
             '  speaker presets (rate, pitch): %s' % ', '.join('%d:(%d, %d)' % (i, sp['rate'], sp['pitch'])
                                                            for i, sp in enumerate(s.get('speakers') or [], 1)),
             '  volume table: %s' % s.get('volume_table')]
    vq = s.get('voice_quality')
    if vq:
        lines.append('  voice quality (preset 1): %s' % ', '.join('%s=%.3g' % kv for kv in vq[0].items()))
    else:
        lines.append('  no voice-quality table (only the English debug build has one)')
    return lines


# =============================================================================================
# commands
# =============================================================================================
def cmd_unpack(args) -> int:
    from . import installers
    out = Out(args)
    src = args.pack or paths.pack_root()
    if not src:
        raise CLIError('pack not found: give the folder holding "MS Voices" (or one installer .exe), or set VOICEFORGE_PACK')
    if not os.path.exists(src):
        raise CLIError('not found: %s' % src)
    if args.list:
        exes = [src] if os.path.isfile(src) else sorted(glob.glob(os.path.join(src, '**', '*.exe'), recursive=True))
        rows = []
        for exe in exes:
            try:
                files = installers.list_cabinet(installers.extract_cabinet(exe))
            except installers.InstallerError:
                continue
            rows.append({'installer': exe, 'files': [{'name': f.name, 'size': f.size} for f in files]})
        if out.json:
            out.data(rows)
        else:
            for r in rows:
                out('%s  (%d files, %.1f MB)' % (os.path.relpath(r['installer'], os.path.dirname(src) if os.path.isfile(src) else src),
                                                 len(r['files']), sum(f['size'] for f in r['files']) / 1e6))
                if args.verbose:
                    for f in r['files']:
                        out('    %9d  %s' % (f['size'], f['name']))
        return 0
    if os.path.isfile(src):
        dest_root = args.output or os.path.join(os.getcwd(), 'extracted')
        dest = os.path.join(dest_root, os.path.splitext(os.path.basename(src))[0])
        try:
            names = installers.unpack_installer(src, dest)
        except installers.InstallerError as e:
            raise CLIError('%s is not a pack installer: %s' % (src, e)) from None
        out('unpacked %d files -> %s' % (len(names), dest))
        if out.json:
            out.data({dest: names})
        return 0
    dest_root = args.output or os.path.join(src, 'Decompiled', 'extracted')
    if os.path.isdir(dest_root) and os.listdir(dest_root) and not args.force:
        out('%s already holds unpacked installers (%d folders); use --force to unpack again'
            % (dest_root, len(os.listdir(dest_root))))
        return 0
    os.makedirs(dest_root, exist_ok=True)
    out('unpacking every installer below %s -> %s (pure-Python LZX, this takes a while) ...' % (src, dest_root))
    res = installers.unpack_tree(src, dest_root)
    for stem, names in sorted(res.items()):
        out('  %-24s %3d files' % (stem, len(names)))
    if out.json:
        out.data(res)
    out('done: %d installers' % len(res))
    return 0


def cmd_list(args) -> int:
    out = Out(args)
    data: Dict[str, Any] = {'stock_ms': [], 'projects': [], 'lh': [], 'installed_modes': [], 'custom_installed': []}
    for key in STOCK_MS:
        try:
            v = load_ms_voice(key)
        except VoiceForgeError as e:
            data['stock_ms'].append({'id': key, 'error': str(e)})
            continue
        data['stock_ms'].append({'id': key, 'name': v.name, 'guid': v.guid, 'gender': v.gender,
                                 'base_pitch_hz': v.base_pitch_hz, 'variants': [x.get('mode_name') for x in v.variants],
                                 'path': v.source_path})
    for p in find_projects(args.projects or []):
        try:
            with open(os.path.join(p, 'voice.json'), encoding='utf-8') as f:
                ident = json.load(f).get('identity') or {}
        except (OSError, ValueError):
            ident = {}
        data['projects'].append({'path': p, 'name': ident.get('name'), 'guid': ident.get('guid'), 'gender': ident.get('gender')})
    for code, ent in sorted(lh_voices().items()):
        for g in ('male', 'female'):
            if ent.get(g):
                data['lh'].append({'id': 'lh:%s:%s' % (code, g), 'language': ent['lang'], 'gender': g, 'path': ent[g]})
    if not args.no_installed:
        try:
            from .engines import sapi4
            if sapi4.available():
                data['installed_modes'] = [{'name': m['name'], 'guid': m['guid'], 'engine': m['engine']}
                                           for m in sapi4.list_modes()]
                data['sapi4_runtime'] = sapi4.runtime_installed()
        except VoiceForgeError as e:
            data['installed_modes_error'] = str(e).splitlines()[0]
        try:
            from . import install
            data['custom_installed'] = [{'id': c['id'], 'kind': c['kind'], 'status': c['status'], 'managed': c['managed'],
                                         'modes': c.get('modes'), 'files': [f['path'] for f in c.get('files', [])]}
                                        for c in install.list_custom_installed()]
        except (VoiceForgeError, OSError) as e:
            data['custom_installed_error'] = str(e)
    if out.json:
        out.data(data)
        return 0
    out('Stock Microsoft voices (from the pack):')
    for s in data['stock_ms']:
        if 'error' in s:
            out('  %-6s unavailable: %s' % (s['id'], s['error']))
        else:
            out('  %-6s %-6s %s  %-6s %3s Hz  %d variant(s)' % (s['id'], s['name'], s['guid'], s['gender'],
                                                              s['base_pitch_hz'], len(s['variants'])))
    out('Voice projects (*.vfvoice):' if data['projects'] else 'Voice projects: none found (make one with "voiceforge decompile sam -o DIR")')
    for p in data['projects']:
        out('  %-24s %s  %s' % (p['name'], p['guid'], p['path']))
    out('L&H TTS3000 voices (from the pack):' if data['lh'] else 'L&H TTS3000 voices: none (pack not unpacked)')
    for e in data['lh']:
        out('  %-14s %-22s %s' % (e['id'], '%s %s' % (e['language'], e['gender']), os.path.basename(e['path'])))
    if not args.no_installed:
        if data.get('installed_modes_error'):
            out('Installed SAPI 4 voices: unavailable (%s)' % data['installed_modes_error'])
        elif data['installed_modes']:
            out('Installed SAPI 4 voices (%d modes%s):' % (len(data['installed_modes']),
                                                         '' if data.get('sapi4_runtime') else ', pack only: SAPI 4 runtime not installed'))
            for m in data['installed_modes']:
                out('  %-44s %s  %s' % (m['name'], m['guid'], m['engine']))
        if data['custom_installed']:
            out('Custom voices installed for SAPI 4 clients:')
            for c in data['custom_installed']:
                out('  %-40s %-9s %-10s %s' % (c['id'], c['kind'], c['status'],
                                              ', '.join(m.get('name') or '?' for m in c.get('modes') or [])))
        else:
            out('Custom voices installed for SAPI 4 clients: none')
    return 0


def cmd_info(args) -> int:
    out = Out(args)
    if voice_kind(args.voice) == 'lh':
        s = lh_summary(load_lh(args.voice))
        if out.json:
            out.data(s)
        else:
            for line in lh_lines(s):
                out(line)
        return 0
    v = load_ms_voice(args.voice)
    d = v.describe()
    if out.json:
        d['cfg_header'] = {k: (v.cfg_header or {}).get(k) for k in ('mode_name', 'base_pitch_hz', 'base_speed_wpm')} \
            if v.cfg_header else None
        out.data(d)
        return 0
    for line in describe_ms_lines(d):
        out(line)
    if v.cfg_header is not None and (v.cfg_header.get('base_pitch_hz') != v.base_pitch_hz
                                     or v.cfg_header.get('base_speed_wpm') != v.base_speed_wpm):
        out('  note: the .cfg header the variants inherit from says %s Hz / %s wpm (the voice says %s Hz / %s wpm)'
            % (v.cfg_header.get('base_pitch_hz'), v.cfg_header.get('base_speed_wpm'), v.base_pitch_hz, v.base_speed_wpm))
    if args.units:
        rows = unit_rows(v)
        phones: Dict[str, int] = {}
        for r in rows:
            phones[r['phone'] or '(alt)'] = phones.get(r['phone'] or '(alt)', 0) + 1
        out('  units per phone: %s' % ', '.join('%s %d' % kv for kv in sorted(phones.items())))
    return 0


def _parse_wavs_spec(spec: Optional[str]) -> Tuple[str, Any]:
    """('first', N) | ('all', None) | ('query', [queries]) | ('none', None)."""
    if spec is None:
        return 'none', None
    s = str(spec).strip().lower()
    if s in ('', 'default'):
        return 'first', 40
    if s in ('0', 'none', 'no'):
        return 'none', None
    if s == 'all':
        return 'all', None
    if s.startswith('first:'):
        try:
            return 'first', max(0, int(s.split(':', 1)[1]))
        except ValueError:
            raise CLIError('bad --wavs %r (first:N, all, none, or phone queries like AA1,S)' % spec) from None
    return 'query', [q for q in str(spec).split(',') if q.strip()]


def ms_previews(voice, proj_dir: str, spec: Optional[str], sample_text: str, engine: str, out: Out) -> dict:
    """Unit WAVs (natural prosody, python back end) and a sample sentence per mode -> <project>/previews/."""
    from .ms import pipeline, synth
    kind, arg = _parse_wavs_spec(spec)
    res = {'units': 0, 'samples': []}
    if kind == 'none':
        return res
    pdir = os.path.join(proj_dir, 'previews')
    udir = os.path.join(pdir, 'units')
    os.makedirs(udir, exist_ok=True)
    rows = unit_rows(voice)
    if kind == 'first':
        sel = [r for r in rows if r['frames']][:arg]
    elif kind == 'all':
        sel = [r for r in rows if r['frames']]
    else:
        sel, seen = [], set()
        for q in arg:
            for r in find_units(rows, q):
                if r['frames'] and r['unit'] not in seen:
                    seen.add(r['unit'])
                    sel.append(r)
    sr = voice.inventory.sample_rate
    for r in sel:
        pcm = synth.render_unit(voice, r['unit'], natural=True)
        write_wav_file(os.path.join(udir, '%04d_%s.wav' % (r['unit'], slug(r['label'].replace('[', '_').replace(']', '')))), pcm, sr)
    res['units'] = len(sel)
    modes = [None] + [v.get('mode_name') for v in voice.variants + voice.embedded_variants]
    for m in modes:
        try:
            r = pipeline.synthesize(voice, sample_text, engine=engine, variant=m)
        except VoiceForgeError as e:
            out('  sample for %s failed: %s' % (m or voice.name, str(e).splitlines()[0]))
            continue
        fn = os.path.join(pdir, 'sample_%s.wav' % slug(m or voice.name))
        write_wav_file(fn, r.pcm, r.rate)
        res['samples'].append({'mode': m or voice.name, 'file': fn, 'engine': r.engine, 'seconds': round(r.seconds, 2)})
    return res


def cmd_decompile(args) -> int:
    out = Out(args)
    if voice_kind(args.voice) == 'lh':
        from .lh.voicefont import export
        vf = load_lh(args.voice)
        wav = '0' if args.wavs is None else ('first:40' if args.wavs in ('', 'default') else args.wavs)
        os.makedirs(args.output, exist_ok=True)
        res = export(vf, args.output, wav=wav, npz=not args.no_npz)
        if out.json:
            out.data(res)
        else:
            out('decompiled %s: %d segments, %d frames, %d WAV previews -> %s'
                % (lh_spec_name(vf.path), res['segments'], res['frames'], res['wavs'], os.path.abspath(args.output)))
            for f in res['files']:
                out('  %s' % f)
            out('edit the .voicefont.json tables or the .frames.npz frames, then: voiceforge lh build %s %s -o new.dll'
                % (args.voice, args.output))
        return 0
    from .ms.project import save_project
    v = load_ms_voice(args.voice)
    dest = project_dir_for(v, args.output)
    if os.path.isdir(dest) and os.listdir(dest) and not args.force:
        raise CLIError('%s already exists; use --force to overwrite the project' % dest)
    p = save_project(v, dest)
    info: Dict[str, Any] = {'project': p, 'name': v.name, 'guid': v.guid, 'units': v.inventory.n_units,
                            'variants': len(v.variants) + len(v.embedded_variants)}
    out('decompiled %s (%s) -> %s' % (v.name, v.guid, p))
    out('  voice.json, phones.txt, trees.json, senones.csv, inventory/ (%d units), variants.json, cdb.txt'
        % v.inventory.n_units)
    if args.wavs is not None:
        prev = ms_previews(v, p, args.wavs, args.sample_text or DEFAULT_TEXT, args.engine, out)
        info['previews'] = prev
        out('  previews: %d unit WAVs, %d sample sentence(s) -> %s' % (prev['units'], len(prev['samples']),
                                                                       os.path.join(p, 'previews')))
    out('edit it, then: voiceforge compile "%s" -o new.vce' % p)
    if out.json:
        out.data(info)
    return 0


def cmd_compile(args) -> int:
    from .ms import project
    out = Out(args)
    if not os.path.isdir(args.project) or not project.is_project(args.project):
        raise CLIError('%s is not a VoiceForge voice project (folder with voice.json)' % args.project)
    v = project.load_project(args.project)
    dest = args.output or os.path.join(os.getcwd(), slug(v.name) + '.vce')
    if not dest.lower().endswith('.vce'):
        dest = os.path.join(dest, slug(v.name) + '.vce') if os.path.isdir(dest) else dest + '.vce'
    old_guid = v.guid
    if getattr(args, 'new_guid', False):
        for n in set_identity(v, new_guid=True):
            out('  ' + n)
    elif stock_guid_reused(v):
        out('warning: this project still uses the stock GUID %s of %s; compile it with --new-guid (or put a '
            'fresh "guid" in voice.json) before installing it' % (v.guid, v.name))
    warnings = [m for m in v.validate() if m.startswith('warning')]
    files = v.save(dest, cfg_path=False if args.no_cfg else True, check=not args.no_check)
    for w in warnings[:10]:
        out('  ' + w)
    out('compiled %s (%s) -> %s' % (v.name, v.guid, ', '.join(files)))
    if v.guid != old_guid:
        proj = os.path.abspath(args.project).rstrip('\\/')
        keep = ('voiceforge decompile "%s" -o "%s" --force' % (files[0], proj) if proj.lower().endswith('.vfvoice')
                else 'put the new GUIDs into voice.json and variants.json')
        out('  note: the project folder still has %s and every --new-guid compile picks new GUIDs; to keep these, '
            'store them in the project: %s' % (old_guid, keep))
    if out.json:
        out.data({'files': files, 'name': v.name, 'guid': v.guid, 'old_guid': old_guid, 'warnings': warnings})
    return 0


def kit_progress(args: Any) -> Optional[Callable[[int, int], None]]:
    """Progress lines on stderr while a voice's syllable kit is rendered for the laughing, crying and
    deranged styles (40 short renders, about ten seconds, once per voice); None with --quiet."""
    if getattr(args, 'quiet', False):
        return None

    def cb(done: int, total: int) -> None:
        if done == 1 or done == total or done % 10 == 0:
            print('recording the voice\'s syllables for the laughs and sobs (once per voice): %d of %d'
                  % (done, total), file=sys.stderr, flush=True)
    return cb


def _read_text(args) -> str:
    if getattr(args, 'text_file', None):
        try:
            with open(args.text_file, encoding='utf-8-sig') as f:
                return f.read()
        except OSError as e:
            raise CLIError('cannot read %s: %s' % (args.text_file, e.strerror or e)) from None
    if args.text is None:
        raise CLIError('give the text to speak (or --text-file FILE)')
    if args.text == '-':
        return sys.stdin.read()
    return args.text


def _speak_lh(args, out: Out) -> int:
    from .engines import lhharness
    dll = lh_dll_path(args.voice)
    text = _read_text(args) if (args.text is not None or getattr(args, 'text_file', None)) else None
    phones = getattr(args, 'phones', False)
    eng = getattr(args, 'engine', 'auto')
    if eng == 'python':
        from .lh import synth as lsynth
        vf = load_lh(dll)
        if text and not phones:
            raise CLIError('the python L&H preview takes phones only (add --phones, e.g. "#h@\'loU#")')
        pcm = lsynth.preview_phones(vf, text or lh_default_phones(vf), speaker=getattr(args, 'speaker', 1) or 1)
        rate = lsynth.SR
        how = 'python preview (approximate)'
    elif phones or text is None:
        vf = None
        if text is None:
            vf = load_lh(dll)
        ph = text if text else lh_default_phones(vf)
        r = lhharness.render_phones(dll, ph, speaker=getattr(args, 'speaker', 1) or 1,
                                    rate=getattr(args, 'rate_step', 5) or 5, pitch=getattr(args, 'pitch_step', 5) or 5,
                                    effect=lh_effect_code(getattr(args, 'effect', None)))
        pcm, rate, how = r.pcm, r.rate, 'vfharness (original DLL, phones %s)' % ph
    else:
        # the same choice as render_text's 'auto' route, made here so the message names the route used
        route = 'direct' if lhharness.direct_available(dll) else 'sapi'
        pcm, rate = lhharness.render_text(dll, text, route=route)
        how = ('L&H TTS3000 (original engine, pack runtime via tools/lhtext)' if route == 'direct'
               else 'L&H TTS3000 via SAPI 4 (original engine)')
    if not len(pcm):
        raise EngineError('the voice produced no audio for %s (%s); nothing was written%s'
                          % (repr(text) if text else 'the demo phones', how,
                             '' if how.startswith('L&H TTS3000') else
                             '. A phone string needs at least one sound between the "#" pauses'))
    dest = args.output or 'speech.wav'
    p = write_wav_file(dest, pcm, rate)
    out('wrote %s (%.2f s, %d Hz) - %s' % (p, len(pcm) / float(rate), rate, how))
    if getattr(args, 'play', False):
        play_wav(p)
    return 0


def cmd_speak(args) -> int:
    from .ms import pipeline
    out = Out(args)
    if voice_kind(args.voice) == 'lh':
        return _speak_lh(args, out)
    text = _read_text(args)
    v = load_ms_voice(args.voice)
    kw: Dict[str, Any] = dict(engine=args.engine, rate=args.rate, pitch=args.pitch, volume=args.volume, variant=args.variant)
    if args.variant:
        try:
            var = v.variant(args.variant)
        except KeyError:
            if not re.fullmatch(r'\d+', str(args.variant)):
                names = [x.get('mode_name') for x in v.variants + v.embedded_variants]
                raise CLIError('voice %s has no variant %r (variants: %s)' % (v.name, args.variant, ', '.join(names) or 'none'))
            kw['variant'] = int(args.variant)
        else:
            if any(x is var for x in v.embedded_variants):
                why = variant_unusable(v, '.vce', var.get('mode_name'))
                if why:
                    raise CLIError(why)
    if args.phones:
        r = pipeline.synthesize(v, phones=text, **kw)
    else:
        r = pipeline.synthesize(v, text, **kw)
    dest = args.output or 'speech.wav'
    p = write_wav_file(dest, r.pcm, r.rate)
    out('wrote %s (%.2f s, %d Hz, %s path)' % (p, r.seconds, r.rate, r.engine))
    for n in r.notes:
        out('  note: %s' % n)
    if out.json:
        out.data({'file': p, 'seconds': r.seconds, 'rate': r.rate, 'engine': r.engine, 'notes': r.notes})
    if args.play:
        play_wav(p)
    return 0


def _save_design_outputs(args, v, out: Out, report: dict) -> List[str]:
    files = []
    if args.output:
        dest = args.output
        if dest.lower().rstrip('\\/').endswith('.vfvoice'):
            from .ms.project import save_project
            files.append(save_project(v, dest))
        else:
            if not dest.lower().endswith('.vce'):
                dest += '.vce'
            files += v.save(dest)
    if getattr(args, 'project', None):
        from .ms.project import save_project
        files.append(save_project(v, project_dir_for(v, args.project)))
    if getattr(args, 'report', None):
        write_json(args.report, report)
        files.append(os.path.abspath(args.report))
    return files


def cmd_design(args) -> int:
    from .ms import transform
    out = Out(args)
    spec = design_spec_from_args(args)
    design, base_hint, preset_name = spec['design'], spec['base'], spec['preset']
    base_spec = args.base or base_hint
    if not base_spec:
        raise CLIError('give a BASE voice (sam, mary, mike, a .vce or a project), or a --preset')
    if not args.output and not args.project and not args.dry_run and not args.save_design:
        raise CLIError('give -o NEW.vce (or --project DIR, --save-design FILE, --dry-run)')
    base = load_ms_voice(base_spec)
    if design.name is None and preset_name:
        design = dataclasses.replace(design, name='%s %s' % (base.name, preset_name.strip().replace('-', ' ').title()))
    msgs = check_design(design, base.inventory.sample_rate)
    for m in msgs:
        if not m.startswith('error'):
            out('  ' + m)
    if any(m.startswith('error') for m in msgs):
        raise ValidationError('invalid design: %s' % next(m for m in msgs if m.startswith('error')), msgs)
    if args.save_design:
        write_json(args.save_design, transform.design_to_dict(design))
        out('design written to %s' % os.path.abspath(args.save_design))
    if args.dry_run:
        if out.json:
            out.data({'base': base.name, 'design': transform.design_to_dict(design), 'messages': msgs})
        else:
            out('dry run: %s from %s' % (design.name or '%s Design' % base.name, base.name))
            for k, val in transform.design_to_dict(design).items():
                default = getattr(transform.VoiceDesign(), k)
                if val != (transform.design_to_dict(transform.VoiceDesign())[k] if isinstance(default, (list, dict, tuple)) else default):
                    out('  %s = %s' % (k, _fmt(val)))
        return 0
    if not args.output and not args.project:
        return 0
    out('designing %s from %s ...' % (design.name or '%s Design' % base.name, base.name))
    v, report = transform.apply_design(base, design, return_report=True)
    files = _save_design_outputs(args, v, out, report)
    if out.json:
        out.data({'files': files, 'name': v.name, 'guid': v.guid, 'report': report})
    else:
        print_report(out, {k: val for k, val in report.items() if k not in ('base', 'base_guid', 'name', 'guid')})
        out('new voice %s %s -> %s' % (v.name, v.guid, ', '.join(files) or '(not saved)'))
        mode = spec.get('mode')
        if mode and mode != 'voice':
            out('  the preset sounds right in the mode %r (a CFG variant)' % mode.replace('{name}', v.name))
    if args.preview is not None:
        from .ms import pipeline
        text = args.preview or DEFAULT_TEXT
        stem = os.path.splitext(args.output)[0] if args.output and args.output.lower().endswith('.vce') else \
            os.path.join(os.getcwd(), slug(v.name))
        r = pipeline.synthesize(v, text, engine=args.engine)
        p = write_wav_file(stem + '_preview.wav', r.pcm, r.rate)
        out('preview (%s path, %.2f s) -> %s' % (r.engine, r.seconds, p))
    return 0


def cmd_presets(args) -> int:
    from .ms import presets
    out = Out(args)
    names = [args.name] if args.name else presets.names()
    rows = [presets.describe(n) for n in names]
    if out.json:
        out.data(rows if not args.name else rows[0])
        return 0
    for r in rows:
        out('%-14s base %-4s  mode %s' % (r['name'], r['base'], 'the voice itself' if r['mode'] == 'voice' else repr(r['mode'])))
        for line in textwrap.wrap(r['description'], 92):
            out('    ' + line)
        if args.name:
            from .ms import transform
            dflt = transform.design_to_dict(transform.VoiceDesign())
            for k, val in r['design'].items():
                if val != dflt.get(k):
                    out('    %s = %s' % (k, _fmt(val)))
    if not args.name:
        out('\nuse: voiceforge design --preset NAME -o new.vce   (base voice = the preset\'s, or give BASE)')
    return 0


def cmd_replace_unit(args) -> int:
    import numpy as np
    from .ms import encoder
    from .wavio import read_wav
    out = Out(args)
    v = load_ms_voice(args.voice)
    uid = parse_unit(v, args.unit)
    if not os.path.isfile(args.wav):
        raise CLIError('WAV not found: %s' % args.wav)
    try:
        pcm, sr = read_wav(args.wav, dtype=np.int16)
    except FormatError as e:
        raise CLIError('cannot read %s: %s' % (args.wav, e)) from None
    if len(pcm) < int(0.02 * sr):
        raise CLIError('%s is too short (%d samples); record at least 20 ms' % (args.wav, len(pcm)))
    db = silent_level(pcm)
    if db is not None:
        raise CLIError(silent_message(args.wav, db))
    label = v.unit_label(uid)
    new, rep = encoder.replace_units(v, {uid: (pcm, int(sr))}, name=args.name, update_senone=not args.keep_senone)
    dest = args.output if args.output.lower().endswith('.vce') else args.output + '.vce'
    files = new.save(dest)
    r = rep[uid]
    out('replaced unit %d (%s) with %s: %d frames (%d voiced), resynthesis SNR %.1f dB'
        % (uid, label, os.path.basename(args.wav), r['frames'], r['voiced_frames'], r['snr_db']))
    out('new voice %s %s -> %s' % (new.name, new.guid, ', '.join(files)))
    if out.json:
        out.data({'unit': uid, 'label': label, 'report': r, 'files': files, 'guid': new.guid})
    return 0


#: the default of ``voiceforge adapt --quality-threshold`` (= ``encoder.ADAPT_PARAMS['quality_threshold']``;
#: a test keeps them equal, so the CLI does not import the encoder just to build its parser)
ADAPT_QUALITY_THRESHOLD = 0.7


def rerecord_reason(r: dict) -> str:
    """Why a take of an adaptation report's ``rerecord`` list should be recorded again, in words."""
    why = r.get('reason')
    if why == 'transcript':
        return r.get('message') or 'it does not seem to say its transcript; none of its units were used'
    if why == 'score' and r.get('message'):
        return '%s; worst %s' % (r['message'], _fmt(r.get('worst_score')))
    return 'worst unit score %s' % _fmt(r.get('worst_score'))


def adapt_summary_lines(report: dict) -> List[str]:
    """Readable lines from an :func:`voiceforge.ms.encoder.adapt_voice` report (tolerant of missing keys)."""
    lines = []
    est = report.get('global') if isinstance(report.get('global'), dict) else {}
    if not est and isinstance(report.get('design'), dict):
        est = report['design']
    if est:
        lines.append('  estimated: %s' % ', '.join('%s=%s' % (k, _fmt(x)) for k, x in list(est.items())[:8]
                                                   if isinstance(x, (int, float))))

    def f0(d):
        d = d or {}
        return _fmt(d.get('f0_median_hz', d.get('f0_median')))
    for m in (report.get('measured') or [])[:6]:
        if not isinstance(m, dict):
            continue
        cb, ca = m.get('cepstral_distance_base'), m.get('cepstral_distance_adapted')
        t = ' '.join(str(m.get('text') or '').split()) or 'recording'
        t = t if len(t) <= 42 else t[:39].rstrip() + '...'          # never run the sentence into the figures
        lines.append('  %s: F0 recording %s / base %s / adapted %s Hz; cepstral distance %s -> %s'
                     % (t, f0(m.get('recording')), f0(m.get('base')), f0(m.get('adapted')), _fmt(cb), _fmt(ca)))
    if isinstance(report.get('replaced'), dict):
        lines.append('  replaced units: %s' % _fmt(report['replaced']))
    return lines


def cmd_adapt(args) -> int:
    from .ms import encoder
    from .ms.pipeline import available_engines
    out = Out(args)
    if not available_engines()['engine']:
        raise CLIError('adapt needs the original engine (Windows + tools/sapi4render/sapi4render.exe) to render the '
                       'base voice for your transcripts')
    if not 0 < args.strength <= 2:
        raise CLIError('--strength must be in (0, 2]')
    base = load_ms_voice(args.base)
    recs = read_recordings(args.recordings)
    out('adapting %s to %d recording(s) (strength %g%s); this renders with the engine and takes a minute or more ...'
        % (base.name, len(recs), args.strength, ', replacing units' if args.replace_units else ''))
    for opt, lo, hi in (('blend', 0.0, 1.0), ('quality_threshold', 0.0, 1.0)):
        val = getattr(args, opt, None)
        if val is not None and not lo <= val <= hi:
            raise CLIError('--%s must be between %g and %g' % (opt.replace('_', '-'), lo, hi))
    workers = getattr(args, 'workers', 0) or 0
    if not 0 <= workers <= 32:
        raise CLIError('--workers must be between 0 and 32')
    extra: Dict[str, Any] = {}
    if hasattr(args, 'blend'):
        extra = {'blend': args.blend, 'quality_threshold': args.quality_threshold,
                 'noise_gate': not args.no_noise_gate, 'smooth_joins': not args.no_smooth_joins,
                 'check_transcripts': not getattr(args, 'no_check_transcripts', False),
                 'workers': workers or None}

    def progress(frac, msg=None):
        if msg and not out.quiet and not out.json:
            print('  %3.0f %%  %s' % (100.0 * float(frac or 0.0), msg), file=sys.stderr)
    v, report = encoder.adapt_voice(base, [(p, r, t, os.path.basename(path)) for p, r, t, path in recs],
                                    strength=args.strength,
                                    replace_units=args.replace_units, name=args.name or '%s Adapted' % base.name,
                                    progress=progress, **extra)
    dest = args.output if args.output.lower().endswith('.vce') else args.output + '.vce'
    files = v.save(dest)
    if args.report:
        write_json(args.report, report)
        files.append(os.path.abspath(args.report))
    if out.json:
        out.data({'files': files, 'name': v.name, 'guid': v.guid, 'report': report})
        return 0
    for line in adapt_summary_lines(report):
        out(line)
    for r in (report.get('rerecord') or [])[:10]:
        out('  record again: %s (%s): %s' % (r.get('recording'), rerecord_reason(r), r.get('text', '')))
    out('adapted voice %s %s -> %s' % (v.name, v.guid, ', '.join(files)))
    return 0


def cmd_validate(args) -> int:
    out = Out(args)
    target = args.file
    low = target.lower()
    if low.endswith('.json') and os.path.basename(low) != 'voice.json':
        from .ms import transform
        try:
            d = transform.design_from_dict(design_dict_from_file(target))
            msgs = check_design(d)
        except (ValidationError, TypeError, ValueError) as e:
            msgs = ['error: %s' % e]
        what = 'design %s' % target
    elif voice_kind(target) == 'lh':
        vf = load_lh(target)
        msgs = [m if m.startswith(('error', 'warning')) else 'error: ' + m for m in vf.validate()]
        what = lh_spec_name(vf.path)
    else:
        v = load_ms_voice(target)
        msgs = v.validate(strict=not args.errors_only)
        what = '%s (%s)' % (v.name, v.guid)
    errors = [m for m in msgs if m.startswith('error')]
    warnings = [m for m in msgs if not m.startswith('error')]
    if out.json:
        out.data({'target': what, 'ok': not errors, 'errors': errors, 'warnings': warnings})
    else:
        for m in msgs:
            out('  ' + m)
        out('%s: %s (%d error(s), %d warning(s))' % (what, 'OK' if not errors else 'INVALID', len(errors), len(warnings)))
    return 1 if errors else 0


def _variant_rows(v) -> List[dict]:
    from .ms import header as hdr
    rows = []
    for where, lst in (('.cfg', v.variants), ('.vce', v.embedded_variants)):
        for i, var in enumerate(lst):
            g = (var.get('new_mode_guid') or hdr.NULL_GUID).lower()
            rows.append({'index': len(rows) + 1, 'where': where, 'pos': i, 'name': var.get('mode_name'),
                         'guid': None if g == hdr.NULL_GUID else '{%s}' % g.upper(), 'hidden': g == hdr.NULL_GUID,
                         'chr_tag': var.get('chr_tag') or '',
                         'effects': [hdr.describe_effect(e) for e in var.get('effects') or []],
                         'base_pitch_hz': None if var.get('base_pitch_hz') in (None, 0xFFFF) else var.get('base_pitch_hz'),
                         'base_speed_wpm': None if var.get('base_speed_wpm') in (None, 0xFFFF) else var.get('base_speed_wpm')})
    return rows


def voice_format_name(v) -> str:
    from .ms import header as hdr
    fmt = (v.header.get('format_guid') or '').lower()
    return {hdr.FMT_V1: 'FMT_V1', hdr.FMT_V1B: 'FMT_V1B', hdr.FMT_V2: 'FMT_V2'}.get(fmt, 'unknown')


def embedded_variants_ignored(v) -> bool:
    """True when the engine ignores variants stored inside the .vce (CFG1..n): only FMT_V2 voice
    headers carry ``num_cfg`` (Sam and voices designed from Sam are FMT_V1)."""
    return voice_format_name(v) != 'FMT_V2'


def check_embedded_allowed(v) -> None:
    """CLIError unless the engine would read a variant stored inside this voice's .vce."""
    if embedded_variants_ignored(v):
        raise CLIError('%s has a %s header: the engine reads variants stored inside the .vce only for FMT_V2 voices '
                       '(Mary, Mike and their designs), so an embedded variant would never be selectable. Leave out '
                       '--embedded to store it in the .cfg' % (v.name, voice_format_name(v)))


def variant_unusable(v, where: str, name: Any = None) -> Optional[str]:
    """Why the variant stored in ``where`` ('.cfg' / '.vce') can never be selected, or None."""
    if where == '.vce' and embedded_variants_ignored(v):
        return ('variant %r is stored inside the .vce, and the engine ignores such variants in a %s voice '
                '(only FMT_V2 voices have them); move it to the .cfg: "variants remove" it and add it again '
                'without --embedded' % (name, voice_format_name(v)))
    return None


def find_variant(v, key: str) -> Tuple[str, int]:
    """('.cfg'|'.vce', position) of a variant by 1-based index, name or GUID."""
    rows = _variant_rows(v)
    k = str(key).strip()
    if re.fullmatch(r'\d+', k):
        n = int(k)
        if not 1 <= n <= len(rows):
            raise CLIError('variant index %d out of range 1..%d' % (n, len(rows)))
        r = rows[n - 1]
        return r['where'], r['pos']
    for r in rows:
        if r['name'] == k or (r['guid'] and r['guid'].strip('{}').lower() == k.strip('{}').lower()):
            return r['where'], r['pos']
    raise CLIError('no variant %r (variants: %s)' % (key, ', '.join(r['name'] for r in rows) or 'none'))


def add_variant_to(v, name: str, effects: Sequence[Any], chr_tag: str = '', hidden: bool = False,
                   pitch_scale: Optional[float] = None, base_pitch_hz: Optional[float] = None,
                   base_speed_wpm: Optional[int] = None, embedded: bool = False) -> Tuple[dict, List[str]]:
    """Add a variant (effect specs as in :func:`voiceforge.ms.transform.variant_effects`). A variant
    without an explicit pitch/rate inherits the .cfg header; where that header differs from the voice
    (stock Sam's .cfg says 113 Hz / 170 wpm) the voice's own values are written into the variant."""
    from .ms import transform
    notes = []
    if not name or not str(name).strip():
        raise CLIError('the variant needs a name')
    if embedded:
        check_embedded_allowed(v)
    name = str(name).replace('{name}', v.name).strip()
    effs = transform.variant_effects(list(effects), v.inventory.sample_rate)
    if not effs and pitch_scale in (None, 1.0) and base_pitch_hz is None and base_speed_wpm is None:
        raise CLIError('a variant needs at least one effect or a pitch/speed override')
    over: Dict[str, Any] = {}
    if base_pitch_hz is not None or pitch_scale not in (None, 1.0):
        over['base_pitch_hz'] = int(round(float(base_pitch_hz or v.base_pitch_hz or 100) * float(pitch_scale or 1.0)))
    if base_speed_wpm is not None:
        over['base_speed_wpm'] = int(base_speed_wpm)
    ch = v.cfg_header
    if ch is not None:
        for f in ('base_pitch_hz', 'base_speed_wpm'):
            if f not in over and ch.get(f) not in (None, getattr(v, f)):
                over[f] = int(getattr(v, f))
                notes.append('%s set to the voice\'s %s (the .cfg header says %s)' % (f, getattr(v, f), ch.get(f)))
    for k, val in over.items():
        lim = (30, 1000) if k == 'base_pitch_hz' else (30, 0xFFFE)
        if not lim[0] <= val <= lim[1]:
            raise CLIError('%s = %s outside %d..%d' % (k, val, lim[0], lim[1]))
    d = v.add_variant(name, effs, chr_tag=chr_tag or '', hidden=hidden, embedded=embedded, **over)
    return d, notes


def _check_save_target(args) -> None:
    """Fail before any work when an edit has nowhere to go (no -o and VOICE is not a project)."""
    from .ms import project
    if not args.output and not (os.path.isdir(args.voice) and project.is_project(args.voice)):
        raise CLIError('give -o OUT.vce (or a project folder as VOICE to edit it in place)')


def _save_voice_back(args, v, out: Out) -> List[str]:
    from .ms import project
    dest = args.output
    if not dest:
        _check_save_target(args)
        return [project.save_project(v, args.voice)]
    if dest.lower().rstrip('\\/').endswith('.vfvoice'):
        return [project.save_project(v, dest)]
    if not dest.lower().endswith('.vce'):
        dest += '.vce'
    if v.source_path and os.path.normcase(os.path.abspath(dest)) == os.path.normcase(os.path.abspath(v.source_path)) \
            and stock_guid_reused(v):
        raise CLIError('refusing to overwrite a stock voice file')
    return v.save(dest)


def cmd_variants(args) -> int:
    from .ms import header as hdr, transform
    out = Out(args)
    if args.vcmd == 'effects':
        rows = [{'name': n, 'description': d} for n, (d, _) in transform.NAMED_EFFECTS.items()]
        param = [('reverb:N', 'reverb preset N = 1..7: ' + '; '.join('%d %s' % kv for kv in hdr.REVERB_PRESETS.items())),
                 ('bandpass:LO:HI[:TAPS]', 'band-pass FIR (Hz)'), ('lowpass:HZ', 'low-pass FIR'), ('highpass:HZ', 'high-pass FIR'),
                 ('resonator:HZ:BW', 'two-pole resonance (IIR)'), ('gain:DB', 'make-up gain (one-tap FIR)')]
        if out.json:
            out.data({'named': rows, 'parametric': [{'form': a, 'description': b} for a, b in param]})
            return 0
        out('Named effects (combine several, e.g. telephone,gain:3):')
        for r in rows:
            out('  %-10s %s' % (r['name'], r['description']))
        out('Parametric effects:')
        for a, b in param:
            out('  %-22s %s' % (a, b))
        out('Variants are separate engine modes: MS Agent selects them by GUID, \\Chr="tag"\\ reaches tagged ones.')
        return 0
    if args.vcmd in ('add', 'remove'):
        _check_save_target(args)
    v = load_ms_voice(args.voice)
    if args.vcmd == 'list':
        rows = _variant_rows(v)
        if out.json:
            out.data({'voice': v.name, 'guid': v.guid, 'variants': rows,
                      'inherited': {k: (v.cfg_header or v.header).get(k) for k in ('base_pitch_hz', 'base_speed_wpm')}})
            return 0
        out('%s %s: %d variant(s)' % (v.name, v.guid, len(rows)))
        for r in rows:
            out('  %d. %-30s %s %s' % (r['index'], r['name'], 'hidden, tag %s' % (r['chr_tag'] or '-') if r['hidden'] else r['guid'],
                                      '(in %s)' % r['where']))
            for e in r['effects']:
                out('       effect: %s' % (e if len(e) < 100 else e[:97] + '...'))
            if r['chr_tag'] and not r['hidden']:
                out('       tag: %s' % r['chr_tag'])
            for k in ('base_pitch_hz', 'base_speed_wpm'):
                if r[k] is not None:
                    out('       %s: %s' % (k, r[k]))
        if v.cfg_header is not None:
            out('  variants inherit %s Hz / %s wpm from the .cfg header' % (v.cfg_header.get('base_pitch_hz'),
                                                                          v.cfg_header.get('base_speed_wpm')))
        return 0
    if args.vcmd == 'add' and args.embedded:
        check_embedded_allowed(v)                                # before any work
    old_name = v.name
    v, cloned = ensure_own_guid(v, getattr(args, 'voice_name', None))
    if cloned:
        out('note: %s carries a stock GUID; working on a copy with fresh GUIDs: %s %s' % (old_name, v.name, v.guid))
    if args.vcmd == 'add':
        effects = []
        for e in args.effect or []:
            effects += [x.strip() for x in e.split(',') if x.strip()]
        d, notes = add_variant_to(v, args.name, effects, chr_tag=args.chr_tag, hidden=args.hidden,
                                  pitch_scale=args.pitch_scale, base_pitch_hz=args.base_pitch,
                                  base_speed_wpm=args.speed_wpm, embedded=args.embedded)
        g = (d.get('new_mode_guid') or hdr.NULL_GUID)
        done = 'added variant %r %s' % (d['mode_name'], 'hidden (tag %s only)' % d.get('chr_tag')
                                        if g == hdr.NULL_GUID else '{%s}' % g.upper())
    else:
        where, pos = find_variant(v, args.variant)
        lst = v.variants if where == '.cfg' else v.embedded_variants
        gone = lst.pop(pos)
        notes, done = [], 'removed variant %r' % gone.get('mode_name')
    errs = v.validate(strict=False)
    if errs:
        raise ValidationError('the voice would be invalid: %s' % errs[0], errs)
    files = _save_voice_back(args, v, out)
    for n in notes:
        out('  note: ' + n)
    out(done)
    out('saved %s' % ', '.join(files))
    return 0


def cmd_units(args) -> int:
    out = Out(args)
    v = load_ms_voice(args.voice)
    if args.ucmd in ('list', 'search'):
        rows = unit_rows(v)
        q = getattr(args, 'query', None) or getattr(args, 'phone', None) or ''
        hits = find_units(rows, q)
        total = len(hits)
        hits = hits[args.offset:args.offset + args.limit] if args.limit > 0 else hits[args.offset:]
        if out.json:
            out.data({'voice': v.name, 'total': total, 'units': hits})
            return 0
        out('%s: %d unit(s)%s%s' % (v.name, total, ' matching %r' % q if q else '',
                                   ', showing %d' % len(hits) if len(hits) < total else ''))
        out('  %6s  %-12s %6s %8s %8s %10s %7s' % ('unit', 'label', 'frames', 'ms', 'voiced%', 'dur_mean', 'gain'))
        for r in hits:
            out('  %6d  %-12s %6d %8.1f %8.1f %10s %7s' % (r['unit'], r['label'], r['frames'], r['ms'], r['voiced_pct'],
                                                       '-' if r['dur_mean_ms'] is None else '%.1f' % r['dur_mean_ms'],
                                                       '-' if r['gain'] is None else '%.3f' % r['gain']))
        return 0
    if args.ucmd == 'info':
        from .ms import inventory as inv_mod
        uid = parse_unit(v, args.unit)
        tr = inv_mod.unit_track(v.inventory, v.inventory.units[uid])
        rec = v.senone_of(uid)
        info = {'unit': uid, 'label': v.unit_label(uid), 'n_frames': tr['n_frames'], 'n_samples': tr['n_samples'],
                'senone': None if rec is None else {'phone': rec.phone, 'index': rec.index, 'dur_mean_ms': rec.dur_mean,
                                                    'dur_sd': rec.dur_sd, 'e1': rec.e1, 'e2': rec.e2, 'gain': rec.gain}}
        if out.json:
            info['track'] = tr
            out.data(info)
            return 0
        out('unit %d %s: %d frames, %d samples (%.1f ms)' % (uid, info['label'], tr['n_frames'], tr['n_samples'],
                                                            tr['n_samples'] * 1000.0 / v.inventory.sample_rate))
        if rec is not None:
            out('  senone %s[%d]: dur_mean %.1f ms (sd %.1f), e1 %.3f, e2 %.3f, default amp %.3f'
                % (rec.phone, rec.index, rec.dur_mean, rec.dur_sd, rec.e1, rec.e2, rec.gain))
        f0 = [x for x in tr['f0_hz'] if x > 0]
        if f0:
            out('  stored F0 %.0f..%.0f Hz (median %.0f); gain %.3g..%.3g' % (min(f0), max(f0), sorted(f0)[len(f0) // 2],
                                                                         min(tr['gain']), max(tr['gain'])))
        return 0
    if args.ucmd == 'export':
        from .ms import inventory as inv_mod, synth
        uid = parse_unit(v, args.unit)
        pcm = synth.render_unit(v, uid, natural=not args.engine_defaults, variant=args.variant)
        dest = args.output or '%04d_%s.wav' % (uid, slug(v.unit_label(uid).replace('[', '_').replace(']', '')))
        p = write_wav_file(dest, pcm, v.inventory.sample_rate)
        out('unit %d (%s) -> %s (%.1f ms)' % (uid, v.unit_label(uid), p, len(pcm) * 1000.0 / v.inventory.sample_rate))
        if args.track:
            write_json(args.track, inv_mod.unit_track(v.inventory, v.inventory.units[uid]))
            out('track -> %s' % os.path.abspath(args.track))
        return 0
    if args.ucmd == 'text':
        from .ms import pipeline
        text = args.text
        eng = 'hybrid' if args.engine in ('auto', 'engine', 'hybrid') and pipeline.available_engines()['hybrid'] else 'python'
        r = pipeline.synthesize(v, text, engine=eng)
        rows = []
        for s in r.segments:
            try:
                lab = v.unit_label(int(s.unit))
            except KeyError:
                lab = 'unit%d' % s.unit
            rows.append({'phone': s.name, 'unit': int(s.unit), 'label': lab, 'dur_ms': round(float(s.dur) * 1000.0, 1)})
        if out.json:
            out.data({'voice': v.name, 'text': text, 'engine': r.engine, 'segments': rows})
            return 0
        out('%s, "%s" (%s path): %d segments' % (v.name, text, r.engine, len(rows)))
        for x in rows:
            out('  %-6s unit %5d  %-12s %6.1f ms' % (x['phone'], x['unit'], x['label'], x['dur_ms']))
        return 0
    raise CLIError('unknown units command')


def _script_paths(args, stem: str, default_prefix: str = 'install') -> Tuple[str, str]:
    script = args.output or os.path.join(os.getcwd(), '%s_%s.ps1' % (default_prefix, stem))
    if not script.lower().endswith('.ps1'):
        script += '.ps1'
    un = getattr(args, 'uninstall_script', None) or os.path.join(os.path.dirname(os.path.abspath(script)),
                                                                'uninstall_%s.ps1' % stem)
    return os.path.abspath(script), os.path.abspath(un)


def _finish_plan(args, plan, out: Out, script: str, undo: Optional[str]) -> int:
    from . import install
    if out.json:
        out.data(plan.to_dict())
    else:
        out(cli_wording(plan.describe(), args))
    if not plan.ok:
        what = {'ms-install': 'install', 'ms-uninstall': 'uninstall', 'lh-install': 'install',
                'lh-restore': 'restore'}.get(getattr(plan, 'kind', ''), 'install')
        raise InstallError('the %s plan has %d error(s); nothing was written' % (what, len(plan.errors)))
    warn = crash_confirmed_warning(args, plan, undo)
    if warn and not getattr(args, 'quiet', False):
        print(warn, file=sys.stderr)
    for p in (script, undo):
        if p:
            os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    install.write_install_script(plan, script)
    out('wrote %s' % script)
    if undo:
        install.write_uninstall_script(plan, undo)
        out('wrote %s' % undo)
    if args.apply:
        done = install.apply(plan, confirm=True)
        for d in done:
            out('  done: %s' % d)
        out('applied the plan')
    else:
        out('to apply it, run in an elevated PowerShell:  powershell -ExecutionPolicy Bypass -File "%s"' % script)
    return 0


def cmd_install(args) -> int:
    from . import install
    out = Out(args)
    src: Any = args.voice
    if os.path.isdir(src):
        src = load_ms_voice(src)
        name = src.name
    elif os.path.isfile(src):
        if not src.lower().endswith('.vce'):
            raise CLIError('give the .vce file of the voice (the .cfg next to it is found automatically)')
        name = os.path.splitext(os.path.basename(src))[0]
    else:
        key = STOCK_ALIASES.get(src.lower(), src.lower())
        if key in STOCK_MS:
            raise CLIError('%s is a stock voice; it is installed by its own pack installer. Install a voice you made '
                           '(a .vce file or a project folder)' % args.voice)
        raise CLIError('voice file not found: %s' % args.voice)
    cfg: Any = None
    if args.no_cfg:
        cfg = False
    elif args.cfg:
        cfg = args.cfg
    plan = install.plan_install_ms(src, cfg=cfg, target_dir=args.target_dir, replace=args.replace,
                                   confirm_crash=getattr(args, 'confirm_crash', 0) or 0)
    script, undo = _script_paths(args, slug(name))
    rc = _finish_plan(args, plan, out, script, undo)
    listed = [m for m in plan.modes if m.get('listed', True)]
    if listed and not out.json:
        out('MS Agent (VBScript):')
        for line in install.ms_agent_snippet(listed[0]['guid']).splitlines():
            out('  ' + line)
    return rc


def cmd_uninstall(args) -> int:
    from . import install
    out = Out(args)
    plan = install.plan_uninstall_ms(args.voice, target_dir=args.target_dir)
    script, _ = _script_paths(args, slug(args.voice), 'uninstall')
    return _finish_plan(args, plan, out, script, None)


def cmd_snippet(args) -> int:
    from . import install
    out = Out(args)
    g = args.voice
    if not re.fullmatch(r'\{?[0-9A-Fa-f-]{36}\}?', g.strip()):
        v = load_ms_voice(g)
        if args.variant:
            where, pos = find_variant(v, args.variant)
            var = (v.variants if where == '.cfg' else v.embedded_variants)[pos]
            why = variant_unusable(v, where, var.get('mode_name'))
            if why:
                raise CLIError(why)
            g = var.get('new_mode_guid') or ''
            if not g or g.lower() == '00000000-0000-0000-0000-000000000000':
                raise CLIError('variant %r is hidden (no mode GUID); select the voice and use %s in the text'
                               % (var.get('mode_name'), var.get('chr_tag')))
        else:
            g = v.guid
    print(install.ms_agent_snippet(g, args.language))
    return 0


# --------------------------------------------------------------------------------------------- lh
def cmd_lh(args) -> int:
    out = Out(args)
    c = args.lcmd
    if c in ('info', 'decompile', 'design', 'build', 'speak', 'preview') and not is_lh_spec(args.voice):
        args.voice = 'lh:' + args.voice
    if c == 'list':
        rows = [{'id': 'lh:%s:%s' % (code, g), 'language': ent['lang'], 'gender': g, 'path': ent[g]}
                for code, ent in sorted(lh_voices().items()) for g in ('male', 'female') if ent.get(g)]
        if out.json:
            out.data(rows)
        elif not rows:
            out('no L&H voices found (unpack the pack first: voiceforge unpack)')
        else:
            for r in rows:
                out('  %-14s %-24s %s' % (r['id'], '%s %s' % (r['language'], r['gender']), r['path']))
        return 0
    if c == 'info':
        args.units = False
        return cmd_info(args)
    if c == 'decompile':
        args.sample_text = None
        args.engine = 'auto'
        args.force = True
        return cmd_decompile(args)
    if c == 'design':
        return _lh_design(args, out)
    if c == 'build':
        from .lh.voicefont import apply_export
        vf = load_lh(args.voice)
        if not os.path.isdir(args.export_dir):
            raise CLIError('export folder not found: %s (make it with "voiceforge lh decompile")' % args.export_dir)
        stem = os.path.splitext(os.path.basename(vf.path))[0]
        if not os.path.isfile(os.path.join(args.export_dir, stem + '.voicefont.json')) and \
                not os.path.isfile(os.path.join(args.export_dir, stem + '.frames.npz')):
            raise CLIError('%s holds no %s.voicefont.json / .frames.npz (exported from another voice?)' % (args.export_dir, stem))
        changed = apply_export(vf, args.export_dir)
        p = vf.save(_dll_out(args.output, vf), verify=not args.no_verify)
        out('built %s: %d segment(s) changed, tables from the export -> %s' % (lh_spec_name(vf.path), len(changed), p))
        return 0
    if c in ('speak', 'preview'):
        return _speak_lh(args, out)
    if c == 'install':
        from . import install
        if not os.path.isfile(args.dll):
            raise CLIError('voice DLL not found: %s' % args.dll)
        voice = args.voice
        if not voice:
            try:
                vf = load_lh(args.dll)
                if vf.lang and vf.gender:
                    voice = '%s/%s' % (vf.lang, vf.gender)
            except VoiceForgeError as e:
                log.info('cannot read %s as a voice font: %s', args.dll, e)
        plan = install.plan_install_lh(args.dll, voice=voice, force=bool(getattr(args, 'force', False)),
                                       confirm_crash=getattr(args, 'confirm_crash', 0) or 0)
        script, undo = _script_paths(args, slug(os.path.splitext(os.path.basename(args.dll))[0]))
        return _finish_plan(args, plan, out, script, undo)
    if c == 'restore':
        from . import install
        plan = install.plan_restore_lh(args.voice)
        script, _ = _script_paths(args, slug(args.voice), 'restore')
        return _finish_plan(args, plan, out, script, None)
    raise CLIError('unknown lh command')


def _dll_out(path: str, vf) -> str:
    if os.path.isdir(path):
        path = os.path.join(path, os.path.basename(vf.path))
    if not path.lower().endswith('.dll'):
        path += '.dll'
    if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(vf.path)):
        raise CLIError('refusing to overwrite the source DLL %s' % path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    return path


def lh_design_from_args(args) -> dict:
    d: Dict[str, Any] = dict(design_dict_from_file(args.design)) if args.design else {}
    for k, attr in (('formant_shift', 'formant'), ('formant_method', 'formant_method'),
                    ('pitch_semitones', 'pitch_semitones'), ('pitch_table', 'pitch_table'),
                    ('breathiness', 'breathiness'), ('gain_db', 'gain'), ('volume_table', 'volume_table')):
        val = getattr(args, attr, None)
        if val is not None:
            d[k] = val
    idx = args.speaker or 1
    if args.speaker_rate is not None or args.speaker_pitch is not None:
        d['speakers'] = list(d.get('speakers') or []) + [{'index': idx, 'rate': args.speaker_rate, 'pitch': args.speaker_pitch}]
    if args.vq:
        q: Dict[str, Any] = {'index': idx}
        for item in args.vq:
            k, sep, val = item.partition('=')
            if not sep:
                raise CLIError('bad --vq %r (expected FIELD=VALUE, e.g. tilt=0.9)' % item)
            try:
                q[k.strip()] = float(val)
            except ValueError:
                raise CLIError('bad --vq value in %r' % item) from None
        d['voice_quality'] = list(d.get('voice_quality') or []) + [q]
    return d


def _lh_design(args, out: Out) -> int:
    from .lh.voicefont import VQ_FIELDS
    vf0 = load_lh(args.voice)
    d = lh_design_from_args(args)
    if args.vq:
        bad = [k for q in d.get('voice_quality', []) for k in q if k != 'index' and k not in VQ_FIELDS]
        if bad:
            raise CLIError('unknown voice-quality field(s) %s (valid: %s)' % (', '.join(bad), ', '.join(VQ_FIELDS)))
    if not d:
        raise CLIError('nothing to change: give --formant, --pitch-semitones, --speaker-rate/--speaker-pitch, --vq, '
                       '--breathiness, --gain, --pitch-table, --volume-table or --design FILE')
    lh_check_design(d)                                # types and ranges, before any work
    if args.save_design:
        write_json(args.save_design, d)
        out('design written to %s' % os.path.abspath(args.save_design))
    vf = vf0.copy()
    out('editing %s ...' % lh_spec_name(vf0.path))
    done = lh_apply_design(vf, d)
    for x in done:
        out('  ' + x)
    p = vf.save(_dll_out(args.output, vf0), verify=not args.no_verify)
    out('patched voice DLL -> %s' % p)
    if args.preview is not None:
        from .engines import lhharness
        ph = args.preview or lh_default_phones(vf0)
        r = lhharness.render_phones(p, ph)
        wp = write_wav_file(os.path.splitext(p)[0] + '_preview.wav', r.pcm, r.rate)
        r0 = lhharness.render_phones(vf0.path, ph)
        wp0 = write_wav_file(os.path.splitext(p)[0] + '_original.wav', r0.pcm, r0.rate)
        out('preview (vfharness, phones %s) -> %s (original: %s)' % (ph, wp, wp0))
    if out.json:
        out.data({'dll': p, 'changes': done, 'design': d})
    return 0


def cmd_studio(args) -> int:
    from .studio.server import serve
    if args.work_dir:
        os.environ['VOICEFORGE_WORK'] = os.path.abspath(args.work_dir)
    serve(host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_gui(args) -> int:
    """Open the desktop program (voiceforge.gui)."""
    from .gui import run_from_args
    return run_from_args(args)


#: commands that live in their own modules: (module, what they are, for the warning)
OPTIONAL_COMMAND_MODULES = (('cli_setup', 'first-run setup'), ('cli_character', 'character'))


def _register_optional_commands(sub) -> None:
    """Commands that live in their own modules (``voiceforge setup`` in :mod:`voiceforge.cli_setup`,
    ``voiceforge character ...`` in :mod:`voiceforge.cli_character`); the CLI works without them."""
    import importlib
    import importlib.util
    for name, what in OPTIONAL_COMMAND_MODULES:
        try:
            if importlib.util.find_spec(__package__ + '.' + name) is None:
                continue
            mod = importlib.import_module(__package__ + '.' + name)
        except Exception as e:                   # a broken optional module must not break the CLI
            log.warning('the %s commands are unavailable: %s', what, e)
            continue
        register = getattr(mod, 'register', None)
        if callable(register):
            try:
                register(sub)
            except Exception as e:
                log.warning('the %s commands could not be registered: %s', what, e)


def cmd_engines(args) -> int:
    """Report which engines/tools are available (diagnostics)."""
    out = Out(args)
    from .engines import sapi4, lhharness
    from .ms.pipeline import available_engines
    info = {'version': __version__, 'python': sys.version.split()[0], 'pack_root': paths.pack_root(),
            'extracted_root': paths.extracted_root(), 'work_dir': paths.work_dir(),
            'sapi4render': sapi4.exe_path(build=False), 'sapi4_available': sapi4.available(),
            'sapi4_runtime': sapi4.runtime_installed(), 'msttssyn_dll': paths.msttssyn_dll(),
            'installed_ms_engine_dir': paths.installed_ms_engine_dir(), 'vfharness': lhharness.harness_exe(build=False),
            'installed_lh_dir': paths.installed_lh_dir(), 'speak_paths': available_engines(),
            'path_problems': paths.ansi_path_problems()}
    if out.json:
        out.data(info)
    else:
        for k, v in info.items():
            if k != 'path_problems':
                out('  %-24s %s' % (k, v))
        for msg in info['path_problems']:
            out('  WARNING: %s' % msg)
    return 0


# =============================================================================================
# round 3: extreme values, effects, Fantasia X, singing, speech editor, morph, dictionaries, MS Agent
# =============================================================================================
#: commands whose own command line lives in their package: ``voiceforge NAME ...`` runs ``python -m MODULE ...``
DELEGATED = {
    'lexicon': ('voiceforge.lexicon.__main__', 'pronunciation dictionaries: where, list, add, remove, lookup, test, '
                                               'export, import, check, repair, install-script'),
    'agent': ('voiceforge.agent.__main__', 'MS Agent: chars, info, speak (a character says a line or plays an LWV), '
                                           'lwv-info / lwv, make-lwv (lip-sync files)'),
    'sing': ('voiceforge.sing.__main__', 'make a voice sing a melody (library tune, notation or MIDI) with lyrics'),
    'wavesynth': ('voiceforge.wavesynth.__main__', 'the Wave Synth, a voice engine of waveforms and noises: presets, '
                                                   'settings, speak (WAV and LWV), save a voice'),
}
#: short names accepted for delegated sub-commands
DELEGATED_ALIASES = {'agent': {'lwv': 'lwv-info', 'characters': 'chars'}, 'lexicon': {'ls': 'list', 'rm': 'remove'}}


def run_delegated(name: str, argv: Sequence[str]) -> int:
    """Run the command line of a round-3 package (``voiceforge lexicon ...`` = ``python -m voiceforge.lexicon ...``)."""
    import importlib
    mod_name = DELEGATED[name][0]
    argv = list(argv)
    aliases = DELEGATED_ALIASES.get(name, {})
    for i, a in enumerate(argv):                       # the first word that is not an option is the sub-command
        if not a.startswith('-'):
            argv[i] = aliases.get(a, a)
            break
    try:
        mod = importlib.import_module(mod_name)
    except ImportError as e:
        print('error: the %s commands are not available in this copy of VoiceForge (%s)' % (name, e), file=sys.stderr)
        return 1
    try:
        return int(mod.main(argv) or 0)
    except SystemExit as e:                            # argparse --help / usage errors
        return int(e.code or 0) if isinstance(e.code, int) else (0 if e.code is None else 2)


def cmd_delegated(args) -> int:
    return run_delegated(args.command, getattr(args, 'rest', []) or [])


def cmd_limits(args) -> int:
    """List the limits of extreme values mode (normal, recommended and extreme ranges, unstable/crash bands)."""
    out = Out(args)
    engines = [args.engine] if args.engine else limits.engines()
    rows = []
    for eng in engines:
        if eng not in limits.engines():
            raise CLIError('unknown engine %r (choose %s)' % (eng, ', '.join(limits.engines())))
        for lim in limits.limits(eng):
            d = lim.to_dict()
            rows.append(d)
    if out.json:
        out.data({'extreme': limits.extreme(), 'limits': rows, 'tiers': limits.TIER_HELP})
        return 0
    out('extreme values mode is ON for this command' if limits.extreme() else
        'extreme values mode is off (--extreme switches it on for one command; the desktop program has View > '
        'Extreme values)')
    for eng in engines:
        out('\n%s' % eng)
        for lim in limits.limits(eng):
            r = lim.range
            bands = '; '.join('%s %s..%s' % (b.tier, _fmt(b.lo), _fmt(b.hi)) for b in lim.bands)
            out('  %-28s normal %s..%s  recommended %s..%s  extreme %s..%s %s%s'
                % (lim.key, _fmt(r.lo), _fmt(r.hi), _fmt(r.rec_lo), _fmt(r.rec_hi), _fmt(r.ext_lo), _fmt(r.ext_hi),
                   lim.unit or '', ('  [%s]' % bands) if bands else ''))
    out('\nTiers: ' + '; '.join('%s = %s' % (k, v) for k, v in limits.TIER_HELP.items()))
    return 0


# --------------------------------------------------------------------------------------------- fx
def _parse_effect_spec(spec: str) -> dict:
    """'vibrato:depth=60,rate=5.5' or 'whisperize' -> {'effect': 'vibrato', 'depth': 60.0, 'rate': 5.5}."""
    name, _, rest = str(spec).partition(':')
    d: Dict[str, Any] = {'effect': name.strip()}
    for part in [p for p in rest.split(',') if p.strip()]:
        k, eq, v = part.partition('=')
        if not eq:
            raise CLIError('effect option %r in %r needs KEY=VALUE' % (part, spec))
        v = v.strip()
        try:
            d[k.strip()] = float(v) if re.fullmatch(r'[-+]?\d+(\.\d*)?([eE][-+]?\d+)?', v) else v
        except ValueError:
            d[k.strip()] = v
    return d


def fx_chain_from_args(args) -> List[dict]:
    """The effect chain of ``--preset`` / ``--chain FILE.json`` / ``--effect SPEC`` (in that order, joined)."""
    from . import fx
    chain: List[dict] = []
    if getattr(args, 'preset', None):
        try:
            chain += fx.preset_chain(args.preset)
        except (KeyError, VoiceForgeError):
            raise CLIError('unknown effect preset %r ("voiceforge fx presets" lists them)' % args.preset) from None
    if getattr(args, 'chain', None):
        with open(args.chain, encoding='utf-8') as f:
            chain += fx.chain_from_json(f.read(), extreme=True)
    for spec in getattr(args, 'effect', None) or []:
        chain.append(_parse_effect_spec(spec))
    if not chain:
        raise CLIError('give --preset NAME, --chain FILE.json or --effect SPEC (e.g. --effect vibrato:depth=60)')
    return fx.validate_chain(chain, extreme=limits.extreme())


def cmd_fx(args) -> int:
    import numpy as np
    from . import fx
    out = Out(args)
    if args.fxcmd == 'list':
        rows = [fx.EFFECTS[n].as_dict() for n in fx.EFFECTS]
        if out.json:
            out.data(rows)
            return 0
        for r in rows:
            out('%-12s %s%s' % (r['name'], r['label'], '' if r.get('live', True) else '  (render only)'))
            for line in textwrap.wrap(r.get('help') or '', 90):
                out('    ' + line)
            for p in r.get('params') or []:
                lo, hi = (p.get('extreme_min'), p.get('extreme_max')) if limits.extreme() else (p.get('min'), p.get('max'))
                out('    %-14s %s..%s %s (default %s)' % (p['key'], _fmt(lo), _fmt(hi), p.get('unit') or '',
                                                         _fmt(p.get('default'))))
        return 0
    if args.fxcmd == 'presets':
        names = [args.name] if args.name else list(fx.PRESETS)
        rows = []
        for n in names:
            try:
                p = fx.preset(n)
            except (KeyError, VoiceForgeError):
                raise CLIError('unknown effect preset %r' % n) from None
            rows.append({'name': n if not args.name else next((k for k in fx.PRESETS if fx.PRESETS[k] is p), n),
                         'description': p.get('description', ''), 'events': p.get('events', ''),
                         'chain': p.get('chain', [])})
        if out.json:
            out.data(rows if not args.name else rows[0])
            return 0
        for r in rows:
            out('%-22s %s' % (r['name'], r['description']))
            if args.name:
                for e in r['chain']:
                    out('    ' + ', '.join('%s=%s' % (k, _fmt(v)) for k, v in e.items()))
        if not args.name:
            out('\nuse: voiceforge fx apply in.wav --preset "Laughing" -o out.wav')
        return 0
    chain = fx_chain_from_args(args)
    if args.fxcmd == 'apply':
        from .wavio import read_wav
        pcm, sr = read_wav(args.input, dtype=np.int16)
        events = None
    else:                                                       # say: render with events, then apply
        from .fx.demo import render_voice
        text = _read_text(args)
        pcm, sr, events = render_voice(args.voice, text)
    if getattr(args, 'native', False):
        from .fx import native
        if not native.available():
            raise CLIError('the native effect library (tools/fantasiax/fxdsp/fxdsp64.dll) is not built; leave out '
                           '--native or build it with tools/fantasiax/fxdsp/build.cmd')
        y = native.apply(pcm, sr, chain, events=events, seed=args.seed)
    else:
        y = fx.apply(pcm, sr, chain, events=events, seed=args.seed)
    dest = write_wav_file(args.output, y, sr)
    info = {'output': dest, 'seconds': len(y) / float(sr), 'rate': sr, 'chain': chain,
            'live_latency_ms': fx.latency(chain, sr) * 1000.0 / sr}
    if out.json:
        out.data(info)
    else:
        out('%s: %.2f s at %d Hz; %s (live latency in Fantasia X %.0f ms)'
            % (dest, info['seconds'], sr, ' + '.join(e['effect'] for e in chain), info['live_latency_ms']))
    if getattr(args, 'play', False):
        play_wav(dest)
    return 0


# --------------------------------------------------------------------------------------------- Fantasia X
def cmd_fantasiax(args) -> int:
    from . import fantasiax as FX
    out = Out(args)
    cfg = FX.load_config(args.config) if getattr(args, 'config', None) else FX.load_config()
    if args.xcmd == 'modes':
        rows = [m.to_dict() for m in cfg]
        if out.json:
            out.data(rows)
            return 0
        if not rows:
            out('no modes (voiceforge fantasiax starter writes the starter set)')
        for m in cfg:
            out('%s  %-50s %s' % (m.mode_guid, m.name, ' + '.join(str(e.get('effect')) for e in m.chain) or '(dry)'))
        return 0
    if args.xcmd == 'add-wavesynth':
        voice, vname = FX.wavesynth_voice(args.voice)
        m = cfg.add_wavesynth(voice, vname, name=args.name)
        p = FX.save_config(cfg, args.config)
        if out.json:
            out.data(m.to_dict())
            return 0
        out('added %s (TTSModeID %s) to %s' % (m.name, m.mode_guid, p))
        why = FX.wavesynth_reader_problem(m.base, cfg.base_dir())
        if why:
            out('note: ' + why)
        out('to use it in MS Agent: voiceforge fantasiax install-script, then run Install-FantasiaX.ps1 once as '
            'administrator')
        return 0
    if args.xcmd == 'starter':
        p = FX.write_starter_config(args.output)
        out('wrote %d starter modes to %s' % (len(FX.STARTER_SET), p))
        return 0
    if args.xcmd in ('preview', 'say'):
        text = _read_text(args)
        r = FX.render(cfg, text, mode=args.mode, out_wav=args.output, events=False, kit_progress=kit_progress(args))
        out('%s: %.2f s at %d Hz (mode %s, through FantasiaX.dll; nothing installed)'
            % (args.output, len(r.pcm) / float(r.rate), r.rate, args.mode))
        if getattr(args, 'play', False):
            play_wav(args.output)
        return 0
    if args.xcmd == 'install-script':
        # base engines with values known to crash the original engine need --confirm-crash twice
        # (ROADMAP.md D.3); write_scripts refuses them otherwise, and main() words the refusal for the CLI
        inst, uninst, plan = FX.write_scripts(cfg, out_dir=args.out_dir, target_dir=args.target,
                                              extreme=limits.extreme(),
                                              confirm_crash=int(getattr(args, 'confirm_crash', 0) or 0),
                                              kit_progress=kit_progress(args))
        warn = crash_confirmed_warning(args, plan, uninst)
        if warn and not args.quiet:
            print(warn, file=sys.stderr)
        if out.json:
            out.data({'install': inst, 'uninstall': uninst, 'plan': plan.to_dict()})
            return 0
        out(cli_wording(plan.describe(), args))
        out('wrote %s\n  and %s' % (inst, uninst))
        out('run it in PowerShell started with "Run as administrator", then restart programs that use MS Agent '
            '(VoiceForge never runs it):  powershell -ExecutionPolicy Bypass -File "%s"' % inst)
        return 0
    if args.xcmd == 'snippet':
        print(FX.agent_snippet(args.mode if not cfg.mode(args.mode) else cfg.mode(args.mode), args.language,
                               character=args.character))
        return 0
    raise CLIError('unknown fantasiax action %r' % args.xcmd)


# --------------------------------------------------------------------------------------------- timeline
def _timeline_voice(spec: str):
    """A voice for the speech editor: sam / mary / mike / a .vce / a project folder."""
    if os.path.exists(spec):
        return load_ms_voice(spec)
    key = STOCK_ALIASES.get(spec.lower(), spec.lower())
    if key in STOCK_MS:
        return key
    raise CLIError('voice not found: %s (give sam, mary, mike, a .vce file or a project folder)' % spec)


def _word_index(tl, spec: str) -> int:
    """A word of a timeline by number (0-based) or by text (the first match, or 'word#2' for the second)."""
    spans = tl.word_spans()
    s = str(spec).strip()
    if re.fullmatch(r'\d+', s):
        i = int(s)
        if not 0 <= i < len(spans):
            raise CLIError('word number %d is outside 0..%d' % (i, len(spans) - 1))
        return i
    want, _, nth = s.partition('#')
    nth_i = int(nth) if nth.isdigit() else 1
    hits = [w['index'] for w in spans if str(w.get('text', '')).strip(' ,.!?;:"\'').lower() == want.lower()]
    if len(hits) < nth_i:
        raise CLIError('no word %r in the line (%s)' % (spec, ' '.join(str(w.get('text')) for w in spans)))
    return hits[nth_i - 1]


def _pairs(items: Optional[Sequence[str]], what: str) -> List[Tuple[str, float]]:
    out = []
    for it in items or []:
        k, eq, v = str(it).rpartition('=')
        if not eq:
            raise CLIError('%s needs WORD=VALUE (got %r)' % (what, it))
        try:
            out.append((k, float(v)))
        except ValueError:
            raise CLIError('%s: %r is not a number' % (what, v)) from None
    return out


def smoothloop_default() -> int:
    from .ms.smoothloop import SMOOTHNESS_DEFAULT
    return int(SMOOTHNESS_DEFAULT)


def _timeline_outputs(args, tl, out: Out) -> dict:
    res: Dict[str, Any] = {}
    sm = getattr(args, 'smoothness', None)
    if sm is not None:
        if not (math.isfinite(sm) and 0 <= sm <= 100):
            raise CLIError('--smoothness must be 0 to 100')
        tl.smoothness = float(sm)
    if getattr(args, 'output', None):
        tl.save(args.output)
        res['timeline'] = os.path.abspath(args.output)
        out('saved the timeline: %s' % res['timeline'])
    wav = getattr(args, 'wav', None)
    lwv_out = getattr(args, 'lwv', None)
    if wav or lwv_out:
        pcm, sr = tl.render()
        if wav:
            res['wav'] = write_wav_file(wav, pcm, sr)
            out('rendered %s (%.2f s)' % (res['wav'], len(pcm) / float(sr)))
        if lwv_out:
            from .agent import lwv
            ev = tl.to_events()
            lwv.write_lwv(lwv_out, pcm, sr, ev.get('text') or getattr(tl, 'text', None), ev)
            res['lwv'] = os.path.abspath(lwv_out)
            out('wrote %s (MS Agent lip-sync audio: Speak "", "%s")' % (res['lwv'], os.path.basename(lwv_out)))
        if getattr(args, 'play', False) and wav:
            play_wav(res['wav'])
    if getattr(args, 'tags', False):
        res['tagged_text'] = tl.to_tagged_text()
        out(res['tagged_text'])
    return res


def cmd_timeline(args) -> int:
    from .perform import timeline as T
    out = Out(args)
    act = args.tcmd
    if act == 'make':
        tl = T.Timeline.from_text(_timeline_voice(args.voice), _read_text(args), engine=args.engine)
        out('%d words, %.2f s (%s timing)' % (len(tl.word_spans()), tl.duration, getattr(tl, 'source', 'engine')))
    elif act == 'transfer':
        import numpy as np
        from .perform import transfer
        from .wavio import read_wav
        pcm, sr = read_wav(args.recording, dtype=np.int16)
        tl = transfer.from_recording(_timeline_voice(args.voice), pcm, int(sr), _read_text(args), pitch=args.pitch,
                                     timing=not args.no_timing, volume=args.volume)
        for n in (getattr(tl, 'meta', {}) or {}).get('transfer', {}).get('notes', []) or []:
            out('note: %s' % n)
        out('timing and intonation of %s applied: %.2f s' % (os.path.basename(args.recording), tl.duration))
    else:
        voice = _timeline_voice(args.voice) if getattr(args, 'voice', None) else None
        tl = T.Timeline.load(args.timeline, voice=voice)
        if act == 'edit':
            for w, f in _pairs(args.word_pitch, '--word-pitch'):
                tl.set_word_pitch(_word_index(tl, w), factor=f)
            for w, hz in _pairs(args.word_hz, '--word-hz'):
                tl.set_word_pitch(_word_index(tl, w), hz=hz)
            for w, f in _pairs(args.stretch, '--stretch'):
                tl.stretch(f, word=_word_index(tl, w))
            for w, s in _pairs(args.pause_before, '--pause-before'):
                tl.insert_pause(s, before_word=_word_index(tl, w))
            for w, s in _pairs(args.pause_after, '--pause-after'):
                tl.insert_pause(s, after_word=_word_index(tl, w))
            for item in args.emphasis or []:
                w, eq, a = str(item).rpartition('=')
                if not eq:
                    w, a = item, '1'
                tl.set_emphasis(_word_index(tl, w), amount=float(a))
            for w, f in _pairs(args.volume, '--volume'):
                tl.set_volume(f, word=_word_index(tl, w))
            if not args.output:
                args.output = args.timeline
        elif act == 'words':
            rows = tl.word_spans()
            if out.json:
                out.data(rows)
                return 0
            for w in rows:
                out('%3d  %-16s %6.3f-%6.3f s  F0 %s Hz' % (w['index'], w.get('text', ''), w['start_s'], w['end_s'],
                                                            _fmt(w.get('f0_mean'))))
            return 0
    res = _timeline_outputs(args, tl, out)
    if out.json:
        out.data(res)
    return 0


# --------------------------------------------------------------------------------------------- morph
def cmd_morph(args) -> int:
    from .ms import morph as M
    out = Out(args)
    a, b = load_ms_voice(args.a), load_ms_voice(args.b)
    probs = M.compatibility_problems(a, b)
    if probs:
        raise CLIError('%s and %s cannot be morphed: %s' % (a.name, b.name, '; '.join(probs[:3])))
    if not 0.0 <= args.t <= 1.0 and not limits.extreme():
        raise CLIError('--t must be between 0 and 1 (0 = %s, 1 = %s); --extreme allows more' % (a.name, b.name))
    name = args.name or M.morph_name(a, b, args.t)
    out('morphing %s and %s at t = %g (about a minute) ...' % (a.name, b.name, args.t))
    v, rep = M.morph(a, b, args.t, name=name, extreme=limits.extreme(), return_report=True,
                     keep_variants=args.keep_variants)
    dest = args.output if args.output.lower().endswith('.vce') else args.output + '.vce'
    files = v.save(dest)
    rd = rep.to_dict() if hasattr(rep, 'to_dict') else dict(rep or {})
    if args.preview is not None:
        from .ms.pipeline import synthesize
        r = synthesize(v, args.preview or DEFAULT_TEXT, engine='auto')
        files.append(write_wav_file(os.path.splitext(dest)[0] + '_preview.wav', r.pcm, r.rate))
    if out.json:
        out.data({'files': files, 'name': v.name, 'guid': v.guid, 'report': rd})
        return 0
    out('new voice %s %s -> %s' % (v.name, v.guid, ', '.join(files)))
    for k in ('lsf_rms_hz', 'exc_snr_db', 'base_pitch_hz', 'seconds'):
        if rd.get(k) is not None:
            out('  %s = %s' % (k, _fmt(rd[k])))
    return 0


# --------------------------------------------------------------------------------------------- adapt script
def cmd_adapt_script(args) -> int:
    from .ms import adapt_script
    out = Out(args)
    base = load_ms_voice(args.base)
    out('choosing %d sentences for %s (the first run per voice renders a corpus with the engine) ...'
        % (args.n, base.name))
    script = adapt_script.make_script(base, n=args.n, max_words=args.max_words, min_words=args.min_words)
    if args.output:
        adapt_script.save_script(script, args.output)
        out('saved %s' % os.path.abspath(args.output))
    if args.text:
        os.makedirs(os.path.dirname(os.path.abspath(args.text)), exist_ok=True)
        with open(args.text, 'w', encoding='utf-8') as f:
            f.write('\n'.join(script.texts()) + '\n')
        out('wrote the sentences to %s' % os.path.abspath(args.text))
    if out.json:
        out.data(script.to_dict())
        return 0
    out(script.text())
    cov = script.coverage or {}
    if isinstance(cov.get('heldout_other_token'), (int, float)):
        out('\nthese sentences contain about %.0f %% of the sound units in typical text (an estimate)'
            % (100 * cov['heldout_other_token']))
    out('record each sentence as NN.wav with the sentence in NN.txt, then: voiceforge adapt %s --recordings DIR '
        '--replace-units -o mine.vce' % args.base)
    return 0


# =============================================================================================
# parser
# =============================================================================================
def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    g = p.add_argument_group('output')
    g.add_argument('-v', '--verbose', action='store_true', default=argparse.SUPPRESS,
                   help='show log messages (and the traceback of a failure)')
    g.add_argument('-q', '--quiet', action='store_true', default=argparse.SUPPRESS, help='print only errors')
    g.add_argument('--extreme', action='store_true', default=argparse.SUPPRESS,
                   help='extreme values mode for this command: values past the normal limits, up to the hard '
                        'limits of the engines ("voiceforge limits" lists them)')
    return p


class _Fmt(argparse.RawDescriptionHelpFormatter):
    def __init__(self, prog):
        super().__init__(prog, max_help_position=30, width=100)


class _Parser(argparse.ArgumentParser):
    """The top-level parser: reads the older ``--confirm-crash 2`` as the option given twice
    (:func:`expand_confirm_crash`) before parsing."""

    def parse_known_args(self, args=None, namespace=None):  # type: ignore[override]
        args = sys.argv[1:] if args is None else args
        return super().parse_known_args(expand_confirm_crash(args), namespace)


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    p = _Parser(
        prog='voiceforge', formatter_class=_Fmt,
        description='VoiceForge %s: decompile the MS Agent Beginner Pack voices and create your own.\n\n'
                    'Microsoft voices: sam, mary, mike, a .vce file or a project folder (*.vfvoice).\n'
                    'L&H TTS3000 voices: lh:eng:male, lh:ged:female, ... or a voice .dll.' % __version__,
        epilog='Examples:\n'
               '  voiceforge speak mary "Hello there" -o hello.wav\n'
               '  voiceforge design --preset child -o kiddo.vce --preview\n'
               '  voiceforge decompile sam -o projects --wavs first:20\n'
               '  voiceforge install kiddo.vce -o install_kiddo.ps1\n'
               '  voiceforge lh design lh:eng:male --formant 1.15 -o Engvm160_young.dll --preview\n'
               '  voiceforge studio\n'
               'Run "voiceforge COMMAND --help" for the options of a command.', parents=[common])
    p.add_argument('--version', action='version', version='voiceforge %s' % __version__)
    sub = p.add_subparsers(dest='command', metavar='COMMAND', parser_class=argparse.ArgumentParser)

    def cmd(name, func, help_, description=None, **kw):
        sp = sub.add_parser(name, help=help_, description=description or help_, parents=[common], formatter_class=_Fmt, **kw)
        sp.set_defaults(func=func)
        return sp

    s = cmd('unpack', cmd_unpack, 'unpack the pack installers (pure Python, no tools needed)')
    s.add_argument('pack', nargs='?', help='pack folder (default: the one VoiceForge sits in) or one installer .exe')
    s.add_argument('-o', '--output', metavar='DIR', help='destination (default <pack>/Decompiled/extracted)')
    s.add_argument('--list', action='store_true', help='only list the installers and their files')
    s.add_argument('--force', action='store_true', help='unpack again even if the destination is not empty')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('list', cmd_list, 'list stock, project, L&H and installed voices')
    s.add_argument('--projects', action='append', metavar='DIR', help='also look for *.vfvoice projects here (repeatable)')
    s.add_argument('--no-installed', action='store_true', help='skip the installed SAPI 4 voices (faster)')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('info', cmd_info, 'show what is inside a voice')
    s.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT | lh:eng:male | FILE.dll')
    s.add_argument('--units', action='store_true', help='also count the units per phone')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('decompile', cmd_decompile, 'MS voice -> editable project folder; L&H DLL -> JSON + NPZ (+ WAV)')
    s.add_argument('voice', help='sam | mary | mike | FILE.vce | lh:eng:male | FILE.dll')
    s.add_argument('-o', '--output', required=True, metavar='DIR',
                   help='destination folder (MS: DIR/<Name>.vfvoice unless DIR ends in .vfvoice)')
    s.add_argument('--wavs', nargs='?', const='first:40', default=None, metavar='SPEC',
                   help='write WAV previews: first:N units (default first:40), all, or phone queries such as AA1,S; '
                        'MS voices also get a sample sentence per mode')
    s.add_argument('--sample-text', metavar='TEXT', help='sentence for the MS sample previews')
    s.add_argument('--engine', default='auto', choices=('auto', 'engine', 'hybrid', 'python'),
                   help='speaking path for the MS sample previews (default auto)')
    s.add_argument('--no-npz', action='store_true', help='L&H: skip the frames .npz')
    s.add_argument('--force', action='store_true', help='overwrite an existing project folder')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('compile', cmd_compile, 'project folder -> .vce (+ .cfg when it has variants)')
    s.add_argument('project', help='project folder (*.vfvoice)')
    s.add_argument('-o', '--output', metavar='OUT.vce', help='output file (default ./<Name>.vce)')
    s.add_argument('--no-cfg', action='store_true', help='do not write the .cfg (variants)')
    s.add_argument('--no-check', action='store_true', help='write even if validation finds errors (the engine may crash)')
    s.add_argument('--new-guid', action='store_true',
                   help='give the compiled voice and its variants fresh mode GUIDs (needed to install a project '
                        'decompiled from a stock voice; the project folder is not changed)')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('speak', cmd_speak, 'speak text with a voice -> WAV')
    s.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT | lh:eng:male | FILE.dll')
    s.add_argument('text', nargs='?', help='text to speak ("-" = read stdin)')
    s.add_argument('-o', '--output', metavar='OUT.wav', help='output WAV (default speech.wav)')
    s.add_argument('--text-file', metavar='FILE', help='read the text from a file')
    s.add_argument('--engine', default='auto', choices=('auto', 'engine', 'hybrid', 'python'),
                   help='MS: engine = original msttssyn.dll (exact), hybrid = engine front end + python back end, '
                        'python = offline; auto picks the best available. L&H: python = approximate preview')
    s.add_argument('--rate', type=float, default=1.0, metavar='X', help='speaking rate factor (2 = twice as fast)')
    s.add_argument('--pitch', type=float, default=1.0, metavar='X', help='pitch factor')
    s.add_argument('--volume', type=float, default=1.0, metavar='X', help='volume factor (engine paths cap it at 1)')
    s.add_argument('--variant', metavar='NAME', help='CFG variant by name, GUID or number (e.g. "Mary in Hall")')
    s.add_argument('--phones', action='store_true',
                   help='TEXT is phones: MS "HH AH0 L OW1 # W ER1 L D ." / L&H voice alphabet "#h@\'loU#"')
    s.add_argument('--speaker', type=int, default=1, metavar='N', help='L&H: speaker preset 1..9')
    s.add_argument('--rate-step', type=int, default=5, metavar='N', help='L&H phones: tune rate step 1..9 (5 default)')
    s.add_argument('--pitch-step', type=int, default=5, metavar='N', help='L&H phones: tune pitch step 1..9 (5 default)')
    s.add_argument('--effect', metavar='E', help='L&H phones: ' + ', '.join(LH_EFFECTS))
    s.add_argument('--play', action='store_true', help='play the result (Windows)')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('design', cmd_design, 'design a new MS voice from a base voice (presets and parameters)',
            description='Design a new Microsoft voice. Start from --preset and/or --design FILE.json and override\n'
                        'any parameter. The result is a new .vce (+ .cfg) with a fresh GUID that the original\n'
                        'engine (and so MS Agent) loads. Parameters and their measured effects: docs/VOICE_DESIGN.md.')
    s.add_argument('base', nargs='?', help="base voice (default: the preset's base voice)")
    s.add_argument('-o', '--output', metavar='NEW.vce', help='output .vce (or a *.vfvoice project folder)')
    s.add_argument('--preset', metavar='P', help='start from a preset ("voiceforge presets" lists them)')
    s.add_argument('--design', metavar='FILE.json', help='start from a design file (VoiceDesign fields)')
    s.add_argument('--project', metavar='DIR', help='also save an editable project folder')
    s.add_argument('--save-design', metavar='FILE.json', help='write the final design as JSON')
    s.add_argument('--report', metavar='FILE.json', help='write the apply report as JSON')
    s.add_argument('--dry-run', action='store_true', help='validate and show the design only')
    s.add_argument('--preview', nargs='?', const='', default=None, metavar='TEXT',
                   help='also render a preview WAV next to the output')
    s.add_argument('--engine', default='auto', choices=('auto', 'engine', 'hybrid', 'python'), help='preview path')
    s.add_argument('--json', action='store_true', help='print JSON')
    add_design_options(s)

    s = cmd('presets', cmd_presets, 'list the design presets with descriptions')
    s.add_argument('name', nargs='?', help='show one preset in full')
    s.add_argument('--json', action='store_true', help='print JSON (usable as --design FILE)')

    s = cmd('replace-unit', cmd_replace_unit, 'replace one acoustic unit with your own recording')
    s.add_argument('voice', help='base voice')
    s.add_argument('unit', help='unit number or label (e.g. 1234 or IY1[3]; see "voiceforge units")')
    s.add_argument('wav', help='recording of that sound (any rate; mono or stereo)')
    s.add_argument('-o', '--output', required=True, metavar='OUT.vce', help='output voice')
    s.add_argument('--name', help='name of the new voice (stock voices get "<Name> Custom")')
    s.add_argument('--keep-senone', action='store_true', help="keep the unit's duration/energy statistics")
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('adapt', cmd_adapt, 'make a voice sound like you from a few recordings (needs the engine)',
            description='Adapt a voice to recordings of a speaker: put WAV files with same-name .txt transcripts\n'
                        '(hello.wav + hello.txt) in a folder. Pitch, vocal-tract length, tilt, tempo, level and\n'
                        'per-phone-class spectra are estimated against the base voice speaking the same text.')
    s.add_argument('base', help='base voice')
    s.add_argument('--recordings', required=True, metavar='DIR', help='folder of WAV + .txt pairs')
    s.add_argument('-o', '--output', required=True, metavar='OUT.vce', help='output voice')
    s.add_argument('--strength', type=float, default=1.0, metavar='S', help='0..1 how far to move (default 1)')
    s.add_argument('--replace-units', action='store_true', help='also replace the units you spoke with your audio (slow)')
    s.add_argument('--blend', type=float, default=1.0, metavar='B',
                   help='recorded units: 0 = converted stock unit, 1 = your unit (default 1)')
    s.add_argument('--quality-threshold', type=float, default=ADAPT_QUALITY_THRESHOLD, metavar='Q',
                   help='recorded units scoring below Q (0..1) fall back to the stock unit (default %g)'
                        % ADAPT_QUALITY_THRESHOLD)
    s.add_argument('--no-check-transcripts', action='store_true',
                   help='use every take, even one that does not seem to say its transcript')
    s.add_argument('--no-noise-gate', action='store_true', help='do not reduce steady background noise first')
    s.add_argument('--no-smooth-joins', action='store_true', help='do not match level/tilt at the unit joins')
    s.add_argument('--workers', type=int, default=0, metavar='N', help='encoder processes (0 = automatic, 1 = none)')
    s.add_argument('--name', help='name of the new voice (default "<Base> Adapted")')
    s.add_argument('--report', metavar='FILE.json', help='write the adaptation report')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('validate', cmd_validate, 'check a voice (or design file) against the engine constraints')
    s.add_argument('file', help='FILE.vce | PROJECT | sam | lh:eng:male | FILE.dll | design.json')
    s.add_argument('--errors-only', action='store_true', help='hide warnings')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('variants', cmd_variants, 'list / add / remove CFG variants (effects modes) of an MS voice')
    vs = s.add_subparsers(dest='vcmd', metavar='ACTION')
    vs.required = True
    t = vs.add_parser('list', help='list the variants', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = vs.add_parser('add', help='add a variant', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('--name', required=True, help='variant (mode) name; "{name}" = the voice name')
    t.add_argument('--effect', action='append', metavar='E', help='effect (repeatable or comma-separated; see "variants effects")')
    t.add_argument('--chr-tag', default='', metavar='TAG', help='\\Chr="TAG"\\ selects it inside text')
    t.add_argument('--hidden', action='store_true', help='no mode GUID: reachable only through --chr-tag')
    t.add_argument('--pitch-scale', type=float, metavar='X', help='variant pitch = voice pitch x X')
    t.add_argument('--base-pitch', type=float, metavar='HZ', help='variant base pitch in Hz')
    t.add_argument('--speed-wpm', type=int, metavar='N',
                   help='reference speed of the variant in words/minute: changes how absolute speed requests '
                        '(\\Spd, an MS Agent character\'s speed) are read (higher = those requests sound slower), '
                        'not the default tempo; for a faster or slower voice use "design --speed"')
    t.add_argument('--embedded', action='store_true',
                   help='store it inside the .vce instead of the .cfg (FMT_V2 voices only: Mary, Mike and their designs)')
    t.add_argument('--voice-name', metavar='NAME', help='rename the voice (when cloning a stock voice)')
    t.add_argument('-o', '--output', metavar='OUT.vce', help='output (default: update a project folder in place)')
    t = vs.add_parser('remove', help='remove a variant', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('variant', help='variant number, name or GUID')
    t.add_argument('--voice-name', metavar='NAME', help='rename the voice (when cloning a stock voice)')
    t.add_argument('-o', '--output', metavar='OUT.vce', help='output (default: update a project folder in place)')
    t = vs.add_parser('effects', help='list the available effects', parents=[common], formatter_class=_Fmt)
    t.add_argument('--json', action='store_true', help='print JSON')
    t.set_defaults(voice=None)

    s = cmd('units', cmd_units, 'browse the acoustic units of an MS voice and export them as WAV')
    us = s.add_subparsers(dest='ucmd', metavar='ACTION')
    us.required = True
    t = us.add_parser('list', help='list units (optionally of one phone)', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('--phone', metavar='P', help='only this phone (AA1, AA = AA0+AA1, S, ...)')
    t.add_argument('--limit', type=int, default=200, metavar='N', help='show at most N rows (0 = all; default 200)')
    t.add_argument('--offset', type=int, default=0, metavar='N', help='skip N rows')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = us.add_parser('search', help='search units by phone label (AA1, IY1[3], S*, #1234)', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('query', help='AA1, AA (= AA0 + AA1), IY1[3], S*, #1234')
    t.add_argument('--limit', type=int, default=200, metavar='N', help='show at most N rows (0 = all)')
    t.add_argument('--offset', type=int, default=0, metavar='N', help='skip N rows')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = us.add_parser('info', help='frames, pitch and statistics of one unit', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('unit', help='unit number or label, e.g. 1503 or AA1[3]')
    t.add_argument('--json', action='store_true', help='print JSON (with the per-frame track)')
    t = us.add_parser('export', help='render one unit to a WAV', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('unit', help='unit number or label, e.g. 1503 or AA1[3]')
    t.add_argument('-o', '--output', metavar='OUT.wav', help='output (default NNNN_<label>.wav)')
    t.add_argument('--engine-defaults', action='store_true',
                   help="render at the Senone mean duration and the voice's base pitch instead of the stored prosody")
    t.add_argument('--variant', metavar='NAME', help='apply a variant\'s effects')
    t.add_argument('--track', metavar='FILE.json', help='also write the per-frame parameter track')
    t = us.add_parser('text', help='which units a text uses (to pick units for replace-unit)', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('text', help='a sentence')
    t.add_argument('--engine', default='auto', choices=('auto', 'engine', 'hybrid', 'python'),
                   help='auto/engine/hybrid = exact engine segments when available, python = offline front end')
    t.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('install', cmd_install, 'write an elevated install script for a voice you made (--apply runs it)',
            description='Plan installing a Microsoft voice next to the registered msttssyn.dll so SAPI 4 programs\n'
                        '(MS Agent) list it. By default only the PowerShell install + uninstall scripts are written;\n'
                        'run them as administrator. --apply installs directly (needs an elevated prompt).')
    s.add_argument('voice', help='FILE.vce (its .cfg is found automatically) or a project folder')
    s.add_argument('--cfg', metavar='FILE.cfg', help='variants file to install with it')
    s.add_argument('--no-cfg', action='store_true', help='install without variants')
    s.add_argument('--target-dir', metavar='DIR', help='engine folder (default: the registered msttssyn.dll folder)')
    s.add_argument('--replace', action='store_true', help='allow replacing a custom voice file of the same name')
    s.add_argument('-o', '--output', metavar='SCRIPT.ps1', help='install script (default ./install_<name>.ps1)')
    s.add_argument('--uninstall-script', metavar='SCRIPT.ps1', help='uninstall script (default next to the install script)')
    s.add_argument('--apply', action='store_true', help='install now (administrator only) instead of only writing scripts')
    add_confirm_crash_option(s)
    s.add_argument('--json', action='store_true', help='print the plan as JSON')

    s = cmd('uninstall', cmd_uninstall, 'write an elevated uninstall script for an installed custom voice')
    s.add_argument('voice', help='voice name, mode GUID, installed file name or install id')
    s.add_argument('--target-dir', metavar='DIR', help='engine folder (default: the registered msttssyn.dll folder)')
    s.add_argument('-o', '--output', metavar='SCRIPT.ps1', help='script (default ./uninstall_<voice>.ps1)')
    s.add_argument('--apply', action='store_true', help='uninstall now (administrator only)')
    s.add_argument('--json', action='store_true', help='print the plan as JSON')

    s = cmd('snippet', cmd_snippet, 'print MS Agent code that speaks with a voice (Character.TTSModeID)')
    s.add_argument('voice', help='voice (file, project, stock name) or a mode GUID')
    s.add_argument('--variant', metavar='NAME', help='use a variant mode')
    s.add_argument('--language', default='vbscript', choices=('vbscript', 'jscript'))

    s = cmd('engines', cmd_engines, 'show which original engines and tools are available')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('lh', cmd_lh, 'L&H TTS3000 voice fonts: info, decompile, design, build, speak, install',
            description='L&H TTS3000 voice-font DLLs (9 languages). Voices: lh:<code>:<male|female>, e.g. lh:eng:male,\n'
                        'or a .dll path. Codes: dun eng frf ged iti jpj kok rur spe.')
    ls = s.add_subparsers(dest='lcmd', metavar='ACTION')
    ls.required = True
    t = ls.add_parser('list', help='list the L&H voices of the pack', parents=[common], formatter_class=_Fmt)
    t.add_argument('--json', action='store_true', help='print JSON')
    t = ls.add_parser('info', help='identity, codec, speaker presets, voice quality', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='lh:eng:male (or eng:male) or a voice .dll')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = ls.add_parser('decompile', help='export tables + frames (JSON/NPZ) and WAV previews', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='lh:eng:male (or eng:male) or a voice .dll')
    t.add_argument('-o', '--output', required=True, metavar='DIR')
    t.add_argument('--wavs', nargs='?', const='first:40', default=None, metavar='SPEC', help='first:N (default 40) or all')
    t.add_argument('--no-npz', action='store_true', help='skip the frames .npz')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = ls.add_parser('design', help='formant shift, speaker presets, voice quality, pitch -> patched DLL', parents=[common],
                      formatter_class=_Fmt)
    t.add_argument('voice', help='lh:eng:male (or eng:male) or a voice .dll')
    t.add_argument('-o', '--output', required=True, metavar='OUT.dll', help='patched voice DLL (never the original)')
    t.add_argument('--design', metavar='FILE.json', help='L&H design file (keys: %s)' % ', '.join(LH_DESIGN_KEYS))
    t.add_argument('--formant', type=float, metavar='X', help='formant shift (>1 smaller/younger; 0.5..2)')
    t.add_argument('--formant-method', choices=('auto', 'lsf', 'spectral'), help='formant shift method (default auto)')
    t.add_argument('--pitch-semitones', type=float, metavar='S',
                   help='shift every speaker preset by S semitones (-%g..%g)' % (LH_PITCH_SEMITONES_LIMIT, LH_PITCH_SEMITONES_LIMIT))
    t.add_argument('--pitch-table', type=float, metavar='X', help='multiply every F0 by X (shared pitch table)')
    t.add_argument('--speaker', type=int, metavar='N', help='speaker preset 1..9 that --speaker-rate/--speaker-pitch/--vq edit (default 1)')
    t.add_argument('--speaker-rate', type=int, metavar='R', help='preset rate offset (-8..3; lower = slower)')
    t.add_argument('--speaker-pitch', type=int, metavar='P', help='preset pitch offset (48 = one octave; -88..64)')
    t.add_argument('--vq', action='append', metavar='FIELD=X', help='voice quality (English): tilt, p4_scale, shimmer, '
                                                                    'oq_jitter, oq_long_period, oq_short_period, return_decay')
    t.add_argument('--breathiness', type=float, metavar='A', help='aspiration change (-1..1)')
    t.add_argument('--gain', type=float, metavar='DB',
                   help='excitation gain in dB (%g..%+g; use --volume-table for bigger level changes)' % LH_GAIN_DB_RANGE)
    t.add_argument('--volume-table', type=float, metavar='X', help='multiply the volume table')
    t.add_argument('--save-design', metavar='FILE.json', help='write the design as JSON')
    t.add_argument('--preview', nargs='?', const='', default=None, metavar='PHONES',
                   help='render a preview with the patched and the original DLL (vfharness)')
    t.add_argument('--no-verify', action='store_true', help='skip re-reading the written DLL')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = ls.add_parser('build', help='build a patched DLL from an edited decompile folder', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='the original voice')
    t.add_argument('export_dir', help='folder written by "lh decompile" (edited)')
    t.add_argument('-o', '--output', required=True, metavar='OUT.dll')
    t.add_argument('--no-verify', action='store_true', help='skip re-reading the written DLL')
    for nm, hl in (('speak', 'speak text (pack runtime via tools/lhtext, else SAPI 4) or phones (vfharness) '
                             'with a voice DLL'),
                   ('preview', 'same as speak')):
        t = ls.add_parser(nm, help=hl, parents=[common], formatter_class=_Fmt)
        t.add_argument('voice', help='lh:eng:male or a (patched) .dll')
        t.add_argument('text', nargs='?', help='text, or phones with --phones (default: a demo phone string)')
        t.add_argument('-o', '--output', metavar='OUT.wav', help='output WAV (default speech.wav)')
        t.add_argument('--text-file', metavar='FILE', help='read the text from a file')
        t.add_argument('--phones', action='store_true', help="TEXT is a voice-alphabet phone string, e.g. \"#h@'loU#\"")
        t.add_argument('--engine', default='auto', choices=('auto', 'python'), help='python = approximate offline preview')
        t.add_argument('--speaker', type=int, default=1, metavar='N', help='speaker preset 1..9')
        t.add_argument('--rate-step', type=int, default=5, metavar='N', help='tune rate step 1..9')
        t.add_argument('--pitch-step', type=int, default=5, metavar='N', help='tune pitch step 1..9')
        t.add_argument('--effect', metavar='E', help=', '.join(LH_EFFECTS))
        t.add_argument('--play', action='store_true', help='play the result (Windows)')
    t = ls.add_parser('install', help='write an elevated script that replaces an installed L&H voice DLL', parents=[common],
                      formatter_class=_Fmt)
    t.add_argument('dll', help='patched voice DLL')
    t.add_argument('--voice', metavar='V', help='installed voice to replace: eng/male, a CLSID or the mode name '
                                                '(default: from the file name)')
    t.add_argument('-o', '--output', metavar='SCRIPT.ps1')
    t.add_argument('--uninstall-script', metavar='SCRIPT.ps1')
    t.add_argument('--apply', action='store_true', help='replace now (administrator only)')
    t.add_argument('--force', action='store_true',
                   help='install even if the DLL is a voice of another language or gender than the one it replaces')
    add_confirm_crash_option(t)
    t.add_argument('--json', action='store_true', help='print the plan as JSON')
    t = ls.add_parser('restore', help='write an elevated script that restores the original L&H voice DLL', parents=[common],
                      formatter_class=_Fmt)
    t.add_argument('voice', help='eng/male, a CLSID or the mode name')
    t.add_argument('-o', '--output', metavar='SCRIPT.ps1')
    t.add_argument('--apply', action='store_true', help='restore now (administrator only)')
    t.add_argument('--json', action='store_true', help='print the plan as JSON')

    # ---- round 3
    s = cmd('adapt-script', cmd_adapt_script, 'choose the sentences to record for "adapt" (guided prompts)',
            description='Pick the sentences to record for a base voice: the ones that cover the sound units MS Agent\n'
                        'text uses most (the first run per voice renders a corpus with the engine, then it is cached).')
    s.add_argument('base', help='base voice (sam | mary | mike | FILE.vce | PROJECT)')
    s.add_argument('-n', type=int, default=20, metavar='N', help='how many sentences (default 20; 5..120)')
    s.add_argument('--max-words', type=int, default=14, metavar='W', help='longest sentence in words (default 14)')
    s.add_argument('--min-words', type=int, default=5, metavar='W', help='shortest sentence in words (default 5)')
    s.add_argument('-o', '--output', metavar='SCRIPT.json', help='save the script (units per sentence) as JSON')
    s.add_argument('--text', metavar='FILE.txt', help='write the sentences, one per line')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('limits', cmd_limits, 'list the normal, recommended and extreme ranges of every parameter',
            description='Extreme values mode (--extreme here, View > Extreme values in the desktop program) widens\n'
                        'every slider to the engines\' hard limits. Values known to crash an engine work for previews\n'
                        'and WAV export; installing them needs --confirm-crash given twice.')
    s.add_argument('engine', nargs='?', help='only this engine: ms, truvoice, tts3000 or character')
    s.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('fx', cmd_fx, 'effects for any voice: list, presets, apply to a WAV, say with an effect',
            description='Effects (the same ones Fantasia X plays live in MS Agent): pitch shift, vibrato, autotune,\n'
                        'monotone, chorus, bit-crush, ring modulation, shout, laughing, crying, rasp, whisper, echo,\n'
                        'reverb, telephone, radio, underwater, singing... and presets such as "Laughing" or "Sheep".\n'
                        'A chain is --preset NAME, --chain FILE.json and/or --effect NAME:KEY=VALUE,... (repeatable).')
    fs = s.add_subparsers(dest='fxcmd', metavar='ACTION')
    fs.required = True
    t = fs.add_parser('list', help='list the effects and their parameters', parents=[common], formatter_class=_Fmt)
    t.add_argument('--json', action='store_true', help='print JSON')
    t = fs.add_parser('presets', help='list the effect presets', parents=[common], formatter_class=_Fmt)
    t.add_argument('name', nargs='?', help='show one preset in full')
    t.add_argument('--json', action='store_true', help='print JSON')
    for nm, hl in (('apply', 'apply effects to a WAV file'), ('say', 'speak text with the original engine, then '
                                                                       'apply effects (word events steer them)')):
        t = fs.add_parser(nm, help=hl, parents=[common], formatter_class=_Fmt)
        if nm == 'apply':
            t.add_argument('input', help='WAV file')
        else:
            t.add_argument('voice', help='sam | mary | mike | truvoice')
            t.add_argument('text', nargs='?', help='text to speak ("-" = read stdin)')
            t.add_argument('--text-file', metavar='FILE', help='read the text from a file')
        t.add_argument('-o', '--output', required=True, metavar='OUT.wav', help='output WAV')
        t.add_argument('--preset', metavar='NAME', help='an effect preset ("voiceforge fx presets")')
        t.add_argument('--chain', metavar='FILE.json', help='an effect chain as JSON (a list of {"effect": ...})')
        t.add_argument('--effect', action='append', metavar='SPEC',
                       help='one effect: NAME or NAME:KEY=VALUE,... e.g. vibrato:depth=60,rate=5.5 (repeatable)')
        t.add_argument('--seed', type=int, default=1, metavar='N', help='variation of laugh/rasp/deranged patterns')
        t.add_argument('--native', action='store_true', help='use the C effect library Fantasia X runs (bit-for-bit '
                                                             'what MS Agent will hear)')
        t.add_argument('--play', action='store_true', help='play the result (Windows)')
        t.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('fantasiax', cmd_fantasiax, 'Fantasia X, the live-effects engine for MS Agent: modes, preview, scripts',
            description='Fantasia X is a SAPI 4 engine that runs Sam, Mary, Mike, TruVoice or TTS3000 underneath and\n'
                        'adds effects live, so MS Agent characters can use them. Its modes live in FantasiaX.json\n'
                        '(the desktop program edits it on the Effects & Fantasia X page). Previews need no install;\n'
                        'MS Agent needs the administrator script written by "install-script".')
    xs = s.add_subparsers(dest='xcmd', metavar='ACTION')
    xs.required = True
    t = xs.add_parser('modes', help='list the modes', parents=[common], formatter_class=_Fmt)
    t.add_argument('--config', metavar='FILE.json', help='FantasiaX.json (default: your working file, else the '
                                                         'starter set)')
    t.add_argument('--json', action='store_true', help='print JSON')
    for nm in ('preview', 'say'):
        t = xs.add_parser(nm, help='speak text with a mode through FantasiaX.dll into a WAV (nothing installed)'
                          if nm == 'preview' else 'same as preview', parents=[common], formatter_class=_Fmt)
        t.add_argument('mode', help='mode name or GUID ("voiceforge fantasiax modes")')
        t.add_argument('text', nargs='?', help='text to speak (SAPI 4 tags allowed)')
        t.add_argument('--text-file', metavar='FILE', help='read the text from a file')
        t.add_argument('-o', '--output', required=True, metavar='OUT.wav', help='output WAV')
        t.add_argument('--config', metavar='FILE.json', help='FantasiaX.json to use')
        t.add_argument('--play', action='store_true', help='play the result (Windows)')
    t = xs.add_parser('install-script', help='write the elevated install + uninstall scripts (never runs them)',
                      parents=[common], formatter_class=_Fmt)
    t.add_argument('--config', metavar='FILE.json', help='FantasiaX.json to install')
    t.add_argument('--out-dir', metavar='DIR', help='folder for the scripts (default <work>/fantasiax)')
    add_confirm_crash_option(t)
    t.add_argument('--target', metavar='DIR', help='install folder (default %%ProgramFiles(x86)%%\\VoiceForge\\FantasiaX)')
    t.add_argument('--json', action='store_true', help='print JSON')
    t = xs.add_parser('add-wavesynth', help='add a Wave Synth voice (a preset or a .wsv file), for MS Agent live',
                      parents=[common], formatter_class=_Fmt,
                      description='Adds a Wave Synth voice as a Fantasia X voice: its reader (Sam, Mary or Mike) reads,\n'
                                  'the Wave Synth speaks, live in MS Agent once Fantasia X is installed. The same as\n'
                                  'Live in MS Agent... on the Wave Synth page.')
    t.add_argument('voice', help='a Wave Synth preset ("voiceforge wavesynth presets") or a .wsv voice file')
    t.add_argument('--name', help='the voice name programs list (default "Wave Synth: <voice> (<reader>)")')
    t.add_argument('--config', metavar='FILE.json', help='FantasiaX.json to change (default: your working file)')
    t.add_argument('--json', action='store_true', help='print the new mode as JSON')
    t = xs.add_parser('starter', help='write the starter set of 20 modes as a FantasiaX.json', parents=[common],
                      formatter_class=_Fmt)
    t.add_argument('-o', '--output', metavar='FILE.json', help='file to write (default: next to FantasiaX.dll)')
    t = xs.add_parser('snippet', help='MS Agent code that speaks with a mode', parents=[common], formatter_class=_Fmt)
    t.add_argument('mode', help='mode name or GUID')
    t.add_argument('--config', metavar='FILE.json', help='FantasiaX.json to use')
    t.add_argument('--language', default='vbscript', choices=('vbscript', 'jscript'))
    t.add_argument('--character', default='Merlin', help='MS Agent character (default Merlin)')

    s = cmd('timeline', cmd_timeline, 'speech editor: make, edit, render a line word by word; "say it like I said it"',
            description='A timeline is one line of speech with exact words, phones, pitch and timing (MS voices).\n'
                        'make: from text; transfer: from your recording (your timing and intonation); edit: change\n'
                        'words; render: WAV and MS Agent lip-sync LWV; --tags prints the closest SAPI 4 tagged text.\n'
                        'WORD is a word of the line ("hello", "the#2" = the second "the") or its number (0 = first).')
    ts = s.add_subparsers(dest='tcmd', metavar='ACTION')
    ts.required = True

    def tl_out(t, need_out=False):
        t.add_argument('--smoothness', type=float, metavar='0-100',
                       help='how very long sounds loop (saved with the line; default %d for a new line): 0 = copies '
                            'of the recorded unit (the old loop), higher = one smooth walk over its steadiest part'
                            % smoothloop_default())
        t.add_argument('-o', '--output', required=need_out, metavar='LINE.json', help='save the timeline (JSON)')
        t.add_argument('--wav', metavar='OUT.wav', help='render it to a WAV')
        t.add_argument('--lwv', metavar='OUT.lwv', help='also write MS Agent lip-sync audio (LWV)')
        t.add_argument('--tags', action='store_true', help='print the closest SAPI 4 tagged text (\\Pit=..\\ ...)')
        t.add_argument('--play', action='store_true', help='play the WAV (Windows)')
        t.add_argument('--json', action='store_true', help='print JSON')
    t = ts.add_parser('make', help='a timeline from text', parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('text', nargs='?', help='the line ("-" = read stdin)')
    t.add_argument('--text-file', metavar='FILE', help='read the line from a file')
    t.add_argument('--engine', default='auto', choices=('auto', 'engine', 'python'),
                   help='timing from the original engine (exact) or the offline front end')
    tl_out(t)
    t = ts.add_parser('transfer', help='"say it like I said it": your timing and intonation from a recording',
                      parents=[common], formatter_class=_Fmt)
    t.add_argument('voice', help='sam | mary | mike | FILE.vce | PROJECT')
    t.add_argument('recording', help='your recording of the line (WAV)')
    t.add_argument('text', nargs='?', help='what you said')
    t.add_argument('--text-file', metavar='FILE', help='read the text from a file')
    t.add_argument('--pitch', default='relative', choices=('relative', 'absolute', 'none'),
                   help='relative = your melody in the voice\'s range (default), absolute = your exact pitch')
    t.add_argument('--no-timing', action='store_true', help='keep the engine\'s timing (pitch only)')
    t.add_argument('--volume', action='store_true', help='also copy your loudness')
    tl_out(t)
    t = ts.add_parser('edit', help='change words of a saved timeline', parents=[common], formatter_class=_Fmt)
    t.add_argument('timeline', help='LINE.json')
    t.add_argument('--voice', help='the voice, when the timeline was made from an unsaved voice')
    t.add_argument('--word-pitch', action='append', metavar='WORD=F', help='pitch factor of a word (1.2 = higher)')
    t.add_argument('--word-hz', action='append', metavar='WORD=HZ', help='pitch of a word in Hz')
    t.add_argument('--stretch', action='append', metavar='WORD=F', help='duration factor of a word (1.5 = slower)')
    t.add_argument('--pause-before', action='append', metavar='WORD=S', help='insert a pause of S seconds before')
    t.add_argument('--pause-after', action='append', metavar='WORD=S', help='insert a pause of S seconds after')
    t.add_argument('--emphasis', action='append', metavar='WORD[=A]', help='emphasise a word (amount A, default 1)')
    t.add_argument('--volume', action='append', metavar='WORD=F', help='loudness factor of a word')
    tl_out(t)
    t = ts.add_parser('render', help='render a saved timeline to WAV / LWV', parents=[common], formatter_class=_Fmt)
    t.add_argument('timeline', help='LINE.json')
    t.add_argument('--voice', help='the voice, when the timeline was made from an unsaved voice')
    tl_out(t)
    t = ts.add_parser('words', help='list the words of a timeline with their times', parents=[common],
                      formatter_class=_Fmt)
    t.add_argument('timeline', help='LINE.json')
    t.add_argument('--voice', help='the voice, when the timeline was made from an unsaved voice')
    t.add_argument('--json', action='store_true', help='print JSON')

    s = cmd('morph', cmd_morph, 'blend two MS voices that share their unit tree (Mary and Mike, and voices made from '
                                'them)')
    s.add_argument('a', help='first voice (t = 0)')
    s.add_argument('b', help='second voice (t = 1)')
    s.add_argument('--t', type=float, default=0.5, metavar='T', help='0 = A, 1 = B, 0.5 = half way (default)')
    s.add_argument('-o', '--output', required=True, metavar='OUT.vce', help='output voice')
    s.add_argument('--name', help='name of the new voice (default "A-B 50%%")')
    s.add_argument('--keep-variants', action='store_true', help="keep A's effect variants")
    s.add_argument('--preview', nargs='?', const='', default=None, metavar='TEXT', help='also render a preview WAV')
    s.add_argument('--json', action='store_true', help='print JSON')

    for name, (_mod, help_) in DELEGATED.items():
        s = sub.add_parser(name, help=help_, add_help=False, formatter_class=_Fmt,
                           description='%s (run "voiceforge %s --help" for its actions and options)' % (help_, name))
        s.add_argument('rest', nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
        s.set_defaults(func=cmd_delegated)

    s = cmd('studio', cmd_studio, 'start VoiceForge Studio, the local web app')
    s.add_argument('--port', type=int, default=0, help='port (default: a free one)')
    s.add_argument('--host', default='127.0.0.1', help='address to bind (default 127.0.0.1; keep it local)')
    s.add_argument('--no-browser', action='store_true', help='do not open a browser')
    s.add_argument('--work-dir', metavar='DIR', help='scratch folder (default %%LOCALAPPDATA%%\\VoiceForge)')

    s = cmd('gui', cmd_gui, 'open the VoiceForge desktop program (also: VoiceForge.exe)',
            description='Open the VoiceForge desktop program: Library, Designer, Units, Adapt, Morph, Variants &\n'
                        'Effects, Identity, Build & Install, Character Voices, Effects & Fantasia X, Wave Synth,\n'
                        'Sing, Speech editor, Dictionary and the Manual, with a tooltip on every control.')
    from .gui import add_arguments as _gui_arguments
    _gui_arguments(s)
    _register_optional_commands(sub)
    return p


def _setup_logging(verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else (logging.ERROR if quiet else logging.WARNING)
    root = logging.getLogger('voiceforge')
    root.setLevel(level)
    if not any(getattr(h, '_voiceforge_cli', False) for h in root.handlers):
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(logging.Formatter('%(levelname)s %(name)s: %(message)s' if verbose else '%(levelname)s: %(message)s'))
        h._voiceforge_cli = True  # type: ignore[attr-defined]
        root.addHandler(h)
    for h in root.handlers:
        if getattr(h, '_voiceforge_cli', False):
            h.setLevel(level)
            h.setStream(sys.stderr)              # follow redirections (tests, embedding)


def _error_text(e: BaseException) -> str:
    if isinstance(e, KeyError) and e.args:
        return str(e.args[0])
    if isinstance(e, OSError) and e.filename:
        return '%s: %s' % (e.strerror or e, e.filename)
    return str(e) or e.__class__.__name__


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')        # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    argv = list(argv) if argv is not None else sys.argv[1:]
    # commands whose command line lives in their package (voiceforge lexicon / agent / sing ...): hand over the
    # rest of the line as it is, so their own --help and options work
    lead = 0
    while lead < len(argv) and argv[lead] in ('-v', '--verbose', '-q', '--quiet', '--extreme'):
        lead += 1
    if lead < len(argv) and argv[lead] in DELEGATED:
        if '--extreme' in argv[:lead]:
            limits.set_extreme(True)
        _setup_logging('-v' in argv[:lead] or '--verbose' in argv[:lead], '-q' in argv[:lead] or
                       '--quiet' in argv[:lead])
        return run_delegated(argv[lead], argv[lead + 1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    for k in ('verbose', 'quiet', 'extreme'):
        if not hasattr(args, k):
            setattr(args, k, False)
    if args.extreme:
        limits.set_extreme(True)                     # this process only; the desktop program's setting is not changed
    _setup_logging(args.verbose, args.quiet)
    func = getattr(args, 'func', None)
    if func is None:
        parser.print_help()
        return 2
    try:
        return int(func(args) or 0)
    except KeyboardInterrupt:
        print('interrupted', file=sys.stderr)
        return 130
    except (VoiceForgeError, OSError, ValueError, KeyError, TypeError) as e:
        user_error = isinstance(e, (VoiceForgeError, OSError, ValueError, KeyError))
        if args.verbose or not user_error:
            traceback.print_exc()
        kind = {EngineError: 'engine error', ValidationError: 'invalid'}.get(type(e), 'error')
        if isinstance(e, InstallError):              # 'install error', 'uninstall error', 'lh restore error'
            cmd = getattr(args, 'command', None) or 'install'
            if cmd == 'lh':
                cmd = ('lh %s' % (getattr(args, 'lcmd', '') or '')).strip()
            kind = '%s error' % cmd
        print('%s: %s' % (kind if user_error else 'internal error', cli_wording(_error_text(e), args)),
              file=sys.stderr)
        probs = getattr(e, 'problems', None) or []
        for m in probs[1:8]:
            print('  %s' % cli_wording(m, args), file=sys.stderr)
        if len(probs) > 8:
            print('  ... %d more' % (len(probs) - 8), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
