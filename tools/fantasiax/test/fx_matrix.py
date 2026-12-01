"""Fantasia X integration matrix: every live effect and every preset through the real engine stack.

For each base voice (default: Microsoft Sam, Mary, Mike and L&H TruVoice Adult Male #1) and each
item -- every ``voiceforge.fx`` effect (the two whose defaults are neutral get audible settings),
two extra chains, every ``voiceforge.fx`` preset, and four pass-through checks -- this renders
through ``sapi4render --engine-dll FantasiaX.dll`` (``voiceforge.fantasiax.render``: no registry,
nothing installed) and checks:

* pass-through items (``[]``, ``passthrough``, ``latency_test`` 777 and 1563 samples): PCM
  byte-identical to the dry base render and every Visual / WordPosition / BookMark at the same
  stream position;
* effect items: PCM vs ``voiceforge.fx.apply(dry render, chain, seed)`` (the numpy reference,
  offline and latency-free) within the live tolerance (``voiceforge.fantasiax.live_parity_problem``:
  at most 0.1 % of the samples differ, each by 1 LSB or by one bitcrush quantizer step in a run no
  longer than the crusher's hold -- near-ties of the 32-bit CRT; README.md "Parity"); event
  positions identical to the dry render;
* lip-sync against the audio itself: for every phone start (a speech Visual event) the lag that
  best aligns the wet log-energy envelope with the dry one in a local window (positive = the wet
  audio is later). Without Fantasia X's latency compensation this lag would equal the chain's
  latency; the matrix also computes that counterfactual to show the measure is sensitive.

Usage (from the VoiceForge folder; needs Windows, the original engines and sapi4render.exe)::

    py -X utf8 tools/fantasiax/test/fx_matrix.py [--dll PATH] [--voices sam,mary,mike,truvoice_m1]
                                                [--only substr,...] [--workers 4] [--out results.json]

Prints a summary (failures, per-voice lip-sync statistics) and writes every measurement as JSON.
The base engines must be deterministic (checked: two dry renders are compared first).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import logging
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))
from voiceforge import fantasiax as fxx, fx            # noqa: E402
from voiceforge.engines import sapi4                   # noqa: E402

log = logging.getLogger('fx_matrix')

TEXT = r'Hello there. \Mrk=7\ How are you today? \Pau=300\ Fine, thanks. And you?'
VOICES = ('sam', 'mary', 'mike', 'truvoice_m1')
PASS = [('pass: empty chain', []), ('pass: passthrough', [{'effect': 'passthrough'}]),
        ('pass: latency_test 777', [{'effect': 'latency_test', 'samples': 777}]),
        ('pass: latency_test 1563', [{'effect': 'latency_test', 'samples': 1563}])]
#: settings for effects whose defaults change nothing
AUDIBLE = {'pitch_shift': {'semitones': 5.0},
           'eq': {'low_gain': 6.0, 'mid_gain': -6.0, 'high_gain': 9.0, 'lowcut': 120.0, 'highcut': 6000.0}}
EXTRA = [('chain pitch -7 formant +3', [{'effect': 'pitch_shift', 'semitones': -7.0, 'formant': 3.0}]),
         ('chain pitch+3 chorus echo reverb', [{'effect': 'pitch_shift', 'semitones': 3.0}, {'effect': 'chorus'},
                                               {'effect': 'echo'}, {'effect': 'reverb'}])]


def items() -> list:
    """(label, chain) of every item of the matrix."""
    out = list(PASS)
    out += [('effect %s' % n, [dict({'effect': n}, **AUDIBLE.get(n, {}))]) for n in fx.EFFECTS]
    out += EXTRA
    out += [('preset %s' % n, fx.preset_chain(n)) for n in fx.PRESETS]
    return out


def positioned(ev: dict) -> list:
    """Visual / WordPosition / BookMark with their stream positions (bm_pos for TruVoice, exact
    qTimeStamp for Microsoft voices) and payloads."""
    keys = {'Visual': ('ipa', 'engine', 'mouth'), 'WordPosition': ('byte_offset', 'char_offset'), 'BookMark': ('mark',)}
    return [(e['src'], e['type'], e.get('stream_pos')) + tuple(json.dumps(e.get(k), sort_keys=True) for k in keys[e['type']])
            for e in ev['events'] if e['src'] in ('tts', 'buf') and e['type'] in keys]


def env_db(pcm: np.ndarray, sr: int, hop_ms: float = 1.0, win_ms: float = 10.0) -> tuple:
    """Log-energy envelope (dB) with ``hop_ms`` frames over ``win_ms`` windows; returns (env, hop)."""
    hop = max(1, int(round(sr * hop_ms / 1000)))
    win = max(hop, int(round(sr * win_ms / 1000)))
    x = pcm.astype(np.float64)
    if len(x) < win:
        return np.zeros(0), hop
    c = np.concatenate([[0.0], np.cumsum(x * x)])
    starts = np.arange(0, len(x) - win + 1, hop)
    return 10 * np.log10((c[starts + win] - c[starts]) / win + 1.0), hop


def local_lags_ms(ev: dict, dry: np.ndarray, wet: np.ndarray, sr: int, before_ms: int = 40, after_ms: int = 80,
                  max_ms: int = 100) -> list:
    """Per speech Visual event: the lag (ms, positive = wet later, within +-max_ms) that maximises the
    Pearson correlation of the wet envelope with the dry one in [event - before, event + after]."""
    a, hop = env_db(dry, sr)
    b, _ = env_db(wet, sr)
    n = min(len(a), len(b))
    a = np.maximum(a[:n], a[:n].max() - 50.0)
    b = np.maximum(b[:n], b[:n].max() - 50.0)
    ms = hop * 1000.0 / sr
    pre, post, lim = int(before_ms / ms), int(after_ms / ms), int(max_ms / ms)
    out, seen = [], set()
    for e in ev['events']:
        if e['src'] != 'tts' or e['type'] != 'Visual' or (e.get('engine') or {}).get('ch') in (' ', '', None):
            continue
        f = (e.get('stream_pos', 0) // 2) // hop
        if f in seen or f - pre - lim < 0 or f + post + lim > n:
            continue
        seen.add(f)
        x = a[f - pre:f + post]
        if x.std() < 1.0:
            continue
        x = (x - x.mean()) / x.std()
        best, lag = -np.inf, 0
        for k in range(-lim, lim + 1):
            y = b[f - pre + k:f + post + k]
            if y.std() < 1e-6:
                continue
            v = float(np.dot(x, (y - y.mean()) / y.std()))
            if v > best:
                best, lag = v, k
        out.append(round(lag * ms, 1))
    return out


def analyse(label: str, chain: list, base_key: str, dry, dll: str, seed: int = 1) -> dict:
    """Render one item through Fantasia X and measure it against the dry render."""
    cfg = fxx.FantasiaXConfig()
    m = cfg.add_mode(base_key, chain=chain, name='%s (Fantasia X: %s)' % (base_key, label), seed=seed, extreme=True)
    t0 = time.time()
    r = fxx.render(cfg, TEXT, mode=m.name, dll=dll)
    sr = dry.rate
    res = {'voice': base_key, 'item': label, 'sec': round(time.time() - t0, 2), 'n': int(len(r.pcm)),
           'len_same': len(r.pcm) == len(dry.pcm), 'latency': fxx.chain_latency(chain, sr),
           'events_same': positioned(r.events) == positioned(dry.events), 'n_events': len(positioned(dry.events))}
    if label.startswith('pass:'):
        res['bytes_identical'] = bool(res['len_same'] and r.pcm.tobytes() == dry.pcm.tobytes())
        res['ok'] = bool(res['bytes_identical'] and res['events_same'])
        return res
    ref = fx.apply(dry.pcm, sr, fxx.normalize_chain(chain), seed=seed)
    if res['len_same']:
        d = np.abs(r.pcm.astype(np.int32) - ref.astype(np.int32))
        idx = np.nonzero(d)[0]
        res.update(max_abs_diff=int(d.max()), n_diff=int(len(idx)),
                   parity_ok=bool(d.max() <= 1 and len(idx) <= fxx.LIVE_MAX_DIFF_FRACTION * len(d)))
        # a quantizer near-tie of the x86 build (32-bit CRT transcendentals differ by 1 ulp from the
        # 64-bit ones numpy uses): one bitcrush step, runs no longer than the crusher's hold
        problem = fxx.live_parity_problem(r.pcm, ref, chain, sr)
        res['x86_near_tie'] = bool(not res['parity_ok'] and not problem)
        if problem:
            res['parity_problem'] = problem
    else:
        res['parity_ok'] = res['x86_near_tie'] = False
    res['changed_vs_dry'] = not np.array_equal(r.pcm, dry.pcm)
    lat = res['latency']
    res['local_lags_ms'] = local_lags_ms(r.events, dry.pcm, r.pcm, sr)
    if lat:
        late = np.concatenate([np.zeros(lat, np.int16), r.pcm[:len(r.pcm) - lat]])
        res['local_lags_uncompensated_ms'] = local_lags_ms(r.events, dry.pcm, late, sr)
    res['ok'] = bool((res['parity_ok'] or res['x86_near_tie']) and res['events_same'] and res['changed_vs_dry'])
    return res


def summary(results: list, rates: dict) -> list:
    """Human-readable summary lines."""
    lines = []
    pas = [r for r in results if r['item'].startswith('pass:')]
    eff = [r for r in results if not r['item'].startswith('pass:') and 'error' not in r]
    lines.append('pass-through renders: %d, byte-identical with identical events: %d' % (len(pas), sum(r['ok'] for r in pas)))
    lines.append('effect/preset renders: %d; sample-exact vs numpy: %d; within the parity tolerance: %d; '
                 'events at their dry positions: %d; audibly changed: %d' % (
                     len(eff), sum(r.get('n_diff') == 0 for r in eff), sum(r['parity_ok'] for r in eff),
                     sum(r['events_same'] for r in eff), sum(r['changed_vs_dry'] for r in eff)))
    for r in eff:
        if r.get('n_diff'):
            lines.append('   not sample-exact: %-12s %-34s %d of %d samples differ, max %d%s' % (
                r['voice'], r['item'], r['n_diff'], r['n'], r['max_abs_diff'],
                ' (isolated x86 near-tie: accepted)' if r.get('x86_near_tie') else ''))
    for r in results:
        if 'error' in r:
            lines.append('   ERROR %s %s: %s' % (r['voice'], r['item'], r['error']))
    for v in dict.fromkeys(r['voice'] for r in eff):
        rs = [r for r in eff if r['voice'] == v]
        sr = rates[v]
        med = [float(np.median(r['local_lags_ms'])) for r in rs if r['local_lags_ms']]
        allw = [x for r in rs for x in r['local_lags_ms']]
        lat_rs = [r for r in rs if r['latency'] and r.get('local_lags_uncompensated_ms')]
        hit = sum(abs(np.median(r['local_lags_uncompensated_ms']) - r['latency'] * 1000.0 / sr) <= 5 for r in lat_rs)
        lines.append('%-12s phone-start energy lag wet vs dry: per-render medians %+.1f..%+.1f ms, %d/%d phone windows '
                     'within 5 ms; uncompensated it would be the latency (%s ms) for %d/%d renders' % (
                         v, min(med), max(med), sum(abs(x) <= 5 for x in allw), len(allw),
                         '/'.join(str(x) for x in sorted({round(r['latency'] * 1000.0 / sr) for r in lat_rs})), hit, len(lat_rs)))
    return lines


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description='Every live effect and preset through FantasiaX.dll vs voiceforge.fx.')
    ap.add_argument('--dll', help='FantasiaX.dll to test (default: tools/fantasiax/FantasiaX.dll).')
    ap.add_argument('--voices', default=','.join(VOICES), help='Stock base keys, comma separated.')
    ap.add_argument('--only', default='', help='Only items whose label contains one of these substrings (comma separated).')
    ap.add_argument('--workers', type=int, default=4, help='Renders running at the same time.')
    ap.add_argument('--out', help='JSON file for every measurement.')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    dll = os.path.abspath(a.dll) if a.dll else fxx.dll_path(build=False)
    info = fxx.dll_info(dll)
    log.info('DLL %s (fxdsp %s, SHA-256 %s)', dll, info['fxdsp'], info['sha256'][:16])
    todo = items()
    if a.only:
        keys = [k.strip().lower() for k in a.only.split(',') if k.strip()]
        todo = [it for it in todo if any(k in it[0].lower() for k in keys)]
    tv = fxx._registered(fxx.TRUVOICE_ENGINE_CLSID)          # noqa: SLF001 - read-only registry lookup
    dry, rates = {}, {}
    for key in a.voices.split(','):
        b = fxx.stock_base(key)
        kw = {'engine_dll': tv} if b['kind'] == 'truvoice' else {}
        dry[key] = sapi4.render(TEXT, voice=b['mode_guid'], events=True, **kw)
        again = sapi4.render(TEXT, voice=b['mode_guid'], events=True, **kw)
        rates[key] = dry[key].rate
        log.info('base %-12s %5d Hz %6d samples; deterministic: pcm %s, events %s', key, dry[key].rate, len(dry[key].pcm),
                 np.array_equal(dry[key].pcm, again.pcm), positioned(dry[key].events) == positioned(again.events))
    results = []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max(1, a.workers)) as ex:
        futs = {ex.submit(analyse, lab, ch, key, dry[key], dll): (lab, key) for key in dry for lab, ch in todo}
        for f in cf.as_completed(futs):
            lab, key = futs[f]
            try:
                results.append(f.result())
            except Exception as e:      # noqa: BLE001 - report every failure, keep going
                results.append({'voice': key, 'item': lab, 'ok': False, 'error': '%s: %s' % (type(e).__name__, e)})
    order = [lab for lab, _ in todo]
    results.sort(key=lambda r: (list(dry).index(r['voice']), order.index(r['item'])))
    for line in summary(results, rates):
        log.info('%s', line)
    log.info('%d/%d renders ok in %.0f s', sum(1 for r in results if r.get('ok')), len(results), time.time() - t0)
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            json.dump({'dll': dll, 'sha256': info['sha256'], 'text': TEXT, 'results': results}, f, indent=1)
    return 0 if all(r.get('ok') for r in results) else 1


if __name__ == '__main__':
    sys.exit(main())
