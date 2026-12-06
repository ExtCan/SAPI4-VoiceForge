"""The syllable kit: the voice's own vowels, from which the laughs, giggles and sobs are made.

VoiceForge renders the kit on the user's computer with the base engine ("hah", "hee", "huh" ...
at four engine pitches) and keeps it in the user's folders, never in the repository (it is a
recording of the engine's voice). :meth:`Kit.from_line` is the fallback without a kit: the
longest vowel of the line itself.

File format (``.vfkit``, little endian): ``b'VFKT'``, version u32 (1), sample rate u32, entry
count u32; per entry: syllable (4 bytes ASCII, NUL padded), engine pitch u32, vowel F0 f64,
sample count u32, int16 samples (the vowel: the longest voiced run of the render).
"""
from __future__ import annotations

import math
import os
import struct
from typing import Callable, Optional

import numpy as np

from ..pitch import pitch_track
from .core import median

KIT_SYLLABLES = (('ha', 'hah'), ('he', 'heh'), ('hi', 'hee'), ('uh', 'huh'), ('ho', 'hoh'), ('ah', 'ah'),
                 ('aw', 'aww'), ('oo', 'ooh'), ('ih', 'hih'), ('eh', 'eh'))
KIT_PITCHES = (120, 170, 240, 330)
KIT_VERSION = 1
MIN_VOWEL_S = 0.06


def _to_float(pcm: np.ndarray) -> np.ndarray:
    a = np.asarray(pcm)
    return a.astype(np.float64) / 32768.0 if a.dtype == np.int16 else a.astype(np.float64)


def longest_voiced(pcm: np.ndarray, sr: int) -> tuple[int, int, float]:
    """``(start, end, median F0)`` (samples, Hz) of the longest voiced run of a render."""
    x = _to_float(pcm)
    _, f = pitch_track(x, sr)
    f = np.asarray(f)
    hop = max(1, int(math.floor(sr * 0.005 + 0.5)))
    best, cur, bs = (0, 0), 0, 0
    for i, on in enumerate(f > 0.0):
        if on:
            if cur == 0:
                bs = i
            cur += 1
            if cur > best[1] - best[0]:
                best = (bs, i + 1)
        else:
            cur = 0
    if best[1] - best[0] < 2:
        return 0, 0, 0.0
    return best[0] * hop, (best[1] - 1) * hop, median(f[best[0]:best[1]])


