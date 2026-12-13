"""Speech-editor timelines for the L&H voices: TruVoice and TTS3000 (ROADMAP E.1, round 4).

A Microsoft voice gets an exact timeline (:mod:`voiceforge.perform.timeline`): VoiceForge re-synthesises it
from the engine's own segments. The L&H engines cannot be driven sound by sound (TruVoice takes no sound
lengths or pitch targets at all, TTS3000 only a phone string), so a :class:`SourceTimeline` works on the
engine's recording of the line instead:

* the engine speaks the line once (:func:`speak`):

  * TruVoice through :func:`voiceforge.tv.render.render_result`, with its ``WordPosition`` and ``Visual``
    events (words, and IPA sounds at synthesis-chunk granularity: sounds reported at one chunk share its
    time evenly). The events lead the audio by the length of its leading silence (about 0.13 s), which is
    added to every position;
  * TTS3000 through :func:`voiceforge.engines.lhharness.render_text_direct` with its ``vfP2Tic`` dump: every
    sound's exact length (1 tic = 11 samples at 11025 Hz) and the orthography track for the words. The dump
    lists each length one place early (``dur[i]`` is the length of ``phones[i + 1]``; every ``-`` boundary then
    gets 0, and the sounds line up with the audio) and leaves out the call's leading pause, which is what is
    left of ``total_tics`` after the sounds and the call's trailing silence (:data:`TTS3000_TAIL_TICS`; measured
    in all nine languages, within about 5 ms);

* its pitch is measured (:func:`voiceforge.sing.dsp.f0_track`) and kept as up to five points per sound, the
  same model as a Microsoft timeline, so every edit of :class:`~voiceforge.perform.timeline.Timeline`
  works unchanged: word pitch, drawn curves, dragged points, stretch, pauses, volume, the emphasis model,
  reset, undo and "say it like I said it";
* :meth:`SourceTimeline.render` applies the edits to the recording. Sounds that are longer, shorter or
  re-pitched go through TD-PSOLA (:func:`voiceforge.sing.dsp.psola`, the method singing uses for these
  voices): the measured pitch times the ratio of the edited points to the original ones. Untouched sounds
  are copied sample for sample (an edited stretch is cross-faded into them over :data:`XFADE_S`), a volume
  change is a smoothed gain and an inserted pause is silence (the audio fades out and in around it). An
  unedited timeline renders the engine's PCM exactly.

Not available for these voices: the long-sound loop (there are no units), CFG variants, the engine's own
``\\Emp\\`` contour (the model is used), SAPI-tagged text and its measurement, and the live (tagged) MS Agent
mode. A saved timeline stores the voice and the text, not the audio: opening it lets the engine speak the
line again (both engines are deterministic) and checks that it comes out the same length.
"""
from __future__ import annotations

import bisect
import copy
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from ..errors import EngineError, FormatError, ValidationError, VoiceForgeError
from .timeline import _TAG_RE, FORMAT, MAX_POINTS, Phone, Timeline, WordInfo, _f32, _i16

log = logging.getLogger('voiceforge.perform.source')

__all__ = ['SourceTimeline', 'SourceVoice', 'Spoken', 'speak', 'is_source', 'SOURCE_KINDS', 'KIND_LABELS',
           'XFADE_S', 'PAD_S', 'TIC_SAMPLES', 'TTS3000_TAIL_TICS', 'TRUVOICE_EVENT_LEAD_S',
           'truvoice_spoken']

SOURCE_KINDS = ('truvoice', 'tts3000')
KIND_LABELS = {'truvoice': 'TruVoice', 'tts3000': 'TTS3000'}
XFADE_S = 0.004                  # cross-fade where an edited stretch meets untouched audio, fade at a pause
PAD_S = 0.02                     # context the PSOLA of an edited stretch reads on each side
GAIN_SMOOTH_S = 0.005            # a volume step is smoothed over this much (no click at a word edge)
TIC_SAMPLES = 11                 # TTS3000: one vfP2Tic duration unit in samples (11025 Hz)
TTS3000_TAIL_TICS = 398          # TTS3000: silence after a call's last sound (393..403 measured, 9 languages)
TRUVOICE_EVENT_LEAD_S = 0.13     # fallback when the leading silence cannot be measured
DEFAULT_F0 = 110.0               # pitch points of a line without any voiced frame (whisper)


def is_source(tl: Any) -> bool:
    """True for a :class:`SourceTimeline` (a TruVoice or TTS3000 line)."""
    return isinstance(tl, SourceTimeline)


# =============================================================================================
# the voice and the engine's recording
# =============================================================================================
@dataclass(frozen=True)
class SourceVoice:
    """What a source timeline is spoken with: ``kind`` 'truvoice' / 'tts3000' and the engine's voice
    (``value``: a TruVoice mode such as 'Adult Male #1', a TTS3000 voice such as 'eng/male')."""
    kind: str
    value: str
    label: str = ''
    guid = None                                      # no SAPI mode GUID of a Microsoft voice

    @property
    def name(self) -> str:
        return self.label or '%s %s' % (KIND_LABELS.get(self.kind, self.kind), self.value)

    def ref(self) -> dict:
        return {'kind': self.kind, 'voice': self.value, 'label': self.label}


