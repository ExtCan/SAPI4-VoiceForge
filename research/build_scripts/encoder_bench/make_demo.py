"""B3 demo + measurement run: parameter sweeps, presets, adaptation, unit replacement.

Writes WAVs and measurements.json to Decompiled/demo/B3 (all renders by the original engine)."""
import json
import os
import sys
import time

import numpy as np

from voiceforge import wavio
from voiceforge.ms import MSVoice, analysis as A, encoder as E, presets as P, transform as T
from voiceforge.engines import sapi4

OUT = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\demo\B3'
REF = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\reference\sapi4oracle'
SR = 22050
TEXT = "We were away a year ago. The quick brown fox jumps over the lazy dog, and my mother is really nice."
HELD_OUT = "Please call Stella. Ask her to bring these things with her from the store."
what = sys.argv[1:] or ['sweep', 'presets', 'adapt', 'replace']
os.makedirs(OUT, exist_ok=True)
meas_path = os.path.join(OUT, 'measurements.json')
M = json.load(open(meas_path)) if os.path.isfile(meas_path) else {}


def save():
    json.dump(M, open(meas_path, 'w'), indent=1, default=float)


def wav(path, x):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wavio.write_wav(path, np.asarray(x, np.int16), SR)


def measure(x, x0):
    fm, fm0 = A.formants(x, SR), A.formants(x0, SR)
    return {'f0_ratio': A.f0_stats(x, SR, fmin=35)['median'] / A.f0_stats(x0, SR, fmin=35)['median'],
            'warp': A.envelope_warp_factor(x0, x, SR),
            'bw_ratio': [b / b0 for b, b0 in zip(fm['bw'][:3], fm0['bw'][:3])],
            'tilt_change': A.spectral_tilt(x, SR) - A.spectral_tilt(x0, SR),
            'centroid_hz': [A.spectral_centroid(x0, SR), A.spectral_centroid(x, SR)],
            'level_change_db': A.active_level_db(x, SR) - A.active_level_db(x0, SR),
            'duration_ratio': A.active_duration(x, SR) / A.active_duration(x0, SR),
            'hnr_1k5_4k5_change_db': A.hnr_db(x, SR, band=(1500, 4500)) - A.hnr_db(x0, SR, band=(1500, 4500)),
            'shimmer_db': [A.period_perturbation(x0, SR)['shimmer_db'], A.period_perturbation(x, SR)['shimmer_db']],
            'peak': int(np.abs(x).max())}


voices = {n: MSVoice.stock(n) for n in ('sam', 'mary', 'mike')}
base = {n: sapi4.render_voice_file(v.clone(name='VF Base'), TEXT).pcm.astype(np.float64) for n, v in voices.items()}

