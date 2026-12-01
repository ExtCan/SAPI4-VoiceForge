"""Waveform, spectrogram and LSF-track drawings on Tk canvases (numpy only).

The spectrogram is turned into an RGB array and handed to Tk as a binary PPM image
(:func:`rgb_photo`); waveforms and tracks are canvas polylines, so they follow the theme colours.
Every ``draw_*`` function clears the canvas first and keeps a reference to its PhotoImage on the
canvas (Tk drops images that Python no longer references).
"""
from __future__ import annotations

import tkinter as tk
from typing import Dict, List, Optional, Sequence

import numpy as np

__all__ = ['rgb_photo', 'colormap', 'spectrogram_db', 'spectrogram_rgb', 'draw_waveform', 'draw_spectrogram',
           'draw_lsf_tracks', 'draw_message', 'waveform_columns']

# anchor colours of the spectrogram map (dark blue -> purple -> orange -> pale yellow)
_ANCHORS_DARK = [(0.00, (8, 10, 30)), (0.30, (58, 24, 110)), (0.55, (170, 45, 110)), (0.78, (245, 120, 60)),
                 (1.00, (252, 245, 190))]
_ANCHORS_LIGHT = [(0.00, (255, 255, 255)), (0.25, (200, 214, 245)), (0.50, (96, 120, 220)), (0.75, (60, 30, 140)),
                  (1.00, (20, 6, 40))]


def colormap(dark: bool = True, n: int = 256) -> np.ndarray:
    """An (n, 3) uint8 colour table for spectrogram levels 0..n-1."""
    anchors = _ANCHORS_DARK if dark else _ANCHORS_LIGHT
    xs = np.array([a[0] for a in anchors])
    cols = np.array([a[1] for a in anchors], np.float64)
    t = np.linspace(0, 1, n)
    out = np.stack([np.interp(t, xs, cols[:, k]) for k in range(3)], axis=1)
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def rgb_photo(rgb: np.ndarray, master: Optional[tk.Misc] = None) -> tk.PhotoImage:
    """A Tk PhotoImage of an (H, W, 3) uint8 array."""
    a = np.ascontiguousarray(np.asarray(rgb, np.uint8))
    if a.ndim != 3 or a.shape[2] != 3:
        raise ValueError('expected an (H, W, 3) array')
    h, w = a.shape[:2]
    data = b'P6\n%d %d\n255\n' % (w, h) + a.tobytes()
    return tk.PhotoImage(master=master, data=data, format='PPM')


