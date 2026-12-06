"""Counter-based random numbers shared bit-for-bit with the C library (fx_core.c ``fx_rng_u64``).

Every random value is a pure function of ``(seed, stream, index)``: the noise sample at absolute
position *n*, the jitter of synthesis pulse *j*, the jump of trigger *k*. Nothing depends on block
sizes or call order, so the streaming C chain and the offline numpy chain draw identical numbers.

    z = seed*0x9E3779B97F4A7C15 + stream*0xD1B54A32D192ED03 + index*0xC2B2AE3D27D4EB4F + 0x632BE59BD9B4E019
    z = splitmix64_finalizer(z)            (all arithmetic mod 2**64)
    uniform = (z >> 11) * 2**-53           in [0, 1)

Streams are ``(effect_index + 1) * 1_000_000 + voice * 1000 + purpose`` (:func:`stream`).
"""
from __future__ import annotations

import numpy as np

M64 = (1 << 64) - 1
_K_SEED = 0x9E3779B97F4A7C15
_K_STREAM = 0xD1B54A32D192ED03
_K_INDEX = 0xC2B2AE3D27D4EB4F
_K_ADD = 0x632BE59BD9B4E019
_F1 = 0xBF58476D1CE4E5B9
_F2 = 0x94D049BB133111EB
_INV53 = 1.0 / 9007199254740992.0

# purposes (the last three decimal digits of a stream)
P_JITTER = 1
P_SHIMMER = 2
P_NOISE = 3
P_CRACKLE = 4
P_PHASE = 5
P_BUBBLE = 6
P_SCHED = 7
P_JUMP = 8
P_CRACKLE_AMP = 9
P_EMOTION = 10          # the emotion styles (voiceforge.fx.emotion): sub-streams in the voice field


def stream(effect_index: int, purpose: int, voice: int = 0) -> int:
    """Stream id for one random purpose of one effect (and harmony voice)."""
    return (effect_index + 1) * 1_000_000 + voice * 1000 + purpose


def u64(seed: int, strm: int, index: int) -> int:
    """The raw 64-bit value (Python ints, exact)."""
    z = (seed * _K_SEED + strm * _K_STREAM + (index & M64) * _K_INDEX + _K_ADD) & M64
    z = ((z ^ (z >> 30)) * _F1) & M64
    z = ((z ^ (z >> 27)) * _F2) & M64
    return z ^ (z >> 31)


def uniform(seed: int, strm: int, index: int) -> float:
    """One uniform number in [0, 1)."""
    return (u64(seed, strm, index) >> 11) * _INV53


def gauss(seed: int, strm: int, index: int) -> float:
    """Approximately normal (mean 0, sd 1, |x| <= 3.46): Irwin-Hall sum of four uniforms
    ``(u(4i) + u(4i+1) + u(4i+2) + u(4i+3) - 2) * sqrt(3)``."""
    s = 0.0
    for k in range(4):
        s += uniform(seed, strm, 4 * index + k)
    return (s - 2.0) * 1.7320508075688772


def uniform_array(seed: int, strm: int, start: int, count: int) -> np.ndarray:
    """``uniform(seed, strm, i)`` for ``i = start .. start+count-1`` (vectorised, same bits)."""
    idx = np.arange(start, start + count, dtype=np.uint64)
    return uniform_at(seed, strm, idx)


def uniform_at(seed: int, strm: int, idx: np.ndarray) -> np.ndarray:
    """``uniform(seed, strm, i)`` for every ``i`` in the uint64 array ``idx``."""
    base = np.uint64((seed * _K_SEED + strm * _K_STREAM + _K_ADD) & M64)
    with np.errstate(over='ignore'):
        z = base + np.asarray(idx, dtype=np.uint64) * np.uint64(_K_INDEX)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(_F1)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(_F2)
        z = z ^ (z >> np.uint64(31))
    return (z >> np.uint64(11)).astype(np.float64) * _INV53
