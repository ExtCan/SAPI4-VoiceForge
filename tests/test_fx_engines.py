"""Effects measured on real renders of the ORIGINAL engines: Microsoft Sam / Mary / Mike
(msttssyn.dll through sapi4render) and L&H TruVoice (tv_enua.dll), with the engines' own word
and phone events.

* pitch shifting lands on target, autotune snaps to the scale, monotone holds the note;
* sing puts each word on the next melody note (word events from the engine);
* every preset produces sane audio (not silent, no NaN, little clipping);
* the C library matches numpy on these renders, also with bitcrush before a pitch effect and for
  the emotion styles (the whole-utterance engine) (when the test DLL is available);
* the fitted octave (monotone, sing) stays in the voice's register on fricative-initial sentences.

Pitch is measured with voiceforge.fx.measure.f0_acf, cross-checked with the effects' tracker
(frames where both agree within 30 cents count as reliable). Skipped with VOICEFORGE_FAST=1 or
when the engines / sapi4render are missing.
"""
import os
import unittest

import numpy as np

from tests import streaming_chain
from voiceforge import fx, paths, tv
from voiceforge.fx import measure as M
from voiceforge.fx import native

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
TEXT = 'Hello there. I am a talking computer, and today I will try something new.'
_cache = {}


def _ms_ok() -> bool:
    if FAST or os.name != 'nt':
        return False
    try:
        from voiceforge.engines import sapi4
        return sapi4.available() and bool(paths.stock_ms_voice_dirs())
    except Exception:
        return False


def _tv_ok() -> bool:
    if FAST or os.name != 'nt':
        return False
    try:
        from voiceforge.engines import sapi4
        return bool(tv.stock_dll()) and bool(sapi4.exe_path())
    except Exception:
        return False


def render(voice, text=TEXT):
    if (voice, text) not in _cache:
        if voice == 'TruVoice':
            from voiceforge.tv import render as tvr
            r = tvr.render_result(text, mode=0, events=True)
        else:
            from voiceforge.engines import sapi4
            r = sapi4.render(text, voice=voice, events=True, dump_segments=True)
        _cache[(voice, text)] = (np.asarray(r.pcm, dtype=np.int16), int(r.rate), fx.events_from_render(r))
    return _cache[(voice, text)]


#: sentences that start on a fricative or affricate: the tracker reports a few spurious high
#: "voiced" frames there (434 Hz at the 'Ch' of "Check" for a 110 Hz voice)
ONSET_TEXTS = ('Check the settings first.', 'Shall we start the show now?', 'Sixty silly snakes sang songs.',
               'Seven brave ducks paddle slowly across the cold green pond.')


def median_midi(y, sr):
    t, f = fx.pitch_track(y, sr)
    v = f[f > 0]
    return 69.0 + 12.0 * np.log2(np.median(v) / 440.0)


def reliable_cents(y, sr):
    t, f = M.f0_acf(y, sr, fmax=450.0, win_s=0.03)
    ty, fy = fx.pitch_track(y, sr)
    j = np.clip(np.round(t / 0.005).astype(int), 0, len(fy) - 1)
    fy = fy[j]
    ok = (f > 0) & (fy > 0) & (np.abs(1200 * np.log2(np.maximum(f, 1) / np.maximum(fy, 1))) < 30)
    return t[ok], 0.5 * (M.cents(f[ok]) + M.cents(fy[ok]))


VOICES = [v for v, ok in (('Sam', _ms_ok), ('Mary', _ms_ok), ('Mike', _ms_ok), ('TruVoice', _tv_ok)) if ok()]


