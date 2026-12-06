"""The Adapt page of the desktop program (guided prompts, per-take recording, quality report, progress/cancel).

The adaptation itself (voiceforge.ms.encoder.adapt_voice) and the guided script
(voiceforge.ms.adapt_script.make_script) are stubbed in the fast tests, so these tests check what the page
does with them: what it passes in, how it shows the result, re-recording, saving and loading takes. One test
makes a real guided script with the original engine (skipped with VOICEFORGE_FAST=1 or without the engine).
"""
import gc
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

from voiceforge import paths

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def _have_stock():
    try:
        paths.stock_ms_voice('mike')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


def tone(seconds=1.0, rate=22050, hz=140):
    t = np.arange(int(seconds * rate)) / rate
    return (4000 * np.sin(2 * np.pi * hz * t)).astype(np.int16)


def fake_result(seconds=0.3, rate=22050):
    from voiceforge.ms.pipeline import SpeechResult
    return SpeechResult(tone(seconds, rate, 150), rate, 'python')


class FakeScript:
    def __init__(self, texts, exact=True):
        self._texts = list(texts)
        self.exact = exact
        self.coverage = {'heldout_other_token': 0.41}

    def texts(self):
        return list(self._texts)


class AdaptBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_adapt_')
        cls._old = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app.quit(force=True)
        except Exception:
            pass
        try:
            cls.root.destroy()
        except tk.TclError:
            pass
        if cls._old is None:
            os.environ.pop('VOICEFORGE_WORK', None)
        else:
            os.environ['VOICEFORGE_WORK'] = cls._old
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.app = cls.root = None          # free the window's Tk objects here, on the Tk thread
        gc.collect()

    def setUp(self):
        self.app.errors.clear()
        self.app.messages.clear()
        self.app.auto_answers.clear()
        self.page = self.app.show_page('adapt')
        p = self.page
        from voiceforge.gui.pages.adapt import PROMPTS
        p.rows = []
        for text in PROMPTS:                                         # a fresh list of starter sentences
            p._new_row(text, origin='starter')
        p._fill_tree()
        from voiceforge.ms import encoder
        for s in p.sliders.values():
            s.reset()
        for k, v in p.flags.items():
            v.set(bool(encoder.ADAPT_PARAMS[k]['default']))
        p.workers.set('0')


