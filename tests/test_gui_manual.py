"""The desktop program's manual: Markdown parsing, topics, links, search and the docs/manual copy
(no display needed), and the rendering in the Tk Text: tables laid out as a grid, search highlights
without empty blocks (:class:`TestRendering`, skips when Tk cannot open a display; its window is
mapped but fully transparent)."""
import gc
import os
import re
import tkinter as tk
import types
import unittest

from voiceforge.gui import manual

HERE = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.join(os.path.dirname(HERE), 'docs', 'manual')

#: topics the desktop program's pages and help buttons rely on (ARCHITECTURE.md 7.2, G1 part)
REQUIRED = ['getting-started', 'first-voice', 'designing', 'presets', 'units-and-recording', 'adapting',
            'variants-and-effects', 'identity-and-guids', 'build-and-install', 'troubleshooting', 'glossary']


class TestParsing(unittest.TestCase):
    def test_blocks(self):
        md = ('# Title\n\nA paragraph\nthat continues.\n\n## Section two\n\n- one\n- two\n  continued\n  - nested\n\n'
              '1. first\n2. second\n\n```\ncode line\n```\n\n> **Tip:** text\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n---\n')
        kinds = [b.kind for b in manual.parse_blocks(md)]
        self.assertEqual(kinds, ['h1', 'p', 'h2', 'ul', 'ol', 'code', 'quote', 'table', 'hr'])
        blocks = manual.parse_blocks(md)
        self.assertEqual(blocks[1].text, 'A paragraph that continues.')
        self.assertEqual(blocks[3].items, [(0, 'one'), (0, 'two continued'), (1, 'nested')])
        self.assertEqual(blocks[4].items, [(0, 'first'), (0, 'second')])
        self.assertEqual(blocks[5].text, 'code line')
        self.assertEqual(blocks[7].rows, [['a', 'b'], ['1', '2']])

    def test_inline(self):
        runs = manual.parse_inline('Press **Save** in `Build` or see [Designing](designing#pitch) and *this*.')
        self.assertIn(('Save', ('bold',), None), runs)
        self.assertIn(('Build', ('code',), None), runs)
        self.assertIn(('Designing', ('link',), 'designing#pitch'), runs)
        self.assertIn(('this', ('italic',), None), runs)
        self.assertEqual(manual.plain('a **b** [c](d)'), 'a b c')
        self.assertEqual(manual.slugify('Vocal tract and timbre'), 'vocal-tract-and-timbre')
        self.assertEqual(manual.topic_id_for_file('x/03-designing.md'), 'designing')


class TestTopics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.topics = manual.load_topics()
        cls.by_id = {t.id: t for t in cls.topics}

    def test_required_topics(self):
        for tid in REQUIRED:
            self.assertIn(tid, self.by_id)
            self.assertTrue(self.by_id[tid].title)
            self.assertGreater(len(self.by_id[tid].plain_text()), 400, tid)

    def test_links_resolve(self):
        bad = []
        pages = {'home', 'library', 'designer', 'units', 'adapt', 'variants', 'identity', 'build', 'characters',
                 'manual'}
        for t in self.topics:
            for _label, target in re.findall(r'\[([^\]]+)\]\(([^)\s]+)\)', t.text):
                if target.startswith(('http://', 'https://')):
                    continue
                if target.startswith('page:'):
                    if target[5:] not in pages:
                        bad.append((t.id, target))
                    continue
                topic, _, anchor = target.partition('#')
                topic = topic or t.id
                if topic not in self.by_id:
                    bad.append((t.id, target))
                elif anchor and anchor not in [h[2] for h in self.by_id[topic].headings]:
                    bad.append((t.id, target))
        self.assertEqual(bad, [])

    def test_search(self):
        res = manual.search(self.topics, 'TTSModeID')
        self.assertTrue(res)
        self.assertIn(res[0][0].id, ('build-and-install', 'first-voice', 'identity-and-guids', 'glossary',
                                     'character-voice-in-ms-agent'))
        self.assertEqual(manual.search(self.topics, ''), [])
        self.assertEqual(manual.search(self.topics, 'zzqqxx-not-there'), [])

    def test_hit_count_counts_the_title_once(self):
        # 'GUID' is in the title of 'Identity and GUIDs'; the title is also a block of the body text,
        # so the count shown in the hit list must equal the hits in the text the reader sees.
        res, _ = manual.search_words(self.topics, 'GUID')
        counts = {t.id: n for t, n, _ in res}
        topic = next(t for t in self.topics if t.id == 'identity-and-guids')
        rx = re.compile(r'(?<!\w)guid\w*', re.IGNORECASE)
        self.assertEqual(counts['identity-and-guids'], len(rx.findall(topic.plain_text())))

    def test_search_several_words(self):
        res, every = manual.search_words(self.topics, 'record microphone')
        self.assertTrue(every)
        ids = [t.id for t, _, _ in res]
        self.assertIn('units-and-recording', ids[:3])
        self.assertIn('adapting', ids[:3])
        for q in ('robot voice', 'how do I make a voice louder', 'sounds like me'):
            self.assertTrue(manual.search(self.topics, q), q)
        self.assertIn('adapting', [t.id for t, _, _ in manual.search(self.topics, 'sounds like me')][:4])
        res, every = manual.search_words(self.topics, 'microphone zzqqxx')
        self.assertTrue(res)                       # no topic has both words: the ones with some of them
        self.assertFalse(every)
        self.assertEqual(manual.query_words('How do I make a voice louder?'), ['make', 'voice', 'louder'])
        self.assertEqual(manual.word_stem('recording'), 'record')

    def test_no_placeholder_text(self):
        for t in self.topics:
            low = t.text.lower()
            for word in ('lorem ipsum', 'todo', 'tbd', 'xxx'):
                self.assertNotIn(word, low, '%s contains %r' % (t.id, word))

    def test_docs_copy_in_sync(self):
        expected = manual.docs_files()
        for name, text in expected.items():
            p = os.path.join(DOCS, name)
            self.assertTrue(os.path.isfile(p), '%s missing: run "python -m voiceforge.gui.manual docs/manual"' % p)
            with open(p, encoding='utf-8') as f:
                self.assertEqual(f.read(), text, '%s is out of date: run "python -m voiceforge.gui.manual docs/manual"'
                                 % p)
        docs_text = expected['01-getting-started.md']
        self.assertNotIn('](page:', docs_text)
        self.assertIn('](02-first-voice.md)', docs_text)


