"""What can sing in the plugin: the voice list and the voice keys the plugin saves.

Keys:

* ``ms:sam``, ``ms:mary``, ``ms:mike``: the stock Microsoft voices (when the engine is on this PC);
* a ``.vce`` path: your own Microsoft-engine voice;
* ``truvoice:<mode>`` (``truvoice:Adult Male #1``) and ``tts3000:<language/gender>`` (``tts3000:eng/female``);
* a ``.vfchar`` path: your own TruVoice or TTS3000 character;
* ``wavesynth:<preset>`` (``wavesynth:Robot``) and a ``.wsv`` path: Wave Synth voices.

:func:`list_voices` lists them (your own files come from the program's recent list); :func:`resolve_voice`
turns a key into a :class:`voiceforge.sing.render.Singer`, kept for the next render.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, List, Optional

from ..errors import FormatError, VoiceForgeError

log = logging.getLogger('voiceforge.singer.voices')

__all__ = ['list_voices', 'resolve_voice', 'voice_info', 'source_hz', 'DEFAULT_VOICE']

#: the voice a new plugin starts with: it needs nothing installed
DEFAULT_VOICE = 'wavesynth:Classic'

_LOCK = threading.RLock()
_SINGERS: Dict[str, Any] = {}
_INFO: Dict[str, dict] = {}


def _stock_ok(name: str) -> bool:
    from .. import paths
    try:
        return os.path.isfile(paths.stock_ms_voice(name))
    except (OSError, KeyError, VoiceForgeError):
        return False


def _recent(kinds: tuple) -> List[dict]:
    """The program's recent files of these kinds (newest first); [] when there is no settings file."""
    try:
        from ..gui.settings import Settings          # (plain json: no windows are opened)
        s = Settings.load()
        return [r for r in s.existing_recent() if r.get('kind') in kinds]
    except Exception as e:                       # noqa: BLE001 - a damaged or missing settings file is normal
        log.debug('recent voices: %s', e)
        return []


def list_voices(include_engines: bool = True) -> List[dict]:
    """Every voice that can sing here: ``[{'key', 'label', 'group'}]``. ``include_engines`` False skips the
    TruVoice / TTS3000 query (it starts the engines' helpers)."""
    out: List[dict] = []
    for name, label in (('sam', 'Sam'), ('mary', 'Mary'), ('mike', 'Mike')):
        if _stock_ok(name):
            out.append({'key': 'ms:' + name, 'label': label, 'group': 'Microsoft'})
    for r in _recent(('vce',)):
        out.append({'key': r['path'], 'label': r.get('name') or os.path.basename(r['path']), 'group': 'Your voices'})
    for r in _recent(('character',)):
        out.append({'key': r['path'], 'label': r.get('name') or os.path.basename(r['path']), 'group': 'Your characters'})
    if include_engines:
        lists = _engine_voices()
        for v in lists.get('truvoice') or []:
            out.append({'key': 'truvoice:%s' % v['id'], 'label': 'TruVoice: %s' % (v.get('label') or v['id']),
                        'group': 'TruVoice'})
        for v in lists.get('tts3000') or []:
            out.append({'key': 'tts3000:%s' % v['id'], 'label': 'TTS3000: %s' % (v.get('label') or v['id']),
                        'group': 'TTS3000'})
    from .. import wavesynth as W
    for name in W.preset_names():
        out.append({'key': 'wavesynth:' + name, 'label': 'Wave Synth: %s' % name, 'group': 'Wave Synth'})
    for r in _recent(('wavesynth', 'wsv')):
        out.append({'key': r['path'], 'label': r.get('name') or os.path.basename(r['path']), 'group': 'Wave Synth'})
    return out


def _engine_voices() -> Dict[str, List[dict]]:
    """TruVoice and TTS3000 base voices (``{'truvoice': [{'id', 'label'}], 'tts3000': [...]}``); an engine that is
    not installed is left out."""
    out: Dict[str, List[dict]] = {'truvoice': [], 'tts3000': []}
    try:
        from .. import character as C
        bks = C.backends()
    except Exception as e:                       # noqa: BLE001 - the L&H engines are optional
        log.debug('L&H voices: %s', e)
        return out
    for name in out:
        b = bks.get(name)
        if b is None:
            continue
        try:
            if not b.available().get('ok'):
                continue
            out[name] = [{'id': v['id'], 'label': v.get('label') or v['id']} for v in b.voices()]
        except Exception as e:                   # noqa: BLE001 - an engine missing is normal
            log.debug('%s voices: %s', name, e)
    return out


def resolve_voice(key: str) -> Any:
    """The :class:`voiceforge.sing.render.Singer` of a voice key (module docstring); kept for the next call.
    Raises :class:`voiceforge.errors.FormatError` for a key that cannot sing."""
    from ..sing.render import resolve_singer
    key = str(key or DEFAULT_VOICE).strip()
    with _LOCK:
        s = _SINGERS.get(key)
        if s is not None:
            return s
        low = key.lower()
        if low.startswith('ms:'):
            s = resolve_singer(key[3:].strip())
        elif low.endswith('.vfchar'):
            from ..character import load_character
            cv = load_character(key)
            s = resolve_singer(cv)
        else:
            s = resolve_singer(key)
        _SINGERS[key] = s
        return s


def voice_info(key: str) -> dict:
    """``{'key', 'label', 'kind', 'low', 'high', 'sweet', 'low_name', 'high_name'}``: the voice's comfortable range
    (MIDI notes), for the plugin's hint."""
    from ..sing.render import voice_range
    with _LOCK:
        got = _INFO.get(key)
        if got is not None:
            return dict(got)
    s = resolve_voice(key)
    try:
        r = voice_range(s)
    except VoiceForgeError as e:
        raise FormatError('cannot measure the range of %s: %s' % (key, e)) from e
    info = {'key': key, 'label': s.label, 'kind': s.kind, 'low': int(r['low']), 'high': int(r['high']),
            'sweet': int(r['sweet']), 'low_name': r['low_name'], 'high_name': r['high_name'],
            'median_hz': float(r.get('median_hz') or 0.0)}
    with _LOCK:
        _INFO[key] = info
    return dict(info)


def source_hz(key: str) -> Optional[float]:
    """The pitch TruVoice / TTS3000 words are spoken at before they are sung (one per voice, so every phrase of
    a song reuses the same spoken words); None for the other engines."""
    s = resolve_voice(key)
    if s.kind not in ('truvoice', 'tts3000'):
        return None
    from ..sing.melody import midi_to_hz
    return float(round(midi_to_hz(voice_info(key)['sweet'])))
