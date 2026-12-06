"""The Dictionary page of the desktop program (voiceforge.gui.pages.dictionary over voiceforge.lexicon).

Every dictionary lives in a temporary folder (VOICEFORGE_LEXICON_DIR), so the real user dictionaries are
never touched. Dialogs are answered automatically (testing mode). The engine tests (Look up / Test with
the original engines) are skipped with VOICEFORGE_FAST=1 or without the engines.
"""
import gc
import os
import shutil
import tempfile
import tkinter as tk
import unittest
from unittest import mock

import numpy as np

FAST = os.environ.get('VOICEFORGE_FAST') == '1'


def walk(widget):
    yield widget
    for c in widget.winfo_children():
        yield from walk(c)


class DictionaryBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vf_gui_dict_')
        cls._env = {k: os.environ.get(k) for k in ('VOICEFORGE_WORK', 'VOICEFORGE_LEXICON_DIR')}
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.tmp, 'work')
        os.environ['VOICEFORGE_LEXICON_DIR'] = os.path.join(cls.tmp, 'lex')
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        cls.root.withdraw()
        from voiceforge.gui.app import VoiceForgeApp
        from voiceforge.gui.settings import Settings
        cls.app = VoiceForgeApp(cls.root, theme='light', settings=Settings(path=os.path.join(cls.tmp, 's.json')),
                                probe=False, testing=True, synchronous_jobs=True)
        cls.page = cls.app.show_page('dictionary')
        cls.app.jobs.wait(60, pump=cls.root.update)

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
        for k, v in cls._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.tmp, ignore_errors=True)
        cls.app = cls.root = cls.page = None          # free the window's Tk objects here, on the Tk thread
        gc.collect()

    def setUp(self):
        self.app.errors.clear()
        self.app.messages.clear()
        self.app.auto_answers.clear()

    def tab(self, engine):
        return self.page.select_engine(engine)


