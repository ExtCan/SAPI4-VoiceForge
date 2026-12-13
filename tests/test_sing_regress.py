"""Regression tests for the round-3 checker findings on voiceforge.sing (S1), one test per finding.

* clipping advice: the message must name a volume that really avoids clipping (it said 0.9);
* exact periods: vowel periods of lyric notes were clamped by the back end's [Ls/2, 2 Ls] rule
  (attack/release units with irregular stored periods were not screened);
* glide timing: the glide started on the beat, so the audible pitch change lagged it;
* PSOLA path: glide had no effect (legato rule missing), onsets were timeline values;
* verify(): onsets must be measured from the audio, spans of the 'engine' path were not vowels;
* message wording for very short notes without consonants; engine-path progress reaching 1.0.

Needs the pack's stock voices (and the offline front end for lyrics); skipped without them. The
L&H and 'engine' parts need the original engines (skipped without them and with VOICEFORGE_FAST=1).
Lyrics are generated filler syllables. Run: ``py -X utf8 -m unittest tests.test_sing_regress -v``
"""
import importlib
import math
import os
import unittest

import numpy as np

from voiceforge.sing import dsp, melodies
from voiceforge.sing.melody import parse_notation

R = importlib.import_module('voiceforge.sing.render')
FAST = os.environ.get('VOICEFORGE_FAST') == '1'
SY = ['lo', 'ma', 'nee', 'so', 'ta', 'dee', 'mo', 'ree', 'na', 'loo', 'bay', 'kai']


def filler(n):
    return ' '.join(SY[i % len(SY)] for i in range(n))


def voice(name):
    from tests.test_sing_render import ms_voice
    return ms_voice(name)


def layout(v, segments, tl=None):
    """Every period the back end lays out, recomputed here from synth.pitch_marks (not from the
    renderer's helper): (start s, length, voiced, clamped). ``tl``: the timeline, for the periods of
    the virtual units a held note is cut from (smooth walks)."""
    from voiceforge.ms import synth as S
    inv = v.inventory
    sr = float(inv.sample_rate)
    srf = S.f32(inv.sample_rate)
    out, pos = [], 0
    for seg in segments:
        dur = S.f32(seg.dur)
        if seg.unit == 0:
            pos += max(0, S.ftol(dur * srf))
            continue
        per = tl.unit_periods(v, seg.unit) if tl is not None else [int(p) for p in inv.units[seg.unit].period]
        times = [S.f32(S.f32(t) * dur * srf) for t in seg.t]
        f0 = [float(S._i16(x)) for x in seg.f0]
        ratio = S.f32(S._fdiv(srf * dur, float(sum(abs(p) for p in per))))
        lens, idx, _ = S.pitch_marks(per, ratio, srf, times, f0, len(times))
        q = 0
        for lt, j in zip(lens, idx):
            raw = S.ftol(S._fdiv(srf, S._interp(q, times, f0, len(times)))) if per[j] > 0 else lt
            out.append(((pos + q) / sr, lt, per[j] > 0, raw != lt))
            q += lt
        pos += q
    return out


