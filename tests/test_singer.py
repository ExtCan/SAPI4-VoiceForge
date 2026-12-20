"""Tests for voiceforge.singer: the singer of the FL Studio plugin (round 4, item 6).

* The message frames, the lyrics stream, the learned score, the schedule and its splices, the singer's
  resampler: always.
* The session played by the simulated FL Studio (:func:`voiceforge.singer.host.simulate`) with the Wave Synth
  (VoiceForge's own engine; Microsoft Sam reads its words, so these tests and the server's that sing skip
  without him or the pronunciation data): first and second time through, an export, loops (between blocks
  and inside one), notes edited between plays, a stop in the middle of a note, chords, notes played while
  stopped, the automatic lookahead, the saved state.
* The server: in this process over pipes, and as ``python -m voiceforge.singer serve`` (a second process).
* Sam, TruVoice and TTS3000 (skipped without them and with VOICEFORGE_FAST=1): a song twice, the second time
  from the learned phrase, every note on pitch, the same level both times.

Lyrics in these tests are original filler lines (no published lyrics).
Run: ``py -X utf8 -m unittest tests.test_singer -v``
"""
import io
import json
import os
import subprocess
import sys
import time
import unittest

import numpy as np

from voiceforge.sing import melodies
from voiceforge.sing import dsp as SD
from voiceforge.sing.melody import midi_to_hz
from voiceforge.singer import protocol as P
from voiceforge.singer.host import SongNote, simulate, song_from_melody
from voiceforge.singer.lyrics import Lyrics
from voiceforge.singer.schedule import Edit, Schedule, plan_splice
from voiceforge.singer.score import TICKS, Score
from voiceforge.singer.session import STOP_FADE, Event, Session
from voiceforge.singer.takes import Take, TakeNote

from tests import needs_frontend_data, needs_stock_voices

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
RATE = 48000
WORDS = 'old ma-chines can sing a-gain ev-ery note from start to end'
VOICE = 'wavesynth:Classic'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def song(n=14, shift=-12):
    """The first ``n`` notes of a built-in tune, moved by ``shift`` semitones."""
    notes, tempo = song_from_melody(melodies.get('twinkle'))
    notes = notes[:n]
    for x in notes:
        x.pitch += shift
    return notes, tempo


def note_cents(audio, notes, tempo, start=0.0, preroll=0.3):
    """Per note: the cents between the sung pitch (median over the middle of the note) and the note, or None
    where nothing voiced is heard."""
    beat_s = 60.0 / tempo
    t, f0 = SD.f0_track(np.asarray(audio, np.float64), RATE, fmin=50, fmax=800)
    out = []
    for x in notes:
        if x.start < start:
            continue
        a = preroll + (x.start - start) * beat_s
        ln = min(x.length * beat_s, 1.0)
        sel = (t >= a + 0.35 * ln) & (t <= a + 0.8 * ln) & (f0 > 0)
        out.append(None if sel.sum() < 3 else float(1200 * np.log2(np.median(f0[sel]) / midi_to_hz(x.pitch))))
    return out


def note_rms(audio, notes, tempo, start=0.0, preroll=0.3):
    beat_s = 60.0 / tempo
    out = []
    for x in notes:
        if x.start < start:
            continue
        a = int((preroll + (x.start - start) * beat_s + 0.3 * x.length * beat_s) * RATE)
        b = int((preroll + (x.start - start) * beat_s + 0.6 * x.length * beat_s) * RATE)
        seg = np.asarray(audio[a:b], np.float64)
        out.append(float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0)
    return out


class Sings:
    """Assertions on a pass's audio."""

    def assertSung(self, audio, notes, tempo, start=0.0, cents=30.0, missing=0):
        c = note_cents(audio, notes, tempo, start)
        bad = [(i, x) for i, x in enumerate(c) if x is None or abs(x) > cents]
        self.assertLessEqual(len(bad), missing, 'notes off pitch or silent: %s' % bad)
        self.assertLess(float(np.max(np.abs(audio))), 1.0)


