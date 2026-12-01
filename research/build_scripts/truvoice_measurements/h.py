"""Scratch helpers for the TruVoice fixer (not part of the package)."""
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, ROOT)

from voiceforge import tv  # noqa: E402
from voiceforge.tv import engine as E  # noqa: E402
from voiceforge.tv.render import render  # noqa: E402

STOCK = tv.stock_dll()
BASE = E.TruVoiceDLL.load(STOCK)
SENT = 'Hello, my name is Peter. I am a text to speech voice.'
FRIC = 'She sells six fresh fish, says Sue, so sassy.'
T2 = 'Whoa, how much hay did the horses have here? Ha!'


def clipped(pcm):
    return int((np.abs(pcm.astype(np.int32)) >= 32767).sum())


def hf_db(x, rate, lo=3000.0, hi=5500.0):
    x = np.asarray(x, float)
    X = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / rate)
    band = X[(f >= lo) & (f < hi)].sum()
    return 10 * np.log10(band / (X.sum() + 1e-9) + 1e-12)


def peak_db(x):
    return 20 * np.log10(np.abs(np.asarray(x, float)).max() / 32767.0 + 1e-12)