class Kit:
    """``(syllable, engine pitch) -> (vowel samples as int16, vowel F0)`` at one sample rate."""

    def __init__(self, sr: int):
        self.sr = int(sr)
        self.entries: dict[tuple[str, int], tuple[np.ndarray, float]] = {}
        self.source = 'kit'

    def __len__(self) -> int:
        return len(self.entries)

    def add(self, syl: str, pitch: int, vowel: np.ndarray, f0: float) -> None:
        v = np.asarray(vowel)
        if v.dtype != np.int16:
            v = np.clip(np.floor(np.asarray(v, dtype=np.float64) * 32768.0 + 0.5), -32768, 32767).astype(np.int16)
        if len(v) and math.isfinite(f0) and f0 > 0.0:
            self.entries[(syl, int(pitch))] = (v, float(f0))

    def add_render(self, syl: str, pitch: int, pcm: np.ndarray, sr: int) -> bool:
        """Add one engine render (its longest voiced run); False if it has no usable vowel."""
        if int(sr) != self.sr:
            raise ValueError('kit renders must all have the kit rate %d Hz (got %d)' % (self.sr, sr))
        a, b, f0 = longest_voiced(pcm, sr)
        if b - a < 2:
            return False
        p = np.asarray(pcm)
        self.add(syl, pitch, p[a:b] if p.dtype == np.int16 else _to_float(p)[a:b], f0)
        return True

    # ---- lookup -------------------------------------------------------------------------------
    def _vowel(self, key: tuple[str, int]) -> tuple[np.ndarray, float]:
        v, f0 = self.entries[key]
        return v.astype(np.float64) / 32768.0, f0

    def vowel(self, syl: str, pitch: int) -> tuple[np.ndarray, float]:
        """The vowel of ``syl`` at engine pitch ``pitch`` (else the nearest pitch, else any syllable)."""
        if (syl, pitch) in self.entries:
            return self._vowel((syl, pitch))
        keys = [k for k in self._order() if k[0] == syl] or self._order()
        best = min(keys, key=lambda k: abs(k[1] - pitch))
        return self._vowel(best)

    def best(self, syl: str, target_f0: float) -> tuple[np.ndarray, float]:
        """The render of ``syl`` whose vowel pitch is closest (in log) to ``target_f0``; vowels shorter
        than 60 ms are skipped unless nothing else is left."""
        mn = int(MIN_VOWEL_S * self.sr)
        keys = [k for k in self._order() if k[0] == syl]
        if not keys:
            keys = self._order()
        good = [k for k in keys if len(self.entries[k][0]) >= mn] or keys
        bk, bd = good[0], None
        for k in good:
            d = abs(math.log(target_f0 / self.entries[k][1]))
            if bd is None or d < bd:
                bk, bd = k, d
        return self._vowel(bk)

    def _order(self) -> list[tuple[str, int]]:
        """Entries in a fixed order (syllables as in KIT_SYLLABLES, then pitch), so ties pick the same."""
        rank = {s: i for i, (s, _) in enumerate(KIT_SYLLABLES)}
        return sorted(self.entries, key=lambda k: (rank.get(k[0], 99), k[0], k[1]))

    # ---- building -----------------------------------------------------------------------------
    @classmethod
    def from_line(cls, line) -> 'Kit':
        """Fallback kit from the line itself: its longest syllable nucleus, for every syllable."""
        kit = cls(line.sr)
        kit.source = 'line'
        if not getattr(line, 'ok', False) or not line.nuclei:
            return kit
        best = line.nuclei[0]
        for q in line.nuclei:
            if q[2] - q[0] > best[2] - best[0]:
                best = q
        sr = line.sr
        a, b = int(best[0] * sr), int(best[2] * sr)
        h = line.h
        fr = line.f0[int(best[0] * sr) // h:int(best[2] * sr) // h + 1]
        fr = fr[fr > 0.0]
        f0 = median(fr) if len(fr) else line.fref
        kit.add('ha', 0, line.x[a:b], f0)
        return kit

    @classmethod
    def render(cls, render_fn: Callable[[str, int], tuple[np.ndarray, int]],
               progress: Optional[Callable[[int, int], None]] = None) -> 'Kit':
        """Render a kit with ``render_fn(text, engine_pitch) -> (int16 pcm, sr)`` (the base engine)."""
        kit: Optional[Kit] = None
        total = len(KIT_SYLLABLES) * len(KIT_PITCHES)
        done = 0
        for p in KIT_PITCHES:
            for syl, text in KIT_SYLLABLES:
                pcm, sr = render_fn(text, p)
                if kit is None:
                    kit = cls(sr)
                if len(pcm) and int(sr) == kit.sr:
                    kit.add_render(syl, p, pcm, sr)
                done += 1
                if progress:
                    progress(done, total)
        if kit is None or not len(kit):
            raise RuntimeError('the engine rendered no usable kit syllables')
        return kit

    # ---- file ---------------------------------------------------------------------------------
    def save(self, path: str) -> None:
        parts = [b'VFKT', struct.pack('<III', KIT_VERSION, self.sr, len(self.entries))]
        for syl, p in self._order():
            v, f0 = self.entries[(syl, p)]
            parts.append(struct.pack('<4sIdI', syl.encode('ascii')[:4], p, f0, len(v)))
            parts.append(np.asarray(v, dtype='<i2').tobytes())
        tmp = path + '.tmp'
        with open(tmp, 'wb') as fh:
            fh.write(b''.join(parts))
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> 'Kit':
        """Read a .vfkit file; ValueError if it is not one, is damaged or is cut short."""
        with open(path, 'rb') as fh:
            data = fh.read()
        if data[:4] != b'VFKT':
            raise ValueError('%s is not a VoiceForge kit file' % path)
        hs = struct.calcsize('<4sIdI')
        try:
            ver, sr, count = struct.unpack_from('<III', data, 4)
            if ver != KIT_VERSION:
                raise ValueError('%s: kit version %d is not supported' % (path, ver))
            if not 4000 <= sr <= 192000:
                raise ValueError('%s: damaged kit file (sample rate %d)' % (path, sr))
            kit = cls(sr)
            o = 16
            for _ in range(count):
                syl, p, f0, n = struct.unpack_from('<4sIdI', data, o)
                o += hs
                if o + 2 * n > len(data):
                    raise ValueError('%s: the kit file is cut short' % path)
                v = np.frombuffer(data, dtype='<i2', count=n, offset=o).astype(np.int16)
                o += 2 * n
                kit.add(syl.rstrip(b'\0').decode('ascii'), p, v, f0)
        except struct.error:
            raise ValueError('%s: the kit file is cut short' % path) from None
        return kit
