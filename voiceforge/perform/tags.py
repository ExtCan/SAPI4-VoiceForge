"""SAPI 4 tagged text for an edited timeline, and how close the live engine gets to it.

ARCHITECTURE.md section 14 / ROADMAP.md B4: the speech editor exports the WAV (exact) and also the
closest tagged text, so that an MS Agent application can say the line live
(``Speak "\\Pit=150\\ How \\Emp\\ are you?"``). Only what the Microsoft engine honours is used
(notes/sapi4-oracle.md section 7; measured again with segment dumps, docs/PERFORMANCE.md):

* ``\\Pau=ms\\`` inserts a silence of exactly that length (a SIL segment), anywhere.
* ``\\Spd=wpm\\`` changes the durations from the next word on: exactly ``base/wpm`` when wpm >= 2/3
  of the base speed (slower values stretch phones less and add pauses between words,
  :func:`voiceforge.ms.prosody.speed_factor`). Restoring it after the word works mid-sentence.
  wpm is a whole number, so a stretch is reproduced exactly only when ``base / stretch`` is one
  (Sam 150 wpm: x1.25 -> 120, x0.75 -> 200); otherwise the nearest wpm leaves a few ms per word.
  The 15 ms SIL before a sentence-final pause is scaled with the sentence's last word even when
  the restore tag sits before the punctuation (x1.25: 18.75 ms); :func:`compare` reports it in
  ``duration_err_ms``.
* ``\\Vol=0..65535\\`` scales the segment amplitudes linearly (65535 = 1.0) from the next word on.
* ``\\Emp\\`` re-plans the intonation of the utterance with an accent on the next word (about
  +3 semitones there, the rest lower); durations and amplitudes stay.
* ``\\Pit=Hz\\`` sets the base pitch: every F0 target scales by
  ``2^(ceil(48 log2(Hz/100))/48)`` (quarter-semitone steps). At the start of a sentence it is
  clean; inside a sentence the engine ENDS the sentence there (final lengthening and a 0.39 s
  pause), so by default (``pitch='sentence'``) it is only placed where a sentence starts anyway,
  and a word raised above its sentence becomes ``\\Emp\\``.

:func:`to_tagged_text` builds the text from the word-level differences between the edited
timeline and the engine's original segments (pitch, duration, volume, pauses, emphasis marks);
:func:`measure` renders it with the original engine and compares it with the edited render word by
word (timing, F0 in semitones, contour correlation). Per-phone edits and drawn curves inside a word
cannot be expressed with tags; their word averages are.
"""
from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..errors import ValidationError

log = logging.getLogger('voiceforge.perform.tags')

__all__ = ['to_tagged_text', 'word_changes', 'measure', 'compare', 'PARAMS', 'best_pitch_hz', 'VOL_FULL']

VOL_FULL = 65535
_TRAILING_PUNCT = '.,;:!?"\')]}'           # punctuation that can end a word token

#: Export options for the GUI / CLI (one-line help each).
PARAMS: Dict[str, Dict[str, Any]] = {
    'pitch': dict(label='Pitch tags', default='sentence', choices=['sentence', 'word', 'none'],
                  help='Where \\Pit\\ may go: only at sentence starts (clean), before any word (the engine '
                       'then starts a new sentence there), or never.'),
    'speed': dict(label='Speed tags', default=True, help='Express stretched or shortened words with \\Spd\\.'),
    'pauses': dict(label='Pause tags', default=True, help='Express inserted or longer pauses with \\Pau\\.'),
    'emphasis': dict(label='Emphasis tags', default=True,
                     help='Write \\Emp\\ before emphasized words (and words raised above their sentence).'),
    'volume': dict(label='Volume tags', default=True, help='Express louder/softer words with \\Vol\\ (at most full volume).'),
    'min_change': dict(label='Smallest change', min=0.0, max=0.5, default=0.04, unit='',
                       help='Relative change below which a word keeps the current setting (0.04 = 4 %).'),
    'restore': dict(label='Restore at end', default=True,
                    help='Reset pitch, speed and volume at the end so the next line starts normal.'),
    'raise_to_emphasis': dict(label='Raised word = emphasis', min=0.0, max=2.0, default=0.0, unit='x',
                              help='Also write \\Emp\\ for words raised this much above their sentence '
                                   '(0 = off; the engine then re-plans the whole sentence).'),
}