# =============================================================================================
# parts
# =============================================================================================
class TestProtocol(unittest.TestCase):

    def test_frames_round_trip(self):
        buf = io.BytesIO()
        P.write_message(buf, {'type': 'block', 't': 512, 'events': [['on', 3, 60, 100]]})
        P.write_message(buf, {'type': 'ack', 't': 512}, b'')
        buf.seek(0)
        h, p = P.read_message(buf)
        self.assertEqual(h, {'type': 'block', 't': 512, 'events': [['on', 3, 60, 100]]})
        self.assertEqual(p, b'')
        self.assertEqual(P.read_message(buf)[0]['type'], 'ack')
        self.assertIsNone(P.read_message(buf))

    def test_edit_round_trip(self):
        e = Edit(4800, 64, np.linspace(-0.5, 0.5, 300).astype(np.float32), 'steady')
        h, p = P.edit_message(e)
        self.assertEqual((h['type'], h['t0'], h['fade'], h['n'], h['how']), ('edit', 4800, 64, 300, 'steady'))
        buf = io.BytesIO(P.encode(h, p))
        e2 = P.edit_from(*P.read_message(buf))
        self.assertEqual((e2.t0, e2.fade, e2.how), (4800, 64, 'steady'))
        np.testing.assert_array_equal(e2.pcm, e.pcm)

    def test_bad_frames(self):
        with self.assertRaises(P.ProtocolError):
            P.read_message(io.BytesIO(P._FRAME.pack(3, 0) + b'abc'))          # not JSON
        with self.assertRaises(P.ProtocolError):
            P.read_message(io.BytesIO(P._FRAME.pack(2, 0) + b'[]'))           # not an object with a type
        with self.assertRaises(P.ProtocolError):
            P.read_message(io.BytesIO(P._FRAME.pack(P.MAX_HEADER + 1, 0)))
        self.assertIsNone(P.read_message(io.BytesIO(P._FRAME.pack(10, 0) + b'{"ty')))   # cut short
        with self.assertRaises(P.ProtocolError):
            P.edit_from({'type': 'edit', 't0': 0, 'fade': 0, 'n': 5}, b'\0' * 8)


class TestLyrics(unittest.TestCase):

    @needs_frontend_data
    def test_items(self):
        ly = Lyrics('sing a-gain _ % end', phones_source='python')
        kinds = [ly.item(k).kind for k in range(6)]
        self.assertEqual(kinds, ['syl', 'syl', 'syl', 'melisma', 'skip', 'syl'])
        self.assertEqual(ly.syllables, 4)
        self.assertEqual(ly.item(1).word.replace('-', ''), 'again')     # (as typed; spoken without the hyphen)
        self.assertIsNone(ly.item(2).word)                    # the second syllable of "again"
        self.assertEqual(ly.item(1).word_index, ly.item(2).word_index)

    @needs_frontend_data
    def test_run_out(self):
        rep = Lyrics('one two', 'repeat', phones_source='python')
        self.assertEqual(rep.item(2).phones, rep.item(0).phones)
        self.assertNotEqual(rep.item(2).word_index, rep.item(0).word_index)   # not joined to the last round
        self.assertEqual(Lyrics('one', 'vowel', phones_source='python').item(3).kind, 'vowel')
        self.assertEqual(Lyrics('one', 'silent', phones_source='python').item(3).kind, 'skip')
        self.assertEqual(Lyrics('').item(0).kind, 'vowel')
        with self.assertRaises(ValueError):
            Lyrics('one', 'loop')


