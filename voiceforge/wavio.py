"""WAV input/output, a windowed-sinc resampler and level helpers (numpy only).

Reading (:func:`read_wav`) understands RIFF/WAVE files with

* integer PCM of 8 (unsigned), 16, 24 or 32 bits,
* IEEE float of 32 or 64 bits,
* ``WAVE_FORMAT_EXTENSIBLE`` (0xFFFE) wrapping either of the above,

and any number of channels; multi-channel audio is mixed down to mono by averaging unless
``mono=False``. Unknown chunks are skipped (odd-sized chunks are padded as the RIFF rules say), and
a ``data`` chunk that claims more bytes than the file holds is truncated to what is present
(streaming writers leave 0xFFFFFFFF there). A ``data`` size of 0 followed by bytes that do not
start another chunk (a streaming writer that left 0) is read to the end of the file.

Writing (:func:`write_wav`) produces plain PCM (format tag 1) or IEEE float (tag 3, with a ``fact``
chunk). Float input is taken as full scale = ``full_scale`` (1.0 by default); integer input as the
int16 scale (full scale 32768), which is what the engines produce.

:func:`resample` is a Kaiser-windowed sinc interpolator evaluated at the exact rational output
positions ``n * rate_in / rate_out``. Its cut-off is ``rolloff`` times the lower Nyquist frequency,
with ``zero_crossings`` sinc lobes on each side (defaults: 0.945 and 32, Kaiser beta 8.6, about 85 dB
stop-band attenuation). Every polyphase branch is normalised to unity DC gain.
"""
from __future__ import annotations

import logging
import math
import os
import struct
from dataclasses import dataclass
from typing import Optional, Union

import numpy as np

from .errors import FormatError

log = logging.getLogger('voiceforge.wavio')

__all__ = ['WavInfo', 'SAMPLE_FORMATS', 'wav_info', 'read_wav', 'write_wav', 'resample',
           'peak_normalize', 'rms_db', 'rms_normalize', 'float_to_int16', 'int16_to_float',
           'trim_silence']

SAMPLE_FORMATS = ('pcm8', 'pcm16', 'pcm24', 'pcm32', 'float32', 'float64')
_TAG_PCM, _TAG_FLOAT, _TAG_EXTENSIBLE = 1, 3, 0xFFFE

Source = Union[str, os.PathLike, bytes, bytearray, memoryview]


@dataclass(frozen=True)
class WavInfo:
    """Format of a WAV file: sample rate, channel count, sample format, number of frames."""
    rate: int
    channels: int
    sample_format: str       # one of SAMPLE_FORMATS
    frames: int

    @property
    def seconds(self) -> float:
        return self.frames / float(self.rate) if self.rate else 0.0


def _load(src: Source) -> bytes:
    if isinstance(src, (bytes, bytearray, memoryview)):
        return bytes(src)
    with open(src, 'rb') as f:
        return f.read()


def _plausible_chunk(data: bytes, pos: int) -> bool:
    """True if ``data[pos:]`` starts with a RIFF chunk header: a printable-ASCII FOURCC and a size
    that fits in the file."""
    if pos + 8 > len(data):
        return False
    if not all(0x20 <= c <= 0x7E for c in data[pos:pos + 4]):
        return False
    return struct.unpack_from('<I', data, pos + 4)[0] <= len(data) - pos - 8


def _parse(data: bytes) -> tuple[WavInfo, memoryview]:
    if len(data) < 12 or data[:4] != b'RIFF' or data[8:12] != b'WAVE':
        raise FormatError('not a RIFF/WAVE file')
    pos, fmt, payload = 12, None, None
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = struct.unpack_from('<I', data, pos + 4)[0]
        body = pos + 8
        if cid == b'fmt ':
            fmt = data[body:body + size]
        elif cid == b'data':
            avail = len(data) - body
            if size > avail:
                log.debug('data chunk claims %d bytes, %d present: truncating', size, avail)
                size = avail
            elif size == 0 and avail > 0 and not _plausible_chunk(data, body):
                # a streaming writer that never patched the size: the samples run to the end
                log.debug('data chunk claims 0 bytes but %d follow (no chunk header): reading to the end', avail)
                size = avail
            payload = memoryview(data)[body:body + size]
            if fmt is not None:
                break
        pos = body + size + (size & 1)
    if fmt is None or len(fmt) < 16:
        raise FormatError('WAV file has no valid fmt chunk')
    if payload is None:
        raise FormatError('WAV file has no data chunk')
    tag, channels, rate, _avg, align, bits = struct.unpack_from('<HHIIHH', fmt, 0)
    if tag == _TAG_EXTENSIBLE:
        if len(fmt) < 40:
            raise FormatError('WAVE_FORMAT_EXTENSIBLE fmt chunk is too short')
        tag = struct.unpack_from('<H', fmt, 24)[0]        # first two bytes of the SubFormat GUID
    if channels < 1 or rate < 1:
        raise FormatError('WAV file has %d channels at %d Hz' % (channels, rate))
    if tag == _TAG_PCM and bits in (8, 16, 24, 32):
        sf = 'pcm%d' % bits
    elif tag == _TAG_FLOAT and bits in (32, 64):
        sf = 'float%d' % bits
    else:
        raise FormatError('unsupported WAV encoding (format tag %d, %d bits)' % (tag, bits))
    width = bits // 8
    if align != width * channels:
        log.debug('fmt block align %d != %d; using the computed value', align, width * channels)
    frames = len(payload) // (width * channels)
    return WavInfo(rate, channels, sf, frames), payload[:frames * width * channels]