# =============================================================================================
# word-level differences
# =============================================================================================
def _ref_phone(tl: Any, p: Any) -> Optional[Any]:
    """The engine's original of phone ``p`` with the timeline's emphasis changes applied (those
    become an Emp tag, so they are not counted as pitch / duration / volume edits)."""
    if not 0 <= p.origin < len(tl.base):
        return None
    from .timeline import apply_ratios
    b = tl.base[p.origin]
    hits = [(f, d, a) for marks in tl.word_marks.values() for o, f, d, a in marks.get('emp_ratios', [])
            if int(o) == p.origin]
    if not hits:
        return b
    import copy
    c = copy.copy(b)
    for f, d, a in hits:
        c.f0 = apply_ratios(c.f0, f)
        c.dur = c.dur * d
        c.amp = apply_ratios(c.amp, a)
    return c


def _wlog_f0(phones: Sequence[Any]) -> Tuple[float, float]:
    num = den = 0.0
    for p in phones:
        if p.unit and p.f0:
            num += p.dur * float(np.mean(np.log(np.maximum(p.f0, 1e-3))))
            den += p.dur
    return num, den


def word_changes(tl: Any) -> List[dict]:
    """Per word of ``tl``: ``pitch`` (F0 factor, duration-weighted geometric mean), ``stretch``
    (duration factor), ``volume`` (amplitude factor), ``emphasis`` (amount marked by
    :meth:`~voiceforge.perform.timeline.Timeline.set_emphasis`), ``pause_before`` (seconds of
    silence added before the word: inserted pauses and lengthened engine pauses; negative =
    shortened) and ``utt``. All relative to the engine's original segments."""
    rows: List[dict] = []
    by_word: Dict[int, List[int]] = {}
    for i, p in enumerate(tl.phones):
        if p.word >= 0:
            by_word.setdefault(p.word, []).append(i)
    prev_end = 0
    for w in tl.words:
        idx = by_word.get(w.index, [])
        cur = [tl.phones[i] for i in idx]
        pairs = [(c, _ref_phone(tl, c)) for c in cur]
        pairs = [(c, r) for c, r in pairs if r is not None]
        cn, cd = _wlog_f0([c for c, _ in pairs])
        rn, rd = _wlog_f0([r for _, r in pairs])
        pitch = math.exp(cn / cd - rn / rd) if cd > 0 and rd > 0 else 1.0
        dc = sum(c.dur for c, _ in pairs)
        dr = sum(r.dur for _, r in pairs)
        stretch = dc / dr if dr > 0 else 1.0
        ac = sum(c.dur * float(np.mean(c.amp)) for c, _ in pairs if c.unit and c.amp)
        ar = sum(c.dur * float(np.mean(r.amp)) for c, r in pairs if c.unit and r.amp)
        volume = ac / ar if ar > 0 else 1.0
        pause = 0.0
        start = idx[0] if idx else prev_end
        for p in tl.phones[prev_end:start]:
            if p.unit:
                continue
            if p.origin < 0:
                pause += p.dur
            elif p.origin < len(tl.base):
                pause += p.dur - tl.base[p.origin].dur
        if idx:
            prev_end = idx[-1] + 1
        rows.append({'word': w.index, 'text': w.text, 'utt': w.utt, 'pitch': pitch, 'stretch': stretch,
                     'volume': volume, 'emphasis': float(tl.word_marks.get(w.index, {}).get('emphasis', 0.0)),
                     'pause_before': pause, 'duration': dr})
    tail = 0.0
    for p in tl.phones[prev_end:]:
        if not p.unit:
            tail += p.dur if p.origin < 0 else p.dur - tl.base[p.origin].dur
    if rows:
        rows[-1]['pause_after'] = tail
    return rows


# =============================================================================================
# tag values
# =============================================================================================
def best_pitch_hz(base_hz: float, factor: float) -> int:
    """Whole-Hz ``\\Pit\\`` value whose engine scale (quarter-semitone steps,
    :func:`voiceforge.ms.prosody.pitch_factor`) relative to the base is closest to ``factor``,
    within the accepted range base/2 .. 2 base."""
    from ..ms.prosody import pitch_factor, pitch_limits
    lo, hi = pitch_limits(base_hz)
    lo = max(lo, 1)
    ref = pitch_factor(base_hz)
    want = math.log(max(factor, 1e-6))
    c0 = int(round(base_hz * factor))
    best, err = int(round(base_hz)), math.inf
    cands = sorted(range(max(lo, c0 - 6), min(hi, c0 + 6) + 1), key=lambda h: (abs(h - c0), h))
    for hz in cands:                          # equal scales (one step spans several Hz): nearest Hz wins
        e = abs(math.log(pitch_factor(hz) / ref) - want)
        if e < err - 1e-12:
            best, err = hz, e
    if err == math.inf:                       # factor outside the accepted range: nearest end
        best = lo if factor < 1 else hi
    return best