@dataclass
class Spoken:
    """The engine's recording of a line: ``pcm`` int16 at ``rate``; ``phones`` [(name, start, end, pause)]
    covering every sample in order; ``words`` [(text, char_offset, start sample)] in text order; ``owner``
    (optional) the word of every sound (-1 = none), else the word is found from the start samples."""
    pcm: np.ndarray
    rate: int
    phones: List[Tuple[str, int, int, bool]]
    words: List[Tuple[str, int, int]]
    notes: List[str] = field(default_factory=list)
    owner: Optional[List[int]] = None


def speak(kind: str, value: str, text: str) -> Spoken:
    """Let the L&H engine speak ``text`` and read its sound and word timings (runs the engine: call it in a
    worker). Raises :class:`EngineError` when the engine is not available."""
    if not isinstance(text, str) or not text.strip():
        raise ValidationError('the line is empty')
    if kind == 'truvoice':
        return _speak_truvoice(value, text)
    if kind == 'tts3000':
        return _speak_tts3000(value, text)
    raise ValidationError('not a TruVoice or TTS3000 voice: %r' % kind)


def _onset(x: np.ndarray, sr: int, floor_db: float = 45.0) -> int:
    """First sample of the first 5 ms frame within ``floor_db`` of the loudest frame (0 for silence)."""
    hop = max(1, int(0.005 * sr))
    n = len(x) // hop
    if n == 0:
        return 0
    fr = np.asarray(x[:n * hop], np.float64).reshape(n, hop)
    rms = np.sqrt((fr ** 2).mean(1))
    peak = float(rms.max())
    if peak <= 0:
        return 0
    loud = np.nonzero(20.0 * np.log10(np.maximum(rms, 1e-12) / peak) > -floor_db)[0]
    return int(loud[0] * hop) if len(loud) else 0


def _contiguous(raw: Sequence[Tuple[str, int, int, bool]], n: int) -> List[Tuple[str, int, int, bool]]:
    """Sounds as a gap-free cover of [0, n): each one ends where the next starts; a pause fills a gap at
    the start; empty sounds are dropped and neighbouring pauses joined."""
    pts = sorted(((name, max(0, min(n, a)), pause) for name, a, _b, pause in raw), key=lambda p: p[1])
    out: List[Tuple[str, int, int, bool]] = []
    if not pts or pts[0][1] > 0:
        out.append(('', 0, pts[0][1] if pts else n, True))
    for i, (name, a, pause) in enumerate(pts):
        b = pts[i + 1][1] if i + 1 < len(pts) else n
        if b > a:
            out.append((name, a, b, pause))
    merged: List[Tuple[str, int, int, bool]] = []
    for p in out:
        if merged and p[3] and merged[-1][3]:
            merged[-1] = ('', merged[-1][1], p[2], True)
        elif p[2] > p[1]:
            merged.append(p)
    return merged


def _speak_truvoice(mode: str, text: str) -> Spoken:
    from ..tv import render as tvr
    return truvoice_spoken(tvr.render_result(text, mode=mode, events=True), text)


def truvoice_spoken(r: Any, text: str) -> Spoken:
    """A TruVoice render (:func:`voiceforge.tv.render.render_result` with ``events=True``) as a :class:`Spoken`:
    its ``Visual`` sounds and ``WordPosition`` words, moved by the lead of the events over the audio (the
    measured leading silence, else :data:`TRUVOICE_EVENT_LEAD_S`), with the pauses kept as sounds of their own.
    Also used for the Effects page's lip-sync files."""
    from types import SimpleNamespace

    from ..agent.lwv import _spread_shared_starts
    from ..engines import sapi4
    pcm = np.asarray(r.pcm, np.int16).ravel()
    sr, n = int(r.rate), len(pcm)
    notes: List[str] = []
    vis = sapi4.phone_timings(SimpleNamespace(events=r.events, segments=None, rate=r.rate)) if r.events else []
    pts = _spread_shared_starts([(int(p['start']), int(p['end']), (p.get('ipa') or '').strip()) for p in vis], n)
    wt = sapi4.word_timings(r) if r.events else []
    lead = 0
    if pts:
        on = _onset(pcm, sr)
        lead = on if 0.03 * sr <= on <= 0.25 * sr else int(round(TRUVOICE_EVENT_LEAD_S * sr))
    else:
        notes.append('TruVoice reported no sounds: the line is one stretch')
    phones = _contiguous([(ipa, a + lead, b + lead, not ipa) for a, b, ipa in pts], n)
    words = [(str(w.get('word') or ''), int(w['char_offset']) if w.get('char_offset') is not None else -1,
              min(n, int(w['sample']) + lead)) for w in wt]
    return Spoken(pcm, sr, phones, _clean_words(words, text), notes)


