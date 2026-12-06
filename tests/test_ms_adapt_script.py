"""Tests for voiceforge.ms.adapt_script (the guided recording script for adaptation).

* fast: the generated corpus (deterministic, readable), the readability filter, harvesting from the
  local Python library, the usage table and greedy prompt choice on the offline front end
  (approximate unit lists), coverage, save/load, the tree key;
* engine (VOICEFORGE_FAST=1 skips): batched unit lists (one render, a bookmark per sentence) equal
  single renders, and a small exact script.
"""
import os
import random
import tempfile
import unittest

from voiceforge.errors import ValidationError
from voiceforge.ms import adapt_script as S
from tests import needs_frontend_data

_CACHE = {}


def stock(name):
    if name not in _CACHE:
        from voiceforge.ms import MSVoice
        try:
            _CACHE[name] = MSVoice.stock(name)
        except Exception as ex:
            raise unittest.SkipTest('stock voice %s unavailable: %s' % (name, ex))
    return _CACHE[name]


class TestCorpus(unittest.TestCase):
    def test_agent_sentences(self):
        a = S.agent_sentences(seed=0)
        self.assertGreater(len(a), 800)
        self.assertEqual(a[:50], S.agent_sentences(seed=0)[:50])
        self.assertEqual(len(set(a)), len(a))
        self.assertFalse(any(ch.isdigit() for s in a for ch in s))
        self.assertGreater(sum(S.readable(s, 4, 16) for s in a) / len(a), 0.9)
        self.assertEqual(len(S.agent_sentences(25)), 25)

    def test_readable(self):
        self.assertTrue(S.readable('Please wait a moment while I check your mail.'))
        for bad in ('Version 2 is out now for everyone.', 'Short one.', 'Ask the IT desk about your login now.',
                    'This has (brackets) in it for no reason.', 'no capital letter at the start here.'):
            self.assertFalse(S.readable(bad), bad)

    def test_harvest_and_corpus(self):
        h = S.harvest_sentences(max_sentences=60, sources=('python',))
        self.assertGreater(len(h), 20)
        self.assertTrue(all(S.readable(s, 4, 22) for s in h))
        c = S.corpus(120, sources=('agent',))
        self.assertEqual(len(c), 120)
        self.assertEqual({src for _, src in c}, {'agent'})
        self.assertEqual(c, S.corpus(120, sources=('agent',)))

    def test_code_like(self):
        """Round-3 review: guided scripts asked people to read 'Return true if the object is any kind of
        function or method.' aloud. code_like() flags such sentences; no generated one is flagged."""
        for s in ('Return true if the object is any kind of function or method.',
                  'Raises an error when the file is closed.', 'The default value of the argument is used.',
                  'Stop running the event loop.', 'Release a semaphore, incrementing the internal counter.',
                  'Use the max_size setting for this.', 'Call getValue on it first.'):
            self.assertTrue(S.code_like(s), s)
        for s in ('Would you like me to read this page for you?', 'Your picture has been saved.',
                  'Goodbye for now, and have a lovely evening.'):
            self.assertFalse(S.code_like(s), s)
        self.assertFalse([s for s in S.agent_sentences(seed=0) if S.code_like(s)])

    def test_harvest_is_cached(self):
        """Reading the Python library took several seconds of every guided script (release verification:
        135 s to choose 20 sentences): the harvest is kept for the process and in the work folder."""
        from unittest import mock
        from voiceforge import paths
        S._HARVEST_MEMO.clear()
        args = dict(max_sentences=50, sources=('python',), seed=11)
        with mock.patch.object(S, '_harvest', wraps=S._harvest) as h:
            a = S.harvest_sentences(**args)
            b = S.harvest_sentences(**args)                       # this process: no second harvest
            self.assertEqual(h.call_count, 1)
            S._HARVEST_MEMO.clear()
            c = S.harvest_sentences(**args)                       # a new process: from the work folder
            self.assertEqual(h.call_count, 1)
            d = S.harvest_sentences(cache=False, **args)
            self.assertEqual(h.call_count, 2)
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        self.assertEqual(a, d)
        cache = os.path.join(paths.work_dir(), 'adapt_cache')
        self.assertTrue([f for f in os.listdir(cache) if f.startswith('harvest_')])
        self.assertNotEqual(S._harvest_key(50, ('python',), 11, 4, 22), S._harvest_key(50, ('python',), 12, 4, 22))
        self.assertNotEqual(S._harvest_key(50, ('python',), 11, 4, 22), S._harvest_key(50, ('docs',), 11, 4, 22))

    def test_engine_threads(self):
        self.assertTrue(2 <= S.engine_threads() <= 8)


