"""Tests for voiceforge.tv.render: real renders with the ORIGINAL TruVoice engine.

* an unmodified copy renders bit-identically to the installed engine (and to the reference set);
* a patched copy also works when Windows relocates it (sapi4render --rebase);
* every speaker parameter has the effect docs/formats/truvoice.md describes, measured on the audio.

Needs Windows, sapi4render.exe and TruVoice 6.0.0.10; skipped with VOICEFORGE_FAST=1.
"""
import os
import subprocess
import unittest

import numpy as np

from voiceforge import paths, tv
from voiceforge.engines import sapi4
from voiceforge.errors import EngineError
from voiceforge.tv import engine as E

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
SENT = 'Hello, my name is Peter. I am a text to speech voice.'
LONG = 'Hello, my name is Peter. I am a text to speech voice. Is this really the way it sounds?'
FRIC = 'She sells six fresh fish, says Sue, so sassy.'


def _ok() -> bool:
    if FAST or os.name != 'nt' or not tv.stock_dll():
        return False
    try:
        return bool(sapi4.exe_path())
    except Exception:
        return False


def _supports_rebase() -> bool:
    exe = sapi4.exe_path()
    try:
        p = subprocess.run([exe], capture_output=True, timeout=30, creationflags=0x08000000)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return b'--rebase' in p.stdout + p.stderr


# ----------------------------------------------------------------------------------- analysis
def lowpass(x, rate, fc):
    X = np.fft.rfft(x)
    X[np.fft.rfftfreq(len(x), 1.0 / rate) > fc] = 0
    return np.fft.irfft(X, len(x))


def f0_track(x, rate, fmin, fmax, hop=0.005, win=0.035, vthr=0.5):
    """Normalised autocorrelation F0 (Hz; 0 = unvoiced) on a 1 kHz low-passed signal."""
    y = lowpass(x, rate, 1000.0)
    n, h = int(win * rate), int(hop * rate)
    lo, hi = int(rate / fmax), int(rate / fmin)
    out = []
    for s in range(0, len(y) - n - hi, h):
        a = y[s:s + n]
        if np.sqrt(np.mean(x[s:s + n] ** 2)) < 150:
            out.append(0.0)
            continue
        ea = np.dot(a, a)
        r = np.array([np.dot(a, y[s + k:s + k + n]) / (np.sqrt(ea * np.dot(y[s + k:s + k + n], y[s + k:s + k + n])) + 1e-9)
                      for k in range(lo, hi + 1)])
        k = int(np.argmax(r))
        out.append(rate / (k + lo) if r[k] >= vthr else 0.0)
    return np.array(out)


def median_f0(x, rate, fmin=40, fmax=260):
    t = f0_track(x, rate, fmin, fmax)
    return float(np.median(t[t > 0]))


def voiced_part(x, frac=0.3):
    env = np.array([np.sqrt(np.mean(x[i:i + 256] ** 2)) for i in range(0, len(x) - 256, 256)])
    act = np.where(env > frac * env.max())[0]
    return x[act[0] * 256:(act[-1] + 1) * 256]


def lpc(fr, order):
    r = np.correlate(fr, fr, 'full')[len(fr) - 1:len(fr) + order]
    a = np.zeros(order + 1)
    a[0] = 1.0
    e = r[0] + 1e-9
    for i in range(1, order + 1):
        k = -(r[i] + np.dot(a[1:i], r[i - 1:0:-1])) / e
        a[1:i + 1] = a[1:i + 1] + k * a[i - 1::-1][:i]
        e *= (1 - k * k)
    return a


def formants(x, rate, order=14, n_out=4):
    """Median (frequencies, bandwidths) of the LPC poles over the loudest 30 ms frames."""
    n, h = int(0.03 * rate), int(0.005 * rate)
    w = np.hamming(n)
    starts = list(range(0, len(x) - n, h))
    rms = np.array([np.sqrt(np.mean(x[s:s + n] ** 2)) for s in starts])
    F, B = [], []
    for i, s in enumerate(starts):
        if rms[i] < 0.6 * rms.max():
            continue
        roots = np.roots(lpc(x[s:s + n] * w, order))
        roots = roots[np.imag(roots) > 0.01]
        f = np.angle(roots) * rate / (2 * np.pi)
        b = -np.log(np.abs(roots)) * rate / np.pi
        o = np.argsort(f)
        f, b = f[o], b[o]
        keep = (b < 700) & (f > 120) & (f < rate / 2 - 150)
        if keep.sum() >= n_out:
            F.append(f[keep][:n_out])
            B.append(b[keep][:n_out])
    return np.median(F, axis=0), np.median(B, axis=0)