def wav_info(src: Source) -> WavInfo:
    """Format of a WAV file (path or bytes) without converting the samples."""
    return _parse(_load(src))[0]


def _decode(info: WavInfo, payload: memoryview) -> np.ndarray:
    """Samples as float64 in [-1, 1) (float formats unscaled), shape (frames, channels)."""
    n = info.frames * info.channels
    sf = info.sample_format
    raw = bytes(payload)
    if sf == 'pcm8':
        x = (np.frombuffer(raw, np.uint8, n).astype(np.float64) - 128.0) / 128.0
    elif sf == 'pcm16':
        x = np.frombuffer(raw, '<i2', n).astype(np.float64) / 32768.0
    elif sf == 'pcm24':
        b = np.frombuffer(raw, np.uint8, n * 3).reshape(n, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v >= 1 << 23, v - (1 << 24), v)
        x = v.astype(np.float64) / float(1 << 23)
    elif sf == 'pcm32':
        x = np.frombuffer(raw, '<i4', n).astype(np.float64) / float(1 << 31)
    elif sf == 'float32':
        x = np.frombuffer(raw, '<f4', n).astype(np.float64)
    else:
        x = np.frombuffer(raw, '<f8', n).astype(np.float64)
    return x.reshape(info.frames, info.channels)


def read_wav(src: Source, mono: bool = True, dtype=np.float32) -> tuple[np.ndarray, int]:
    """Read a WAV file (path or bytes). Returns ``(samples, rate)``.

    ``dtype`` float32/float64: samples scaled to [-1, 1) (float files are returned unscaled).
    ``dtype`` int16: int16 PCM values (16-bit files exactly; others rounded and clipped).
    ``mono=True`` averages all channels and returns shape (frames,); otherwise (frames, channels).
    """
    info, payload = _parse(_load(src))
    dt = np.dtype(dtype)
    if dt == np.int16 and info.sample_format == 'pcm16':
        x = np.frombuffer(bytes(payload), '<i2').reshape(info.frames, info.channels).astype(np.int16)
        if mono:
            x = x[:, 0].copy() if info.channels == 1 else \
                np.clip(np.rint(x.astype(np.float64).mean(axis=1)), -32768, 32767).astype(np.int16)
        return x, info.rate
    y = _decode(info, payload)
    if mono:
        y = y[:, 0] if info.channels == 1 else y.mean(axis=1)
    if dt == np.int16:
        return float_to_int16(y), info.rate
    if dt.kind != 'f':
        raise ValueError('read_wav dtype must be a float type or int16, not %s' % dt)
    return np.ascontiguousarray(y, dtype=dt), info.rate