@needs_frontend_data
class TestOfflineScript(unittest.TestCase):
    """Usage and prompts with the offline front end (no engine; approximate unit lists)."""

    @classmethod
    def setUpClass(cls):
        cls.sam = stock('sam')
        cls.sents = [(s, 'agent') for s in S.agent_sentences(60, seed=2)] + \
                    [(s, 'harvest') for s in S.harvest_sentences(60, sources=('python',))]
        cls.usage = S.unit_usage(cls.sam, sentences=cls.sents, engine='python', cache=False)

    def test_usage(self):
        u = self.usage
        self.assertFalse(u.exact)
        self.assertEqual(u.tree, S.tree_key(self.sam))
        self.assertGreater(len(u.counts), 200)
        self.assertTrue(all(1 <= k <= self.sam.inventory.n_units for k in u.counts))
        # the two sources contribute equally by default
        share = {}
        for s in u.sentences:
            share[s['source']] = share.get(s['source'], 0.0) + len(s['units']) * u.weights[s['source']]
        self.assertAlmostEqual(share['agent'] / u.total, 0.5, places=6)
        top = u.top(5)
        self.assertEqual(len(top), 5)
        self.assertGreaterEqual(top[0][2], top[-1][2])
        u2 = S.UnitUsage.from_dict(u.to_dict())
        self.assertEqual(u2.counts, u.counts)

    def test_greedy_beats_random(self):
        sc = S.make_script(self.sam, n=6, usage=self.usage, holdout=0.0)
        self.assertEqual(len(sc.prompts), 6)
        self.assertEqual(len(set(sc.texts())), 6)
        self.assertTrue(all(S.readable(t) for t in sc.texts()))
        self.assertTrue(all(p.new_units for p in sc.prompts))
        pool = [s for s in self.usage.sentences if S.readable(s['text']) and s['source'] in S.PROMPT_SOURCES]
        rng = random.Random(0)
        rand = []
        for _ in range(20):
            pick = rng.sample(pool, 6)
            rand.append(S.coverage([x for s in pick for x in s['units']], self.usage)['token'])
        self.assertGreater(sc.coverage['token'], max(rand))
        self.assertGreater(sc.coverage['token'], 0.2)

    def test_prompts_are_not_programming_docs(self):
        """Round-3 review: guided scripts asked people to read docstrings aloud ("Return true if the
        object is any kind of function or method."). Harvested text only weighs the usage now."""
        sc = S.make_script(self.sam, n=12, usage=self.usage, holdout=0.0)
        agent = {s['text'] for s in self.usage.sentences if s['source'] == 'agent'}
        self.assertTrue(set(sc.texts()) <= agent, set(sc.texts()) - agent)
        every = S.make_script(self.sam, n=40, usage=self.usage, holdout=0.0, prompt_sources=None)
        harvested = {s['text'] for s in self.usage.sentences if s['source'] == 'harvest'}
        self.assertTrue(set(every.texts()) & harvested, 'prompt_sources=None takes every source')
        # ... but never a sentence that reads like programming documentation (release verification:
        # "never pick Python-docstring-style sentences", whatever the sources)
        self.assertFalse([t for t in every.texts() if t in harvested and S.code_like(t)], every.texts())

    def test_no_assistant_sentences_still_no_docstrings(self):
        """A corpus without the generated sentences falls back to the harvested ones, leaving out every
        sentence that reads like programming documentation."""
        only = S.UnitUsage.from_dict(self.usage.to_dict())
        only.sentences = [s for s in only.sentences if s['source'] == 'harvest']
        with self.assertLogs('voiceforge.ms.adapt_script', 'WARNING'):
            sc = S.make_script(self.sam, n=8, usage=only, holdout=0.0)
        self.assertTrue(sc.prompts)
        self.assertFalse([t for t in sc.texts() if S.code_like(t)], sc.texts())

    def test_heldout_does_not_leak(self):
        """The held-out sentences do not steer the choice: changing their unit lists leaves the
        prompts as they are (the greedy weights used to count the whole corpus, held-out part
        included), and the held-out coverage comes with a random-prompt baseline."""
        a = S.make_script(self.sam, n=5, usage=self.usage, holdout=0.3, seed=3)
        u2 = S.UnitUsage.from_dict(self.usage.to_dict())
        rng = random.Random(1)
        order = list(range(len(u2.sentences)))
        random.Random(3).shuffle(order)                        # the hold-out make_script draws (seed 3)
        hold = set(order[:int(len(u2.sentences) * 0.3)])
        top = [u for u, _, _ in self.usage.top(40)]
        for i in hold:                                          # flood the hold-out with other units
            u2.sentences[i] = dict(u2.sentences[i], units=[rng.choice(top) for _ in range(60)])
        u2.counts = {}
        for s in u2.sentences:
            for u in s['units']:
                u2.counts[u] = u2.counts.get(u, 0.0) + u2.weights.get(s['source'], 1.0)
        b = S.make_script(self.sam, n=5, usage=u2, holdout=0.3, seed=3)
        self.assertEqual(a.texts(), b.texts())
        c = a.coverage
        self.assertIn('heldout_other_random_mean', c)
        self.assertTrue(0.0 <= c['heldout_other_random_mean'] <= c['heldout_other_random_p95'] <= 1.0)
        self.assertEqual(len(c['corpus_id']), 12)

    def test_save_load_and_text(self):
        sc = S.make_script(self.sam, n=3, usage=self.usage)
        with tempfile.TemporaryDirectory() as d:
            p = S.save_script(sc, os.path.join(d, 'script.json'))
            back = S.load_script(p)
        self.assertEqual(back.texts(), sc.texts())
        self.assertEqual(back.units(), sc.units())
        self.assertTrue(sc.text().startswith(' 1. '))
        with self.assertRaises(ValidationError):
            S.Script.from_dict({'format': 'something else'})

    def test_wrong_tree_refused(self):
        with self.assertRaises(ValidationError):
            S.make_script(stock('mary'), n=3, usage=self.usage)
        with self.assertRaises(ValidationError):
            S.make_script(self.sam, n=0, usage=self.usage)

    def test_tree_key(self):
        self.assertEqual(S.tree_key(stock('mary')), S.tree_key(stock('mike')))
        self.assertNotEqual(S.tree_key(stock('mary')), S.tree_key(self.sam))

    def test_params_have_help(self):
        for k, spec in S.SCRIPT_PARAMS.items():
            self.assertTrue(spec['help'], k)
            self.assertLessEqual(spec['min'], spec['default'])
            self.assertLessEqual(spec['default'], spec['max'])


