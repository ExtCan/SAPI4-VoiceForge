"""Tests for voiceforge.sing.render and voiceforge.sing.dsp: singing with the old voices.

* DSP on synthetic signals (YIN + refinement, PSOLA pitch/time, silence splitting): always.
* Microsoft voices, 'exact' path (needs the pack's stock voices, no engine): for Sam, Mary and
  Mike the measured F0 of every measurable note is within +-20 cents of the note and every vowel
  starts within +-20 ms of its beat; the PCM re-renders bit-identically from the timeline's
  segments with the bit-exact back end; every segment stays inside the back end's stretch limit.
* L&H TruVoice / TTS3000 and the Microsoft 'engine' path: need the original engines (skipped
  without them and with VOICEFORGE_FAST=1).

Lyrics in these tests are original filler lines (no published lyrics).
Run: ``py -X utf8 -m unittest tests.test_sing_render -v``
"""
import importlib
import json
import math
import os
import unittest

import numpy as np

from voiceforge.errors import FormatError, ValidationError
from voiceforge.sing import dsp, melodies
from voiceforge.sing.melody import Melody, Note, cents, midi_to_hz, parse_notation

R = importlib.import_module('voiceforge.sing.render')   # the package re-exports a render() function
FAST = os.environ.get('VOICEFORGE_FAST') == '1'
LINE = 'old machines can sing again every note from start to end'
_VOICES = {}


def ms_voice(name):
    if name not in _VOICES:
        try:
            from voiceforge.ms.voice import MSVoice
            _VOICES[name] = MSVoice.stock(name)
        except (OSError, KeyError, ValueError) as e:
            _VOICES[name] = e
    v = _VOICES[name]
    if isinstance(v, Exception):
        raise unittest.SkipTest('stock voice %s not available: %s' % (name, v))
    return v


def pulse_train(f0, sr, seconds, formant=700.0, bw=120.0):
    """A glottal-pulse train through one resonance (deterministic)."""
    n = int(seconds * sr)
    x = np.zeros(n)
    t = 0.0
    while t < n:
        x[int(t)] = 1.0
        t += sr / (f0(t / sr) if callable(f0) else f0)
    r = math.exp(-math.pi * bw / sr)
    a1, a2 = 2 * r * math.cos(2 * math.pi * formant / sr), -r * r
    y = np.zeros(n)
    for i in range(n):
        y[i] = x[i] + a1 * (y[i - 1] if i else 0.0) + a2 * (y[i - 2] if i > 1 else 0.0)
    return y / np.abs(y).max() * 12000.0