def hf_ratio_db(x, rate, fc=3000.0):
    X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / rate)
    return 10 * np.log10(X[f > fc].sum() / X.sum())


def period_marks(x, rate, f0):
    y = lowpass(x, rate, 1.8 * f0)
    T = rate / f0
    thr = 0.25 * np.abs(y).max()
    marks, i = [], 1
    while i < len(y) - 1:
        if y[i] > thr and y[i] >= y[i - 1] and y[i] >= y[i + 1]:
            j = min(len(y), i + int(0.5 * T))
            k = i + int(np.argmax(y[i:j]))
            marks.append(k)
            i = k + int(0.6 * T)
        else:
            i += 1
    return np.array(marks)


def jitter_shimmer(x, rate, f0):
    m = period_marks(x, rate, f0)
    T = np.diff(m).astype(float)
    T = T[(T > 0.5 * np.median(T)) & (T < 1.5 * np.median(T))]
    A = np.array([np.max(np.abs(x[a:b])) for a, b in zip(m[:-1], m[1:])])
    return float(np.mean(np.abs(np.diff(T))) / np.mean(T)), float(np.mean(np.abs(np.diff(A))) / np.mean(A))


def h1_h2(x, rate, f0):
    X = 20 * np.log10(np.abs(np.fft.rfft(x * np.hanning(len(x)))) + 1e-9)
    f = np.fft.rfftfreq(len(x), 1.0 / rate)
    pk = lambda c: X[(f > 0.8 * c) & (f < 1.2 * c)].max()
    return float(pk(f0) - pk(2 * f0))


def vowel_frames(plain, rate, ms=20):
    """(frames, levels in dB, periodicity) of ``plain`` after a 150 Hz high-pass, and the mask of its vowel
    frames: periodic (normalised autocorrelation peak above 0.6 at 60-400 Hz) and within 25 dB of the loudest."""
    fr, e, per = frame_stats(plain, rate, ms)
    return (per > 0.6) & (e > e.max() - 25)


