"""Render demos of every effect and preset with the original voices and measure them.

    py -m voiceforge.fx.demo --out DIR [--voices Sam,Mary,Mike,TruVoice] [--wav presets|all|none] [--text "..."]

For each voice it renders the sentence with the original engine (with word/phone events), applies
every preset and every effect at its defaults, writes ``<voice>_<name>.wav`` (``--wav``)
and measures each result: level change, spectral-centroid change, median pitch change, voiced
fraction, loudness-modulation rate and the streaming latency. ``metrics.json`` and a Markdown
table (``metrics.md``) are written to DIR. Renders of the original voices are for listening on
this machine only (never commit them).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import time
from typing import Any

import numpy as np

from .. import wavio
from . import EFFECTS, PRESETS, apply, events_from_render, latency, preset_chain
from . import measure as M

log = logging.getLogger('voiceforge.fx.demo')

DEFAULT_TEXT = 'Hello there. I am a talking computer, and today I will try something new.'


def render_voice(voice: str, text: str) -> tuple[np.ndarray, int, list]:
    """``(int16 pcm, rate, events)`` from the original engine."""
    if voice.lower() == 'truvoice':
        from ..tv import render as tvr
        r = tvr.render_result(text, mode=0, events=True)
    else:
        from ..engines import sapi4
        r = sapi4.render(text, voice=voice, events=True, dump_segments=True)
    return np.asarray(r.pcm, dtype=np.int16), int(r.rate), events_from_render(r)


def _median_pitch(y: np.ndarray, sr: int) -> float:
    t, f = M.f0_acf(y, sr, fmax=600.0, win_s=0.03)
    v = f[f > 0]
    return float(np.median(v)) if len(v) else 0.0


def _mod_rate(y: np.ndarray, sr: int) -> float:
    t, e = M.envelope(y, sr, 0.005)
    if len(e) < 64:
        return 0.0
    e = e - np.mean(e)
    E = np.abs(np.fft.rfft(e * np.hanning(len(e))))
    fr = np.fft.rfftfreq(len(e), 0.005)
    band = (fr > 2.0) & (fr < 15.0)
    return float(fr[band][np.argmax(E[band])]) if band.any() else 0.0


def measure_pair(x: np.ndarray, y: np.ndarray, sr: int) -> dict[str, Any]:
    """Metrics of output ``y`` relative to input ``x``."""
    p0, p1 = _median_pitch(x, sr), _median_pitch(y, sr)
    return {
        'level_db': round(M.rms_db(y) - M.rms_db(x), 1),
        'centroid_ratio': round(M.spectral_centroid(y, sr) / max(1.0, M.spectral_centroid(x, sr)), 2),
        'pitch_cents': round(1200.0 * math.log2(p1 / p0), 0) if p0 > 0 and p1 > 0 else None,
        'voiced': round(M.voiced_fraction(y, sr), 2),
        'mod_hz': round(_mod_rate(y, sr), 1),
        'clipped': round(float(np.mean(np.abs(y.astype(np.int32)) >= 32767)), 4),
    }


def run(out: str, voices: list[str], text: str, wav: str = 'presets') -> dict:
    """``wav``: 'presets' (originals + presets), 'all' (also every effect) or 'none'."""
    os.makedirs(out, exist_ok=True)
    results: dict = {'text': text, 'voices': {}}
    for v in voices:
        try:
            x, sr, ev = render_voice(v, text)
        except Exception as e:          # an engine missing on this machine
            log.warning('cannot render %s: %s', v, e)
            continue
        res: dict = {'rate': sr, 'seconds': round(len(x) / sr, 2), 'voiced': round(M.voiced_fraction(x, sr), 2),
                     'pitch_hz': round(_median_pitch(x, sr), 1), 'items': {}}
        if wav != 'none':
            wavio.write_wav(os.path.join(out, '%s_original.wav' % v), x, sr)
        items = [('preset: ' + n, preset_chain(n)) for n in PRESETS] + [('effect: ' + n, [{'effect': n}]) for n in EFFECTS]
        for label, chain in items:
            t0 = time.time()
            y = apply(x, sr, chain, events=ev)
            dt = time.time() - t0
            m = measure_pair(x, y, sr)
            m['latency_ms'] = round(1000.0 * latency(chain, sr) / sr, 1)
            m['cpu_x_realtime'] = round((len(x) / sr) / max(dt, 1e-6), 1)
            res['items'][label] = m
            if wav == 'all' or (wav == 'presets' and label.startswith('preset')):
                fn = '%s_%s.wav' % (v, label.split(': ', 1)[1].replace(' ', '_').replace('/', '-'))
                wavio.write_wav(os.path.join(out, fn), y, sr)
        results['voices'][v] = res
        log.info('%s done (%d items)', v, len(items))
    with open(os.path.join(out, 'metrics.json'), 'w', encoding='utf-8') as f:
        json.dump(results, f, indent=1)
    with open(os.path.join(out, 'metrics.md'), 'w', encoding='utf-8') as f:
        f.write(markdown(results))
    return results


def markdown(results: dict) -> str:
    """One table per voice: item, level change, centroid ratio, pitch change, voiced fraction,
    modulation rate, latency."""
    lines = []
    for v, res in results['voices'].items():
        lines.append('### %s (%d Hz, %.1f s, median pitch %.0f Hz, voiced %.0f %%)\n'
                     % (v, res['rate'], res['seconds'], res['pitch_hz'], 100 * res['voiced']))
        lines.append('| item | level dB | centroid x | pitch cents | voiced | mod Hz | latency ms |')
        lines.append('|---|---:|---:|---:|---:|---:|---:|')
        for k, m in res['items'].items():
            lines.append('| %s | %+.1f | %.2f | %s | %.2f | %.1f | %.0f |' % (
                k, m['level_db'], m['centroid_ratio'], '-' if m['pitch_cents'] is None else '%+.0f' % m['pitch_cents'],
                m['voiced'], m['mod_hz'], m['latency_ms']))
        lines.append('')
    return '\n'.join(lines)


def main(argv: Any = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', required=True, help='folder for the WAVs and metrics')
    ap.add_argument('--voices', default='Sam,Mary,Mike,TruVoice', help='comma-separated voices (Sam, Mary, Mike, TruVoice)')
    ap.add_argument('--text', default=DEFAULT_TEXT, help='sentence to render')
    ap.add_argument('--wav', choices=('presets', 'all', 'none'), default='presets',
                    help='which results to write as WAV (presets = the originals and every preset)')
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    run(args.out, [v.strip() for v in args.voices.split(',') if v.strip()], args.text, wav=args.wav)
    return 0


if __name__ == '__main__':
    sys.exit(main())