def _speed_wpm(base_wpm: float, stretch: float) -> int:
    from ..ms.prosody import speed_limits
    lo, hi = speed_limits(base_wpm)
    return int(min(hi, max(lo, round(base_wpm / max(stretch, 1e-6)))))


def to_tagged_text(tl: Any, pitch: str = 'sentence', speed: bool = True, pauses: bool = True,
                   emphasis: bool = True, volume: bool = True, min_change: float = 0.04,
                   restore: bool = True, raise_to_emphasis: float = 0.0) -> str:
    """The closest SAPI 4 tagged text for timeline ``tl`` (module docstring; :data:`PARAMS`).

    ``raise_to_emphasis``: in ``pitch='sentence'`` mode a word whose pitch factor is at least this
    much above its sentence's also gets ``\\Emp\\`` (0, the default, disables it: measured on five
    single-word raises the engine's re-planned contour came out further from the edit than the
    plain text, docs/PERFORMANCE.md). Words marked with ``set_emphasis`` always get ``\\Emp\\``.
    Tags go right before each word in the original text (speed and volume changes are undone
    right after the word); text that is not a word (spaces, punctuation) is kept as it is."""
    if pitch not in ('sentence', 'word', 'none'):
        raise ValidationError("pitch must be 'sentence', 'word' or 'none'")
    if not tl.words or any(w.char_offset < 0 for w in tl.words):
        raise ValidationError('the timeline has no word positions in its text (needs an engine timeline)')
    from ..ms.prosody import attribute_bases
    v = tl._require_voice()
    base_hz, base_wpm = attribute_bases(v, tl.variant)
    rows = word_changes(tl)
    text = tl.text
    out: List[str] = []
    cur_hz, cur_wpm, cur_vol = int(round(base_hz)), int(round(base_wpm)), VOL_FULL
    # sentence pitch: duration-weighted geometric mean per utterance
    utt_f: Dict[int, float] = {}
    acc: Dict[int, List[float]] = {}
    for r in rows:
        a = acc.setdefault(r['utt'], [0.0, 0.0])
        a[0] += r['duration'] * math.log(max(r['pitch'], 1e-6))
        a[1] += r['duration']
    for u, (n, d) in acc.items():
        utt_f[u] = math.exp(n / d) if d > 0 else 1.0
    base_wpm_i, base_hz_i = int(round(base_wpm)), int(round(base_hz))

    def want_wpm(r: dict) -> int:
        s_ = r['stretch']
        return _speed_wpm(base_wpm, s_) if speed and abs(s_ - 1.0) > min_change else base_wpm_i

    def want_vol(r: dict) -> int:
        vf = r['volume']
        return int(round(VOL_FULL * min(1.0, vf))) if volume and abs(vf - 1.0) > min_change else VOL_FULL

    pos = 0
    prev_utt = None
    for k, r in enumerate(rows):
        w = tl.words[r['word']]
        out.append(text[pos:w.char_offset])
        pos = w.char_offset
        tags: List[str] = []
        if pauses and r['pause_before'] >= 0.005:
            tags.append('\\Pau=%d\\' % int(round(r['pause_before'] * 1000)))
        new_sentence = r['utt'] != prev_utt
        prev_utt = r['utt']
        if pitch == 'sentence' and new_sentence:
            f = utt_f.get(r['utt'], 1.0)
            hz = best_pitch_hz(base_hz, f) if abs(f - 1.0) > min_change else base_hz_i
            if hz != cur_hz:
                tags.append('\\Pit=%d\\' % hz)
                cur_hz = hz
        elif pitch == 'word':
            f = r['pitch']
            hz = best_pitch_hz(base_hz, f) if abs(f - 1.0) > min_change else base_hz_i
            if hz != cur_hz:
                tags.append('\\Pit=%d\\' % hz)
                cur_hz = hz
        # speed / volume: set before the word, back to normal right after the word itself (before
        # its punctuation), so the pause that follows keeps its length
        wpm, vol = want_wpm(r), want_vol(r)
        if volume and r['volume'] > 1.0 + min_change:
            log.info('word %r: volume x%.2f cannot be expressed (tags reach full volume at most)', r['text'], r['volume'])
        if wpm != cur_wpm:
            tags.append('\\Spd=%d\\' % wpm)
            cur_wpm = wpm
        if vol != cur_vol:
            tags.append('\\Vol=%d\\' % vol)
            cur_vol = vol
        emp = emphasis and (r['emphasis'] >= 0.5 or (
            pitch == 'sentence' and raise_to_emphasis > 0 and
            r['pitch'] / utt_f.get(r['utt'], 1.0) >= raise_to_emphasis))
        if emp:
            tags.append('\\Emp\\')
        if tags:
            out.append(' '.join(tags) + ' ')
        nxt = rows[k + 1] if k + 1 < len(rows) else None
        after: List[str] = []
        if cur_wpm != base_wpm_i and (nxt is None or want_wpm(nxt) != cur_wpm):
            after.append('\\Spd=%d\\' % base_wpm_i)
            cur_wpm = base_wpm_i
        if cur_vol != VOL_FULL and (nxt is None or want_vol(nxt) != cur_vol):
            after.append('\\Vol=%d\\' % VOL_FULL)
            cur_vol = VOL_FULL
        if after:
            core = len(w.text.rstrip(_TRAILING_PUNCT)) or len(w.text)
            end = w.char_offset + core
            if text[w.char_offset:end] == w.text[:core]:
                out.append(text[pos:end] + ''.join(after))
                pos = end
            else:                                   # word text not found verbatim: tag before the next word
                out.append(text[pos:w.char_offset + len(w.text)] + ' ' + ' '.join(after))
                pos = w.char_offset + len(w.text)
    out.append(text[pos:])
    tail: List[str] = []
    last = rows[-1] if rows else {}
    if pauses and last.get('pause_after', 0.0) >= 0.005:
        tail.append('\\Pau=%d\\' % int(round(last['pause_after'] * 1000)))
    if restore:
        if cur_hz != int(round(base_hz)):
            tail.append('\\Pit=%d\\' % int(round(base_hz)))
        if cur_wpm != int(round(base_wpm)):
            tail.append('\\Spd=%d\\' % int(round(base_wpm)))
        if cur_vol != VOL_FULL:
            tail.append('\\Vol=%d\\' % VOL_FULL)
    s = ''.join(out)
    if tail:
        s = s.rstrip() + ' ' + ' '.join(tail)
    return s