if 'sweep' in what:
    sweep = [('sam', dict(pitch_scale=0.5, period_scale=1.0)), ('sam', dict(pitch_scale=0.5)),
             ('sam', dict(pitch_scale=0.7)), ('sam', dict(pitch_scale=1.4)),
             ('sam', dict(pitch_scale=2.0, period_scale=1.0)), ('sam', dict(pitch_scale=2.0)),
             ('mary', dict(pitch_scale=0.6)), ('mike', dict(pitch_scale=1.6)),
             ('sam', dict(formant_shift=0.8)), ('sam', dict(formant_shift=0.9)), ('sam', dict(formant_shift=1.1)),
             ('sam', dict(formant_shift=1.2)), ('sam', dict(formant_shift=1.4)),
             ('sam', dict(formant_shift=0.9, formant_method='lsf')), ('sam', dict(formant_shift=1.1, formant_method='lsf')),
             ('sam', dict(formant_shift=1.2, formant_method='lsf')),
             ('mary', dict(formant_shift=0.85)), ('mike', dict(formant_shift=1.15)),
             ('sam', dict(bandwidth_scale=0.5)), ('sam', dict(bandwidth_scale=0.7)), ('sam', dict(bandwidth_scale=1.5)),
             ('sam', dict(bandwidth_scale=2.0)),
             ('sam', dict(tilt_db_per_oct=-4.0)), ('sam', dict(tilt_db_per_oct=4.0)),
             ('sam', dict(excitation_eq=[(250, -6.0), (2500, 6.0)])),
             ('sam', dict(breathiness=0.5)), ('sam', dict(breathiness=1.0)), ('mary', dict(breathiness=1.0)),
             ('sam', dict(roughness=0.3)), ('sam', dict(roughness=0.6)), ('sam', dict(roughness=1.0)),
             ('sam', dict(speed_scale=0.7)), ('sam', dict(speed_scale=1.5)), ('sam', dict(speed_scale=2.5)),
             ('sam', dict(duration_scale_by_class={'vowel': 1.5})),
             ('sam', dict(loudness_db=-6.0)), ('sam', dict(loudness_db=3.0))]
    rows = []
    for vn, kw in sweep:
        t = time.time()
        nv, rep = T.apply_design(voices[vn], T.VoiceDesign(name='VF Sweep', **kw), return_report=True)
        td = time.time() - t
        x = sapi4.render_voice_file(nv, TEXT).pcm.astype(np.float64)
        m = measure(x, base[vn])
        rep.pop('base_guid', None), rep.pop('guid', None)
        rows.append({'voice': vn, 'design': kw, 'design_seconds': td, 'measured': m, 'report': rep})
        tag = '_'.join('%s%s' % (k[:6], v if not isinstance(v, (list, dict)) else 'x') for k, v in kw.items())
        if len(rows) % 3 == 0:
            wav(os.path.join(OUT, 'sweep', '%s_%s.wav' % (vn, tag)), x)
        print(vn, kw, {k: (np.round(v, 3).tolist() if isinstance(v, (list, float)) else v) for k, v in m.items()}, '%.1fs' % td, flush=True)
    # variants (Mike)
    names = ['telephone', 'radio', 'megaphone', 'tinny', 'muffled', 'pipe', 'robot', 'robot2', 'hall', 'stadium', 'space', 'whisper', 'monotone']
    nv = T.apply_design(voices['mike'], T.VoiceDesign(name='VF FX', keep_variants=False,
                                                       variants=[{'name': '{name} ' + n, 'effects': [n]} for n in names]))
    x0 = sapi4.render_voice_file(nv, TEXT).pcm.astype(np.float64)
    var_rows = []
    for n in names:
        x = sapi4.render_voice_file(nv, TEXT, variant='VF FX ' + n).pcm.astype(np.float64)
        bl = [A.band_level_db(x, SR, lo, hi) - A.band_level_db(x0, SR, lo, hi) for lo, hi in ((0, 300), (300, 3400), (3400, 11025))]
        fs = A.f0_stats(x, SR)
        var_rows.append({'effect': n, 'band_change_db': bl, 'level_change_db': A.active_level_db(x, SR) - A.active_level_db(x0, SR),
                         'f0_median': fs['median'], 'f0_p5_p95': [fs['p5'], fs['p95']], 'voiced_frac': fs['voiced_frac'],
                         'records': [e['kind'] + ('[%d]' % len(e['coefs']) if 'coefs' in e else '') for e in nv.variant('VF FX ' + n)['effects']]})
        wav(os.path.join(OUT, 'variants', 'mike_%s.wav' % n), x)
        print(var_rows[-1], flush=True)
    fs0 = A.f0_stats(x0, SR)
    M['sweep'] = rows
    M['variants'] = {'base_f0_median': fs0['median'], 'base_f0_p5_p95': [fs0['p5'], fs0['p95']], 'rows': var_rows}
    save()

if 'presets' in what:
    pr = {}
    for name in P.names():
        info = P.PRESET_INFO[name]
        b = info['base']
        t = time.time()
        nv = T.apply_design(voices[b], P.get(name, name='VF %s' % name.title().replace('-', ' ')))
        td = time.time() - t
        d = os.path.join(OUT, 'presets', name)
        nv.save(os.path.join(d, 'vf_%s.vce' % name.replace('-', '_')))
        x = sapi4.render_voice_file(nv, TEXT).pcm.astype(np.float64)
        wav(os.path.join(d, 'voice.wav'), x)
        row = {'base': b, 'design_seconds': td, 'measured': measure(x, base[b]), 'name': nv.name, 'guid': nv.guid,
               'variants': [v['mode_name'] for v in nv.variants]}
        if info['mode'] != 'voice':
            vn = info['mode'].replace('{name}', nv.name)
            y = sapi4.render_voice_file(nv, TEXT, variant=vn).pcm.astype(np.float64)
            wav(os.path.join(d, 'variant.wav'), y)
            row['variant'] = {'name': vn, 'level_change_db': A.active_level_db(y, SR) - A.active_level_db(base[b], SR),
                              'peak': int(np.abs(y).max())}
        pr[name] = row
        print(name, {k: (np.round(v, 3).tolist() if isinstance(v, (float, list)) else v) for k, v in row['measured'].items()}, row.get('variant'), flush=True)
    M['presets'] = pr
    save()