class DSP(unittest.TestCase):
    def test_measure_f0(self):
        sr = 22050
        for f in (65.4, 98.0, 147.0, 220.0, 392.0):
            x = pulse_train(f, sr, 0.3)
            m = dsp.measure_f0(x, sr, 0.0, 0.3, fmin=f / 1.8, fmax=f * 1.8)
            self.assertLess(abs(cents(m, f)), 6.0, f)        # the pulse train itself jitters by half a sample
        x = pulse_train(150.0, sr, 0.07)                       # a 70 ms vowel
        self.assertLess(abs(cents(dsp.measure_f0(x, sr, 0, 0.07, fmin=80, fmax=270), 150.0)), 5.0)
        noise = np.random.default_rng(1).normal(0, 3000, sr // 4)
        self.assertEqual(dsp.measure_f0(noise, sr, 0, 0.25, fmin=80, fmax=300), 0.0)
        self.assertEqual(dsp.measure_f0(np.zeros(100), sr), 0.0)
        t, f0 = dsp.f0_track(pulse_train(120.0, sr, 0.2), sr)
        self.assertGreater(np.mean(np.abs(f0[f0 > 0] - 120.0) < 2.0), 0.9)

    def test_psola_pitch_and_time(self):
        sr = 11025
        x = pulse_train(110.0, sr, 0.5)
        n = len(x)
        y = dsp.psola(x, sr, n, [0, n], [0, n], lambda pos: 165.0)
        self.assertEqual(len(y), n)
        self.assertLess(abs(cents(dsp.measure_f0(y, sr, 0.05, 0.45, fmin=90, fmax=300), 165.0)), 10.0)
        z = dsp.psola(x, sr, 2 * n, [0, 2 * n], [0, n], None)      # twice as long, same pitch
        self.assertEqual(len(z), 2 * n)
        self.assertLess(abs(cents(dsp.measure_f0(z, sr, 0.1, 0.9, fmin=60, fmax=200), 110.0)), 10.0)
        rms = lambda a: float(np.sqrt(np.mean(a ** 2)))            # noqa: E731
        self.assertLess(abs(20 * math.log10(rms(z[n // 2:3 * n // 2]) / rms(x[n // 4:3 * n // 4]))), 3.0)
        self.assertEqual(len(dsp.psola(np.zeros(0), sr, 50, [0, 50], [0, 0])), 50)

    def test_fx_bridge(self):
        sr = 11025
        x = pulse_train(110.0, sr, 0.4)
        y = dsp.fx_psola(x, sr, lambda pos: 140.0)
        if y is None:
            self.skipTest('voiceforge.fx is not available (the built-in PSOLA is used)')
        self.assertEqual(len(y), len(x))
        self.assertLess(abs(cents(dsp.measure_f0(y, sr, 0.1, 0.35, fmin=80, fmax=250), 140.0)), 15.0)

    def test_split_and_trim(self):
        sr = 11025
        rng = np.random.default_rng(3)
        floor = rng.normal(0, 30, sr * 3)                           # a noise floor, as in TruVoice's pauses
        x = floor.copy()
        spans = [(0.2, 0.6), (1.2, 1.5), (2.2, 2.8)]
        for a, b in spans:
            x[int(a * sr):int(b * sr)] += pulse_train(120.0, sr, b - a)
        got = dsp.split_on_silence(x, sr, 3, min_gap=0.3)
        self.assertIsNotNone(got)
        for (a, b), (ga, gb) in zip(spans, got):
            self.assertLess(abs(ga / sr - a), 0.03)
            self.assertLess(abs(gb / sr - b), 0.03)
        self.assertIsNone(dsp.split_on_silence(x, sr, 5, min_gap=0.3))
        t = dsp.trim_silence(x[:int(0.9 * sr)], sr)
        self.assertLess(abs(len(t) / sr - 0.4), 0.03)
        f = dsp.fade(np.ones(100), 10, 20)
        self.assertLess(f[0], 0.1)
        self.assertLess(f[-1], 0.1)
        self.assertEqual(f[50], 1.0)


class Plumbing(unittest.TestCase):
    def test_params_and_errors(self):
        keys = {p['key'] for p in R.PARAMS}
        self.assertTrue({'transpose', 'vibrato_cents', 'vibrato_rate', 'glide', 'consonant_scale', 'volume',
                         'vowel', 'a4'} <= keys)
        for p in R.PARAMS:
            self.assertTrue(p['help'] and len(p['help']) > 20, p['key'])
        m = melodies.get('scale')
        with self.assertRaises(ValidationError):
            R.render('sam', m, vibrato_cents=500)
        with self.assertRaises(TypeError):
            R.render('sam', m, wobble=1)
        with self.assertRaises(ValidationError):
            R.render('sam', m, vowel='K')
        with self.assertRaises(ValueError):
            R.render('sam', m, engine='magic')
        with self.assertRaises(FormatError):
            R.resolve_singer('no such voice at all')
        with self.assertRaises(FormatError):
            R.render('truvoice', m, engine='exact')
        with self.assertRaises(TypeError):
            R.render('sam', 'C4 D4')
        with self.assertRaises(ValidationError):
            R.render('sam', Melody([Note(60, 0, -1)]))
        self.assertEqual(R.resolve_singer('tts3000:eng/female').kind, 'tts3000')
        self.assertEqual(R.resolve_singer('truvoice:Adult Female #2').character.voice, 'Adult Female #2')

    def test_choose_transpose(self):
        m = parse_notation('C4 D4 E4 G4 A4')
        self.assertEqual(R.choose_transpose(m, 60.0, 160.0, 100.0, 'auto'), -24)
        s = R.choose_transpose(m, 60.0, 160.0, 100.0, 'fit')
        self.assertTrue(all(60.0 <= 440 * 2 ** ((n.pitch + s - 69) / 12) <= 160.0 for n in m.notes))
        self.assertEqual(R.choose_transpose(m, 60.0, 160.0, None, 5), 5)
        with self.assertRaises(ValueError):
            R.choose_transpose(m, 60.0, 160.0, None, 'up')

    def test_truvoice_range_has_a_floor(self):
        """Round 4, item 9: TruVoice Adult Male #2 (Peedy, base pitch 50 Hz) sang the C-major scale at C1-C2
        (33-65 Hz, 'transposed by -36'). The range now starts at TRUVOICE_SING_FLOOR_HZ: the scale goes to
        C2-C3. A voice whose range is above the floor keeps it as it was; TTS3000 has no floor."""
        from unittest import mock
        scale = parse_notation('C4 D4 E4 F4 G4 A4 B4 C5')

        def rng(kind, hz):
            with mock.patch.object(R, '_lh_natural_hz', return_value=hz):
                return R.voice_range(R.resolve_singer('%s:%s' % (kind, 'Adult Male #2' if kind == 'truvoice'
                                                                  else 'eng/male')))
        peedy = rng('truvoice', 50.0)
        self.assertGreaterEqual(peedy['low_hz'], R.TRUVOICE_SING_FLOOR_HZ)
        self.assertGreaterEqual(peedy['high'] - peedy['low'], 12)
        self.assertTrue(peedy['low'] <= peedy['sweet'] <= peedy['high'])
        shift = R.choose_transpose(scale, peedy['low_hz'], peedy['high_hz'], midi_to_hz(peedy['sweet']), 'auto')
        self.assertEqual(shift, -24)                                     # C2-C3, not C1-C2 (-36)
        # Adult Male #1 (base 85 Hz) only loses the notes under the floor; a female voice is unchanged
        m1 = rng('truvoice', 85.0)
        c = int(round(R.hz_to_midi(85.0)))
        self.assertEqual((m1['high'], m1['sweet']), (c + 14, c + 4))
        self.assertGreaterEqual(m1['low_hz'], R.TRUVOICE_SING_FLOOR_HZ)
        c = int(round(R.hz_to_midi(208.0)))
        self.assertEqual({k: rng('truvoice', 208.0)[k] for k in ('low', 'high', 'sweet')},
                         {'low': c - 10, 'high': c + 14, 'sweet': c + 4})
        c = int(round(R.hz_to_midi(50.0)))
        self.assertEqual(rng('tts3000', 50.0)['low'], c - 10)


class MicrosoftExact(unittest.TestCase):
    """The 'exact' path: no engine needed, only the pack's voice files."""

    def setUp(self):
        from tests.test_sing_lyrics import need_frontend
        need_frontend(self)

    def check(self, name, mel_name, n_notes, **kw):
        v = ms_voice(name)
        mel = melodies.get(mel_name)
        mel.notes = mel.notes[:n_notes]
        pcm, sr, tl = R.render(v, mel, text=LINE, underflow='repeat', overflow='drop', phones_source='python',
                               **kw)
        self.assertEqual(pcm.dtype, np.int16)
        self.assertEqual(sr, 22050)
        self.assertEqual(tl.engine, 'exact')
        self.assertEqual(len(tl.notes), n_notes)
        rep = R.verify(pcm, sr, tl)
        measured = [r for r in rep['notes'] if r['cents'] is not None]
        self.assertGreaterEqual(len(measured), 0.85 * n_notes, '%s %s: %s' % (name, mel_name, rep))
        self.assertLessEqual(rep['max_abs_cents'], 20.0, '%s %s: %s' % (name, mel_name, rep['notes']))
        # the exact path's own timeline is ground truth (bit-exact back end): every vowel's voicing
        # starts within 20 ms of its beat
        self.assertLessEqual(rep['max_abs_planned_onset_ms'], 20.0)
        self.assertEqual(rep['clamped_periods'], 0, '%s %s' % (name, mel_name))
        # onsets measured from the audio: pitch crossings within 20 ms; voicing onsets after an
        # unvoiced consonant are a coarser measurement (YIN frames of ~2 periods; docs/SINGING.md)
        self.assertGreater(rep['n_onsets'], 0, '%s %s' % (name, mel_name))
        rows = [(r['name'], r['onset_ms'], r['onset_method']) for r in rep['notes'] if r['onset_ms'] is not None]
        for _, ms, how in rows:
            self.assertLessEqual(abs(ms), 20.0 if how == 'pitch' else 70.0, '%s %s: %s' % (name, mel_name, rows))
        # bit-exact: the segments (and the smooth walks held notes are cut from) are the whole story
        self.assertTrue(np.array_equal(tl.synthesizer(v).render_pcm(tl.segments), pcm))
        # every segment within the back end's stretch limit (voiced x3, unvoiced x2)
        ctx = R._MSContext(v)
        ctx.virtual = {uid: tl.unit_periods(v, uid) for uid in tl.walks}
        for s in tl.segments:
            if s.unit:
                self.assertLessEqual(ctx.predict_len(s), ctx.max_len(s.unit, min(s.f0)) + 1)
        return v, pcm, sr, tl, rep

    def test_sam(self):
        self.check('sam', 'twinkle', 16)
        self.check('sam', 'mountain_king', 14)

    def test_mary(self):
        self.check('mary', 'funeral_march', 11)
        self.check('mary', 'mountain_king', 14)

    def test_mike(self):
        self.check('mike', 'ode_to_joy', 16)

    def test_timeline(self):
        v, pcm, sr, tl, rep = self.check('mike', 'scale', 8)
        self.assertEqual([n['name'] for n in tl.notes][:3], ['C3', 'D3', 'E3'])        # auto: one octave down
        self.assertEqual(tl.transpose, -12)
        self.assertTrue(all(a['start'] <= b['start'] for a, b in zip(tl.words, tl.words[1:])))
        self.assertEqual([w['text'] for w in tl.words][:3], ['old', 'machines', 'can'])
        self.assertTrue(all(0 <= ph['start'] <= ph['end'] <= tl.duration + 1e-6 for ph in tl.phones))
        self.assertAlmostEqual(tl.duration, len(pcm) / sr)
        d = json.loads(tl.to_json())
        self.assertEqual(d['format'], 'voiceforge.sing.timeline/1')
        self.assertEqual(len(d['segments']), len(tl.segments))
        ls = tl.lip_sync()
        self.assertEqual(set(ls), {'words', 'phones'})
        self.assertEqual(tl.melody.notes[0].pitch, 48)

    def test_long_notes_chain_units(self):
        from voiceforge.ms.smoothloop import VIRTUAL_BASE
        from voiceforge.ms.synth import Synthesizer
        v = ms_voice('sam')
        mel = parse_notation('T=60 C3/1 G2/2. A2/4 C3/1', title='long')          # 4 s and 3 s notes
        for smooth in (0, 50):
            pcm, sr, tl = R.render(v, mel, transpose=0, smoothness=smooth)       # "ah"
            rep = R.verify(pcm, sr, tl)
            self.assertLessEqual(rep['max_abs_cents'], 10.0, rep['notes'])
            self.assertLessEqual(rep['max_abs_onset_ms'] or 0.0, 20.0)
            self.assertGreater(len([s for s in tl.segments if s.unit]), 12)      # chained sustain segments
            self.assertAlmostEqual(tl.notes[-1]['vowel_end'] - tl.notes[-1]['vowel_start'], 4.0, delta=0.05)
            pieces = [s.unit for s in tl.segments if s.unit >= VIRTUAL_BASE]
            if smooth:
                # round 4, item 8: a held note is one smooth walk over its sustain unit, cut into the segments
                self.assertGreater(len(pieces), 12)
                self.assertEqual(sorted(pieces), sorted(tl.walks))
                self.assertLessEqual(len({id(tl.walks[u]["walk"]) for u in pieces}), len(tl.notes))  # a walk per note
                self.assertTrue(np.array_equal(tl.synthesizer(v).render_pcm(tl.segments), pcm))
                d = json.loads(tl.to_json())
                self.assertEqual(len(d['walks']), len(pieces))
            else:
                # smoothness 0 is the singer of 1.2.0: copies of the sustain unit, re-rendered by the plain back end
                self.assertEqual(pieces, [])
                self.assertTrue(np.array_equal(Synthesizer(v).render_pcm(tl.segments), pcm))

    def test_options(self):
        v = ms_voice('mary')
        mel = parse_notation('T=80 G3/2 A3/2 B3/2 G3/2')
        base = R.render(v, mel, text='la _ la la', phones_source='python', transpose=0)
        vib = R.render(v, mel, text='la _ la la', phones_source='python', vibrato_cents=40, vibrato_rate=5.5,
                       vibrato_delay=0.1, transpose=0)
        self.assertLess(abs(len(base[0]) - len(vib[0])), 0.02 * 22050)          # a few periods differ
        self.assertFalse(np.array_equal(base[0], vib[0]))
        self.assertTrue(base[2].notes[1]['melisma'])
        _, f = dsp.f0_track(vib[0][int(vib[2].notes[0]['vowel_start'] * 22050):
                                   int(vib[2].notes[0]['vowel_end'] * 22050)], 22050, fmin=130, fmax=300)
        st = 1200 * np.log2(f[f > 0] / vib[2].notes[0]['target_hz'])
        self.assertGreater(np.ptp(st), 30.0)                                       # it wobbles
        self.assertLess(abs(np.median(st)), 15.0)                                  # around the note
        quiet = R.render(v, mel, text='la la la la', phones_source='python', volume=0.5, transpose=0)
        self.assertLess(np.abs(quiet[0].astype(float)).max(), 0.6 * np.abs(base[0].astype(float)).max())
        up = R.render(v, mel, text='la la la la', phones_source='python', transpose=3)
        self.assertEqual(up[2].transpose, 3)
        tuned = R.render(v, mel, phones_source='python', a4=415.0, vowel='OW1', transpose=0)
        self.assertAlmostEqual(tuned[2].notes[0]['target_hz'], 196.0 * 415 / 440, places=1)

    def test_whisper_variant_and_range(self):
        v = ms_voice('sam')
        r = R.voice_range(v)
        self.assertLess(r['low'], r['high'])
        self.assertTrue(60 <= r['median_hz'] <= 160)
        mel = parse_notation('T=120 E2/4 G2 A2 B2')
        if any(x.get('mode_name', '').lower().find('whisper') >= 0 for x in v.variants + v.embedded_variants):
            name = next(x['mode_name'] for x in v.variants + v.embedded_variants if 'whisper' in x['mode_name'].lower())
            pcm, sr, tl = R.render(v, mel, text='hush hush hush hush', phones_source='python', variant=name)
            self.assertGreater(len(pcm), 0)


@unittest.skipIf(FAST, 'VOICEFORGE_FAST=1: no engine runs')
class Engines(unittest.TestCase):
    """PSOLA on the L&H engines and the Microsoft 'engine' path (original DLLs, Windows)."""

    def setUp(self):
        from tests.test_sing_lyrics import need_frontend
        need_frontend(self)

    def lh(self, voice):
        try:
            sg = R.resolve_singer(voice)
            from voiceforge import character
            ok = character.get_backend(sg.kind).available()
        except Exception as e:
            self.skipTest('%s not available: %s' % (voice, e))
        if not ok.get('ok'):
            self.skipTest('%s not available: %s' % (voice, ok.get('why')))
        mel = melodies.get('twinkle')
        mel.notes = mel.notes[:12]
        pcm, sr, tl = R.render(voice, mel, text=LINE, phones_source='python', underflow='repeat')
        self.assertEqual(tl.engine, 'psola')
        rep = R.verify(pcm, sr, tl)
        self.assertGreaterEqual(rep['n_measured'] - rep['n_unvoiced'], 10, rep)
        self.assertLessEqual(rep['max_abs_cents'], 25.0, rep['notes'])
        self.assertLess(np.abs(pcm.astype(float)).max(), 32767)
        return tl

    def test_truvoice(self):
        self.lh('truvoice:Adult Male #1')

    def test_tts3000(self):
        self.lh('tts3000:eng/female')

    def test_ms_engine_path(self):
        try:
            from voiceforge.engines import sapi4
            if not sapi4.available():
                raise RuntimeError('sapi4render unavailable')
        except Exception as e:
            self.skipTest(str(e))
        v = ms_voice('mike')
        mel = melodies.get('scale')
        mel.notes = mel.notes[:6]
        pcm, sr, tl = R.render(v, mel, engine='engine', text='one two three four five six', phones_source='python')
        self.assertEqual(tl.engine, 'engine')
        self.assertIn('\\Pit=', tl.tagged_text)
        rep = R.verify(pcm, sr, tl)
        self.assertLessEqual(rep['max_abs_cents'], 25.0, rep['notes'])
        self.assertLessEqual(rep['max_abs_onset_ms'], 60.0, rep['notes'])
        txt = R.tagged_text(R._prepare(mel, 'one two three four five six', {'phones_source': 'python'}), v, -12)
        self.assertEqual(txt.count('\\Pit='), 6)


if __name__ == '__main__':
    unittest.main()