class TestScore(unittest.TestCase):

    def test_learn_and_forget(self):
        s = Score()
        for k in range(3):
            s.note_on(k * TICKS, 60 + k, 100, 120.0)
            s.note_off(k * TICKS, k * TICKS + 900)
        self.assertEqual([n.length for n in s.notes], [900, 900, 900])
        self.assertEqual(s.rank(2 * TICKS), 2)
        # the playhead went over 0..3 beats and only the first and last notes came: the middle one is gone
        gone = s.passed(0, 3 * TICKS, [0, 2 * TICKS])
        self.assertEqual([n.tick for n in gone], [TICKS])
        self.assertEqual([n.tick for n in s.notes], [0, 2 * TICKS])
        # a changed note forgets its length
        i, changed = s.note_on(0, 62, 100, 120.0)
        self.assertTrue(changed)
        self.assertIsNone(s.notes[i].length)

    def test_phrases(self):
        s = Score()
        for k, (a, b) in enumerate([(0, 900), (960, 1900), (4800, 5700)]):
            s.note_on(a, 60, 100, 120.0)
            s.note_off(a, b)
        ps = s.phrases(0.3)
        self.assertEqual([(p.first, p.end) for p in ps], [(0, 2), (2, 3)])
        self.assertTrue(ps[0].complete)                       # the next note is known
        self.assertFalse(ps[1].complete)                      # nothing heard after the last note
        s.passed(0, 7000, [0, 960, 4800])
        self.assertTrue(s.phrases(0.3)[1].complete)

    def test_loop_end_completes_a_phrase(self):
        s = Score()
        for a in (0, 960):
            s.note_on(a, 60, 100, 120.0)
            s.note_off(a, a + 960)
        s.passed(0, 1914, [0, 960])
        self.assertFalse(s.phrases(0.3)[0].complete)
        s.add_cut(1920)                                       # FL Studio's loop jumps back from here
        self.assertTrue(s.phrases(0.3)[0].complete)

    def test_saved(self):
        s = Score()
        s.note_on(480, 64, 90, 100.0)
        s.note_off(480, 900)
        s.passed(0, 1500, [480])
        s.add_cut(1500)
        d = json.loads(json.dumps(s.to_dict()))
        s2 = Score.from_dict(d)
        self.assertEqual(s2.to_dict(), s.to_dict())
        # another resolution
        d['ticks'] = 480
        self.assertEqual(Score.from_dict(d).notes[0].tick, 960)
        self.assertEqual(len(Score.from_dict({'notes': 'nonsense'})), 0)


class TestSchedule(unittest.TestCase):

    def test_apply_and_read(self):
        s = Schedule()
        s.apply(Edit(100, 0, np.ones(50, np.float32), 'x'))
        self.assertEqual(float(s.read(90, 70).sum()), 50.0)
        # cross-fade from what was there
        s.apply(Edit(120, 10, np.full(10, 3.0, np.float32), 'y'))
        x = s.read(120, 30)
        self.assertAlmostEqual(float(x[0]), 1.0, delta=0.1)
        self.assertAlmostEqual(float(x[9]), 3.0, delta=0.1)
        self.assertEqual(float(np.abs(x[10:]).sum()), 0.0)     # silence after the edit's audio
        # an edit that comes late: only what is still to play changes
        before = float(s.read(122, 1)[0])
        s.apply(Edit(100, 0, np.full(300, 5.0, np.float32), 'z'), 125)
        self.assertEqual(float(s.read(122, 1)[0]), before)
        self.assertAlmostEqual(float(s.read(125 + 70, 1)[0]), 5.0, places=4)   # (faded in from what was there)

    def _note(self, key, first, onset, s0, s1, end, known=True, hz=200.0):
        return TakeNote(key, (key, 60, ('AA1',), False), 60, onset, first, s0, s1, end, hz, known, False, False,
                        False, 0)

    def test_splice_keeps_notes_before_the_take(self):
        """A take for a new note does not cut the planned note before it short (a loop's last note)."""
        r = 1000
        sched = Schedule()
        tone = np.sin(np.arange(2000) * 0.3).astype(np.float32) * 0.5
        sched.apply(Edit(1000, 0, tone, 'x'))                 # the note planned 1000..3000
        old = [self._note('a', 1000, 1100, 1150, 2800, 3000)]
        new_pcm = np.zeros(1500, np.float32)
        new_pcm[400:] = 0.3                                   # the new note's consonants from 2900
        take = Take(new_pcm, 2500, [self._note('b', 2900, 3100, 3150, 3800, 4000)])
        s = plan_splice(sched, old, take, 1200, r)
        self.assertGreaterEqual(s.t0 + s.fade, 2800, s)       # not before the old note's end (or the take's start)

    def test_late_splice(self):
        sched = Schedule()
        sched.apply(Edit(0, 0, np.full(3000, 0.2, np.float32), 'x'))
        take = Take(np.full(1000, 0.4, np.float32), 1000, [self._note('b', 1000, 1100, 1150, 1800, 2000)])
        s = plan_splice(sched, [], take, 1500, 1000)
        self.assertEqual((s.how, s.t0), ('late', 1500))