# =============================================================================================
# measuring
# =============================================================================================
def _word_stats(tl: Any) -> List[dict]:
    """Exact word spans (renders if needed) plus duration-weighted log F0 per word."""
    if tl._lengths is None or len(tl._lengths) != len(tl.phones):
        tl.render()
    spans = tl.word_spans()
    sr = float(tl.sample_rate)
    out = []
    for w in spans:
        idx = w['phones']
        n, d = _wlog_f0([tl.phones[i] for i in idx])
        out.append({'text': w['text'], 'start': w['start'] / sr, 'end': w['end'] / sr,
                    'logf0': n / d if d > 0 else float('nan'), 'phones': idx})
    return out


def _contour(tl: Any, stats: List[dict], k: int = 10) -> np.ndarray:
    """log F0 at k points across each word (word-normalised time), NaN in unvoiced stretches."""
    times, hz = tl.f0_curve(0.005)
    out = []
    for w in stats:
        a, b = w['start'], w['end']
        for j in range(k):
            x = a + (j + 0.5) / k * (b - a)
            i = int(round(x / 0.005))
            f = hz[i] if 0 <= i < len(hz) else 0.0
            out.append(math.log(f) if f > 0 else float('nan'))
    return np.array(out)


def _norm(word: str) -> str:
    return ''.join(ch for ch in word.lower() if ch.isalnum() or ch == "'")


def _match_words(a: List[dict], b: List[dict]) -> Tuple[List[dict], List[dict]]:
    """The words of two timelines paired by their (normalised) text, in order (difflib)."""
    import difflib
    a = [w for w in a if _norm(w['text'])]
    b = [w for w in b if _norm(w['text'])]
    if [_norm(w['text']) for w in a] == [_norm(w['text']) for w in b]:
        return a, b
    sm = difflib.SequenceMatcher(a=[_norm(w['text']) for w in a], b=[_norm(w['text']) for w in b], autojunk=False)
    pa, pb = [], []
    for blk in sm.get_matching_blocks():
        pa += a[blk.a:blk.a + blk.size]
        pb += b[blk.b:blk.b + blk.size]
    if len(pa) < max(len(a), len(b)):
        log.warning('word lists differ: %d / %d words, %d matched', len(a), len(b), len(pa))
    return pa, pb