def _speak_tts3000(voice: str, text: str) -> Spoken:
    from ..engines import lhharness as H
    from ..lh.backend import parse_voice
    code, gender = parse_voice(voice)
    if not H.direct_available(language=code):
        raise EngineError('a TTS3000 timeline needs tools/lhtext (the pack\'s TTS3000 runtime, used without '
                          'SAPI) and the voice\'s language runtime')
    r = H.render_text_direct(text, code, gender, dump_p2tic=True)
    pcm = np.asarray(r.pcm, np.int16).ravel()
    sr, n = int(r.rate), len(pcm)
    notes: List[str] = []
    raw: List[Tuple[str, int, int, bool]] = []
    owner: List[int] = []                             # engine word of each raw sound (-1 = pause)
    engine_words: List[str] = []
    pos = 0

    def add(name: str, m: int, pause: bool, w: int) -> None:
        nonlocal pos
        if pause and raw and raw[-1][3]:              # neighbouring pauses become one
            raw[-1] = ('', raw[-1][1], pos + m, True)
        else:
            raw.append((name, pos, pos + m, pause))
            owner.append(w)
        pos += m
    for call in r.p2tic or []:
        ph, dur = str(call.get('phones') or ''), [int(d) for d in call.get('dur') or []]
        a2, a3 = str(call.get('a2') or ''), str(call.get('a3') or '')
        spans = [(m.start(), m.end()) for m in re.finditer(r'\S+', a3) if any(ch.isalnum() for ch in m.group())]
        first = len(engine_words)
        engine_words += [_clean(a3[a:b]) for a, b in spans]
        where = _phone_positions(ph, a2)
        total = int(call.get('total_tics') or 0)
        # tools/lhtext dumps the lengths one place early: dur[i] is the length of ph[i + 1] (the '-' boundaries
        # get 0). The leading pause ph[0] is not listed: it is what the sounds and the trailing silence leave.
        tics = ([0] + dur)[:len(ph)]
        tics += [0] * (len(ph) - len(tics))
        if tics:
            tics[0] = max(0, total - sum(dur) - TTS3000_TAIL_TICS)
        local: List[Tuple[str, int, bool, int]] = []
        prev = -1                                     # the last sound character (not a boundary or pause)
        for k, (c, d) in enumerate(zip(ph, tics)):
            if c not in '-#':
                prev = k
            m = d * TIC_SAMPLES
            if m <= 0:
                continue
            if c == '#':
                local.append(('', m, True, -1))
                continue
            src = prev if c == '-' and prev >= 0 else k   # (not seen) a boundary's time goes to the sound before
            local.append((_lh_name(ph[src]), m, False, _span_at(where[src], spans) if where[src] >= 0 else -2))
        ws = [w for _, _, _, w in local]
        for i, w in enumerate(ws):                    # a sound the voice added (a glottal stop): next word's
            if w == -2:
                nxt = next((x for x in ws[i + 1:] if x >= 0), None)
                prv = next((x for x in reversed(ws[:i]) if x >= 0), None)
                ws[i] = nxt if nxt is not None else (prv if prv is not None else -1)
        for (name, m, pause, _), w in zip(local, ws):
            add(name, m, pause, w + first if w >= 0 else -1)
        rest = (total - sum(tics)) * TIC_SAMPLES
        if rest > 0:                                  # the voice's trailing silence after the sentence
            add('', rest, True, -1)
    if not raw:
        raise EngineError('TTS3000 reported no sounds for the line')
    if pos != n:
        notes.append('the sound lengths (%d samples) differ from the audio (%d); the last sound absorbs it'
                     % (pos, n))
        name, a, _b, pause = raw[-1]
        raw[-1] = (name, a, max(a, n), pause)
    labels = _label_words(engine_words, text)
    starts: Dict[int, int] = {}
    for (_name, a, _b, _pause), w in zip(raw, owner):
        if w >= 0 and w not in starts:
            starts[w] = a
    words: List[Tuple[str, int, int]] = []
    last = 0
    for i, (label, off) in enumerate(labels):
        last = starts.get(i, last)
        words.append((label, off, last))
    keep = [k for k, (_name, a, b, _pause) in enumerate(raw) if min(b, n) > a]
    phones = [(raw[k][0], raw[k][1], min(raw[k][2], n), raw[k][3]) for k in keep]
    return Spoken(pcm, sr, phones, words, notes, [owner[k] for k in keep])


def _lh_name(c: str) -> str:
    """A printable name for a TTS3000 voice-DLL sound code (its own single-byte codes, no IPA)."""
    return c if ' ' < c <= '~' else '%02X' % (ord(c) & 0xFF)


def _clean(s: str) -> str:
    return ''.join(ch for ch in s if ch.isalnum()).lower()


