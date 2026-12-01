"""Notes, scales and melodies for the pitch effects.

Melodies come from :mod:`voiceforge.sing.melodies` (owner S1, section 13), imported lazily: a
``Melody`` has ``tempo`` (bpm) and ``notes`` whose ``pitch`` is a MIDI number (None = rest) with
``start``/``length`` in beats. The effect chain stores a melody by name; :func:`bake_notes` (called
by ``chain_to_json``) adds the note data as ``notes: [[midi, start, length], ...]`` and ``bpm`` so
the C library never needs the melody library. Without notes both implementations fall back to
the same built-in C-major scale (:data:`FALLBACK_NOTES`).
"""
from __future__ import annotations

import logging
import math
from typing import Any, Optional, Sequence

from .spec import NOTE_NAMES, SCALES

log = logging.getLogger('voiceforge.fx.music')

#: C4 D4 E4 F4 G4 A4 B4 C5 B4 A4 G4 F4 E4 D4 as quarter notes (also hard-coded in fx_pitch.c)
FALLBACK_NOTES: list[list[float]] = [[float(p), float(i), 1.0] for i, p in
                                     enumerate((60, 62, 64, 65, 67, 69, 71, 72, 71, 69, 67, 65, 64, 62))]
FALLBACK_BPM = 100.0


def midi_to_hz(m: float) -> float:
    return 440.0 * 2.0 ** ((m - 69.0) / 12.0)


def hz_to_cents(hz: float) -> float:
    """Absolute pitch in cents: MIDI number * 100 (6900 = A4 = 440 Hz)."""
    return 1200.0 * math.log2(hz / 440.0) + 6900.0


def cents_to_hz(c: float) -> float:
    return 440.0 * 2.0 ** ((c - 6900.0) / 1200.0)


def note_label(m: float) -> str:
    m = int(round(m))
    return '%s%d' % (NOTE_NAMES[m % 12], m // 12 - 1)


def scale_mask(key: int, scale: str) -> int:
    """12-bit mask of the allowed pitch classes (bit k = pitch class k)."""
    mask = 0
    for s in SCALES[scale]:
        mask |= 1 << ((key + s) % 12)
    return mask


def nearest_in_scale(c: float, mask: int) -> int:
    """Nearest allowed MIDI note to absolute pitch ``c`` (cents); ties go to the lower note.
    Mirrors ``fx_nearest_in_scale``."""
    m0 = int(math.floor(c / 100.0))
    best, bestd = m0, math.inf
    for m in range(m0 - 6, m0 + 8):
        if (mask >> (m % 12)) & 1:
            d = abs(c - 100.0 * m)
            if d < bestd:
                best, bestd = m, d
    return best


def _melodies_module() -> Any:
    try:
        from ..sing import melodies  # noqa: WPS433 (lazy: owned by S1, imported on demand)
        return melodies
    except Exception as e:           # missing or broken: fall back, never fail the effect
        log.debug('voiceforge.sing.melodies unavailable: %s', e)
        return None


def melody_names() -> list[str]:
    """Names of the available melodies (empty when the melody library is missing)."""
    mod = _melodies_module()
    if mod is None:
        return []
    try:
        return list(mod.names())
    except Exception:
        return []


def _note_fields(n: Any) -> Optional[tuple[float, float, float]]:
    get = (lambda k: n.get(k)) if isinstance(n, dict) else (lambda k: getattr(n, k, None))
    pitch = get('pitch')
    if pitch is None:
        pitch = get('midi')
    if pitch is None:
        return None
    start = get('start')
    length = get('length')
    if length is None:
        length = get('duration')
    if start is None or length is None:
        return None
    return float(pitch), float(start), float(length)


def melody_notes(melody: Any) -> tuple[list[list[float]], float]:
    """``([[midi, start, length], ...], bpm)`` of a Melody object, a dict with ``notes``/``tempo``,
    or a plain note list. Rests are dropped; notes are sorted by start."""
    if isinstance(melody, (list, tuple)):
        notes, bpm = melody, FALLBACK_BPM
    elif isinstance(melody, dict):
        notes, bpm = melody.get('notes') or [], float(melody.get('tempo') or melody.get('bpm') or FALLBACK_BPM)
    else:
        notes, bpm = getattr(melody, 'notes', []) or [], float(getattr(melody, 'tempo', FALLBACK_BPM) or FALLBACK_BPM)
    out = []
    for n in notes:
        if isinstance(n, (list, tuple)):
            if len(n) >= 3 and n[0] is not None:
                out.append([float(n[0]), float(n[1]), float(n[2])])
            continue
        f = _note_fields(n)
        if f is not None:
            out.append(list(f))
    out.sort(key=lambda x: x[1])
    return out, bpm


def resolve_melody(name: str) -> tuple[list[list[float]], float, str]:
    """``(notes, bpm, resolved_name)`` for a melody name. ``name`` may list alternatives separated
    by ``|`` (the first available wins); names are matched exactly, then through the library's
    aliases, then as a substring. Falls back to :data:`FALLBACK_NOTES` (logged) when nothing matches."""
    mod = _melodies_module()
    alts = [a.strip() for a in str(name or '').split('|') if a.strip()] or ['scale']
    if mod is not None:
        try:
            available = list(mod.names())
        except Exception:
            available = []
        for alt in alts:
            key = alt.lower().replace(' ', '_').replace('-', '_')
            tries = [alt, key] + [n for n in available if key in n.lower()]
            for t in tries:
                try:
                    m = mod.get(t)
                except Exception:
                    continue
                notes, bpm = melody_notes(m)
                if notes:
                    return notes, bpm, t
    log.warning('melody %r not available; singing the built-in scale instead', name)
    return [list(n) for n in FALLBACK_NOTES], FALLBACK_BPM, 'scale (built-in)'


def bake_notes(entry: dict) -> dict:
    """A copy of a ``sing`` chain entry with ``notes`` and ``bpm`` filled in (unchanged when
    already present)."""
    if entry.get('effect') != 'sing' or entry.get('notes'):
        return dict(entry)
    notes, bpm, _ = resolve_melody(entry.get('melody', 'scale'))
    out = dict(entry)
    out['notes'] = notes
    out['bpm'] = bpm
    return out


def notes_of(entry: dict) -> tuple[list[list[float]], float]:
    """The notes a ``sing`` entry will sing (baked ones, else resolved by name)."""
    raw = entry.get('notes')
    if raw:
        notes = [[float(n[0]), float(n[1]), float(n[2])] for n in raw if len(n) >= 3]
        notes.sort(key=lambda x: x[1])
        if notes:
            return notes, float(entry.get('bpm') or FALLBACK_BPM)
    notes, bpm, _ = resolve_melody(entry.get('melody', 'scale'))
    return notes, bpm


def mean_pitch(notes: Sequence[Sequence[float]]) -> float:
    """Middle of the melody's range (MIDI), used to fit it to the voice's octave."""
    ps = [n[0] for n in notes]
    return 0.5 * (min(ps) + max(ps)) if ps else 60.0