@unittest.skipUnless(VOICES, 'original engines not available (or VOICEFORGE_FAST=1)')
class TestOnEngineRenders(unittest.TestCase):
    def test_pitch_shift_on_target(self):
        for v in VOICES:
            x, sr, ev = render(v)
            tx, fx0 = M.f0_acf(x, sr, fmax=450.0, win_s=0.03)
            for st in (5, -7):
                y = fx.apply(x, sr, [{'effect': 'pitch_shift', 'semitones': st}])
                ty, fy = M.f0_acf(y, sr, fmax=450.0, win_s=0.03)
                d = M.cents(fy) - M.cents(fx0)
                d = d[np.isfinite(d)]
                on = np.mean(np.abs(d - 100 * st) < 50)
                with self.subTest(voice=v, st=st):
                    self.assertGreater(on, 0.65 if v == 'TruVoice' else 0.85)
                    self.assertLess(abs(np.median(d) - 100 * st), 20.0)

    def test_autotune_snaps(self):
        for v in VOICES:
            x, sr, ev = render(v)
            y = fx.apply(x, sr, [{'effect': 'autotune', 'key': 'C', 'scale': 'major', 'speed': 0}])
            t, c = reliable_cents(y, sr)
            notes = np.array([m for m in range(20, 100) if m % 12 in (0, 2, 4, 5, 7, 9, 11)]) * 100.0
            dev = np.array([np.min(np.abs(notes - q)) for q in c])
            with self.subTest(voice=v):
                self.assertGreater(len(dev), 100)
                self.assertLess(np.median(dev), 6.0)
                self.assertGreater(np.mean(dev < 15.0), 0.8)

    def test_monotone_holds_the_note(self):
        for v in VOICES:
            x, sr, ev = render(v)
            y = fx.apply(x, sr, [{'effect': 'monotone', 'note': 57, 'fit_octave': 1}])
            t, c = reliable_cents(y, sr)
            with self.subTest(voice=v):
                target = 100.0 * round(np.median(c) / 100.0)
                self.assertEqual(int(target) % 1200, 900)                # an A
                self.assertLess(np.median(np.abs(c - target)), 6.0)

    def test_sing_words_on_notes(self):
        notes = [[57, 0, 1], [60, 1, 1], [64, 2, 1], [62, 3, 1], [59, 4, 1], [55, 5, 1]]
        for v in VOICES:
            x, sr, ev = render(v)
            words = [e for e in ev if e['type'] == 'word']
            y = fx.apply(x, sr, [{'effect': 'sing', 'notes': notes, 'unit': 'word', 'fit_octave': 1, 'glide': 0,
                                  'vib_depth': 0}], events=ev)
            t, c = reliable_cents(y, sr)
            got = []
            for i, w in enumerate(words):
                a = w['pos'] / sr + 0.03
                b = (words[i + 1]['pos'] / sr if i + 1 < len(words) else len(x) / sr) - 0.03
                m = (t > a) & (t < b)
                if m.sum() >= 3:
                    got.append((i, np.median(c[m]) / 100.0))
            with self.subTest(voice=v):
                self.assertGreater(len(got), len(words) // 2)
                octave = round((got[0][1] - notes[0][0]) / 12.0) * 12
                hits = sum(1 for i, m in got if abs(m - (notes[i % len(notes)][0] + octave)) < 0.3)
                self.assertGreater(hits / len(got), 0.8, got)

    def test_octave_fit_ignores_fricative_onsets(self):
        """Robot monotone in A and a fitted song stay in the voice's register on sentences that start
        with a fricative (regression: 'Check the settings first.' went 2 octaves up on Sam, 'Shall we
        start the show now?' on Mike, 3 of 8 sentences on TruVoice Male #1)."""
        mono = fx.preset_chain('Robot monotone in A')[:1]
        song = fx.preset_chain('Funeral singer')[:1]
        for v in VOICES:
            for text in ONSET_TEXTS:
                x, sr, ev = render(v, text)
                dry = median_midi(x, sr)
                out = median_midi(fx.apply(x, sr, mono, events=ev), sr)
                sung = median_midi(fx.apply(x, sr, song, events=ev), sr)
                with self.subTest(voice=v, text=text):
                    self.assertLess(abs(out - 57.0 - 12.0 * round((out - 57.0) / 12.0)), 0.5)   # on an A
                    self.assertLess(abs(out - dry), 9.0, (dry, out))                          # its own register
                    self.assertLess(abs(sung - dry), 10.0, (dry, sung))

    @unittest.skipUnless(native.available(), 'fxdsp64.dll not built')
    def test_c_library_matches_after_bitcrush(self):
        """bitcrush before a pitch effect: quantised engine audio makes exact ties in the tracker,
        which numpy and C must break the same way (regression: up to 56232 LSB apart)."""
        import json
        pitch = [n for n, sp in fx.EFFECTS.items() if sp.pitch]
        for v in [w for w in VOICES if w in ('Mary', 'TruVoice')]:
            x, sr, ev = render(v)
            for name in pitch:
                chain = streaming_chain([{'effect': 'bitcrush'}, {'effect': name}])
                if len(chain) < 2:
                    continue
                js = fx.chain_to_json(chain)
                a = fx.apply(x, sr, json.loads(js), events=ev)
                b = native.apply(x, sr, js, events=ev, block=[441, 37, 2048])
                d = np.abs(a.astype(np.int64) - b.astype(np.int64))
                with self.subTest(voice=v, effect=name):
                    self.assertLessEqual(int(d.max()), 1)
                    self.assertLessEqual(float(np.mean(d > 0)), 0.001)

    def test_presets_sane(self):
        for v in VOICES:
            x, sr, ev = render(v)
            for name in fx.PRESETS:
                y = fx.apply(x, sr, fx.preset_chain(name), events=ev)
                with self.subTest(voice=v, preset=name):
                    if fx.changes_length(fx.preset_chain(name)):     # an emotion style: longer
                        self.assertGreater(len(y), len(x))
                    else:
                        self.assertEqual(len(y), len(x))
                    self.assertGreater(M.rms_db(y), -40.0)
                    self.assertLess(np.mean(np.abs(y.astype(np.int32)) >= 32767), 0.005)

    @unittest.skipUnless(native.available(), 'fxdsp64.dll not built')
    def test_c_library_matches_on_renders(self):
        for v in VOICES[:1] + VOICES[-1:]:
            x, sr, ev = render(v)
            for name in fx.PRESETS:
                js = fx.chain_to_json(fx.preset_chain(name))
                import json
                if fx.changes_length(fx.preset_chain(name)):     # an emotion style: the whole-utterance engine
                    a = fx.to_int16(fx.apply_ex(x.astype(np.float64) / 32768.0, sr, json.loads(js), ev, seed=1)[0])
                    b = native.apply_ex(x, sr, js, ev, seed=1)[0]
                else:
                    a = fx.apply(x, sr, json.loads(js), events=ev)
                    b = native.apply(x, sr, js, events=ev, block=[441, 37, 2048])
                with self.subTest(voice=v, preset=name):
                    self.assertEqual(len(a), len(b))
                    d = np.abs(a.astype(np.int64) - b.astype(np.int64))
                    self.assertLessEqual(int(d.max()), 1)


if __name__ == '__main__':
    unittest.main()