def write_wav(dst: Union[str, os.PathLike, None], data: np.ndarray, rate: int,
              sample_format: str = 'pcm16', full_scale: Optional[float] = None) -> bytes:
    """Write ``data`` (shape (n,) or (n, channels)) as a WAV file and return the file bytes.

    ``full_scale``: the input value that maps to digital full scale. Default 1.0 for float input
    and 32768 for integer input (int16 PCM values; int16 written as pcm16 is copied exactly).
    PCM output is rounded to nearest and clipped; float output is written unclipped.
    ``dst`` may be None to only build the bytes."""
    if sample_format not in SAMPLE_FORMATS:
        raise ValueError('sample_format must be one of %s' % (SAMPLE_FORMATS,))
    rate = int(rate)
    if rate < 1:
        raise ValueError('sample rate must be positive')
    x = np.asarray(data)
    if x.ndim == 1:
        x = x[:, None]
    if x.ndim != 2:
        raise ValueError('WAV data must be 1-D or (frames, channels)')
    channels = x.shape[1]
    if channels < 1:
        raise ValueError('WAV data needs at least one channel')
    is_int = np.issubdtype(x.dtype, np.integer)
    fs = float(full_scale) if full_scale is not None else (32768.0 if is_int else 1.0)
    if sample_format == 'pcm16' and x.dtype == np.int16 and fs == 32768.0:
        body = np.ascontiguousarray(x, '<i2').tobytes()
    else:
        y = x.astype(np.float64) / fs
        if sample_format == 'pcm8':
            body = np.clip(np.rint(y * 128.0) + 128.0, 0, 255).astype(np.uint8).tobytes()
        elif sample_format == 'pcm16':
            body = np.clip(np.rint(y * 32768.0), -32768, 32767).astype('<i2').tobytes()
        elif sample_format == 'pcm24':
            v = np.clip(np.rint(y * float(1 << 23)), -(1 << 23), (1 << 23) - 1).astype('<i4')
            body = v.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        elif sample_format == 'pcm32':
            body = np.clip(np.rint(y * float(1 << 31)), -(1 << 31), (1 << 31) - 1).astype('<i4').tobytes()
        elif sample_format == 'float32':
            body = y.astype('<f4').tobytes()
        else:
            body = y.astype('<f8').tobytes()
    is_float = sample_format.startswith('float')
    bits = int(sample_format[5:] if is_float else sample_format[3:])
    align = channels * bits // 8
    fmt = struct.pack('<HHIIHH', _TAG_FLOAT if is_float else _TAG_PCM, channels, rate, rate * align,
                      align, bits)
    chunks = [(b'fmt ', fmt + (b'\0\0' if is_float else b''))]
    if is_float:
        chunks.append((b'fact', struct.pack('<I', x.shape[0])))
    chunks.append((b'data', body))
    payload = b''.join(cid + struct.pack('<I', len(b)) + b + (b'\0' if len(b) & 1 else b'')
                       for cid, b in chunks)
    blob = b'RIFF' + struct.pack('<I', 4 + len(payload)) + b'WAVE' + payload
    if dst is not None:
        with open(dst, 'wb') as f:
            f.write(blob)
    return blob


# ---------------------------------------------------------------------------------------------
# resampling
# ---------------------------------------------------------------------------------------------
def _kaiser(u: np.ndarray, beta: float) -> np.ndarray:
    """Kaiser window evaluated at u in [-1, 1] (0 outside)."""
    inside = np.abs(u) < 1.0
    w = np.zeros_like(u)
    w[inside] = np.i0(beta * np.sqrt(1.0 - u[inside] ** 2)) / np.i0(beta)
    return w


def _kernel(frac: np.ndarray, k: np.ndarray, scale: float, half: float, beta: float) -> np.ndarray:
    """Weights of input samples base+k for output positions base+frac: shape (len(frac), len(k))."""
    d = k[None, :] - frac[:, None]
    h = scale * np.sinc(scale * d) * _kaiser(d / half, beta)
    return h / h.sum(axis=1, keepdims=True)