def spectrogram_db(pcm: np.ndarray, rate: int, n_fft: int = 256, hop: int = 32) -> np.ndarray:
    """(frames, n_fft/2) magnitude spectrogram in dB (Hann window)."""
    x = np.asarray(pcm, np.float64)
    if len(x) < n_fft:
        x = np.concatenate([x, np.zeros(n_fft - len(x))])
    frames = 1 + (len(x) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(frames)[:, None]
    mag = np.abs(np.fft.rfft(x[idx] * np.hanning(n_fft), axis=1))[:, :n_fft // 2]
    return 20.0 * np.log10(mag + 1e-3)


def spectrogram_rgb(pcm: np.ndarray, rate: int, width: int, height: int, dark: bool = True,
                    floor_db: float = 70.0, max_hz: Optional[float] = None) -> np.ndarray:
    """An (height, width, 3) image of the spectrogram, low frequencies at the bottom."""
    db = spectrogram_db(pcm, rate)
    top = float(db.max()) if db.size else 0.0
    q = np.clip((db - (top - floor_db)) / floor_db, 0.0, 1.0)            # frames x bins
    bins = q.shape[1]
    if max_hz:
        bins = max(2, min(bins, int(round(bins * max_hz / (rate / 2.0)))))
        q = q[:, :bins]
    # resample to width x height (nearest in time, linear in frequency)
    fi = np.clip((np.arange(width) + 0.5) * q.shape[0] / float(width), 0, q.shape[0] - 1).astype(int)
    rows = np.linspace(bins - 1, 0, height)
    lo = np.floor(rows).astype(int)
    hi = np.minimum(lo + 1, bins - 1)
    fr = rows - lo
    img = q[fi][:, lo] * (1 - fr) + q[fi][:, hi] * fr                   # width x height
    lut = colormap(dark)
    return lut[np.clip((img.T * 255).astype(int), 0, 255)]


def waveform_columns(pcm: np.ndarray, width: int) -> np.ndarray:
    """(width, 2) min/max of the samples falling into each pixel column (scaled to -1..1)."""
    x = np.asarray(pcm, np.float64) / 32768.0
    n = len(x)
    out = np.zeros((max(1, width), 2))
    if n == 0:
        return out
    edges = np.linspace(0, n, width + 1).astype(int)
    for i in range(width):
        a, b = edges[i], max(edges[i] + 1, edges[i + 1])
        seg = x[a:min(b, n)]
        if seg.size:
            out[i] = (seg.min(), seg.max())
    return out


def _size(canvas: tk.Canvas) -> tuple:
    canvas.update_idletasks()
    w = max(int(canvas.winfo_width()), int(float(canvas.cget('width') or 0)), 60)
    h = max(int(canvas.winfo_height()), int(float(canvas.cget('height') or 0)), 40)
    if w <= 60 and canvas.winfo_width() <= 1:
        w = int(float(canvas.cget('width') or 400))
    if h <= 40 and canvas.winfo_height() <= 1:
        h = int(float(canvas.cget('height') or 120))
    return w, h


def caption(canvas: tk.Canvas, text: str, colors: Dict[str, str], x: int = 6, y: int = 4) -> int:
    """Draw a small caption at (x, y) on a box of the plot background, so traces never strike it
    through; returns the y just below the caption."""
    item = canvas.create_text(x, y, text=text, anchor='nw', fill=colors['plot_text'], font='VFSmall')
    try:
        x0, y0, x1, y1 = canvas.bbox(item)
    except (TypeError, ValueError, tk.TclError):
        return y + 14
    box = canvas.create_rectangle(x0 - 3, y0 - 1, x1 + 3, y1 + 1, fill=colors['plot_bg'], outline='')
    canvas.tag_lower(box, item)
    return int(y1) + 2


def draw_message(canvas: tk.Canvas, text: str, colors: Dict[str, str]) -> None:
    """Clear the canvas and centre a short message on it."""
    canvas.delete('all')
    w, h = _size(canvas)
    canvas.configure(background=colors['plot_bg'])
    canvas.create_text(w // 2, h // 2, text=text, fill=colors['plot_text'], font='VFSmall')


def draw_waveform(canvas: tk.Canvas, pcm: np.ndarray, rate: int, colors: Dict[str, str],
                  marks: Sequence[int] = (), title: str = '') -> None:
    """Waveform of int16 ``pcm`` with optional sample ``marks`` (frame starts) as faint lines."""
    canvas.delete('all')
    canvas.configure(background=colors['plot_bg'])
    w, h = _size(canvas)
    if pcm is None or not len(pcm):
        draw_message(canvas, 'no audio', colors)
        return
    mid = h / 2.0
    canvas.create_line(0, mid, w, mid, fill=colors['plot_grid'])
    n = len(pcm)
    for m in marks:
        x = (float(m) / n) * w
        canvas.create_line(x, 4, x, h - 4, fill=colors['plot_grid'])
    cols = waveform_columns(pcm, w)
    amp = (h / 2.0 - 6) / max(1e-6, float(np.max(np.abs(cols))) or 1.0) if np.max(np.abs(cols)) > 0 else 1.0
    amp = min(amp, (h / 2.0 - 6) / 0.05)
    pts: List[float] = []
    for i, (lo, hi) in enumerate(cols):
        pts.extend((i, mid - hi * amp, i, mid - lo * amp))
    if len(pts) >= 4:
        canvas.create_line(*pts, fill=colors['plot_fg'], width=1)
    label = title or '%.0f ms' % (1000.0 * n / float(rate))
    caption(canvas, label, colors)


def draw_spectrogram(canvas: tk.Canvas, pcm: np.ndarray, rate: int, colors: Dict[str, str], dark: bool,
                     max_hz: Optional[float] = None) -> None:
    """Spectrogram image of ``pcm`` filling the canvas, with kHz labels."""
    canvas.delete('all')
    canvas.configure(background=colors['plot_bg'])
    w, h = _size(canvas)
    if pcm is None or not len(pcm):
        draw_message(canvas, 'no audio', colors)
        return
    top_hz = float(max_hz or rate / 2.0)
    img = rgb_photo(spectrogram_rgb(pcm, rate, w, h, dark=dark, max_hz=top_hz), master=canvas)
    canvas.create_image(0, 0, image=img, anchor='nw')
    canvas._vf_image = img                       # keep a reference
    step = 2000 if top_hz > 6000 else 1000
    for f in range(step, int(top_hz), step):
        y = h - (f / top_hz) * h
        canvas.create_text(4, y, text='%d kHz' % (f // 1000), anchor='w', fill='#d0d0d0' if dark else '#404040',
                           font='VFSmall')


def draw_lsf_tracks(canvas: tk.Canvas, track: dict, rate: int, colors: Dict[str, str], max_hz: Optional[float] = None) -> None:
    """The LSF frequencies (Hz) of every frame of a unit as lines over time, voiced frames solid,
    plus the F0 contour in the second colour (right-hand scale, 0..400 Hz)."""
    canvas.delete('all')
    canvas.configure(background=colors['plot_bg'])
    w, h = _size(canvas)
    lsf = np.asarray(track.get('lsf_hz') or [], np.float64)
    if lsf.ndim != 2 or not lsf.size:
        draw_message(canvas, 'no LSF frames', colors)
        return
    top = float(max_hz or rate / 2.0)
    nf = lsf.shape[0]
    # the caption gets its own strip at the top; the tracks use the space below it
    y_top = caption(canvas, 'LSF tracks (blue, 0-%d kHz)   F0 (pink, 0-400 Hz)' % int(top // 1000), colors) + 2
    span = max(10.0, h - 4 - y_top)
    xs = np.linspace(8, w - 8, nf) if nf > 1 else np.array([w / 2.0])
    for f in range(1000, int(top), 1000):
        y = h - 4 - (f / top) * span
        canvas.create_line(0, y, w, y, fill=colors['plot_grid'])
    for k in range(lsf.shape[1]):
        ys = h - 4 - np.clip(lsf[:, k] / top, 0, 1) * span
        if nf > 1:
            canvas.create_line(*np.column_stack([xs, ys]).ravel().tolist(), fill=colors['plot_fg'], width=1)
        else:
            canvas.create_oval(xs[0] - 2, ys[0] - 2, xs[0] + 2, ys[0] + 2, outline=colors['plot_fg'])
    f0 = np.asarray(track.get('f0_hz') or [], np.float64)
    if f0.size == nf and np.any(f0 > 0):
        ys = h - 4 - np.clip(f0 / 400.0, 0, 1) * span
        seg: List[float] = []
        for x, y, v in zip(xs, ys, f0 > 0):
            if v:
                seg.extend((x, y))
            elif len(seg) >= 4:
                canvas.create_line(*seg, fill=colors['plot_fg2'], width=2)
                seg = []
            else:
                seg = []
        if len(seg) >= 4:
            canvas.create_line(*seg, fill=colors['plot_fg2'], width=2)