class ExactPath(unittest.TestCase):
    def setUp(self):
        from tests.test_sing_lyrics import need_frontend
        need_frontend(self)

    def test_clipping_advice_is_computed(self):
        v = voice('mary')
        mel = melodies.get('twinkle')
        mel.notes = mel.notes[:14]
        loud = R.render_result(v, mel, text=filler(14), phones_source='python', volume=2.0)
        tl = loud.timeline
        msg = [m for m in tl.messages if 'clip' in m]
        self.assertEqual(len(msg), 1, tl.messages)
        self.assertIn('volume=%.2f' % tl.safe_volume, msg[0])
        self.assertIn('at volume 2.00', msg[0])
        self.assertLess(tl.safe_volume, 2.0)
        self.assertGreater(tl.peak, 1.0)
        ok = R.render_result(v, mel, text=filler(14), phones_source='python', volume=tl.safe_volume)
        self.assertFalse([m for m in ok.timeline.messages if 'clip' in m])
        self.assertLess(int(np.abs(ok.pcm.astype(np.int32)).max()), 32767)
        self.assertGreaterEqual(ok.timeline.safe_volume, tl.safe_volume)
        self.assertLessEqual(ok.timeline.peak, 1.0)

    def test_lyric_vowels_hold_exact_periods(self):
        # the checker's cases: Mary "dee" on C3 (a stored 28-sample period), Mike "mo" on B3
        for name, mel_name in (('mary', 'twinkle'), ('mike', 'scale')):
            v = voice(name)
            mel = melodies.get(mel_name)
            n = len(mel.sung_notes)
            r = R.render_result(v, mel, text=filler(n), phones_source='python', glide=0.0, vibrato_cents=0.0)
            tl = r.timeline
            rng = R.voice_range(v)
            per = layout(v, tl.segments, tl)
            self.assertEqual(sum(1 for q in per if q[2] and q[3]), 0, 'clamped periods anywhere, %s' % name)
            checked = 0
            for note in tl.notes:
                if not rng['low'] <= note['pitch'] <= rng['high']:
                    continue
                self.assertEqual(note['clamped_periods'], 0, note)
                want = int(round(r.rate / note['target_hz']))
                for t, lt, vo, _ in per:
                    mid = t + 0.5 * lt / r.rate
                    if vo and note['steady_start'] <= mid < note['steady_end']:
                        self.assertEqual(lt, want, '%s %s %s at %.3f s' % (name, note['name'], note['syllable'], t))
                        checked += 1
            self.assertGreater(checked, 1000)
            self.assertFalse([m for m in tl.messages if 'back end clamped' in m])

    def test_glide_is_centred_on_the_beat(self):
        v = voice('mike')
        mel = melodies.get('mountain_king')
        mel.notes = mel.notes[:16]
        res = {}
        for glide in (0.0, 0.06):
            r = R.render_result(v, mel, glide=glide, vibrato_cents=0.0)
            tl = r.timeline
            per = [q for q in layout(v, tl.segments, tl) if q[2]]
            errs = []
            for a, b in zip(tl.notes, tl.notes[1:]):
                if abs(1200 * math.log2(b['target_hz'] / a['target_hz'])) < 150 or not b['joined']:
                    continue
                mid = math.sqrt(a['target_hz'] * b['target_hz'])
                up = b['target_hz'] > a['target_hz']
                # ground truth from the layout: the first period past the middle, timed at its middle
                t = next(t + 0.5 * lt / r.rate for t, lt, _, _ in per
                         if t > b['start'] - 0.08 and ((r.rate / lt > mid) if up else (r.rate / lt < mid)))
                errs.append(t - b['start'])
                self.assertLess(abs(t - b['start']), 0.012, (glide, b['name'], t - b['start']))
            self.assertGreater(len(errs), 8)
            # vowel to vowel with a glide: every held period is still exact (the old note's units
            # end where the glide starts; the new note's first unit sings the glide, then holds)
            for n in tl.notes:
                want = int(round(r.rate / n['target_hz']))
                held = [lt for t, lt, _, _ in per if n['steady_start'] <= t + 0.5 * lt / r.rate < n['steady_end']]
                self.assertTrue(held and all(lt == want for lt in held), (glide, n['name'], set(held), want))
            rep = R.verify(r.pcm, r.rate, tl)
            meas = [q['onset_ms'] for q in rep['notes'] if q['onset_method'] == 'pitch']
            self.assertGreater(len(meas), 8)
            self.assertLessEqual(max(abs(x) for x in meas), 20.0, meas)
            res[glide] = (float(np.mean(errs)), float(np.mean(meas)))
        # a 60 ms glide moves the audible change by no more than a few ms (it lagged by ~a glide)
        self.assertLess(abs(res[0.06][0] - res[0.0][0]), 0.004, res)
        self.assertLess(abs(res[0.06][1] - res[0.0][1]), 6.0, res)

    def test_aspiration_before_the_beat(self):
        v = voice('sam')
        mel = parse_notation('T=90 G2/4 A2/4 B2/4 C3/4', title='asp')
        r = R.render_result(v, mel, text='ta kai to pa', phones_source='python', transpose=0, vibrato_cents=0.0)
        for n in r.timeline.notes:
            # the vowel unit may start unvoiced (aspiration); its voicing starts on the beat
            self.assertLess(abs(n['voicing_start'] - n['start']), 0.012, n)
            self.assertLessEqual(n['vowel_start'], n['voicing_start'] + 1e-9)

    def test_short_note_message_wording(self):
        v = voice('sam')
        mel = parse_notation('T=120 C3/4 D3*0.02 E3/4', title='short')            # a 10 ms note, no lyrics
        r = R.render_result(v, mel, transpose=0)
        msgs = ' '.join(r.timeline.messages)
        self.assertIn('shorter than 20 ms', msgs)
        self.assertNotIn('consonant', msgs)

    def test_psola_path_glides_and_legato(self):
        # the PSOLA path with a Microsoft voice (no L&H engine needed): glide must change the
        # audio and joined notes must be timeline-joined, as on the exact path
        v = voice('mary')
        mel = parse_notation('T=100 G3/4 B3/4 D4/4 B3/4 G3/2', title='legato')
        a = R.render_result(v, mel, engine='psola', glide=0.0, vibrato_cents=0.0, transpose=0)
        b = R.render_result(v, mel, engine='psola', glide=0.1, vibrato_cents=0.0, transpose=0)
        self.assertFalse(len(a.pcm) == len(b.pcm) and np.array_equal(a.pcm, b.pcm))
        self.assertTrue(all(n['joined'] for n in a.timeline.notes[1:]))
        rep = R.verify(a.pcm, a.rate, a.timeline)
        meas = [q['onset_ms'] for q in rep['notes'] if q['onset_method'] == 'pitch']
        self.assertGreaterEqual(len(meas), 3)
        self.assertLessEqual(max(abs(x) for x in meas), 25.0, meas)
        self.assertLessEqual(rep['max_abs_cents'], 25.0)