def resample(x: np.ndarray, rate_in: int, rate_out: int, *, zero_crossings: int = 32,
             rolloff: float = 0.945, beta: float = 8.6) -> np.ndarray:
    """Resample ``x`` (shape (n,) or (n, channels)) from ``rate_in`` to ``rate_out`` Hz.

    Output sample m sits at input position m * rate_in / rate_out (exact rational arithmetic), so
    the output has ceil(n * rate_out / rate_in) samples and the first samples coincide. Returns
    float64 (same scale as the input)."""
    if int(rate_in) != rate_in or int(rate_out) != rate_out or rate_in <= 0 or rate_out <= 0:
        raise ValueError('sample rates must be positive integers')
    rate_in, rate_out = int(rate_in), int(rate_out)
    x = np.asarray(x, np.float64)
    if x.ndim == 2:
        return np.stack([resample(x[:, c], rate_in, rate_out, zero_crossings=zero_crossings,
                                  rolloff=rolloff, beta=beta) for c in range(x.shape[1])], axis=1)
    if x.ndim != 1:
        raise ValueError('resample expects (n,) or (n, channels) data')
    if rate_in == rate_out or len(x) == 0:
        return x.copy()
    g = math.gcd(rate_in, rate_out)
    up, down = rate_out // g, rate_in // g
    n_out = (len(x) * up + down - 1) // down
    scale = min(1.0, up / down) * rolloff           # cut-off in cycles per input sample * 2
    half = zero_crossings / scale                   # kernel half width in input samples
    kmax = int(math.ceil(half))
    k = np.arange(-kmax + 1, kmax + 1, dtype=np.float64)
    xp = np.concatenate([np.zeros(kmax), x, np.zeros(kmax + 1)])
    table = None
    if up <= 2048:                                  # one kernel row per polyphase branch
        table = _kernel(np.arange(up) / up, k, scale, half, beta)
    out = np.empty(n_out)
    chunk = max(1, (1 << 20) // len(k))
    offs = np.arange(-kmax + 1, kmax + 1) + kmax
    for s in range(0, n_out, chunk):
        m = np.arange(s, min(s + chunk, n_out), dtype=np.int64)
        num = m * down
        base, phase = num // up, num % up
        w = table[phase] if table is not None else _kernel(phase / up, k, scale, half, beta)
        out[s:s + len(m)] = np.einsum('ij,ij->i', xp[base[:, None] + offs[None, :]], w)
    return out


# ---------------------------------------------------------------------------------------------
# levels
# ---------------------------------------------------------------------------------------------
def peak_normalize(x: np.ndarray, peak: float = 0.9, full_scale: float = 1.0) -> np.ndarray:
    """Scale so that max |x| == peak * full_scale (silence is returned unchanged), float64."""
    y = np.asarray(x, np.float64)
    m = float(np.max(np.abs(y))) if y.size else 0.0
    return y.copy() if m == 0.0 else y * (peak * full_scale / m)


def rms_db(x: np.ndarray, full_scale: float = 1.0) -> float:
    """RMS level in dB relative to full scale (-inf for silence)."""
    y = np.asarray(x, np.float64) / full_scale
    ms = float(np.mean(y * y)) if y.size else 0.0
    return 10.0 * math.log10(ms) if ms > 0 else float('-inf')


def rms_normalize(x: np.ndarray, target_db: float = -20.0, full_scale: float = 1.0,
                  max_peak: Optional[float] = 0.99) -> np.ndarray:
    """Scale to an RMS of ``target_db`` dBFS; with ``max_peak`` the gain is limited so that the
    peak stays below max_peak * full_scale. float64."""
    y = np.asarray(x, np.float64)
    cur = rms_db(y, full_scale)
    if not math.isfinite(cur):
        return y.copy()
    gain = 10.0 ** ((target_db - cur) / 20.0)
    if max_peak is not None:
        pk = float(np.max(np.abs(y)))
        gain = min(gain, max_peak * full_scale / pk)
    return y * gain


def float_to_int16(x: np.ndarray, full_scale: float = 1.0) -> np.ndarray:
    """Round to nearest and clip to int16 (x * 32768 / full_scale)."""
    y = np.asarray(x, np.float64) * (32768.0 / full_scale)
    return np.clip(np.rint(y), -32768, 32767).astype(np.int16)


def int16_to_float(x: np.ndarray) -> np.ndarray:
    """int16 PCM -> float32 in [-1, 1)."""
    return (np.asarray(x, np.float32) / np.float32(32768.0)).astype(np.float32)


def trim_silence(x: np.ndarray, rate: int, threshold_db: float = -50.0, pad_ms: float = 10.0,
                 full_scale: float = 1.0, frame_ms: float = 10.0) -> np.ndarray:
    """Cut leading and trailing silence: frames (``frame_ms``) whose RMS is below ``threshold_db``
    dBFS, keeping ``pad_ms`` of margin. All-silent input gives an empty array."""
    y = np.asarray(x)
    n = max(1, int(round(rate * frame_ms / 1000.0)))
    nf = (len(y) + n - 1) // n
    if nf == 0:
        return y[:0].copy()
    f = np.zeros(nf * n)
    f[:len(y)] = np.asarray(y, np.float64) / full_scale
    level = np.mean(f.reshape(nf, n) ** 2, axis=1)
    loud = np.nonzero(level > 10.0 ** (threshold_db / 10.0))[0]
    if loud.size == 0:
        return y[:0].copy()
    pad = int(round(rate * pad_ms / 1000.0))
    a = max(0, loud[0] * n - pad)
    b = min(len(y), (loud[-1] + 1) * n + pad)
    return y[a:b].copy()