@unittest.skipUnless(_have_stock(), 'pack not available')
class TestAdaptPage(AdaptBase):
    def test_controls_from_adapt_params(self):
        from voiceforge.ms import encoder
        p = self.page
        for k in ('strength', 'blend', 'quality_threshold'):
            self.assertAlmostEqual(p.sliders[k].value, float(encoder.ADAPT_PARAMS[k]['default']))
        for k in ('replace_units', 'per_class', 'adapt_speed', 'adapt_level', 'noise_gate', 'smooth_joins'):
            self.assertEqual(bool(p.flags[k].get()), bool(encoder.ADAPT_PARAMS[k]['default']))
        self.assertEqual(len(p.rows), 8)                          # the starter sentences
        self.assertEqual(p.recs, [])

    def test_guided_script_replaces_prompts_keeps_takes(self):
        p = self.page
        p.rows[0]['pcm'] = tone()
        kept = p.rows[0]['text']
        texts = ['First guided sentence for the voice.', 'Second guided sentence here.', kept]
        seen = {}

        def fake_make_script(voice, n=20, progress=None, cancel=None, **kw):
            seen.update(n=n, voice=voice.name, progress=callable(progress), cancel=callable(cancel))
            progress(0.5, 'half way')
            return FakeScript(texts)
        p.base.select('stock:mike')
        p.n_prompts.set('5')
        self.app.auto_answers['yes_no'] = True
        with mock.patch('voiceforge.ms.adapt_script.make_script', side_effect=fake_make_script):
            p.make_script()
        self.assertEqual(self.app.errors, [])
        self.assertEqual(seen, {'n': 5, 'voice': 'Mike', 'progress': True, 'cancel': True})
        self.assertEqual([r['text'] for r in p.rows], [kept] + texts[:2])     # the take stays, no duplicate
        self.assertIn('41 %', p.script_label.cget('text'))
        # bad sentence counts are refused
        p.n_prompts.set('500')
        p.make_script()
        self.assertEqual(len(self.app.errors), 1)

    def test_tree_change_warns(self):
        from voiceforge.ms import adapt_script
        p = self.page
        p.base.select('stock:mike')
        p.script = FakeScript(['x'])
        p.script_tree = adapt_script.tree_key(self.app.session.voice_obj('stock:mike'))
        p.base.select('stock:sam')
        p._base_changed()
        self.assertIn('another kind of voice', p.script_label.cget('text'))

    def test_takes_save_load_and_quit_guard(self):
        p = self.page
        row = p.rows[1]
        row.update(pcm=tone(1.2), rate=22050, saved=False)
        p._fill_tree()
        self.assertEqual(p.unsaved_names(), ['1 adaptation take'])
        self.assertIn('adaptation take', ' '.join(self.app.pages_unsaved()))
        folder = os.path.join(self.tmp, 'takes')
        self.app.auto_answers['directory'] = folder
        p.save_takes()
        self.assertEqual(p.unsaved_names(), [])
        self.assertTrue(os.path.isfile(os.path.join(folder, 'take_01.wav')))
        with open(os.path.join(folder, 'take_01.txt'), encoding='utf-8') as f:
            self.assertEqual(f.read().strip(), row['text'])
        # loading the folder fills the matching prompt instead of adding a row
        row['pcm'] = None
        n = len(p.rows)
        self.app.auto_answers['directory'] = folder
        p.add_folder()
        self.assertEqual(len(p.rows), n)
        self.assertIsNotNone(row['pcm'])
        # removing the take of a prompt keeps the prompt
        p.tree.selection_set(row['iid'])
        p.remove_selected()
        self.assertIn(row, p.rows)
        self.assertIsNone(row['pcm'])

    def test_adapt_passes_settings_and_shows_report(self):
        p = self.page
        p.rows[0].update(pcm=tone(1.0), rate=22050, name='take A')
        p.rows[1].update(pcm=tone(1.1), rate=22050, name='take B')
        p._fill_tree()
        p.sliders['blend'].set(0.6)
        p.sliders['quality_threshold'].set(0.4)
        p.flags['replace_units'].set(True)
        p.flags['noise_gate'].set(False)
        p.workers.set('2')
        seen = {}
        report = {'warnings': ['a warning'], 'global': {'pitch_scale': 1.1},
                  'replaced': {'units': 5, 'scored': 7, 'fallback': 2, 'score_median': 0.8, 'snr_db_median': 9.5,
                               'blend': 0.6},
                  'units': [{'unit': 10, 'label': 'AA1[2]', 'phone': 'AA1', 'recording': 'take A', 'score': 0.9,
                             'used': True, 'start_s': 0.1, 'end_s': 0.2, 'parts': {'align': 1.0}},
                            {'unit': 11, 'label': 'S[1]', 'phone': 'S', 'recording': 'take B', 'score': 0.2,
                             'used': False, 'start_s': 0.3, 'end_s': 0.4, 'parts': {'noise': 0.1}}],
                  'rerecord': [{'recording': 'take B', 'text': p.rows[1]['text'], 'worst_score': 0.2, 'count': 1}],
                  'timing': {'render': 2.0, 'encode': 3.0}}

        def fake_adapt(base, recs, **kw):
            seen.update(kw)
            seen['recs'] = [r[3] for r in recs]
            kw['progress'](0.5, 'encoding units')
            self.assertFalse(kw['cancel']())
            return base.clone(name=kw.get('name')), report
        p.base.select('stock:mike')
        p.name.set('Mike Me Too')
        with mock.patch('voiceforge.ms.pipeline.available_engines', return_value={'engine': True, 'hybrid': True,
                                                                                  'python': True}), \
                mock.patch('voiceforge.ms.encoder.adapt_voice', side_effect=fake_adapt), \
                mock.patch('voiceforge.ms.pipeline.synthesize', return_value=fake_result()):
            p.adapt()
            self.app.jobs.wait(60, pump=self.root.update)
        self.assertEqual(self.app.errors, [])
        self.assertEqual(seen['recs'], ['take A', 'take B'])
        self.assertAlmostEqual(seen['blend'], 0.6)
        self.assertAlmostEqual(seen['quality_threshold'], 0.4)
        self.assertTrue(seen['replace_units'])
        self.assertFalse(seen['noise_gate'])
        self.assertEqual(seen['workers'], 2)
        self.assertEqual(self.app.session.current.voice.name, 'Mike Me Too')
        # units worst first; the take to record again is marked and listed
        kids = p.units.get_children()
        self.assertEqual([p.units.item(k, 'text') for k in kids], ['S[1]', 'AA1[2]'])
        self.assertEqual(p.units.item(kids[0], 'values')[2], 'stock')
        self.assertEqual(len(p.redo.get_children()), 1)
        self.assertTrue(p.rows[1]['redo'])
        summary = p.report_panel.get()
        self.assertIn('Recorded units used: 5 of 7', summary)
        self.assertIn('a warning', summary)
        self.assertIsNotNone(p.p_new.pcm)
        self.assertIsNotNone(p.p_base.pcm)
        # play the bit of a unit
        p.units.selection_set(kids[1])
        self.root.update()
        self.assertIn('AA1', p.unit_info.cget('text'))
        p.play_unit()
        self.assertEqual(self.app.errors, [])

    def test_adapt_refusals(self):
        p = self.page
        p.adapt()                                                    # no takes
        self.assertIn('at least one', self.app.errors[-1]['message'])
        p.rows[0]['pcm'] = tone()
        p.rows[0]['text'] = ''
        p.adapt()
        self.assertIn('no transcript', self.app.errors[-1]['message'])
        p.rows[0]['text'] = 'Hello there.'
        p.workers.set('99')
        with mock.patch('voiceforge.ms.pipeline.available_engines', return_value={'engine': True, 'hybrid': True,
                                                                                  'python': True}):
            p.base.select('stock:mike')
            p.adapt()
        self.assertIn('Workers', self.app.errors[-1]['message'])
        p.workers.set('0')

    def test_cancel_stops_cleanly(self):
        from voiceforge.ms import encoder
        p = self.page
        p.rows[0].update(pcm=tone(), rate=22050)

        def cancelled(base, recs, **kw):
            raise encoder.AdaptCancelled('cancelled')
        p.base.select('stock:mike')
        with mock.patch('voiceforge.ms.pipeline.available_engines', return_value={'engine': True, 'hybrid': True,
                                                                                  'python': True}), \
                mock.patch('voiceforge.ms.encoder.adapt_voice', side_effect=cancelled):
            job_holder = {}
            orig = self.app.run_job

            def run_job(label, fn, *a, **kw):
                def wrapped(job):
                    job.cancel()                                     # the user pressed Cancel
                    return fn(job)
                j = orig(label, wrapped, *a, **kw)
                job_holder['job'] = j
                return j
            with mock.patch.object(self.app, 'run_job', side_effect=run_job):
                p.adapt()
        self.assertEqual(self.app.errors, [])                        # a cancel is not an error dialog
        self.assertIn('Cancelled', p.stage.cget('text'))
        self.assertIn('disabled', p.cancel_btn.state())
        # regression (round-3 review): the status bar said 'adapting Mike failed' next to 'Cancelled'
        self.assertIn('cancelled', self.app.status_var.get())
        self.assertNotIn('failed', self.app.status_var.get())

    def test_transcript_check_option_and_reasons(self):
        """Regression (round-3 review): the transcript check had no checkbox, and a take left out for its
        transcript showed under Record again as score 0.00 with no reason."""
        from voiceforge.gui.pages import adapt as A
        from voiceforge.ms import encoder
        p = self.page
        self.assertIn('check_transcripts', p.flags)
        self.assertEqual(bool(p.flags['check_transcripts'].get()),
                         bool(encoder.ADAPT_PARAMS['check_transcripts']['default']))
        p.flags['check_transcripts'].set(False)
        self.assertFalse(p._settings()['check_transcripts'])
        p.flags['check_transcripts'].set(True)
        bad = {'recording': 'take_03.wav', 'text': 'The message is ready.', 'worst_score': 0.0, 'count': 0,
               'reason': 'transcript', 'message': 'does not seem to say its transcript; none of its units were used'}
        low = {'recording': 'take_04.wav', 'text': 'Another one.', 'worst_score': 0.3, 'count': 2, 'reason': 'score',
               'message': '2 unit(s) scored below 0.70'}
        self.assertIn('transcript', A.rerecord_reason(bad))
        self.assertIn('scored below 0.70', A.rerecord_reason(low))
        rep = {'rerecord': [bad, low], 'measured': [
            {'text': 'The message is ready, so you can start over now.', 'recording': {'f0_median_hz': 217.6},
             'base': {'f0_median_hz': 105.8}, 'adapted': {'f0_median_hz': 200.0}, 'cepstral_distance_base': 1.2,
             'cepstral_distance_adapted': 0.9}]}
        lines = A.summary_lines(rep)
        self.assertTrue(any(ln.startswith('"The message is ready, so you can start over now.": ') for ln in lines),
                        lines)
        self.assertTrue(any('Left out' in ln and 'take_03.wav' in ln for ln in lines), lines)
        p.report = rep
        p._show_report(mock.Mock(name='v', guid='{0}'), {})
        kids = p.redo.get_children()
        self.assertEqual(len(kids), 2)
        self.assertIn('transcript', p.redo.item(kids[0], 'values')[1])
        p.redo.selection_set(kids[0])
        self.root.update()
        self.assertIn('take_03.wav', p.redo_info.cget('text'))

    def test_summary_time_counts_the_total_once(self):
        """Regression (round-3 release check): the encoder's own 'total' was added to its stages, so the Summary
        said 'Time: 320 s (... total 160 s)', twice the real time."""
        from voiceforge.gui.pages import adapt as A
        lines = A.summary_lines({'timing': {'checks': 2.0, 'base_renders': 20.0, 'replace_units': 46.0,
                                            'total': 160.0}})
        self.assertEqual(lines[-1], 'Time: 160 s (checks 2 s, base_renders 20 s, replace_units 46 s).')
        lines = A.summary_lines({'timing': {'render': 2.0, 'encode': 3.0}})      # no total: the stages add up
        self.assertEqual(lines[-1], 'Time: 5 s (render 2 s, encode 3 s).')
        self.assertEqual(A.summary_lines({'timing': {'total': 0.2}})[-1], 'Time: 0 s.')

    def test_extreme_mode_widens_strength_only(self):
        """Regression (round-3 release check): no Adapt slider followed extreme mode. Strength widens (the encoder
        takes any strength and keeps the design inside what the engine plays); Blend and the quality threshold are
        fractions and keep 0..1."""
        from voiceforge.gui.pages import adapt as A
        from voiceforge.ms import encoder
        p = self.page
        s = p.sliders['strength']
        self.assertEqual((s.lo, s.hi), (0.0, 2.0))
        self.app.set_extreme(True, persist=False)
        try:
            self.assertEqual((s.lo, s.hi), A.EXTREME_RANGES['strength'])
            for key in ('blend', 'quality_threshold'):
                self.assertEqual((p.sliders[key].lo, p.sliders[key].hi), (0.0, 1.0))
            s.set(3.5)
            self.assertEqual(s.badge_text(), 'EXTREME')
            self.assertAlmostEqual(p._settings()['strength'], 3.5)
        finally:
            self.app.set_extreme(False, persist=False)
        self.assertEqual((s.lo, s.hi), (0.0, 2.0))
        self.assertLessEqual(s.value, 2.0)                                # clamped back
        s.set(float(encoder.ADAPT_PARAMS['strength']['default']))
        # a range the encoder gives itself wins
        self.assertEqual(A.extreme_range('blend', {'extreme_min': -0.5, 'extreme_max': 1.5}), (-0.5, 1.5))
        self.assertIsNone(A.extreme_range('blend', encoder.ADAPT_PARAMS['blend']))


@unittest.skipIf(FAST, 'renders a corpus with the original engine')
@unittest.skipUnless(_have_stock(), 'pack not available')
class TestGuidedScriptEngine(AdaptBase):
    def test_real_guided_script(self):
        from voiceforge.ms.pipeline import available_engines
        if not available_engines()['engine']:
            self.skipTest('the original engine is not available')
        p = self.page
        p.base.select('stock:mary')
        p.n_prompts.set('5')
        p.make_script()
        self.app.jobs.wait(600, pump=self.root.update)
        self.assertEqual(self.app.errors, [])
        self.assertEqual(len(p.rows), 5)
        self.assertTrue(all(r['text'] for r in p.rows))


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
