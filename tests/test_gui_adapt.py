"""The Adapt page of the desktop program (guided prompts, per-take recording, quality report, progress/cancel).

The adaptation itself (voiceforge.ms.encoder.adapt_voice) and the guided script
(voiceforge.ms.adapt_script.make_script) are stubbed in the fast tests, so these tests check what the page
does with them: what it passes in, how it shows the result, re-recording, saving and loading takes. One test
makes a real guided script with the original engine (skipped with VOICEFORGE_FAST=1 or without the engine).
"""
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


if __name__ == '__main__':
    unittest.main()