class VerifyMeasures(unittest.TestCase):
    """verify() reads the audio, not the timeline (no voices needed)."""

    def test_onset_and_spread_from_audio(self):
        from tests.test_sing_curve import pulses
        sr = 22050
        t_change = 0.512                     # the audio changes 12 ms after the planned beat (0.5 s)

        def f0(t):
            if t < t_change:
                return 110.0
            if t < 0.95:
                return 146.83
            return 146.83 * 2 ** (-1.0 / 12)                    # the last 150 ms falls a semitone
        x = pulses(f0, 1.2)
        tl = R.SingTimeline(sample_rate=sr, engine='exact', voice='test')
        tl.notes = [dict(index=0, pitch=45, name='A2', target_hz=110.0, start=0.1, end=0.5, vowel_start=0.1,
                         vowel_end=0.5, steady_start=0.1, steady_end=0.5, joined=False, onset_phones=[]),
                    dict(index=1, pitch=50, name='D3', target_hz=146.83, start=0.5, end=1.1, vowel_start=0.5,
                         vowel_end=1.1, steady_start=0.53, steady_end=1.1, joined=True, onset_phones=[])]
        rep = R.verify(x, sr, tl)
        row = rep['notes'][1]
        self.assertEqual(row['onset_method'], 'pitch')
        self.assertAlmostEqual(row['onset_ms'], 12.0, delta=5.0)       # measured, not the planned 0
        self.assertEqual(row['planned_onset_ms'], 0.0)
        self.assertLess(abs(row['cents']), 10.0)                        # the median hides the fall ...
        self.assertLess(row['cents_low'], -80.0)                        # ... the spread shows it
        self.assertEqual(rep['notes'][0]['onset_method'], 'voicing')    # after silence


@unittest.skipIf(FAST, 'VOICEFORGE_FAST=1: no engine runs')
class EnginePath(unittest.TestCase):
    def setUp(self):
        from tests.test_sing_lyrics import need_frontend
        need_frontend(self)
        try:
            from voiceforge.engines import sapi4
            if not sapi4.available():
                raise RuntimeError('sapi4render unavailable')
        except Exception as e:
            self.skipTest(str(e))

    def test_vowel_spans_and_progress(self):
        v = voice('mike')
        mel = melodies.get('scale')
        mel.notes = mel.notes[:5]
        prog = []
        r = R.render_result(v, mel, engine='engine', text='one two three four five', phones_source='python',
                            progress=lambda f, m: prog.append(f))
        self.assertEqual(prog[-1], 1.0)
        tl = r.timeline
        sr = r.rate
        for n in tl.notes:
            self.assertLessEqual(n['steady_end'], n['vowel_end'] + 1e-9)
            vowel = [ph for ph in tl.phones if abs(ph['start'] - n['vowel_start']) < 1e-6]
            self.assertTrue(vowel and vowel[0]['phone'][0] in 'AEIOU', n)        # a vowel segment of the dump
            self.assertLess(n['vowel_end'] - n['vowel_start'], 0.6)
        rep = R.verify(r.pcm, sr, tl)
        self.assertIsNotNone(rep['max_abs_spread_cents'])
        self.assertGreaterEqual(rep['n_measured'], 4)


if __name__ == '__main__':
    unittest.main()