def _phone_positions(phones: str, a2: str) -> List[int]:
    """For each character of the voice's ``phones`` string: its position in the front end's phone track
    ``a2`` (same order, plus stress marks and spaces), -1 for boundaries and pauses, -2 when the voice
    added a sound that is not in ``a2`` (looked for only within the next two words)."""
    out: List[int] = []
    j = 0
    for c in phones:
        if c in '-#':
            out.append(-1)
            continue
        limit, spaces = len(a2), 0
        for q in range(j, len(a2)):                   # stop after two more words
            if a2[q] == ' ':
                spaces += 1
                if spaces > 2:
                    limit = q
                    break
        k = a2.find(c, j, limit)
        if k < 0 and c.isalpha():                     # the voice changed its case ('p' -> 'P')
            k = a2.find(c.swapcase(), j, limit)
        if k < 0:
            out.append(-2)
            continue
        out.append(k)
        j = k + 1
    return out


def _span_at(p: int, spans: Sequence[Tuple[int, int]]) -> int:
    """Index of the word span holding position ``p``, else the nearest one (-1 without words)."""
    if not spans:
        return -1
    for i, (a, b) in enumerate(spans):
        if a <= p < b:
            return i
    return min(range(len(spans)), key=lambda i: min(abs(p - spans[i][0]), abs(p - (spans[i][1] - 1))))


def _text_words(text: str) -> List[Tuple[str, int]]:
    """Words of ``text`` (SAPI tags removed) with their character offsets."""
    plain = _TAG_RE.sub(lambda m: ' ' * len(m.group()), text)
    return [(m.group(), m.start()) for m in re.finditer(r'\S+', plain) if any(ch.isalnum() for ch in m.group())]


def _label_words(engine: Sequence[str], text: str) -> List[Tuple[str, int]]:
    """Labels and character offsets for the engine's words: the written words of ``text`` they stand for.

    The engine's words come from its letter track (lower case, letters it did not use dropped, "there" ->
    "thee", and words it spoke as one merged, "am fine" -> "amfine"), so they are aligned with the written
    words by letter similarity (dynamic programming: one engine word to one, two or three written words or
    the other way round, or a word on one side only). An engine word without a written word keeps its own
    letters."""
    from difflib import SequenceMatcher
    tw = _text_words(text)
    cw = [_clean(w) for w, _ in tw]
    ne, nt = len(engine), len(tw)
    skip, extra = 1.0, 0.5                          # costs: a word on one side only; each additional merged word
    band = max(8, abs(ne - nt) + 8)

    def dis(a: str, b: str) -> float:
        if a == b:
            return 0.0
        if not a or not b:
            return 1.0
        return 1.0 - SequenceMatcher(None, a, b, autojunk=False).ratio()
    inf = float('inf')
    cost = [[inf] * (nt + 1) for _ in range(ne + 1)]
    back: List[List[Optional[Tuple[int, int]]]] = [[None] * (nt + 1) for _ in range(ne + 1)]
    cost[0][0] = 0.0
    for i in range(ne + 1):
        for j in range(nt + 1):
            c0 = cost[i][j]
            if c0 == inf or abs(i - j) > band:
                continue
            steps = [(0, 1, skip), (1, 0, skip)]
            steps += [(1, k, dis(engine[i], ''.join(cw[j:j + k])) + extra * (k - 1))
                      for k in (1, 2, 3) if i < ne and j + k <= nt]
            steps += [(k, 1, dis(''.join(engine[i:i + k]), cw[j]) + extra * (k - 1))
                      for k in (2, 3) if i + k <= ne and j < nt]
            for di, dj, c in steps:
                if i + di <= ne and j + dj <= nt and c0 + c < cost[i + di][j + dj]:
                    cost[i + di][j + dj] = c0 + c
                    back[i + di][j + dj] = (di, dj)
    out: List[Tuple[str, int]] = [('', -1)] * ne
    i, j = ne, nt
    while i > 0 or j > 0:
        st = back[i][j]
        if st is None:                                # outside the band (cannot happen with a sane band)
            break
        di, dj = st
        i, j = i - di, j - dj
        if di and dj:
            label, off = ' '.join(w for w, _ in tw[j:j + dj]), tw[j][1]
            for q in range(i, i + di):
                out[q] = (label, off)
        elif di:
            nxt = tw[j][1] if j < nt else (tw[-1][1] if tw else -1)
            out[i] = (engine[i], nxt)
    for q, (label, off) in enumerate(out):
        if not label:
            out[q] = (engine[q], off)
    return out


def _clean_words(words: Sequence[Tuple[str, int, int]], text: str) -> List[Tuple[str, int, int]]:
    """TruVoice words without SAPI tags and without tokens that are only punctuation."""
    out = []
    for w, off, at in words:
        w = _TAG_RE.sub('', w).strip()
        if any(ch.isalnum() for ch in w):
            out.append((w, off, at))
    if not out:
        out = [(w, off, 0) for w, off in _text_words(text)][:1]
    return out


def _sentence_ends(words: Sequence[Tuple[str, int, int]], text: str) -> List[int]:
    """Indices of the words after which a sentence ends (. ! or ? in the text up to the next word)."""
    ends = []
    for i, (w, off, _at) in enumerate(words):
        if off >= 0:
            nxt = next((o for _, o, _ in words[i + 1:] if o > off), len(text))
            tail = text[off:nxt]
        else:
            tail = w
        if re.search(r'[.!?]', _TAG_RE.sub('', tail)):
            ends.append(i)
    return ends