def frame_stats(x, rate, ms=20):
    X = np.fft.rfft(x)
    X[np.fft.rfftfreq(len(x), 1.0 / rate) < 150] = 0
    y = np.fft.irfft(X, len(x))
    h = int(rate * ms / 1000)
    fr = y[:len(y) // h * h].reshape(-1, h)
    e = 10 * np.log10((fr ** 2).mean(axis=1) + 1e-9)
    lo, hi = int(rate / 400), int(rate / 60)
    per = []
    for f in fr:
        f = f - f.mean()
        ac = np.correlate(f, f, 'full')[len(f) - 1:]
        per.append(ac[lo:hi].max() / ac[0] if ac[0] > 1e-9 else 0.0)
    return fr, e, np.array(per)


def rms_db(x):
    return 20 * np.log10(np.sqrt(np.mean(np.asarray(x, float) ** 2)) + 1e-9)


# --------------------------------------------------------------------------------------- tests
@unittest.skipUnless(_ok(), 'needs Windows, sapi4render and TruVoice 6.0.0.10 (and not VOICEFORGE_FAST)')
class TruVoiceRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = E.TruVoiceDLL.load(tv.stock_dll())
        cls._cache = {}

    def render(self, text, slot=0, edits=None, **kw):
        d = self.base.copy()
        if edits:
            d.set_params(slot % 10, edits)
        if slot >= 10:
            d.set_phone_modes(True)
        key = (text, slot, tuple(sorted((edits or {}).items())), tuple(sorted(kw.items())))
        if key not in self._cache:
            pcm, rate = _render(text, slot, d, **kw)
            self._cache[key] = (pcm.astype(np.float64), rate)
        return self._cache[key]

    # -- identity ----------------------------------------------------------------------------
    def test_copy_renders_identically_to_installed_engine(self):
        from voiceforge.tv.render import render
        installed = tv.installed_dll()
        copy_pcm, rate = render(SENT, mode='Adult Male #1', dll=tv.stock_dll())
        self.assertEqual(rate, 11025)
        if tv.registered_dll() and tv.registered_dll() == tv.stock_dll() and sapi4.runtime_installed():
            # through the SAPI 4 enumerator and the registered engine (no --engine-dll)
            reg = sapi4.render(SENT, voice='{CA141FD0-AC7F-11D1-97A3-006008273000}')
            self.assertTrue(np.array_equal(reg.pcm, copy_pcm), 'registered engine and private copy differ')
        ref = os.path.join(paths.pack_root() or '', 'Decompiled', 'reference', 'sapi4oracle', 'tv_adult_female_1', 'hello.wav')
        if os.path.isfile(ref):
            _, rp = sapi4.read_wav(ref)
            pcm, _ = render('Hello, my name is Wanda. I am a text to speech voice.', mode=8, dll=installed)
            self.assertTrue(np.array_equal(pcm, rp), 'differs from the reference render')

    def test_unmodified_dll_object_and_saved_copy_identical(self):
        from voiceforge.tv.render import render
        import tempfile
        d = self.base.copy()
        a, _ = render(SENT, mode=3, dll=d)
        with tempfile.TemporaryDirectory() as t:
            d.set_param(3, 'jitter', 4)
            d.set_param(3, 'jitter', E.stock_params(3)['jitter'])
            p = d.save(os.path.join(t, 'copy.dll'))
            b, _ = render(SENT, mode=3, dll=p)
        self.assertTrue(np.array_equal(a, b))

    def test_relocated_load_of_patched_copy(self):
        if not _supports_rebase():
            self.skipTest('this sapi4render build has no --rebase')
        from voiceforge.tv.render import render_result
        d = self.base.copy()
        d.set_param(1, 'f1_scale', 40)
        d.rename_mode(1, name='Relocation Test, American English', speaker='Reloc')
        d.new_identity()
        a = render_result(SENT, mode=1, dll=d)
        b = render_result(SENT, mode=1, dll=d, rebase=True)
        self.assertTrue(np.array_equal(a.pcm, b.pcm))
        self.assertIn('Relocation Test', b.summary.get('voice', ''))

    def test_new_identity_enumerates_new_names_and_guids(self):
        from voiceforge.tv.render import list_modes, render
        d = self.base.copy()
        clsid = d.new_identity()
        d.rename_mode(4, name='Pirate Pete, American English', speaker='Pete')
        d.set_suffix(' (VoiceForge)')
        d.set_phone_modes(True)
        modes = list_modes(d)
        self.assertEqual(len(modes), 20)
        self.assertEqual(modes[4]['name'], 'Pirate Pete, American English (VoiceForge)')
        self.assertEqual(modes[4]['szSpeaker'], 'Pete')
        self.assertEqual(modes[4]['guid'], E.mode_guid(clsid, 4))
        self.assertEqual(modes[14]['name'], 'Pirate Pete, American English (Phone Optimized)')
        self.assertTrue(all(m['gEngineID'].upper() == clsid for m in modes))
        pcm, rate = render('Ahoy there.', mode=modes[4]['guid'], dll=d)
        ref, _ = render('Ahoy there.', mode=4, dll=self.base)
        self.assertTrue(np.array_equal(pcm, ref))             # identity does not change the sound
        pcm8, rate8 = render('Ahoy there.', mode=14, dll=d)
        self.assertEqual(rate8, 8000)

    def test_bad_arguments(self):
        from voiceforge.tv.render import render
        with self.assertRaises(ValueError):
            render(SENT, mode=0, pitch=500)
        with self.assertRaises(ValueError):
            render(SENT, mode=0, speed=20)
        with self.assertRaises(ValueError):
            render('  ')
        with self.assertRaises(KeyError):
            render(SENT, mode='No Such Voice')

    def test_pitch_and_speed_attributes(self):
        x0, r = self.render(SENT, 0)
        x1, _ = self.render(SENT, 0, pitch=150)
        self.assertGreater(median_f0(x1, r, 60, 400) / median_f0(x0, r), 1.4)
        x2, _ = self.render(SENT, 0, speed=250)
        self.assertLess(len(x2) / len(x0), 0.7)

    # -- measured parameter effects ------------------------------------------------------------
    def test_base_pitch(self):
        x0, r = self.render(LONG, 0)
        x1, _ = self.render(LONG, 0, {'base_pitch': 150})
        self.assertGreater(median_f0(x1, r, 60, 400) / median_f0(x0, r), 1.3)
        self.assertEqual(len(x1), len(x0))

    def test_base_speed(self):
        x0, r = self.render(SENT, 0)
        x1, _ = self.render(SENT, 0, {'base_speed': 75})
        self.assertGreater(len(x1) / len(x0), 1.6)

    def test_intonation(self):
        x0, r = self.render(LONG, 0)
        x1, _ = self.render(LONG, 0, {'intonation': 0})
        x2, _ = self.render(LONG, 0, {'intonation': 65535})
        f0, f1, f2 = median_f0(x0, r), median_f0(x1, r), median_f0(x2, r)
        self.assertLess(f1, 0.85 * f0)              # flatter: median falls towards the 85 Hz baseline
        self.assertGreater(f2, 1.15 * f0)

    def _formants(self, edits):
        x, r = self.render('ah', 0, edits)
        return formants(voiced_part(x), r)

    def test_formant_scales(self):
        F0, _ = self._formants(None)
        F1, _ = self._formants({'f1_scale': 30})
        self.assertAlmostEqual(F1[0] / F0[0], 1.3, delta=0.08)
        F2, _ = self._formants({'f2_scale': 30})
        self.assertAlmostEqual((F2[1] - 504) / (F0[1] - 504), 1.3, delta=0.1)     # F2 = 504 Hz + 8 Hz x code
        F3, _ = self._formants({'f3_scale': 20})
        self.assertAlmostEqual(F3[2] / F0[2], 1.2, delta=0.05)
        F4, _ = self._formants({'f4_scale': 15})
        self.assertAlmostEqual(F4[3] / F0[3], 1.15, delta=0.06)
        for f in (F1, F2, F3, F4):
            self.assertTrue(np.all(np.diff(f) > 0))

    def test_bandwidth_scales(self):
        _, B0 = self._formants(None)
        _, B1 = self._formants({'b1_scale': 100})
        self.assertGreater(B1[0] / B0[0], 1.6)
        _, B2 = self._formants({'b2_scale': 100})
        self.assertGreater(B2[1] / B0[1], 1.6)
        _, B3 = self._formants({'b3_scale': 100})
        self.assertGreater(B3[2] / B0[2], 1.5)

    def test_f5_b4_b5_change_the_output(self):
        x0, _ = self.render('ah', 0)
        for edits in ({'f5_hz': 4800}, {'b4_hz': 900}, {'b5_hz': 800}):
            x1, _ = self.render('ah', 0, edits)
            self.assertEqual(len(x1), len(x0))
            self.assertFalse(np.array_equal(x0, x1), edits)
        F0, _ = self._formants(None)
        F5, _ = formants(voiced_part(self.render('ah', 0, {'f5_hz': 4800})[0]), 11025, n_out=5)
        self.assertGreater(F5[4], 4500)

    def _vowel(self, edits):
        x, r = self.render('ahhhhhhhhhhhhh', 0, edits)
        return voiced_part(x), r

    def test_jitter_and_shimmer(self):
        x0, r = self._vowel(None)
        j0, s0 = jitter_shimmer(x0, r, 84)
        x1, _ = self._vowel({'jitter': 15})
        j1, _ = jitter_shimmer(x1, r, 84)
        self.assertGreater(j1, 3 * j0)
        x2, _ = self._vowel({'shimmer': 15})
        _, s2 = jitter_shimmer(x2, r, 84)
        self.assertGreater(s2, 3 * s0)

    def test_open_quotient(self):
        x2, r = self._vowel({'open_quotient': 2})
        x16, _ = self._vowel({'open_quotient': 16})
        self.assertGreater(h1_h2(x16, r, 84) - h1_h2(x2, r, 84), 6.0)

    def test_pulse_shape(self):
        xs, r = self._vowel({'pulse_shape': 4})
        xb, _ = self._vowel({'pulse_shape': 31})
        self.assertGreater(hf_ratio_db(xb, r) - hf_ratio_db(xs, r), 8.0)       # brighter, buzzier
        x17, _ = self._vowel(None)
        self.assertGreater(rms_db(x17) - rms_db(xs), 4.0)                     # soft pulses are quieter

    def test_aspiration(self):
        # an offset on the aspiration track: modest values add breath to /h/ and transitions, large values
        # (the level table is steep) drown even steady vowels in noise
        x0, r = self.render(SENT, 0)
        x1, _ = self.render(SENT, 0, {'aspiration': 40})
        self.assertGreater(rms_db(x1) - rms_db(x0), 2.0)
        v0, _ = self._vowel(None)
        v1, _ = self._vowel({'aspiration': 50})
        self.assertGreater(hf_ratio_db(v1, r) - hf_ratio_db(v0, r), 6.0)

    def test_voice_gain_and_whisper(self):
        v0, r = self._vowel(None)
        v1, _ = self._vowel({'voice_gain': 0})
        v2, _ = self._vowel({'voice_gain': 4000})
        self.assertGreater(rms_db(v0) - rms_db(v1), 20.0)                       # voicing source switched off
        self.assertTrue(rms_db(v1) < rms_db(v2) < rms_db(v0))
        x, _ = self.render(SENT, 9, {'voice_gain': 0, 'aspiration': 35})        # aspiration adds noise...
        self.assertGreater(rms_db(x), rms_db(self.render(SENT, 9, {'voice_gain': 0})[0]) + 3.0)
        self.assertLess(np.mean(np.abs(x) >= 32767), 0.001)                    # and it does not clip

    def test_whisper_keeps_the_vowels(self):
        # regression (round 4): the whisper of rounds 2-3 (voicing 0 + aspiration 28) left the vowels about 34 dB
        # under the plain voice, because the engine has almost no breath noise in vowels; the whisper patch makes
        # the noise follow the voicing track, so the vowels keep their level, without any periodicity left
        plain, r = self.render(SENT, 9)
        vowel = vowel_frames(plain, r)
        _, e0, _ = frame_stats(plain, r)
        old, _ = self.render(SENT, 9, {'voice_gain': 0, 'jitter': 0, 'shimmer': 0, 'aspiration': 28})
        d = self.base.copy()
        d.set_params(9, {'voice_gain': 0, 'jitter': 0, 'shimmer': 0, 'aspiration': 20})
        d.set_whisper(9)
        pcm, _ = _render(SENT, 9, d)
        new = pcm.astype(np.float64)
        n = min(len(plain), len(old), len(new)) // int(r * 0.02)
        _, eo, _ = frame_stats(old, r)
        _, en, pn = frame_stats(new, r)
        m = vowel[:n]
        self.assertLess(np.median(eo[:n][m] - e0[:n][m]), -20.0)                # the cause: vowels nearly gone
        self.assertGreater(np.median(en[:n][m] - e0[:n][m]), -6.0)              # the fix: vowels keep their level
        self.assertLess(np.median(pn[:n][m]), 0.45)                             # ... as noise (plain: about 0.7)
        self.assertGreater(np.median(frame_stats(plain, r)[2][:n][m]), 0.6)
        self.assertEqual(int(np.count_nonzero(np.abs(new) >= 32767)), 0)
        # the other modes of the same patched copy sound exactly as before
        self.assertTrue(np.array_equal(_render(SENT, 8, d)[0], self.render(SENT, 8)[0].astype(np.int16)))

    def test_tilt(self):
        xd, r = self.render(SENT, 0, {'tilt': -100})
        xb, _ = self.render(SENT, 0, {'tilt': 100})
        self.assertGreater(hf_ratio_db(xb, r) - hf_ratio_db(xd, r), 10.0)

    def test_frication_scale_and_ceiling(self):
        x0, r = self.render(FRIC, 1)
        xu, _ = self.render(FRIC, 1, {'fric_scale': 6000})
        xd, _ = self.render(FRIC, 1, {'fric_scale': -6000})
        self.assertGreater(hf_ratio_db(xu, r), hf_ratio_db(xd, r) + 3.0)
        xc, _ = self.render(FRIC, 1, {'fric_fmax': 2000})
        self.assertLess(hf_ratio_db(xc, r), hf_ratio_db(x0, r) - 1.0)
        # the engine skips fric_scale for slot 0
        a, _ = self.render(FRIC, 0)
        b, _ = self.render(FRIC, 0, {'fric_scale': 6000})
        self.assertTrue(np.array_equal(a, b))

    def test_slot0_mostly_ignores_the_frication_ceiling(self):
        # 0x10059482 skips the fric_scale reads and the first fric_fmax cap for speaker 0
        def band(x, r):
            X = np.abs(np.fft.rfft(x)) ** 2
            f = np.fft.rfftfreq(len(x), 1.0 / r)
            return 10 * np.log10(X[(f >= 3000) & (f < 5500)].sum() / X.sum())
        d1 = band(*self.render(FRIC, 1, {'fric_fmax': 2500})) - band(*self.render(FRIC, 1))
        d0 = band(*self.render(FRIC, 0, {'fric_fmax': 2500})) - band(*self.render(FRIC, 0))
        self.assertLess(d1, -2.0)
        self.assertGreater(d0, -1.5)

    def test_slot0_aspiration_reaches_every_voice_onset(self):
        # only slot 0 is patched, yet slot 3 changes in its first ~0.2 s (and nowhere after 0.3 s)
        from voiceforge.tv.render import render
        d = self.base.copy()
        d.set_param(0, 'aspiration', 40)
        a, r = self.render(SENT, 3)
        b, _ = render(SENT, mode=3, dll=d)
        self.assertEqual(len(a), len(b))
        diff = np.nonzero(a - b.astype(np.float64))[0]
        self.assertGreater(len(diff), 0)
        self.assertLess(diff[-1] / r, 0.3)
        d2 = self.base.copy()
        d2.set_param(0, 'jitter', 9)                        # other slot-0 fields stay private
        c, _ = render(SENT, mode=3, dll=d2)
        self.assertTrue(np.array_equal(a, c))

    def test_one_mode_engine(self):
        from voiceforge.tv.render import list_modes, render
        d = self.base.copy()
        d.new_identity()
        d.rename_mode(0, name='Solo Voice', speaker='Solo')
        d.set_mode_count(1)
        modes = list_modes(d)
        self.assertEqual([m['name'] for m in modes], ['Solo Voice (TruVoice)'])
        self.assertEqual(modes[0]['guid'], E.mode_guid(d.engine_clsid, 0))
        a, _ = render(SENT, mode=0, dll=d)
        b, _ = self.render(SENT, 0)
        self.assertTrue(np.array_equal(a, b))                 # count and identity do not change the sound
        # the engine itself refuses an unlisted slot (bypassing the Python check)
        from voiceforge.tv.render import _run, resolve
        p, _ = resolve(d)
        rc, _, err = _run(['render', '--engine-dll', p, '--engine-clsid', d.engine_clsid, '--voice',
                           E.mode_guid(d.engine_clsid, 3), '--text-file', __file__,
                           '--out', os.path.join(paths.work_dir(), 'truvoice', 'never.wav')], 60)
        self.assertNotEqual(rc, 0)

    def test_float_pitch_is_absolute_above_ten(self):
        a, _ = self.render(SENT, 0, pitch=150)
        b, _ = self.render(SENT, 0, pitch=150.0)
        c, _ = self.render(SENT, 0, pitch=150 / 85.0)
        self.assertTrue(np.array_equal(a, b))
        self.assertTrue(np.array_equal(a, c))

    def test_tags_approximate_the_attributes(self):
        # docs/formats/truvoice.md section 4: the .acs values (attributes) are exact, the tags close
        bs = chr(92)
        x, r = self.render(SENT, 1, pitch=85, speed=100)
        y, _ = self.render(bs + 'Pit=85' + bs + ' ' + bs + 'Spd=100' + bs + ' ' + SENT, 1)
        z, _ = self.render(bs + 'Pit=85' + bs + bs + 'Spd=100' + bs + SENT, 1)
        self.assertEqual(len(x), len(y))
        self.assertTrue(np.array_equal(y, z))                  # spaced and joined forms are the same
        self.assertLess(abs(median_f0(x, r, 50, 300) - median_f0(y, r, 50, 300)), 8.0)

    def test_phone_optimized_twin(self):
        x, r = self.render(SENT, 10)
        self.assertEqual(r, 8000)
        x8, r8 = self.render(SENT, 18)
        self.assertGreater(median_f0(x8, r8, 100, 450), 1.5 * median_f0(x, r))

    def test_extremes_do_not_crash(self):
        hi = {p.key: p.hi for p in E.PARAMS}
        hi['fric_scale'] = 0                          # with F3 at +45 % raised consonant noise is crash tier
        lo = {p.key: p.lo for p in E.PARAMS}
        for slot in (1, 8):
            for edits in (hi, lo):
                x, r = self.render('She sells sixty-six sea shells, 1234! Ahh, eee, ooh?', slot, edits)
                self.assertGreater(len(x), r)


def _render(text, slot, d, **kw):
    from voiceforge.tv.render import render
    return render(text, mode=slot, dll=d, **kw)


class NoEngineTest(unittest.TestCase):
    def test_missing_dll_is_a_clear_error(self):
        from voiceforge.tv.render import resolve
        with self.assertRaises(EngineError):
            resolve(os.path.join(os.path.dirname(__file__), 'no_such_tv_enua.dll'))

    def test_available_reports_dict(self):
        a = tv.available()
        self.assertIn('ok', a)
        self.assertIn('why', a)


if __name__ == '__main__':
    unittest.main()