class TestResample(unittest.TestCase):

    def test_same_as_wavio(self):
        from voiceforge.singer.takes import resample
        from voiceforge.wavio import resample as reference
        rng = np.random.default_rng(3)
        for rin, rout in ((11025, 48000), (16000, 44100), (22050, 48000), (48000, 44100), (8000, 96000)):
            for n in (1, 7, 2000):
                x = rng.standard_normal(n)
                a, b = reference(x, rin, rout), resample(x, rin, rout)
                self.assertEqual(len(a), len(b), (rin, rout, n))
                self.assertLess(float(np.max(np.abs(a - b))), 1e-9, (rin, rout, n))


# =============================================================================================
# the session, played by the simulated FL Studio (the Wave Synth)
# =============================================================================================
@needs_frontend_data
@needs_stock_voices
class TestSession(Sings, unittest.TestCase):

    def run_song(self, notes, tempo, passes=2, mode='offline', settings=None, **kw):
        st = {'voice': VOICE, 'lyrics': WORDS}
        st.update(settings or {})
        return simulate(notes, tempo, st, passes=passes, mode=mode, **kw)

    def test_export_twice(self):
        """An export the first time sings note by note; the second time the learned phrase, the same notes."""
        notes, tempo = song()
        res, s = self.run_song(notes, tempo)
        self.assertEqual(res[0].stats['late'], 0)
        self.assertGreaterEqual(res[0].stats['windows'], len(notes))
        self.assertEqual(res[1].stats['windows'], 0)
        self.assertEqual(res[1].stats['phrases_used'], 1)
        for r in res:
            self.assertSung(r.audio, notes, tempo)
        self.assertEqual(len(s.score), len(notes))
        a, b = note_rms(res[0].audio, notes, tempo), note_rms(res[1].audio, notes, tempo)
        self.assertLess(abs(20 * np.log10(np.mean(a) / np.mean(b))), 1.0)

    def test_realtime_twice(self):
        notes, tempo = song()
        res, s = self.run_song(notes, tempo, mode='realtime', settings={'latency': 'auto'})
        self.assertLessEqual(res[0].stats['late'], 2)         # (a slow computer may be late once or twice)
        self.assertGreaterEqual(res[1].stats['phrases_used'], 1)
        for r in res:
            self.assertSung(r.audio, notes, tempo)
        self.assertIn(s.latency_s, (0.5, 0.75, 1.0, 1.5))

    def test_start_in_the_middle(self):
        notes, tempo = song()
        res, s = self.run_song(notes, tempo, passes=1, start=6.0)
        self.assertSung(res[0].audio, notes, tempo, start=6.0)
        self.assertEqual(len(s.score), len([x for x in notes if x.start >= 6.0]))

    def test_loops(self):
        """FL Studio's loop: the last note before the loop's end is sung whole, the looped phrase is learned
        and sung from the second time round (the loop wrapping between two blocks, or inside one)."""
        notes, tempo = song()
        part = [x for x in notes if x.start < 12.0]
        beat_s = 60.0 / tempo
        for wrap in (False, True):
            with self.subTest(wrap=wrap):
                res, s = self.run_song(part, tempo, passes=1, end=12.0, loop=3, loop_wrap=wrap)
                self.assertGreaterEqual(res[0].stats['phrases_used'], 2)
                self.assertIn(12 * TICKS, s.score.cuts)
                for k in range(3):
                    seg = res[0].audio[int(k * 12.0 * beat_s * RATE):]
                    self.assertSung(seg, part, tempo)
                # the note cut by the loop's end keeps its learned length
                self.assertEqual(s.score.notes[-1].length, TICKS)

    def test_edits_between_plays(self):
        notes, tempo = song()
        changed = [SongNote(x.start, x.length, x.pitch, x.velocity) for x in notes]
        changed[4].pitch += 2
        del changed[9]

        def edit(k, ns):
            return changed if k >= 1 else ns
        res, s = self.run_song(notes, tempo, passes=3, edit=edit)
        self.assertSung(res[1].audio, changed, tempo)
        self.assertSung(res[2].audio, changed, tempo)
        self.assertEqual(res[2].stats['windows'], 0)
        self.assertEqual(len(s.score), len(changed))
        # where the deleted note was: only the note before it, held on, or silence; never its own pitch
        gone = notes[9]
        c = note_cents(res[2].audio, [gone], tempo)[0]
        self.assertTrue(c is None or abs(c) > 50, c)

    def test_stop_in_a_note(self):
        notes, tempo = song(4)
        s = Session(RATE, {'voice': VOICE, 'lyrics': WORDS, 'latency': 0.5})
        s.warm()
        sched = Schedule()
        t, n = 0, 512
        out = []
        beat = RATE * 60.0 / tempo
        playing_until = int(2.5 * beat)
        for blk in range(int(4 * RATE / n)):
            playing = t < playing_until
            evs = []
            if playing:
                for x in notes:
                    on = int(x.start * beat)
                    if t <= on < t + n:
                        evs.append(Event('on', on - t, x.pitch, 100))
            s.block({'t': t, 'n': n, 'playing': playing, 'ppq': t / beat if playing else None, 'tempo': tempo,
                     'offline': True, 'events': evs})
            for e in s.work():
                sched.apply(e)
            if not playing and t - n < playing_until:
                sched.apply(Edit(t, int(STOP_FADE * RATE), np.zeros(0, np.float32), 'stop'))
                sched.clear(t + int(STOP_FADE * RATE))
            out.append(sched.read(t, n))
            t += n
        audio = np.concatenate(out)
        stop = -(-playing_until // n) * n
        self.assertGreater(float(np.abs(audio[:stop]).max()), 0.05)
        self.assertEqual(float(np.abs(audio[stop + int(STOP_FADE * RATE) + 1:]).max()), 0.0)

    def test_chords_sing_the_top_note(self):
        notes, tempo = song()
        both = list(notes) + [SongNote(x.start, x.length, x.pitch - 7, x.velocity) for x in notes[::2]]
        both.sort(key=lambda x: (x.start, x.pitch))
        res, s = self.run_song(both, tempo, passes=1)
        self.assertSung(res[0].audio, notes, tempo)
        self.assertEqual(len(s.score), len(notes))

    def test_notes_while_stopped(self):
        """A note played while FL Studio is stopped sings ``live_lead`` later and is not learned."""
        s = Session(RATE, {'voice': VOICE, 'lyrics': WORDS})
        sched = Schedule()
        t, n = 0, 512
        out = []
        for blk in range(int(1.6 * RATE / n)):
            evs = [Event('on', 0, 52, 100)] if blk == 2 else [Event('off', 0, 52, 0)] if blk == 70 else []
            s.block({'t': t, 'n': n, 'playing': False, 'offline': True, 'events': evs})
            for e in s.work():
                sched.apply(e)
            out.append(sched.read(t, n))
            t += n
        audio = np.concatenate(out)
        self.assertEqual(len(s.score), 0)
        beat_at = 2 * n + int(0.25 * RATE)
        c = note_cents(audio, [SongNote(0.0, 0.6, 52)], 60.0, preroll=beat_at / RATE)[0]
        self.assertIsNotNone(c)
        self.assertLess(abs(c), 30.0)

    def test_automatic_lookahead(self):
        s = Session(RATE, {'voice': VOICE, 'lyrics': WORDS})
        self.assertEqual(s.settings['latency'], 'auto')
        s.warm()
        first = s.latency_s
        self.assertGreater(s.lead_s, 0.05)
        self.assertIn(first, (0.5, 0.75, 1.0, 1.5))
        # a play with a note sung late: one step longer from the next play
        s.playing = True
        s._late_play = 1
        s._stop(0)
        self.assertGreater(s.latency_s, first)
        s2 = Session(RATE, {'voice': VOICE, 'lyrics': WORDS, 'latency': 0.8})
        self.assertEqual(s2.latency_s, 0.8)
        self.assertEqual(Session(RATE, {'latency': 9}).latency_s, 1.5)

    def test_lead_covers_the_whole_lyrics(self):
        """The lookahead allows for the longest consonants between two vowels anywhere in the lyrics, sung as
        long as on a held note, not only near their start."""
        light = ' '.join(['a'] * 14)
        s1 = Session(RATE, {'voice': VOICE, 'lyrics': light})
        s2 = Session(RATE, {'voice': VOICE, 'lyrics': light + ' strengths splash'})
        self.assertGreater(s2._measure_lead(), s1._measure_lead() + 0.1)
        keys = s2._syllable_keys()
        self.assertEqual(keys[0], keys[13])                 # one word sung many times: measured once
        self.assertEqual(len({k for k in keys if k}), 3)

    def test_state(self):
        notes, tempo = song(8)
        res, s = self.run_song(notes, tempo, passes=1)
        state = json.loads(json.dumps(s.state()))
        s2 = Session(RATE, {'voice': VOICE, 'lyrics': WORDS}, state=state)
        self.assertEqual(s2.score.to_dict(), s.score.to_dict())
        # a saved song sings its learned phrase the first time
        res2, _ = self.run_song(notes, tempo, passes=1, state=state)
        self.assertGreaterEqual(res2[0].stats['phrases_used'], 1)
        self.assertSung(res2[0].audio, notes, tempo)

    def test_another_rate(self):
        notes, tempo = song(6)
        global RATE
        old = RATE
        RATE = 44100
        try:
            res, s = self.run_song(notes, tempo, passes=1, rate=44100)
            self.assertSung(res[0].audio, notes, tempo)
        finally:
            RATE = old

    def test_settings(self):
        s = Session(RATE, {'voice': VOICE, 'lyrics': WORDS})
        self.assertEqual(s.problems, [])
        s.configure({'voice': 'no such voice'})
        self.assertTrue(any('voice' in p for p in s.problems))
        s.configure({'voice': VOICE, 'params': {'transpose': 2.4, 'vibrato_cents': 0}})
        self.assertEqual(s.params['transpose'], 2)
        self.assertEqual(s.problems, [])
        st = s.status()
        for k in ('voice', 'notes', 'phrases', 'ready', 'syllables', 'late', 'problems', 'latency'):
            self.assertIn(k, st)


# =============================================================================================
# the server
# =============================================================================================
class TestServer(Sings, unittest.TestCase):

    @needs_frontend_data
    @needs_stock_voices
    def test_in_process(self):
        from voiceforge.singer.client import PluginClient
        notes, tempo = song()
        c = PluginClient(RATE, {'voice': VOICE, 'lyrics': WORDS}, inproc=True, worker='inline')
        try:
            self.assertIn(c.latency, (0.5, 0.75, 1.0, 1.5))
            outs = c.play(notes, tempo, passes=2, offline=True)
            for a in outs:
                self.assertSung(a, notes, tempo)
            # the second time is the learned phrase: the same as the simulated FL Studio's
            res, _ = simulate(notes, tempo, {'voice': VOICE, 'lyrics': WORDS}, passes=2, mode='offline')
            n = min(len(outs[1]), len(res[1].audio))
            self.assertLess(float(np.max(np.abs(outs[1][:n] - res[1].audio[:n]))), 1e-4)
            c.send({'type': 'get_state'})
            c._wait('state', 30)
            self.assertEqual(len(c.state['score']['notes']), len(notes))
            c.send({'type': 'voices', 'engines': False})
            c._wait('voices', 60)
            self.assertIn(VOICE, [v['key'] for v in c.voices])
            # new lyrics while FL Studio plays: measured for the lookahead once it stops (that takes seconds)
            def until(test, seconds=60.0):
                end = time.monotonic() + seconds
                while not test() and time.monotonic() < end:
                    time.sleep(0.02)
                return test()
            c.block(512, True, 0.0, tempo, [])
            c.settings({'lyrics': WORDS + ' once more'})
            self.assertTrue(until(lambda: c.server._warm_later))
            c.block(512, False, None, tempo, [])
            self.assertTrue(until(lambda: not c.server._warm_later))
            self.assertIn(c.server.session.latency_s, (0.5, 0.75, 1.0, 1.5))
            c.send({'type': 'nonsense'})
            c._wait('error', 30)
            c.settings({'voice': 'no such voice'})
            c._wait('status', 30)
            self.assertTrue(c.status['problems'])
        finally:
            c.close()

    @needs_frontend_data
    @needs_stock_voices
    def test_second_process(self):
        """``python -m voiceforge.singer serve``, as the plugin starts it (an export: fast and exact)."""
        from voiceforge.singer.client import PluginClient
        notes, tempo = song(6)
        c = PluginClient(RATE, {'voice': VOICE, 'lyrics': WORDS}, inproc=False, worker='process')
        try:
            outs = c.play(notes, tempo, passes=2, offline=True)
            for a in outs:
                self.assertSung(a, notes, tempo)
            self.assertEqual(c.errors, [])
        finally:
            c.close()
        self.assertEqual(c.proc.returncode, 0)

    def test_command_line(self):
        out = subprocess.run([sys.executable, '-m', 'voiceforge.singer', 'voices', '--json', '--no-engines'],
                             cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        keys = [v['key'] for v in json.loads(out.stdout)]
        self.assertIn(VOICE, keys)

    def test_the_learned_notes_come_when_a_play_ends(self):
        """When FL Studio stops, the singer sends the learned notes at once (a project saved then has them); in an
        export before its answer to the block that stops it, which the plugin waits for."""
        import threading
        from voiceforge.singer import server as SV
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        srv_in, to = os.fdopen(r1, 'rb', buffering=0), os.fdopen(w1, 'wb', buffering=0)
        frm, srv_out = os.fdopen(r2, 'rb', buffering=0), os.fdopen(w2, 'wb', buffering=0)
        server = SV.Server(srv_in, srv_out, worker='none', warm=False)

        def run():
            try:
                server.run()
            finally:
                srv_out.close()

        def send(h):
            to.write(P.encode(h))
            to.flush()

        def until(kind):
            seen = []
            while True:
                m = P.read_message(frm)
                self.assertIsNotNone(m, 'the singer stopped')
                seen.append(m[0])
                if m[0]['type'] == kind:
                    return seen

        def block(t, playing, events=()):
            return {'type': 'block', 't': t, 'n': 512, 'playing': playing, 'ppq': (t / RATE * 2) if playing else None,
                    'tempo': 120.0, 'offline': True, 'events': list(events)}
        watchdog = threading.Timer(120.0, srv_out.close)
        watchdog.daemon = True
        th = threading.Thread(target=run, daemon=True)
        th.start()
        watchdog.start()
        try:
            send({'type': 'hello', 'v': 1, 'rate': RATE, 'settings': {'voice': VOICE, 'lyrics': WORDS,
                                                                       'latency': 0.5}, 'state': {}})
            until('ready')
            send(block(0, False))
            until('ack')
            # three notes of a quarter of a second, in an export
            t = 512
            for k in range(3):
                for kind, at in (('on', 0.0), ('off', 0.25)):
                    s0 = int(round((0.1 + 0.3 * k + at) * RATE))
                    while t + 512 <= s0:
                        send(block(t, True))
                        until('ack')
                        t += 512
                    send(block(t, True, [[kind, s0 - t, 60 + k, 100]]))
                    until('ack')
                    t += 512
            send(block(t, False))
            seen = until('ack')
            states = [m for m in seen if m['type'] == 'state']
            self.assertTrue(states, 'no learned notes before the ack: %s' % [m['type'] for m in seen])
            self.assertEqual(len(states[-1]['state']['score']['notes']), 3)
            send({'type': 'bye'})
            th.join(30)
            self.assertFalse(th.is_alive())
        finally:
            watchdog.cancel()
            to.close()
            frm.close()

    def test_full_speed(self):
        """The singer and its renderer ask Windows not to slow them down (they have no window)."""
        from voiceforge.singer.server import full_speed
        got = full_speed()
        if os.name != 'nt':
            self.assertFalse(got)
        elif sys.getwindowsversion().build >= 16299 and sys.getwindowsversion().product_type == 1:
            self.assertTrue(got)                 # desktop Windows 10, version 1709, and later
        else:
            self.assertIsInstance(got, bool)     # (a server may have no power throttling to leave)

    def test_voices_listed_elsewhere(self):
        from voiceforge.singer.server import list_voices_elsewhere
        vs = list_voices_elsewhere()
        self.assertIsNotNone(vs)
        self.assertIn(VOICE, [v['key'] for v in vs])

    def test_the_voice_list_does_not_hold_up_the_singing(self):
        """Listing the TruVoice and TTS3000 voices takes seconds (it starts their engines): the plugin asks for the
        list as soon as the singer is ready, and FL Studio may start playing at once. The notes must not wait."""
        import threading
        from unittest import mock
        from voiceforge.singer import server as SV
        from voiceforge.singer import voices as V
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        srv_in, to = os.fdopen(r1, 'rb', buffering=0), os.fdopen(w1, 'wb', buffering=0)
        frm, srv_out = os.fdopen(r2, 'rb', buffering=0), os.fdopen(w2, 'wb', buffering=0)
        server = SV.Server(srv_in, srv_out, worker='none', warm=False)
        slow = {'key': 'truvoice:Slow', 'label': 'TruVoice: Slow', 'group': 'TruVoice'}

        def slow_engines():
            time.sleep(3.0)
            return {'truvoice': [{'id': 'Slow', 'label': 'Slow'}], 'tts3000': []}

        def slow_elsewhere(timeout=SV.VOICES_TIMEOUT):
            time.sleep(3.0)
            return V.list_voices(include_engines=False) + [slow]

        def run():
            try:
                server.run()
            finally:
                srv_out.close()

        def until(kind):
            while True:
                m = P.read_message(frm)
                self.assertIsNotNone(m, 'the singer stopped')
                if m[0]['type'] == kind:
                    return m[0]

        def send(h):
            to.write(P.encode(h))
            to.flush()

        def block(t, playing, events=()):
            return {'type': 'block', 't': t, 'n': 512, 'playing': playing, 'ppq': (t / RATE * 2) if playing else None,
                    'tempo': 120.0, 'offline': True, 'events': list(events)}
        # (should the singer never answer, its pipe is closed after a while: the test fails instead of waiting)
        watchdog = threading.Timer(120.0, srv_out.close)
        watchdog.daemon = True
        with mock.patch.object(V, '_engine_voices', slow_engines), \
                mock.patch.object(SV, 'list_voices_elsewhere', slow_elsewhere):
            th = threading.Thread(target=run, daemon=True)
            th.start()
            watchdog.start()
            try:
                send({'type': 'hello', 'v': 1, 'rate': RATE, 'settings': {'voice': VOICE, 'lyrics': WORDS,
                                                                           'latency': 0.5}, 'state': {}})
                until('ready')
                send(block(0, False))
                until('ack')
                # the plugin asks for the voices: the quick ones come at once
                t0 = time.monotonic()
                send({'type': 'voices', 'engines': True})
                first = until('voices')['voices']
                self.assertLess(time.monotonic() - t0, 1.5, 'the voice list held up the singer')
                self.assertIn(VOICE, [v['key'] for v in first])
                self.assertNotIn(slow['key'], [v['key'] for v in first])
                # FL Studio starts playing while TruVoice and TTS3000 are being listed: the note does not wait
                t0 = time.monotonic()
                send(block(512, True, [['on', 0, 48, 100]]))
                until('ack')
                self.assertLess(time.monotonic() - t0, 1.5, 'the note waited for the voice list')
                # ... and the whole list follows
                whole = until('voices')['voices']
                self.assertIn(slow['key'], [v['key'] for v in whole])
                send(block(1024, False))
                until('ack')
                send({'type': 'bye'})
                th.join(30)
                self.assertFalse(th.is_alive())
            finally:
                watchdog.cancel()
                to.close()
                frm.close()


# =============================================================================================
# the old voices
# =============================================================================================
@unittest.skipIf(FAST, 'VOICEFORGE_FAST=1: no engine runs')
class TestEngines(Sings, unittest.TestCase):

    def sing(self, voice):
        from voiceforge.singer.voices import resolve_voice, voice_info
        try:
            sg = resolve_voice(voice)
            if sg.kind in ('truvoice', 'tts3000'):
                from voiceforge import character
                ok = character.get_backend(sg.kind).available()
                if not ok.get('ok'):
                    self.skipTest('%s not available: %s' % (voice, ok.get('why')))
            info = voice_info(voice)
        except Exception as e:                     # noqa: BLE001 - no such engine or voice here
            self.skipTest('%s not available: %s' % (voice, e))
        notes, tempo = song(14, 0)
        mid = float(np.median([x.pitch for x in notes]))
        shift = int(round((info['sweet'] - mid) / 12.0)) * 12
        for x in notes:
            x.pitch += shift
        res, s = simulate(notes, tempo, {'voice': voice, 'lyrics': WORDS}, passes=2, mode='offline')
        self.assertEqual(s.problems, [])
        self.assertEqual(res[1].stats['phrases_used'], 1)
        for r in res:
            self.assertSung(r.audio, notes, tempo, cents=35.0, missing=1)
        a, b = note_rms(res[0].audio, notes, tempo), note_rms(res[1].audio, notes, tempo)
        self.assertLess(abs(20 * np.log10(np.mean(a) / np.mean(b))), 1.5)

    def test_sam(self):
        self.sing('ms:sam')

    def test_truvoice(self):
        self.sing('truvoice:Adult Male #1')

    def test_tts3000(self):
        self.sing('tts3000:eng/female')


if __name__ == '__main__':
    unittest.main()
