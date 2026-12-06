"""The spoken line as the emotion styles see it: only what Fantasia X can also know live.

The audio, its pitch track, its pauses (the phrase breaks are the pauses that best match the
text's inner punctuation) and its syllable nuclei (voiced, loud peaks of the smoothed loudness).
Word timings are not used. Times are seconds of the padded line (``PAD_S`` of silence is added
on both sides, so the line always has a lead and a trail pause and room for the resynthesis).
"""
from __future__ import annotations

import re
from typing import Optional

import numpy as np

from ..pitch import pitch_track
from .core import box, db10, frame_energy, frame_hop, iround, median, percentile

PAD_S = 0.35
SILENCE_DB = 45.0          # frames this far below the loudest are pauses
NUCLEUS_DB = 24.0          # syllable peaks are at most this far below the loudest frame
_TAG = re.compile(r'\\[^\\]*\\')
_PUNCT = re.compile(r'[.,;:!?](?=\s+\S)')


def clean_text(text: str) -> str:
    """The text without engine tags (``\\Pit=120\\`` and the like)."""
    return _TAG.sub('', text or '')


def punctuation_shares(text: str) -> list[float]:
    """Where each inner punctuation mark (one followed by more text) sits, as a share of the text."""
    t = clean_text(text)
    if not t:
        return []
    n = len(t)
    return [m.end() / n for m in _PUNCT.finditer(t)]


class Line:
    def __init__(self, x: np.ndarray, sr: int, text: Optional[str] = None):
        self.sr = int(sr)
        self.pad = iround(PAD_S * sr)
        self.pad_s = self.pad / self.sr
        self.n_in = len(x)
        self.x = np.concatenate([np.zeros(self.pad), np.asarray(x, dtype=np.float64), np.zeros(self.pad)])
        self.end_s = len(self.x) / self.sr
        self.text = text
        self.ok = self._analyze()

    def secs(self, k: int) -> float:
        """Time of frame ``k``."""
        return k * self.h / self.sr

    def _analyze(self) -> bool:
        x, sr = self.x, self.sr
        _, f0 = pitch_track(x, sr)
        self.f0 = np.asarray(f0, dtype=np.float64)
        v = self.f0[self.f0 > 0.0]
        if len(v) < 4:
            return False
        self.fref = median(v)
        self.p5 = percentile(v, 5.0)
        self.h = frame_hop(sr)
        e = db10(frame_energy(x, sr))
        self.edb = e
        top = float(np.max(e))
        self.top = top
        sil = e < top - SILENCE_DB
        runs: list[tuple[int, int]] = []
        i, n = 0, len(sil)
        while i < n:
            if sil[i]:
                j = i
                while j < n and sil[j]:
                    j += 1
                runs.append((i, j))
                i = j
            else:
                i += 1
        if len(runs) < 2 or runs[0][0] != 0 or runs[-1][1] != n:
            return False
        lead, trail = runs[0], runs[-1]
        h = self.h
        inner = [r for r in runs[1:-1] if (r[1] - r[0]) * h / sr >= 0.025]
        if self.text is None:
            chosen = [r for r in inner if (r[1] - r[0]) * h / sr >= 0.15]
        else:
            t0s, t1s = self.secs(lead[1]), self.secs(trail[0])
            chosen = []
            for share in punctuation_shares(self.text):
                te = t0s + share * (t1s - t0s)
                best, bs = None, -1.0
                for r in inner:
                    if r in chosen:
                        continue
                    a, b = self.secs(r[0]), self.secs(r[1])
                    d = abs(0.5 * (a + b) - te) / (t1s - t0s)
                    s = (min(b - a, 0.4) + 0.05) / (1.0 + 12.0 * d)
                    if s > bs:
                        best, bs = r, s
                if best is not None:
                    chosen.append(best)
        pauses = [lead] + sorted(chosen) + [trail]
        self.pause_frames = pauses
        self.pauses = [(self.secs(a), self.secs(b)) for a, b in pauses]
        span_frames = [(b0, a1) for (a0, b0), (a1, b1) in zip(pauses[:-1], pauses[1:])]
        self.spans = [(self.secs(a), self.secs(b)) for a, b in span_frames]
        # syllable nuclei: voiced peaks of the smoothed loudness
        nf = min(len(e), len(self.f0))
        fv = np.zeros(len(e), dtype=bool)
        fv[:nf] = self.f0[:nf] > 0.0
        es = box(e, 9)
        nuc = []
        for ia, ib in span_frames:
            seg = es[ia:ib]
            vv = fv[ia:ib]
            pk = [k for k in range(1, len(seg) - 1)
                  if seg[k] >= seg[k - 1] and seg[k] > seg[k + 1] and vv[k] and seg[k] > top - NUCLEUS_DB]
            kept: list[int] = []
            for k in pk:
                if kept:
                    kp = kept[-1]
                    dip = float(np.min(seg[kp:k + 1]))
                    if (k - kp) * h / sr < 0.09 or min(seg[kp], seg[k]) - dip < 2.5:
                        if seg[k] > seg[kp]:
                            kept[-1] = k
                        continue
                kept.append(k)
            for k in kept:
                lo = k
                while lo > 0 and vv[lo - 1] and seg[lo - 1] > seg[k] - 8.0:
                    lo -= 1
                hi = k
                while hi < len(seg) - 1 and vv[hi + 1] and seg[hi + 1] > seg[k] - 8.0:
                    hi += 1
                nuc.append((self.secs(ia + lo), self.secs(ia + k), self.secs(ia + hi + 1), float(seg[k])))
        nuc = [q for q in nuc if q[2] - q[0] >= 0.035]
        out: list[tuple[float, float, float, float]] = []
        for a, p, b, lv in nuc:
            if out and a < out[-1][2]:
                mid = 0.5 * (out[-1][1] + p)
                out[-1] = (out[-1][0], out[-1][1], mid, out[-1][3])
                a = mid
            out.append((a, p, b, lv))
        self.nuclei = out          # (start, peak, end, level dB)
        return bool(self.spans) and bool(self.nuclei)

    def nuclei_in(self, k: int) -> list[tuple[float, float, float, float]]:
        a, b = self.spans[k]
        return [q for q in self.nuclei if a - 0.01 <= q[1] <= b + 0.01]

    def cut_point(self, a: float, b: float) -> float:
        """The quietest frame between ``a`` and ``b`` (a syllable boundary)."""
        h, sr = self.h, self.sr
        ia, ib = int(a * sr) // h, int(b * sr) // h
        if ib <= ia + 1:
            return 0.5 * (a + b)
        return self.secs(ia + int(np.argmin(self.edb[ia:ib])))