if 'adapt' in what:
    recs = []
    for n in ('hello', 'pangram', 'digits'):
        x, sr = wavio.read_wav(os.path.join(REF, 'ms_mary', n + '.wav'), dtype=np.int16)
        recs.append((x, sr, json.load(open(os.path.join(REF, 'ms_mary', n + '.json'), encoding='utf-8'))['text']))
    modes = (('global', dict(per_class=False)), ('global+per_class', dict()),
             ('global+per_class+replace_units', dict(replace_units=True)))
    res = M.get('adapt', {})
    for mode, kw in modes:
        if mode in res and 'only_missing' in what:
            continue
        t = time.time()
        v, rep = E.adapt_voice(voices['sam'], recs, name='VF Sam as Mary', **kw)
        td = time.time() - t
        xs = sapi4.render_voice_file(voices['sam'].clone(name='VF Sam'), HELD_OUT).pcm.astype(np.float64)
        xm = sapi4.render_voice_file(voices['mary'].clone(name='VF Mary'), HELD_OUT).pcm.astype(np.float64)
        xa = sapi4.render_voice_file(v, HELD_OUT).pcm.astype(np.float64)
        d = os.path.join(OUT, 'adapt', mode.replace('+', '_'))
        v.save(os.path.join(d, 'vf_sam_as_mary.vce'))
        wav(os.path.join(d, 'held_out_adapted.wav'), xa)
        wav(os.path.join(OUT, 'adapt', 'held_out_sam.wav'), xs)
        wav(os.path.join(OUT, 'adapt', 'held_out_mary.wav'), xm)
        held = {k: E._measure(x, SR) for k, x in (('sam', xs), ('mary', xm), ('adapted', xa))}
        held['warp_mary_vs_sam'] = A.envelope_warp_factor(xs, xm, SR, lo=0.7, hi=1.5)
        held['warp_mary_vs_adapted'] = A.envelope_warp_factor(xa, xm, SR, lo=0.7, hi=1.5)
        held['cepstral_distance_sam_mary'] = E._align(xs, xm, SR)[1]
        held['cepstral_distance_adapted_mary'] = E._align(xa, xm, SR)[1]
        rep.pop('design_report', None)
        res[mode] = {'seconds': td, 'report': rep, 'held_out': held}
        print(mode, '%.0fs' % td, json.dumps(held, default=float)[:900], flush=True)
    M['adapt'] = res
    save()

if 'replace' in what:
    text = 'Keep it. Please keep the green leaf.'
    sam, mary = voices['sam'], voices['mary']
    r0 = sapi4.render_voice_file(sam.clone(name='VF Sam'), text, dump_segments=True)
    rm = sapi4.render_voice_file(mary.clone(name='VF Mary'), text, dump_segments=True)
    s_iy = [s for s in r0.segments.segments if s.name == 'IY1']
    m_iy = [s for s in rm.segments.segments if s.name == 'IY1']
    items = {}
    for s, m in zip(s_iy, m_iy):
        items.setdefault(s.unit, (E.decode_unit(mary, mary.inventory.units[m.unit]), SR))
    v, rep = E.replace_units(sam, items, name='VF Sam with Mary IY')
    r1 = sapi4.render_voice_file(v, text, dump_segments=True)
    wav(os.path.join(OUT, 'replace', 'sam_stock.wav'), r0.pcm)
    wav(os.path.join(OUT, 'replace', 'sam_with_mary_iy.wav'), r1.pcm)
    wav(os.path.join(OUT, 'replace', 'mary_stock.wav'), rm.pcm)
    rows = []
    for s0, s1, m in zip(s_iy, [s for s in r1.segments.segments if s.name == 'IY1'], m_iy):
        new = r1.pcm[s1.offset:s1.end].astype(np.float64)
        old = r0.pcm[s0.offset:s0.end].astype(np.float64)
        e_new, e_old = A.lpc_envelope_db(new, SR), A.lpc_envelope_db(old, SR)
        e_m = A.lpc_envelope_db(E.decode_unit(mary, mary.inventory.units[m.unit]), SR)

        def dist(p, q):
            return float(np.sqrt(np.mean(((p - p.mean()) - (q - q.mean()))[10:400] ** 2)))
        rows.append({'unit': s0.unit, 'mary_unit': m.unit, 'segment': [s1.offset, s1.end],
                     'env_dist_new_to_mary_db': dist(e_new, e_m), 'env_dist_new_to_old_sam_db': dist(e_new, e_old),
                     'env_dist_old_sam_to_mary_db': dist(e_old, e_m),
                     'formants_new': A.formants(new, SR)['freq'][:3], 'formants_old': A.formants(old, SR)['freq'][:3]})
        print(rows[-1], flush=True)
    first = min(s.offset for s in s_iy)
    M['replace'] = {'text': text, 'units': rep, 'segments': rows,
                    'identical_before_first_replaced_segment': bool(np.array_equal(r0.pcm[:first], r1.pcm[:first])),
                    'first_replaced_offset': first}
    save()