class TestLayoutHelpers(unittest.TestCase):
    def test_wrap_runs(self):
        width = lambda s, st: len(s)                                   # noqa: E731 (one pixel per character)
        lines = manual.wrap_runs([('aaa bbb ccc', (), None)], 7, width)
        self.assertEqual([''.join(r[0] for r in ln) for ln in lines], ['aaa bbb', 'ccc'])
        runs = [('one ', (), None), ('two', ('bold',), None), (' three', (), None)]   # a run ending in a space
        lines = manual.wrap_runs(runs, 7, width)
        self.assertEqual([''.join(r[0] for r in ln) for ln in lines], ['one two', 'three'])
        self.assertIn(('two', ('bold',), None), lines[0])
        lines = manual.wrap_runs([('ab ', (), None), ('cd', (), None)], 3, width)
        self.assertEqual([''.join(r[0] for r in ln) for ln in lines], ['ab ', 'cd'])  # no line starts with a space
        self.assertEqual(manual.wrap_runs([('longword', (), None)], 3, width), [[('longword', (), None)]])
        self.assertEqual(manual.wrap_runs([], 10, width), [[]])

    def test_mix(self):
        self.assertEqual(manual.mix('#000000', '#ffffff', 0.5), '#808080')
        self.assertEqual(manual.mix('#262a31', '#3b414b', 0.0), '#262a31')
        self.assertEqual(manual.mix('#262a31', '#3b414b', 1.0), '#3b414b')