def compare(edited: Any, other: Any) -> dict:
    """Word-by-word comparison of two timelines of the same words (exact spans).

    Returns timing (mean absolute word start / end error in ms, word duration error in %), the RMS
    per-word F0 difference in semitones, the F0 contour correlation on a word-normalised time axis,
    the total durations and their difference (``duration_err_ms``, which also sees pauses after
    the last word), and per-word rows."""
    a, b = _word_stats(edited), _word_stats(other)
    a, b = _match_words(a, b)
    n = len(a)
    if n == 0:
        return {'words': 0}
    st = [abs(x['start'] - y['start']) * 1000 for x, y in zip(a, b)]
    en = [abs(x['end'] - y['end']) * 1000 for x, y in zip(a, b)]
    du = [abs((y['end'] - y['start']) / max(x['end'] - x['start'], 1e-6) - 1) * 100 for x, y in zip(a, b)]
    f0d = [12 / math.log(2) * (y['logf0'] - x['logf0']) for x, y in zip(a, b)
           if math.isfinite(x['logf0']) and math.isfinite(y['logf0'])]
    ca, cb = _contour(edited, a), _contour(other, b)
    ok = np.isfinite(ca) & np.isfinite(cb)
    corr = float(np.corrcoef(ca[ok], cb[ok])[0, 1]) if ok.sum() > 3 and np.std(ca[ok]) > 0 and np.std(cb[ok]) > 0 \
        else float('nan')
    rows = [{'text': x['text'], 'start_ms': (x['start'] * 1000, y['start'] * 1000),
             'dur_ms': ((x['end'] - x['start']) * 1000, (y['end'] - y['start']) * 1000),
             'f0_hz': (math.exp(x['logf0']) if math.isfinite(x['logf0']) else 0.0,
                       math.exp(y['logf0']) if math.isfinite(y['logf0']) else 0.0)} for x, y in zip(a, b)]
    da, db = edited.duration, other.duration
    return {
        'words': n,
        'duration_s': (da, db),
        # word starts / ends miss pauses after the last word (e.g. the 15 ms SIL before a
        # sentence-final pause, which \Spd\ scales with the sentence's last word): the total does not
        'duration_err_ms': abs(db - da) * 1000.0,
        'word_start_mae_ms': float(np.mean(st)), 'word_end_mae_ms': float(np.mean(en)),
        'word_duration_err_pct': float(np.mean(du)),
        'word_f0_rms_semitones': float(math.sqrt(np.mean(np.square(f0d)))) if f0d else float('nan'),
        'f0_contour_corr': corr,
        'rows': rows,
    }


def measure(tl: Any, tagged: Optional[str] = None, **tag_kw: Any) -> dict:
    """Render the tagged text (default :func:`to_tagged_text` of ``tl`` with ``tag_kw``) with the
    ORIGINAL engine and compare it with the edited timeline (:func:`compare`). Also compares the
    unedited engine render with the edited one (``baseline``), i.e. how much the edits moved the
    speech, so the tags' share of it can be judged. Needs the engine (Windows + sapi4render)."""
    from .timeline import Timeline
    tagged = tagged if tagged is not None else to_tagged_text(tl, **tag_kw)
    v = tl._require_voice()
    voice_arg = v
    ref = tl.voice_ref or {}
    if ref.get('kind') == 'stock':
        voice_arg = ref['name']
    elif ref.get('kind') == 'file':
        voice_arg = ref['path']
    other = Timeline.from_text(voice_arg, tagged, variant=tl.variant, engine='engine')
    plain = Timeline.from_text(voice_arg, tl.text, variant=tl.variant, engine='engine')
    res = compare(tl, other)
    base = compare(tl, plain)
    res['tagged'] = tagged
    res['baseline'] = {k: base[k] for k in ('word_start_mae_ms', 'word_end_mae_ms', 'word_duration_err_pct',
                                            'word_f0_rms_semitones', 'f0_contour_corr', 'duration_s',
                                            'duration_err_ms') if k in base}
    return res