def _engine():
    if os.environ.get('VOICEFORGE_FAST'):
        raise unittest.SkipTest('VOICEFORGE_FAST=1: engine tests skipped')
    from voiceforge.engines import sapi4
    if not sapi4.available():
        raise unittest.SkipTest('sapi4render / msttssyn.dll not available')
    return sapi4


class TestEngineScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sapi4 = _engine()
        cls.mary = stock('mary')

    def test_batched_unit_lists_are_exact(self):
        texts = ['Would you like me to read this page for you?', 'Your picture has been saved.',
                 'Thank you for waiting, that was very helpful.', 'Press the space bar when you are ready.']
        batched, exact = S.prompt_units(self.mary, texts, engine='engine', batch=4)
        self.assertTrue(exact)
        for t, ul in zip(texts, batched):
            r = self.sapi4.render_voice_file(self.mary.clone(name='VF Mary'), t, dump_segments=True)
            self.assertEqual(ul, [(s.name, int(s.unit)) for s in r.segments.segments if s.unit > 0], t)

    def test_small_exact_script(self):
        sents = [(s, 'agent') for s in S.agent_sentences(40, seed=4)]
        u = S.unit_usage(self.mary, sentences=sents, engine='engine', cache=False)
        self.assertTrue(u.exact)
        sc = S.make_script(self.mary, n=4, usage=u, holdout=0.25)
        self.assertTrue(sc.exact)
        self.assertEqual(len(sc.prompts), 4)
        self.assertTrue(0.0 < sc.coverage['heldout_token'] <= 1.0)


if __name__ == '__main__':
    unittest.main()