class TestRendering(unittest.TestCase):
    """The MarkdownView of the Manual page, with the real theme and fonts."""

    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as e:
            raise unittest.SkipTest('no display for Tk: %s' % e)
        try:
            cls.root.attributes('-alpha', 0.0)                 # mapped, so the layout is real, but invisible
        except tk.TclError:
            pass
        from voiceforge.gui.theme import ThemeManager
        cls.theme = ThemeManager(cls.root, 'light')
        cls.view = manual.MarkdownView(cls.root, types.SimpleNamespace(theme=cls.theme), lambda target: None)
        cls.view.pack(fill='both', expand=True)
        cls.root.geometry('640x720+0+0')
        cls.root.update()
        cls.topics = {t.id: t for t in manual.load_topics()}

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()
        cls.root = cls.theme = cls.view = None          # free the window's Tk objects here, on the Tk thread
        gc.collect()

    def setUp(self):
        self.text = self.view.text
        if self.theme.name != 'light':
            self.theme.apply('light')
        self.root.geometry('640x720+0+0')
        self.root.update()

    def show(self, topic):
        self.view.show(topic if isinstance(topic, manual.Topic) else self.topics[topic])
        self.root.update()

    def bbox(self, index):
        self.text.see(index)
        self.text.update_idletasks()
        b = self.text.bbox(index)
        self.assertIsNotNone(b, index)
        return b

    def area_x(self):
        """Screen x of the left edge of the text area (tab stops and margins count from there)."""
        return int(self.text.cget('padx')) + int(self.text.cget('borderwidth'))

    def table_rows(self):
        """{table tag: [(line number, row tag, [cell start indices])]} of the shown topic."""
        out = {}
        last = int(self.text.index('end-1c').split('.')[0])
        for n in range(1, last + 1):
            names = self.text.tag_names('%d.0' % n)
            tag = next((x for x in names if x.startswith('table-')), None)
            row = next((x for x in names if x in ('thead', 'trow0', 'trow1')), None)
            if tag is None or row is None:
                continue
            line = self.text.get('%d.0' % n, '%d.end' % n)
            starts, col = ['%d.0' % n], 0
            for i, ch in enumerate(line):
                if ch == '\t':
                    col += 1
                    starts.append('%d.%d' % (n, i + 1))
            out.setdefault(tag, []).append((n, row, starts))
        return out

    # ------------------------------------------------------------------ tables
    def test_tables_are_grids(self):
        """Every table of the manual: one tab stop per column, each cell starts exactly at its column in
        every row, the header row is styled, and the cells are not in the monospace font."""
        topics = [t for t in self.topics.values() if any(b.kind == 'table' for b in t.blocks)]
        self.assertGreaterEqual(len(topics), 5)
        x0 = self.area_x()
        for topic in topics:
            self.show(topic)
            tables = self.table_rows()
            md_tables = [b for b in topic.blocks if b.kind == 'table']
            self.assertEqual(len(tables), len(md_tables), topic.id)
            for (tag, rows), block in zip(sorted(tables.items(), key=lambda kv: kv[1][0][0]), md_tables):
                ncol = max(len(r) for r in block.rows)
                stops = [int(self.text.tag_cget(tag, 'lmargin1'))]
                tabs = self.text.tk.splitlist(self.text.tk.call(self.text, 'tag', 'cget', tag, '-tabs'))
                stops += [int(float(str(s))) for s in tabs]
                self.assertEqual(len(stops), ncol, (topic.id, tag))
                self.assertEqual(int(self.text.tag_cget(tag, 'lmargin2')), stops[-1], (topic.id, tag))
                self.assertEqual(rows[0][1], 'thead', topic.id)
                self.assertIn('bold', self.text.tag_names(rows[0][2][0]))
                self.assertEqual(len(rows), len(block.rows), (topic.id, tag))
                self.assertEqual(['trow%d' % (i % 2 == 0) for i in range(1, len(rows))], [r[1] for r in rows[1:]])
                for (n, _row, starts), cells in zip(rows, block.rows):
                    self.assertEqual(len(starts), ncol, (topic.id, n))
                    got = self.text.get('%d.0' % n, '%d.end' % n).split('\t')
                    self.assertEqual(got, [manual.plain(c) for c in cells] + [''] * (ncol - len(cells)))
                    for k, ix in enumerate(starts):
                        if not got[k]:
                            continue
                        self.assertEqual(self.bbox(ix)[0], x0 + stops[k], (topic.id, n, k, got[k]))
                        fonts = {str(self.text.tag_cget(x, 'font')) for x in self.text.tag_names(ix)} - {''}
                        self.assertNotIn('VFMono', fonts, (topic.id, n, k))
                    self.assertIn('bold', self.text.tag_names(starts[0]))   # the first column is bold

    def test_long_cell_wraps_under_its_column(self):
        """Identity and GUIDs at a narrow width: a long 'Meaning' wraps onto lines that start under the
        Meaning column (the hanging indent), not at the left edge."""
        self.show('identity-and-guids')
        rows = next(iter(self.table_rows().values()))
        n, _, starts = next(r for r in rows if self.text.get(r[2][0], r[2][1]).strip() == 'Name')
        lines = self.text.count('%d.0' % n, '%d.end' % n, 'update', 'displaylines')
        lines = lines[0] if isinstance(lines, tuple) else lines
        self.assertGreaterEqual(lines or 0, 1, 'the Name row should wrap at 640 pixels')
        col_x = self.bbox(starts[1])[0]
        second = self.text.index('%s +1 display lines display linestart' % starts[1])
        self.assertEqual(int(second.split('.')[0]), n)                  # still the same row
        self.assertEqual(self.bbox(second)[0], col_x)

    def test_wide_window_ends_the_table_at_its_content(self):
        self.show('identity-and-guids')
        tag = next(iter(self.table_rows()))
        natural, pad = self.view._tables[tag]
        self.assertEqual(int(self.text.tag_cget(tag, 'rmargin')), pad)  # narrow: the rows span the page
        self.root.geometry('1900x720+0+0')
        self.root.update()
        area = self.text.winfo_width() - 2 * int(self.text.cget('padx'))
        self.assertEqual(int(self.text.tag_cget(tag, 'rmargin')), area - natural)
        rows = self.table_rows()[tag]
        n, _, starts = max(rows, key=lambda r: len(self.text.get('%d.0' % r[0], '%d.end' % r[0])))
        lines = self.text.count('%d.0' % n, '%d.end' % n, 'update', 'displaylines')
        self.assertFalse(lines and (lines[0] if isinstance(lines, tuple) else lines), 'no row wraps when wide')

    def test_long_first_column_cell_is_wrapped(self):
        md = ('# T\n\n| Key | Value |\n|---|---|\n| %s | short |\n| b | %s |\n'
              % (' '.join(['word'] * 40), ' '.join(['text'] * 60)))
        blocks = manual.parse_blocks(md)
        self.show(manual.Topic('t', 'T', '', md, blocks, []))
        tag, rows = next(iter(self.table_rows().items()))
        self.assertGreater(len(rows), 3)                               # the long key took several lines
        stops = [int(self.text.tag_cget(tag, 'lmargin1')), int(self.text.tag_cget(tag, 'lmargin2'))]
        for n, row, starts in rows:
            first = self.text.get(starts[0], '%s lineend' % starts[0]).split('\t')[0]
            if first:
                self.assertLessEqual(self.view._font['bold'].measure(first), stops[1] - stops[0], first)
        self.assertEqual(len({r[1] for r in rows[1:-1]}), 1)            # the wrapped key lines share one row colour

    def test_theme_switch_recolours_tables(self):
        self.show('presets')
        tag = next(iter(self.table_rows()))
        for name in ('dark', 'light'):
            self.theme.apply(name)
            c = self.theme.colors
            self.assertEqual(self.text.tag_cget('thead', 'background'), manual.mix(c['surface'], c['border'], 0.42))
            self.assertEqual(self.text.tag_cget('thead', 'foreground'), c['heading'])
            self.assertEqual(self.text.tag_cget(tag, 'rmargincolor'), c['surface'])

    # ------------------------------------------------------------------ search highlight
    def test_highlight_fills_no_empty_block(self):
        """Searching 'GUID' in Identity and GUIDs used to paint an empty orange block at the end of the
        'Base speed and retime' section: the 16 pixels of space above the 'GUIDs' heading belonged to
        the heading line, and Tk fills a line's spacing with a tag's background. Every highlight now
        covers its word and at most a few pixels around it."""
        self.show('identity-and-guids')
        self.assertGreater(self.view.highlight('GUID'), 5)
        ranges = self.text.tag_ranges('match')
        self.assertTrue(ranges)
        heading = None
        for a, b in zip(ranges[0::2], ranges[1::2]):
            word = self.text.get(a, b)
            self.assertRegex(word, r'^\w+$', (str(a), word))            # never empty, blank or a line end
            self.assertEqual(word.lower(), 'guid')
            bh = self.bbox(a)[3]                                       # the text's own height
            h = self.text.dlineinfo(a)[3]                              # the line with its spacing
            self.assertLessEqual(h - bh, 2 * manual.ROW_SPACING, 'highlight of %s at %s is %d px taller than the '
                                 'text' % (word, a, h - bh))
            if 'h2' in self.text.tag_names(a):
                heading = a
        self.assertIsNotNone(heading, 'the GUIDs heading is highlighted')
        # the space above the heading is still there, on a line of its own that nothing highlights
        above = self.text.index('%s linestart -1 line' % heading)
        self.assertEqual(self.text.get(above, '%s lineend' % above), '')
        self.bbox(above)
        self.assertGreaterEqual(self.text.dlineinfo(above)[3], manual.SPACE['h2'][0])
        self.assertFalse(set(self.text.tag_names(above)) & {'match', 'match_current'})

    def test_no_line_with_text_has_large_spacing(self):
        """No tag gives a line with text more than ROW_SPACING pixels above or below it (vertical space
        between blocks is made of spacer lines), so no search hit can grow into an empty block."""
        allowed = {'li0', 'li1', 'li2'}                               # 3 px under each list item
        for name in self.text.tag_names():
            if name.startswith('space-') or name in allowed:
                continue
            for opt in ('spacing1', 'spacing3'):
                v = self.text.tag_cget(name, opt)
                if v not in ('', None):
                    self.assertLessEqual(int(float(str(v))), manual.ROW_SPACING, (name, opt))
        for topic in self.topics.values():
            self.show(topic)
            for name in self.text.tag_names():
                if name.startswith('space-'):
                    for a, b in zip(*[iter(self.text.tag_ranges(name))] * 2):
                        self.assertRegex(self.text.get(a, b), r'^\n+$', (topic.id, name))


def tearDownModule():
    """Wait for the job threads and free what is left of the windows here, on the Tk thread (a worker thread
    must never free a Tk object: tests/test_gui_threads.py)."""
    from voiceforge.gui import worker
    worker.wait_for_workers(60)
    gc.collect()


if __name__ == '__main__':
    unittest.main()