class TestDictionaryPage(DictionaryBase):
    def test_tabs_and_where_box(self):
        from voiceforge.gui.pages.dictionary import ENGINE_TABS
        p = self.page
        self.assertEqual([e for e, _ in ENGINE_TABS], ['microsoft', 'truvoice', 'tts3000'])
        self.assertEqual(list(p.tabs), ['microsoft', 'truvoice', 'tts3000'])
        for eid, tab in p.tabs.items():
            self.assertTrue(tab.loaded, eid)
            text = tab.where_text.cget('text')
            self.assertIn('VOICEFORGE_LEXICON_DIR', text)          # the test folder is named, not the real place
            self.assertTrue(text.strip())
        self.assertIn('MS Agent does not see', self.tab('tts3000').agent_label.cget('text'))
        # regression (round-3 review): in the test folder the box said both 'MS Agent uses these words' and
        # 'not where the engine looks'
        for eid in ('microsoft', 'truvoice'):
            t = self.tab(eid)
            self.assertIn('MS Agent does not see these words (test folder)', t.agent_label.cget('text'))
            self.assertNotIn('straight to the file the engine reads', t.pending_label.cget('text'))
            self.assertIn('Test folder', t.pending_label.cget('text'))
        self.assertIs(p.select_engine('tv'), p.tabs['truvoice'])             # engine aliases work
        self.assertIs(self.app.show_page('lexicon'), p)                       # and so does the page alias

    def test_every_control_has_a_tooltip(self):
        from voiceforge.gui.tooltip import has_tooltip
        interactive = {'TButton', 'TEntry', 'TCombobox', 'TCheckbutton', 'TSpinbox', 'Treeview', 'TNotebook'}
        miss = [str(w) for w in walk(self.page) if w.winfo_class() in interactive and not has_tooltip(w)]
        self.assertEqual(miss, [])

    def test_add_search_remove(self):
        from voiceforge import lexicon
        t = self.tab('microsoft')
        t.word.set('Zorbly')
        t.pron.set('Z AO1 R B L IY0')
        t.add()
        self.assertEqual(self.app.errors, [])
        self.assertIn('ZORBLY', [w.word for w in lexicon.list_words('microsoft')])
        self.assertIn('ZORBLY', [t.tree.item(i, 'text') for i in t.tree.get_children()])
        t.word.set('tomato')
        t.pron.set('təˈmɑːtoʊ')
        t.ipa.set(True)
        t.add()
        self.assertEqual(self.app.errors, [])
        e = next(w for w in lexicon.list_words('microsoft') if w.word == 'TOMATO')
        self.assertEqual(e.pron.split()[0], 'T')
        t.search.set('zor')
        self.assertEqual([t.tree.item(i, 'text') for i in t.tree.get_children()], ['ZORBLY'])
        self.assertIn('of', t.count.cget('text'))
        t.search.set('')
        self.assertEqual(len(t.tree.get_children()), 2)
        # selecting a word fills the editor
        iid = next(i for i in t.tree.get_children() if t.tree.item(i, 'text') == 'TOMATO')
        t.tree.selection_set(iid)
        self.root.update()
        self.assertEqual(t.word.get(), 'TOMATO')
        self.assertFalse(t.ipa.get())
        # a bad pronunciation is refused with a message, nothing is written
        before = lexicon.list_words('microsoft')
        t.word.set('Bad')
        t.pron.set('Q9 ZZ1')
        t.add()
        self.assertEqual(len(self.app.errors), 1)
        self.assertEqual([w.word for w in lexicon.list_words('microsoft')], [w.word for w in before])
        self.app.errors.clear()
        # remove (asks first)
        t.tree.selection_set(iid)
        self.root.update()
        self.app.auto_answers['yes_no'] = False
        t.remove()
        self.assertIn('TOMATO', [w.word for w in lexicon.list_words('microsoft')])
        self.app.auto_answers['yes_no'] = True
        t.tree.selection_set(next(i for i in t.tree.get_children() if t.tree.item(i, 'text') == 'TOMATO'))
        t.remove()
        self.assertNotIn('TOMATO', [w.word for w in lexicon.list_words('microsoft')])
        self.assertTrue(any(self.app.messages))
        # backups were made before each change and are listed
        self.assertTrue(lexicon.backups('microsoft'))
        self.assertNotEqual(t.backups.get_children(), ('none',))

    def test_export_import_and_replace_guard(self):
        from voiceforge import lexicon
        t = self.tab('truvoice')
        lexicon.add_word('truvoice', 'Zorbly', 'zcRblE')
        t.refresh()
        csv_path = os.path.join(self.tmp, 'tv.csv')
        self.app.auto_answers['save_file'] = csv_path
        t.export_csv()
        self.assertTrue(os.path.isfile(csv_path))
        # a file with no usable row is refused, even with "replace all words": the dictionary is not emptied
        bad = os.path.join(self.tmp, 'bad.csv')
        with open(bad, 'w', encoding='utf-8') as f:
            f.write('word,pron\n123,???\n456,!!!\n')
        n_before = len(lexicon.list_words('truvoice'))
        t.replace.set(True)
        self.app.auto_answers['open_file'] = bad
        t.import_csv()
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('no row', self.app.errors[0]['message'])
        self.assertEqual(len(lexicon.list_words('truvoice')), n_before)
        self.app.errors.clear()
        # replacing asks first; declining keeps everything
        good = os.path.join(self.tmp, 'good.csv')
        with open(good, 'w', encoding='utf-8') as f:
            f.write('word,pron\nBlorp,blcRp\n')
        self.app.auto_answers['open_file'] = good
        self.app.auto_answers['yes_no'] = False
        t.import_csv()
        self.assertEqual(len(lexicon.list_words('truvoice')), n_before)
        self.app.auto_answers['open_file'] = good
        self.app.auto_answers['yes_no'] = True
        t.import_csv()
        self.assertEqual([w.word for w in lexicon.list_words('truvoice')], ['BLORP'])
        t.replace.set(False)
        # adding (not replacing) the exported list brings Zorbly back
        self.app.auto_answers['open_file'] = csv_path
        t.import_csv()
        self.assertEqual(sorted(w.word for w in lexicon.list_words('truvoice')), ['BLORP', 'ZORBLY'])
        self.assertEqual(self.app.errors, [])

    def test_restore_checks_the_backup(self):
        from voiceforge import lexicon
        t = self.tab('microsoft')
        lexicon.add_word('microsoft', 'Alpha', 'AE1 L F AH0')
        lexicon.add_word('microsoft', 'Beta', 'B EY1 T AH0')
        t.refresh()
        files = t._backup_files
        self.assertTrue(files)
        # restore the oldest backup (the state before Alpha's change at the latest)
        t.backups.selection_set('b%d' % (len(files) - 1))
        self.app.auto_answers['yes_no'] = True
        t.restore()
        self.assertEqual(self.app.errors, [])
        # a corrupted backup is refused and the dictionary stays as it was
        words = [w.word for w in lexicon.list_words('microsoft')]
        files = t._backup_files                                 # restoring made a new backup first
        with open(files[0], 'wb') as f:
            f.write(b'[MSTTSUSERLEXVER100]\r\nW0RD\tQQ9 \r\n')
        t._fill_backups()
        t.backups.selection_set('b0')
        t.restore()
        self.assertEqual(len(self.app.errors), 1)
        self.assertIn('not restored', self.app.errors[0]['message'])
        self.assertEqual([w.word for w in lexicon.list_words('microsoft')], words)

    def test_install_script_is_written_not_run(self):
        from voiceforge import lexicon
        t = self.tab('truvoice')
        lexicon.add_word('truvoice', 'Zorbly', 'zcRblE')
        with mock.patch('subprocess.run', side_effect=AssertionError('must not run anything')), \
                mock.patch('subprocess.Popen', side_effect=AssertionError('must not run anything')):
            t.write_install_script()
        self.assertEqual(self.app.errors, [])
        title, msg = self.app.messages[-1]
        self.assertIn('never runs it', msg)
        path = msg.split('\n\n')[1]
        self.assertTrue(path.lower().endswith('.cmd') and os.path.isfile(path), path)
        # TTS3000 keeps no words of its own: no script
        self.assertIn('disabled', self.tab('tts3000').install_btn.state())

    def test_silent_test_render_warns(self):
        from voiceforge import lexicon
        t = self.tab('tts3000')
        t.info['available'] = True
        t.word.set('zorbly')
        t.pron.set('XXXX')
        silent = lexicon.TestResult(engine='tts3000', word='zorbly', text='zorbly', pron='XXXX', ipa='',
                                    pcm=np.zeros(0, np.int16), rate=11025, voice='v')
        with mock.patch('voiceforge.lexicon.test', return_value=silent):
            t.test()
        self.assertIn('said nothing', t.result.cget('text'))
        loud = lexicon.TestResult(engine='microsoft', word='ZORBLY', text='ZORBLY', pron='Z AO1 R B L IY0',
                                  ipa='zˈɔɹbli', pcm=(3000 * np.sin(np.arange(4000) * 0.1)).astype(np.int16),
                                  rate=22050, voice='Sam', spoken='Z AO1 R B L IY0')
        t = self.tab('microsoft')
        t.word.set('Zorbly')
        t.pron.set('Z AO1 R B L IY0')
        with mock.patch('voiceforge.lexicon.test', return_value=loud):
            t.test()
        self.assertIn('The engine spoke: Z AO1 R B L IY0', t.result.cget('text'))
        self.assertIsNotNone(t.player.pcm)
        self.assertEqual(self.app.errors, [])

    def test_replace_import_with_skipped_rows_works_after_yes(self):
        """Regression (round-3 review, major): the page asked, got Yes, then called import_csv(replace=True)
        without confirm=True, so the library refused and the user saw 'Import with confirm=True'."""
        from voiceforge import lexicon
        for w in lexicon.list_words('truvoice'):
            lexicon.remove_word('truvoice', w.word)
        lexicon.add_word('truvoice', 'Tomato', 'tXmAtO')
        lexicon.add_word('truvoice', 'Zorbly', 'zcRblE')
        t = self.tab('truvoice')
        t.refresh()
        mixed = os.path.join(self.tmp, 'mixed_tv.csv')
        with open(mixed, 'w', encoding='utf-8') as f:
            f.write('word,pron\nBlorp,blcRp\n123,???\n')
        t.replace.set(True)
        try:
            self.app.auto_answers['open_file'] = mixed
            self.app.auto_answers['yes_no'] = False
            t.import_csv()
            self.assertEqual(sorted(w.word for w in lexicon.list_words('truvoice')), ['TOMATO', 'ZORBLY'])
            self.app.auto_answers['yes_no'] = True
            t.import_csv()
        finally:
            t.replace.set(False)
        self.assertEqual(self.app.errors, [], [e['message'] for e in self.app.errors])
        self.assertEqual([w.word for w in lexicon.list_words('truvoice')], ['BLORP'])
        self.assertIn('imported mixed_tv.csv', self.app.status_var.get())

    def test_restore_offers_the_readable_entries(self):
        from voiceforge import lexicon
        t = self.tab('microsoft')
        lexicon.add_word('microsoft', 'Gamma', 'G AE1 M AH0')
        t.refresh()
        files = t._backup_files
        with open(files[0], 'wb') as f:                      # one good entry, one the engine would reject
            f.write(b'[MSTTSUSERLEXVER100]\r\nDELTA\tD EH1 L T AH0 \r\nW0RD\tQQ9 \r\n')
        t._fill_backups()
        before = [w.word for w in lexicon.list_words('microsoft')]
        t.backups.selection_set('b0')
        self.app.auto_answers['yes_no'] = False
        t.restore()
        self.assertEqual([w.word for w in lexicon.list_words('microsoft')], before)
        self.assertIn('not restored', self.app.status_var.get())
        t.backups.selection_set('b0')
        self.app.auto_answers['yes_no'] = True
        t.restore()
        self.assertEqual(self.app.errors, [])
        self.assertEqual([w.word for w in lexicon.list_words('microsoft')], ['DELTA'])
        self.assertIn('readable entries', self.app.status_var.get())

    def test_word_warnings_silent_add_and_error_wording(self):
        from voiceforge import lexicon
        from voiceforge.gui.pages import dictionary as D
        self.assertEqual(D.MS_LONGEST_SPOKEN, lexicon.ms.MAX_SPOKEN_WORD)
        t = self.tab('microsoft')
        # 65 letters: the engine still uses it (the old page asked about anything over 64)
        t.word.set('Ab' * 32 + 'c')
        t.pron.set('AE1 B')
        self.app.auto_answers['yes_no'] = False
        t.add()
        self.assertEqual(self.app.errors, [])
        self.assertIn(('AB' * 32 + 'C'), [w.word for w in lexicon.list_words('microsoft')])
        # a word the engine skips (ten copies of one letter first): asked, and No keeps it out
        t.word.set('C' * 10 + 'D')
        t.add()
        self.assertNotIn('C' * 10 + 'D', [w.word for w in lexicon.list_words('microsoft')])
        # a bad pronunciation names the bad tokens once and the phone list once
        t.word.set('Bad')
        t.pron.set('Q Q9 ZZ')
        t.add()
        msg = self.app.errors[-1]['message']
        self.assertEqual(msg.count('ZH'), 1, msg)
        self.assertIn("'Q', 'Q9', 'ZZ' are not phones", msg)
        self.app.errors.clear()
        # TTS3000: Add after a silent Test asks first
        t3 = self.tab('tts3000')
        t3.info['available'] = True
        t3.word.set('Zorbly')
        t3.pron.set('XXXX')
        silent = lexicon.TestResult(engine='tts3000', word='zorbly', text='zorbly', pron='XXXX', ipa='',
                                    pcm=np.zeros(0, np.int16), rate=11025, voice='v')
        with mock.patch('voiceforge.lexicon.test', return_value=silent):
            t3.test()
        self.app.auto_answers['yes_no'] = False
        t3.add()
        self.assertNotIn('Zorbly', [w.word for w in lexicon.list_words('tts3000')])
        self.app.auto_answers['yes_no'] = True
        t3.add()
        self.assertIn('Zorbly', [w.word for w in lexicon.list_words('tts3000')])
        lexicon.remove_word('tts3000', 'Zorbly')
        # tooltips are written for people, not programmers
        for txt in D.TIPS.values():
            self.assertNotIn('=True', txt)
            self.assertNotIn('confirm', txt)
        lines = D.storage_summary('microsoft', {'real_path': r'C:\x\Lex\me.lex', 'staged_path': r'C:\w\me.lex',
                                                'notes': [r'Only an administrator can change C:\x; install_script() '
                                                          'writes a .cmd', 'n2']})
        self.assertFalse(any('install_script' in s for s in lines))
        self.assertIn('n2', lines)

    def test_helpers(self):
        from voiceforge.gui.pages import dictionary as D
        self.assertTrue(any(x.startswith('AA1') for x in D.palette_items('microsoft')))
        self.assertTrue(D.palette_items('truvoice'))
        self.assertEqual(D.palette_items('tts3000'), [])
        lines = D.storage_summary('microsoft', {'real_path': r'C:\x\Lex\me.lex', 'staged_path': r'C:\w\me.lex',
                                                'notes': ['n1']})
        self.assertTrue(any('administrator' in s for s in lines))
        self.assertIn('n1', lines)
        self.assertTrue(any('MS Agent does not see' in s for s in D.storage_summary('tts3000', {'path': 'p'})))
        p = os.path.join(self.tmp, 'mixed.csv')
        with open(p, 'w', encoding='utf-8') as f:
            f.write('word,pron\nZorbly,Z AO1 R B L IY0\nbad1,Z AO1\n')
        pre = D.csv_preview('microsoft', p)
        self.assertEqual((pre['rows'], pre['usable'], len(pre['skipped'])), (2, 1, 1))


@unittest.skipIf(FAST, 'starts the original engines')
class TestDictionaryEngine(DictionaryBase):
    def setUp(self):
        super().setUp()
        from voiceforge.engines import sapi4
        if not sapi4.available():
            self.skipTest('sapi4render / the original engine is not available')

    def test_lookup_and_test_microsoft(self):
        t = self.tab('microsoft')
        if not t.info.get('available'):
            self.skipTest('the Microsoft engine is not available')
        t.word.set('tomato')
        t.pron.set('')
        t.lookup()
        self.assertEqual(self.app.errors, [])
        self.assertIn('M', t.pron.get())
        t.word.set('Zorbly')
        t.pron.set('HH EH0 L OW1')
        t.test()
        self.assertEqual(self.app.errors, [])
        self.assertIn('HH EH0 L OW1', t.result.cget('text'))
        self.assertGreater(len(t.player.pcm), 1000)


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