# =============================================================================================
# pitch analysis
# =============================================================================================
def _analyse(pcm: np.ndarray, sr: int) -> Dict[str, Any]:
    """F0 track (5 ms frames), the same track with unvoiced gaps filled, and PSOLA pitch marks."""
    from ..sing import dsp
    x = np.asarray(pcm, np.float64)
    times, f0 = dsp.f0_track(x, sr)
    times, f0 = np.asarray(times, np.float64), np.asarray(f0, np.float64)
    voiced = f0 > 0
    if voiced.sum() >= 2:
        filled = np.interp(times, times[voiced], f0[voiced])
    elif voiced.sum() == 1:
        filled = np.full_like(f0, float(f0[voiced][0]))
    else:
        filled = np.full_like(f0, DEFAULT_F0)
    if len(filled) >= 5:                              # median of 5 frames: no single-frame octave jumps
        pad = np.pad(filled, 2, mode='edge')
        filled = np.median(np.stack([pad[k:k + len(filled)] for k in range(5)]), axis=0)
    marks = dsp.pitch_marks(x, sr, times, f0)
    return {'times': times, 'f0': f0, 'filled': filled, 'marks': marks}


def _ramp(m: int, rising: bool) -> np.ndarray:
    """Raised-cosine ramp of ``m`` samples (0 -> 1 when ``rising``), without its end points."""
    w = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, m + 2)[1:-1])
    return w if rising else w[::-1]


# =============================================================================================
# the timeline
# =============================================================================================
class SourceTimeline(Timeline):
    """A TruVoice or TTS3000 line as an editable timeline over the engine's recording (module docstring).

    ``src_lengths``: samples of every original sound (``base``) in the recording; ``shared``: the recording and
    its analysis, shared by copies and snapshots (``{'pcm', 'analysis'}``; the recording is spoken again
    when it is missing, e.g. after :meth:`from_json`)."""

    def __init__(self, voice: SourceVoice, phones: List[Phone], words: List[WordInfo], text: str = '',
                 sample_rate: int = 11025, base: Optional[List[Phone]] = None, src_lengths: Sequence[int] = (),
                 shared: Optional[Dict[str, Any]] = None, meta: Optional[dict] = None):
        super().__init__(voice, phones, words, text, sample_rate, [], base, voice.ref(), None, voice.kind, meta)
        self.src_lengths: List[int] = [int(n) for n in src_lengths]
        if len(self.src_lengths) != len(self.base):
            raise ValidationError('need one recorded length per original sound (%d, got %d)'
                                  % (len(self.base), len(self.src_lengths)))
        self.shared: Dict[str, Any] = shared if shared is not None else {'pcm': None, 'analysis': None}

    def __repr__(self) -> str:
        return '<SourceTimeline %s %r: %d words, %d sounds, %.2f s, %d edits>' % (
            self.voice.name, self.text[:40], len(self.words), len(self.phones), self.duration, len(self.history))

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_engine(cls, kind: str, value: str, text: str, label: str = '') -> 'SourceTimeline':
        """Let the engine speak ``text`` with the voice and make its timeline (runs the engine)."""
        return cls.from_spoken(SourceVoice(kind, value, label), text, speak(kind, value, text))

    @classmethod
    def from_spoken(cls, voice: SourceVoice, text: str, sp: Spoken) -> 'SourceTimeline':
        """The timeline of a recording with its timings (:func:`speak`, or a test's own)."""
        sr = int(sp.rate)
        pcm = np.asarray(sp.pcm, np.int16).ravel()
        if not sp.phones or sp.phones[0][1] != 0 or sp.phones[-1][2] != len(pcm) or \
                any(a[2] != b[1] or a[2] <= a[1] for a, b in zip(sp.phones, sp.phones[1:])) or \
                sp.phones[-1][2] <= sp.phones[-1][1]:
            raise ValidationError('the sounds must cover the recording without gaps')
        an = _analyse(pcm, sr)
        words = [WordInfo(i, w, int(off)) for i, (w, off, _) in enumerate(sp.words)]
        wstarts = list(np.maximum.accumulate([int(at) for _, _, at in sp.words])) if sp.words else []
        phones: List[Phone] = []
        for i, (name, a, b, pause) in enumerate(sp.phones):
            dur = _f32((b - a) / float(sr))
            if pause:
                phones.append(Phone(name or 'SIL', 0, dur, [], [], [], -1, i, 0))
                continue
            if sp.owner is not None:
                w = int(sp.owner[i])
            elif wstarts:
                w = max(0, bisect.bisect_right(wstarts, a) - 1)
            else:
                w = -1
            w = min(w, len(words) - 1)
            k = int(min(MAX_POINTS, max(2, 1 + round(dur / 0.03))))
            tt = np.linspace(0.0, 1.0, k)
            hz = np.interp((a + tt * (b - a)) / sr, an['times'], an['filled']) if len(an['times']) else \
                np.full(k, DEFAULT_F0)
            phones.append(Phone(name or '?', 1, dur, [_f32(x) for x in tt], [_i16(x) for x in hz], [1.0] * k, w, i, 0))
        # utterances (sentences): the emphasis model lowers the rest of the word's sentence only
        ends = _sentence_ends(sp.words, text)
        for w in words:
            w.utt = sum(1 for e in ends if e < w.index)
        cur = 0
        for p in phones:
            if p.word >= 0:
                cur = words[p.word].utt
            p.utt = cur
        return cls(voice, phones, words, text, sr, None, [b - a for _, a, b, _ in sp.phones],
                   {'pcm': pcm, 'analysis': an}, {'engine_samples': int(len(pcm)), 'notes': list(sp.notes)})

    def copy(self) -> 'SourceTimeline':
        """Deep copy; the recording and its analysis are shared."""
        shared, self.shared = self.shared, {}
        try:
            tl = super().copy()
        finally:
            self.shared = shared
        tl.shared = shared
        return tl

    def snapshot(self) -> 'SourceTimeline':
        """A light copy for a worker thread (phones, words, marks and history; no undo stacks)."""
        s = SourceTimeline(self.voice, copy.deepcopy(self.phones), copy.deepcopy(self.words), self.text,
                           self.sample_rate, self.base, self.src_lengths, self.shared, dict(self.meta))
        s.word_marks = copy.deepcopy(self.word_marks)
        s.history = list(self.history)
        return s

    # ------------------------------------------------------------------ the recording
    def source_pcm(self) -> np.ndarray:
        """The engine's recording (spoken again when it is not in memory, e.g. after :meth:`from_json`)."""
        pcm = self.shared.get('pcm')
        if pcm is None:
            sp = speak(self.voice.kind, self.voice.value, self.text)
            if int(sp.rate) != self.sample_rate or len(sp.pcm) != sum(self.src_lengths):
                raise VoiceForgeError('%s now speaks this line differently (%d samples at %d Hz instead of %d at '
                                      '%d Hz); make the timeline again' % (self.voice.name, len(sp.pcm), sp.rate,
                                                                          sum(self.src_lengths), self.sample_rate))
            pcm = np.asarray(sp.pcm, np.int16).ravel()
            self.shared['pcm'] = pcm
        return pcm

    def _analysis(self) -> Dict[str, Any]:
        an = self.shared.get('analysis')
        if an is None:
            an = _analyse(self.source_pcm(), self.sample_rate)
            self.shared['analysis'] = an
        return an

    def _require_voice(self) -> Any:
        return self.voice

    # ------------------------------------------------------------------ lengths
    def _out_len(self, i: int) -> int:
        p = self.phones[i]
        o = p.origin
        if 0 <= o < len(self.base) and p.dur == self.base[o].dur:
            return self.src_lengths[o]
        return max(0, int(round(float(p.dur) * self.sample_rate)))

    def phone_lengths(self) -> List[int]:
        """Samples per sound: a sound keeps its recorded length until an edit changes its duration."""
        return [self._out_len(i) for i in range(len(self.phones))]

    def phone_samples(self, i: int, inv: Any = None, long_phones: str = 'loop', whisper: Optional[bool] = None,
                      smoothness: Any = None) -> int:
        return self._out_len(i)

    def _loopable(self, i: int) -> bool:
        return False

    def fit_lengths(self, targets: Sequence[int], max_iter: int = 4) -> float:
        """Set the sound lengths to ``targets`` (samples; exact here, any length is possible)."""
        if len(targets) != len(self.phones):
            raise ValidationError('need one target length per phone (%d)' % len(self.phones))
        sr = float(self.sample_rate)
        for p, t in zip(self.phones, targets):
            t = int(max(0, t))
            o = p.origin
            if 0 <= o < len(self.base) and t == self.src_lengths[o]:
                p.dur = self.base[o].dur              # its own length: copied unchanged
            else:
                p.dur = _f32(t / sr)
        self._lengths = None
        return 0.0

    def to_events(self) -> dict:
        self._lengths = self.phone_lengths()          # known without rendering
        return super().to_events()

    def segments(self, long_phones: str = 'loop'):
        raise VoiceForgeError('%s has no synthesis segments: it is edited on its recording' % self.voice.name)

    def to_tagged_text(self, **kw: Any) -> str:
        raise VoiceForgeError('tagged text is made for the Microsoft voices only')

    def measure_tagged(self, tagged: Optional[str] = None, **kw: Any) -> dict:
        raise VoiceForgeError('tagged text is made for the Microsoft voices only')

    # ------------------------------------------------------------------ rendering
    def _classes(self, lengths: Sequence[int]) -> List[str]:
        """Per sound: 'copy' (recorded length and pitch), 'proc' (PSOLA) or 'zero' (an inserted pause)."""
        out = []
        for p, n in zip(self.phones, lengths):
            o = p.origin
            if not 0 <= o < len(self.base):
                out.append('zero')
                continue
            b = self.base[o]
            same = n == self.src_lengths[o] and list(p.t) == list(b.t) and list(p.f0) == list(b.f0)
            out.append('copy' if same else 'proc')
        return out

    @staticmethod
    def _ratio_curve(p: Phone, b: Phone, frac: np.ndarray, key: str) -> np.ndarray:
        """Edited / original value of the pitch ('f0') or loudness ('amp') points at fractions ``frac``."""
        if not p.t or not b.t:
            return np.ones(len(frac))
        num = np.interp(frac, p.t, getattr(p, key))
        den = np.interp(frac, b.t, getattr(b, key))
        with np.errstate(divide='ignore', invalid='ignore'):
            r = np.where(den > 0, num / np.where(den > 0, den, 1.0), 1.0)
        return np.nan_to_num(r, nan=1.0, posinf=1.0, neginf=1.0)

    def render(self, long_phones: str = 'loop', smoothness: Any = None) -> Tuple[np.ndarray, int]:
        """The edited line: ``(int16 PCM, sample rate)`` (module docstring). ``long_phones`` and ``smoothness``
        are ignored (no units loop here)."""
        src = self.source_pcm()
        sr = self.sample_rate
        lengths = self.phone_lengths()
        classes = self._classes(lengths)
        gains_on = any(p.amp != self.base[p.origin].amp for p in self.phones if 0 <= p.origin < len(self.base))
        self._lengths = list(lengths)
        if not gains_on and all(c == 'copy' for c in classes) and \
                [p.origin for p in self.phones] == list(range(len(self.base))):
            return np.asarray(src, np.int16).copy(), sr
        in_start = np.concatenate([[0], np.cumsum(self.src_lengths)]).astype(np.int64)
        out_start = np.concatenate([[0], np.cumsum(lengths)]).astype(np.int64)
        total = int(out_start[-1])
        y = np.zeros(total, np.float64)
        x = np.asarray(src, np.float64)
        seams: List[Tuple[int, np.ndarray, bool]] = []      # (output position, processed audio, before it?)
        i = 0
        while i < len(self.phones):
            c = classes[i]
            if c == 'zero':
                i += 1
                continue
            if c == 'copy':
                o = self.phones[i].origin
                y[out_start[i]:out_start[i + 1]] = x[in_start[o]:in_start[o] + lengths[i]]
                i += 1
                continue
            j = i + 1
            while j < len(self.phones) and classes[j] == 'proc' and \
                    self.phones[j].origin == self.phones[j - 1].origin + 1:
                j += 1
            self._render_run(x, y, i, j, lengths, in_start, out_start, classes, seams)
            i = j
        for pos, part, before in seams:                  # cross-fade edited stretches into their neighbours
            m = len(part)
            if m <= 0:
                continue
            w = _ramp(m, True)
            if before:                                   # untouched audio -> processed, ending at pos
                y[pos - m:pos] = y[pos - m:pos] * (1.0 - w) + part * w
            else:                                        # processed -> untouched audio, starting at pos
                y[pos:pos + m] = part * (1.0 - w) + y[pos:pos + m] * w
        fade = max(1, int(XFADE_S * sr))
        for k, c in enumerate(classes):                  # the audio fades out and in around an inserted pause
            if c != 'zero' or lengths[k] <= 0:
                continue
            a, b = int(out_start[k]), int(out_start[k + 1])
            m = min(fade, a)
            if m > 0:
                y[a - m:a] *= _ramp(m, False)
            m = min(fade, total - b)
            if m > 0:
                y[b:b + m] *= _ramp(m, True)
        if gains_on:
            g = np.ones(total)
            for k, p in enumerate(self.phones):
                o = p.origin
                if not 0 <= o < len(self.base) or lengths[k] <= 0:
                    continue
                frac = (np.arange(lengths[k]) + 0.5) / lengths[k]
                g[out_start[k]:out_start[k + 1]] = self._ratio_curve(p, self.base[o], frac, 'amp')
            m = max(1, int(GAIN_SMOOTH_S * sr))
            if m > 1 and total > m:
                g = np.convolve(np.pad(g, (m // 2, m - 1 - m // 2), mode='edge'), np.ones(m) / m, mode='valid')
            y *= g
        return np.clip(np.round(y), -32768, 32767).astype(np.int16), sr

    def _render_run(self, x: np.ndarray, y: np.ndarray, i: int, j: int, lengths: Sequence[int],
                    in_start: np.ndarray, out_start: np.ndarray, classes: Sequence[str],
                    seams: List[Tuple[int, np.ndarray, bool]]) -> None:
        """PSOLA of the sounds i..j-1 (consecutive originals) into ``y``, with :data:`PAD_S` of context."""
        from ..sing import dsp
        an = self._analysis()
        sr = self.sample_rate
        ph = self.phones
        o_a, o_b = ph[i].origin, ph[j - 1].origin
        in_a, in_b = int(in_start[o_a]), int(in_start[o_b + 1])
        pad = int(PAD_S * sr)
        pad_l, pad_r = min(pad, in_a), min(pad, len(x) - in_b)
        run = int(out_start[j] - out_start[i])
        if run <= 0:
            return
        # the time map (output sample -> input sample): context 1:1, each sound onto its own input; a sound
        # shortened to nothing makes a jump (two knots at one output position)
        k_out, k_in = [0.0], [float(in_a - pad_l)]
        if pad_l > 0:
            k_out.append(float(pad_l))
            k_in.append(float(in_a))
        pos = float(pad_l)
        bounds = [pos]
        for k in range(i, j):
            pos += lengths[k]
            bounds.append(pos)
            k_out.append(pos)
            k_in.append(float(in_start[ph[k].origin + 1]))
        if pad_r > 0:
            k_out.append(pos + pad_r)
            k_in.append(float(in_b + pad_r))
        n_total = pad_l + run + pad_r
        bounds_a = np.asarray(bounds)
        curves: List[Optional[Tuple[Phone, Phone]]] = []
        for k in range(i, j):
            p, b = ph[k], self.base[ph[k].origin]
            same = list(p.t) == list(b.t) and list(p.f0) == list(b.f0)
            curves.append(None if same else (p, b))
        times, filled = an['times'], an['filled']

        def target(t_out: float) -> float:
            if t_out < pad_l or t_out >= pad_l + run:
                return 0.0                               # context: the recorded pitch
            k = int(np.searchsorted(bounds_a, t_out, side='right')) - 1
            k = min(max(k, 0), len(curves) - 1)
            cv = curves[k]
            if cv is None:
                return 0.0
            n_k = bounds_a[k + 1] - bounds_a[k]
            frac = np.array([(t_out - bounds_a[k]) / n_k if n_k > 0 else 0.0])
            ratio = float(self._ratio_curve(cv[0], cv[1], frac, 'f0')[0])
            if abs(ratio - 1.0) < 1e-6:
                return 0.0
            t_in = float(np.interp(t_out, k_out, k_in)) / sr
            f_in = float(np.interp(t_in, times, filled)) if len(times) else DEFAULT_F0
            return f_in * ratio
        out = dsp.psola(x, sr, n_total, k_out, k_in, target, an['marks'])
        y[int(out_start[i]):int(out_start[j])] = out[pad_l:pad_l + run]
        xf = int(XFADE_S * sr)
        if i > 0 and classes[i - 1] == 'copy' and ph[i - 1].origin == o_a - 1:
            m = min(xf, pad_l, int(out_start[i] - out_start[i - 1]))
            if m > 0:
                seams.append((int(out_start[i]), out[pad_l - m:pad_l], True))
        if j < len(ph) and classes[j] == 'copy' and ph[j].origin == o_b + 1:
            m = min(xf, pad_r, int(out_start[j + 1] - out_start[j]))
            if m > 0:
                seams.append((int(out_start[j]), out[pad_l + run:pad_l + run + m], False))

    # ------------------------------------------------------------------ files
    def to_json(self, indent: Optional[int] = None) -> str:
        """Like :meth:`Timeline.to_json`, plus the recorded length of every original sound (the audio itself is
        spoken again when the file is opened)."""
        d = json.loads(super().to_json())
        d['src_lengths'] = list(self.src_lengths)
        return json.dumps(d, indent=indent, ensure_ascii=False)

    @classmethod
    def from_json(cls, s: Union[str, bytes, dict], voice: Any = None) -> 'SourceTimeline':
        d = json.loads(s) if isinstance(s, (str, bytes)) else s
        if d.get('format') != FORMAT:
            raise FormatError('not a %s document (format=%r)' % (FORMAT, d.get('format')))
        ref = d.get('voice') or {}
        kind = ref.get('kind')
        if kind not in SOURCE_KINDS or not ref.get('voice'):
            raise FormatError('not a TruVoice or TTS3000 timeline')
        try:
            phones = [Phone.from_dict(p) for p in d['phones']]
            base = [Phone.from_dict(p) for p in d.get('base', d['phones'])]
            words = [WordInfo.from_dict(w) for w in d.get('words', [])]
            lengths = [int(n) for n in d['src_lengths']]
        except (KeyError, TypeError, ValueError) as e:
            raise FormatError('bad timeline JSON: %s' % e) from e
        v = voice if isinstance(voice, SourceVoice) else SourceVoice(kind, str(ref['voice']),
                                                                     str(ref.get('label') or ''))
        try:
            tl = cls(v, phones, words, d.get('text', ''), int(d.get('sample_rate', 11025)), base, lengths, None,
                     d.get('meta') or {})
        except ValidationError as e:
            raise FormatError('bad timeline JSON: %s' % e) from e
        tl.word_marks = {int(k): dict(v_) for k, v_ in (d.get('word_marks') or {}).items()}
        tl.history = list(d.get('history') or [])
        return tl
