"""VoiceForge Studio: start the server on a free port in a thread and call every endpoint app.js uses.

Fast tests use the python speaking path and the cheap design parameters; engine-backed calls (the
original msttssyn.dll through sapi4render, the L&H harness) skip themselves without the tools or
with VOICEFORGE_FAST=1. ``node --check`` validates app.js when node is installed.
"""
import base64
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import numpy as np

from voiceforge import paths
from voiceforge.studio import server as S
from voiceforge.wavio import write_wav
from tests import needs_frontend_data

FAST = os.environ.get('VOICEFORGE_FAST') == '1'
STATIC = os.path.join(os.path.dirname(S.__file__), 'static')


def _have_stock():
    try:
        paths.stock_ms_voice('sam')
        return True
    except (KeyError, FileNotFoundError, OSError):
        return False


def _engine():
    if FAST or os.name != 'nt':
        return False
    from voiceforge.engines import sapi4
    return sapi4.available()


def _harness():
    if FAST or os.name != 'nt':
        return False
    from voiceforge.engines import lhharness
    return lhharness.available() and bool(paths.lh_voice_dlls())


class StudioBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix='vf_studio_test_')
        # everything the server writes through paths.work_dir() (install staging, projects, caches) goes
        # into this class's temp folder too, never into the real %LOCALAPPDATA%\VoiceForge (round-3 release
        # review: every run left a vf_studio_install_test-* folder with a 1.6 MB .vce in install-staging)
        cls._old_work = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(cls.work, 'work')
        cls.httpd, cls.studio = S.make_server('127.0.0.1', 0, work_dir=cls.work)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:%d' % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        if cls._old_work is None:
            os.environ.pop('VOICEFORGE_WORK', None)
        else:
            os.environ['VOICEFORGE_WORK'] = cls._old_work
        shutil.rmtree(cls.work, ignore_errors=True)

    # ------------------------------------------------------------------ http helpers
    def req(self, method, path, body=None, token=True, headers=None, raw=False):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        h = {'Content-Type': 'application/json'} if body is not None else {}
        if token:
            h['X-VoiceForge-Token'] = self.studio.token
        h.update(headers or {})
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=300) as resp:
                payload = resp.read()
                status, ctype = resp.status, resp.headers.get('Content-Type', '')
                disp = resp.headers.get('Content-Disposition', '')
        except urllib.error.HTTPError as e:
            payload, status, ctype, disp = e.read(), e.code, e.headers.get('Content-Type', ''), ''
            e.close()
        if raw:
            return status, payload, ctype, disp
        return status, (json.loads(payload.decode('utf-8')) if ctype.startswith('application/json') else payload)

    def ok(self, method, path, body=None):
        status, data = self.req(method, path, body)
        self.assertEqual(status, 200, '%s %s -> %s %s' % (method, path, status, data))
        return data

    def task(self, start, timeout=600):
        self.assertIn('task', start)
        end = time.time() + timeout
        while time.time() < end:
            t = self.ok('GET', '/api/tasks/' + start['task'])
            self.assertIn(t['status'], ('queued', 'running', 'done', 'error'))
            if t['status'] == 'done':
                return t['result']
            if t['status'] == 'error':
                self.fail('task failed: %s %s' % (t['error'], t['problems'][:3]))
            time.sleep(0.1)
        self.fail('task timed out')

    def task_error(self, start, timeout=300):
        end = time.time() + timeout
        while time.time() < end:
            t = self.ok('GET', '/api/tasks/' + start['task'])
            if t['status'] in ('done', 'error'):
                return t
            time.sleep(0.1)
        self.fail('task timed out')

    def wav_ok(self, aid):
        status, payload, ctype, _ = self.req('GET', '/api/audio/%s?t=%s' % (aid, self.studio.token), token=False, raw=True)
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith('audio/wav'))
        self.assertEqual(payload[:4], b'RIFF')
        return payload


class TestStaticAndSecurity(StudioBase):
    def test_index_has_token_and_assets(self):
        status, payload, ctype, _ = self.req('GET', '/', token=False, raw=True)
        self.assertEqual(status, 200)
        html = payload.decode('utf-8')
        self.assertIn(self.studio.token, html)
        self.assertNotIn('{{TOKEN}}', html)
        for asset in ('/static/app.js', '/static/style.css'):
            self.assertIn(asset, html)
            st, body, ct, _ = self.req('GET', asset, token=False, raw=True)
            self.assertEqual(st, 200, asset)
            self.assertGreater(len(body), 1000)
        st, _, ct, _ = self.req('GET', '/favicon.ico', token=False, raw=True)
        self.assertEqual(st, 200)

    def test_no_external_resources(self):
        for fn in ('index.html', 'app.js', 'style.css'):
            with open(os.path.join(STATIC, fn), encoding='utf-8') as f:
                text = f.read()
            self.assertIsNone(re.search(r'(?:src|href)\s*=\s*["\']https?://', text), fn)
            self.assertNotIn('@import url(http', text)
            self.assertNotIn('fonts.googleapis', text)

    def test_every_element_id_used_by_app_js_exists(self):
        with open(os.path.join(STATIC, 'app.js'), encoding='utf-8') as f:
            js = f.read()
        with open(os.path.join(STATIC, 'index.html'), encoding='utf-8') as f:
            html = f.read()
        ids = set(re.findall(r'id="([^"]+)"', html))
        # literal lookups only ($('#name')); ids built at run time ('d-' + key) are created by app.js itself
        used = set(re.findall(r"\$\('#([A-Za-z0-9_-]+)'\)", js))
        self.assertGreater(len(used), 50)
        self.assertEqual(sorted(used - ids), [])
        for sel in re.findall(r"\$\('#([A-Za-z0-9_-]+) [^']+'\)", js):          # '#u-table tbody' etc.
            self.assertIn(sel, ids)

    def test_api_needs_token(self):
        st, data = self.req('GET', '/api/status', token=False)
        self.assertEqual(st, 403)
        self.assertIn('token', data['error'])
        st, data = self.req('GET', '/api/status', token=False, headers={'X-VoiceForge-Token': 'wrong'})
        self.assertEqual(st, 403)

    def test_foreign_host_refused(self):
        st, data = self.req('GET', '/api/status', headers={'Host': 'evil.example.com'})
        self.assertEqual(st, 403)

    def test_unknown_routes_and_methods(self):
        st, data = self.req('GET', '/api/nothing')
        self.assertEqual(st, 404)
        st, data = self.req('DELETE', '/api/status')
        self.assertEqual(st, 405)
        st, data = self.req('GET', '/static/../server.py', token=False)
        self.assertIn(st, (404, 400))
        st, data = self.req('GET', '/api/voices/vdeadbeef')
        self.assertEqual(st, 404)
        st, data = self.req('GET', '/api/tasks/t00000000')
        self.assertEqual(st, 404)

    def test_bad_bodies(self):
        st, payload, _, _ = self.req('POST', '/api/voices/open', raw=True, headers={'Content-Type': 'application/json'})
        self.assertEqual(st, 400)
        r = urllib.request.Request(self.base + '/api/voices/open', data=b'{not json', method='POST',
                                   headers={'X-VoiceForge-Token': self.studio.token})
        try:
            urllib.request.urlopen(r, timeout=30)
            self.fail('expected 400')
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)
            e.close()

    def test_static_metadata_endpoints(self):
        s = self.ok('GET', '/api/status')
        self.assertIn('engines', s)
        self.assertTrue(s['engines']['python'])
        sc = self.ok('GET', '/api/design/schema')
        keys = {x['key'] for x in sc['sliders']}
        self.assertTrue({'pitch_scale', 'speed_scale', 'formant_shift', 'bandwidth_scale', 'tilt_db_per_oct',
                         'breathiness', 'roughness', 'loudness_db'} <= keys)
        for x in sc['sliders']:
            self.assertLessEqual(x['min'], x['default'])
            self.assertLessEqual(x['default'], x['max'])
        ef = self.ok('GET', '/api/effects')
        self.assertIn('telephone', [e['name'] for e in ef['named']])
        self.assertEqual(len(ef['reverb_presets']), 7)
        pr = self.ok('GET', '/api/presets')['presets']
        self.assertGreaterEqual(len(pr), 10)
        self.assertTrue(all(p['description'] for p in pr))
        self.ok('GET', '/api/tasks')

    def test_json_is_standard_even_with_non_finite_floats(self):
        b = S.json_bytes({'a': float('-inf'), 'b': [np.float64('nan'), 1.5], 'c': np.array([1.0, np.inf]), 'd': 2})
        self.assertEqual(json.loads(b), {'a': None, 'b': [None, 1.5], 'c': [1.0, None], 'd': 2})

        def strict(payload):          # what browsers' JSON.parse accepts: no NaN / Infinity tokens
            return json.loads(payload.decode('utf-8'), parse_constant=lambda c: self.fail('bare %s in the JSON' % c))
        t = self.studio.tasks.submit('test', 'non-finite result', lambda task: {'snr_db': float('-inf'), 'x': np.float32('nan')})
        self.studio.tasks.wait(t.id, 30)
        st, payload, ctype, _ = self.req('GET', '/api/tasks/' + t.id, raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(strict(payload)['result'], {'snr_db': None, 'x': None})

    def test_index_controls_are_labelled(self):
        from html.parser import HTMLParser
        with open(os.path.join(STATIC, 'index.html'), encoding='utf-8') as f:
            html = f.read()

        class P(HTMLParser):
            def __init__(self):
                super().__init__()
                self.controls, self.label_for, self.loose_labels, self.depth = [], set(), [], []

            def handle_starttag(self, tag, attrs):
                a = dict(attrs)
                if tag == 'label':
                    self.depth.append({'for': a.get('for'), 'wraps': False, 'text': ''})
                    if a.get('for'):
                        self.label_for.add(a['for'])
                elif tag in ('input', 'select', 'textarea') and a.get('type') != 'hidden':
                    if self.depth:
                        self.depth[-1]['wraps'] = True
                    self.controls.append((a.get('id'), bool(self.depth), a.get('aria-label') or a.get('aria-labelledby')))

            def handle_data(self, data):
                if self.depth:
                    self.depth[-1]['text'] += data

            def handle_endtag(self, tag):
                if tag == 'label' and self.depth:
                    lab = self.depth.pop()
                    if not lab['for'] and not lab['wraps']:
                        self.loose_labels.append(lab['text'].strip())
        p = P()
        p.feed(html)
        unlabelled = [c[0] for c in p.controls if not (c[1] or c[2] or (c[0] and c[0] in p.label_for))]
        self.assertEqual(unlabelled, [])
        self.assertEqual(p.loose_labels, [], 'labels tied to no control')

    def test_app_js_avoids_spread_over_audio(self):
        with open(os.path.join(STATIC, 'app.js'), encoding='utf-8') as f:
            js = f.read()
        # Math.max(...array) overflows the call stack for long arrays (a unit replaced by a long take)
        self.assertIsNone(re.search(r'Math\.(?:max|min)\([^)]*\.\.\.', js))

    def test_spectrogram_helper(self):
        x = (np.sin(np.arange(4000) * 2 * np.pi * 1000 / 22050) * 10000).astype(np.int16)
        sp = S.spectrogram(x, 22050)
        q = np.frombuffer(base64.b64decode(sp['data']), np.uint8).reshape(sp['frames'], sp['bins'])
        self.assertEqual(int(np.argmax(q.mean(axis=0))), round(1000 / (22050 / 256)))
        self.assertEqual(S.spectrogram(np.zeros(10, np.int16), 22050)['frames'], 1)


@unittest.skipUnless(_have_stock(), 'the pack (stock voices) is not available')
class TestVoices(StudioBase):
    def open(self, src='sam'):
        return self.ok('POST', '/api/voices/open', {'source': src})

    def test_library_and_open(self):
        lib = self.ok('GET', '/api/library')
        self.assertEqual([s['id'] for s in lib['stock']], ['sam', 'mary', 'mike'])
        d = self.open('mary')
        self.assertEqual(d['name'], 'Mary')
        self.assertTrue(d['stock_guid'])
        self.assertEqual(len(d['variants_detail']), 7)
        self.assertIn(d['id'], [v['id'] for v in self.ok('GET', '/api/voices')['voices']])
        self.assertEqual(self.ok('GET', '/api/voices/' + d['id'])['guid'], d['guid'])
        st, data = self.req('POST', '/api/voices/open', {'source': 'nobody-here'})
        self.assertEqual(st, 400)
        self.assertIn('unknown voice', data['error'])
        self.ok('DELETE', '/api/voices/' + d['id'])
        st, _ = self.req('GET', '/api/voices/' + d['id'])
        self.assertEqual(st, 404)

    def test_upload_and_download_round_trip(self):
        d = self.open('sam')
        c = self.ok('POST', '/api/voices/%s/clone' % d['id'], {'name': 'VF Studio Clone'})
        self.assertNotEqual(c['guid'], d['guid'])
        st, vce, ctype, disp = self.req('GET', '/api/voices/%s/download/vce?t=%s' % (c['id'], self.studio.token),
                                        token=False, raw=True)
        self.assertEqual(st, 200)
        self.assertIn('VF_Studio_Clone.vce', disp)
        st, cfg, _, _ = self.req('GET', '/api/voices/%s/download/cfg?t=%s' % (c['id'], self.studio.token), token=False, raw=True)
        self.assertEqual(st, 200)
        up = self.ok('POST', '/api/voices/upload', {'name': 'x.vce', 'vce': base64.b64encode(vce).decode(),
                                                    'cfg': base64.b64encode(cfg).decode()})
        self.assertEqual((up['name'], up['guid']), ('VF Studio Clone', c['guid']))
        self.assertEqual(len(up['variants_detail']), 1)
        st, z, ctype, _ = self.req('GET', '/api/voices/%s/download/zip?t=%s' % (c['id'], self.studio.token), token=False, raw=True)
        self.assertEqual(st, 200)
        import zipfile
        names = zipfile.ZipFile(io.BytesIO(z)).namelist()
        self.assertIn('VF_Studio_Clone.vce', names)
        st, z, _, _ = self.req('GET', '/api/voices/%s/download/project?t=%s' % (c['id'], self.studio.token), token=False, raw=True)
        self.assertEqual(st, 200)
        self.assertTrue(any(n.endswith('voice.json') for n in zipfile.ZipFile(io.BytesIO(z)).namelist()))
        st, data = self.req('POST', '/api/voices/upload', {'vce': base64.b64encode(b'not a compound file').decode()})
        self.assertEqual(st, 400)

    def test_identity_clones_stock_and_syncs_cfg_pitch(self):
        d = self.open('sam')
        r = self.ok('POST', '/api/voices/%s/identity' % d['id'],
                    {'name': 'VF Ident', 'gender': 'female', 'age': 14, 'style': 'Test', 'base_pitch_hz': 140,
                     'base_speed_wpm': 160})
        self.assertEqual(r['id'], d['id'])
        self.assertNotEqual(r['guid'], d['guid'])                  # cloned before editing
        self.assertTrue(r['notes'])
        self.assertEqual((r['name'], r['gender'], r['age'], r['base_pitch_hz']), ('VF Ident', 'female', 14, 140))
        self.assertEqual(r['inherited'], {'base_pitch_hz': 140, 'base_speed_wpm': 160})
        g = r['guid']
        r2 = self.ok('POST', '/api/voices/%s/identity' % d['id'], {'new_guid': True})
        self.assertNotEqual(r2['guid'], g)
        st, data = self.req('POST', '/api/voices/%s/identity' % d['id'], {'base_pitch_hz': 5})
        self.assertEqual(st, 400)
        v = self.ok('GET', '/api/voices/%s/validate' % d['id'])
        self.assertTrue(v['ok'], v['errors'])

    def test_identity_refusals_leave_the_voice_unchanged(self):
        m = self.open('mary')
        st, data = self.req('POST', '/api/voices/%s/identity' % m['id'], {'name': 'Голос'})
        self.assertEqual(st, 400)
        self.assertIn('ANSI', data['error'])
        g = self.ok('GET', '/api/voices/' + m['id'])
        self.assertEqual((g['name'], g['guid'], g['stock_guid']), ('Mary', m['guid'], True))   # not even cloned
        self.assertIn('Mary in Hall', [v['name'] for v in g['variants_detail']])
        k = self.open('mike')
        for body in ({'speaker': 'S' * 400, 'style': 'T' * 400}, {'style': 'T' * 300}, {'name': 'Fine', 'gender': 'robot'},
                     {'name': ['not', 'text']}):
            st, data = self.req('POST', '/api/voices/%s/identity' % k['id'], body)
            self.assertEqual(st, 400, body)
            g = self.ok('GET', '/api/voices/' + k['id'])                    # still readable
            self.assertEqual((g['name'], g['speaker'], g['guid']), ('Mike', k['speaker'], k['guid']), body)
        self.assertTrue(self.ok('GET', '/api/voices/%s/validate' % k['id'])['ok'])
        # base speed: a reference value unless retime is asked for
        r = self.ok('POST', '/api/voices/%s/identity' % k['id'], {'name': 'VF Ref Mike', 'base_speed_wpm': 220})
        self.assertEqual(r['base_speed_wpm'], 220)
        self.assertTrue(any('reference value' in n for n in r['notes']), r['notes'])
        rows0 = {u['unit']: u['dur_mean_ms'] for u in self.ok('GET', '/api/voices/%s/units?q=AA1&limit=3' % k['id'])['units']}
        r = self.ok('POST', '/api/voices/%s/identity' % k['id'], {'base_speed_wpm': 330, 'retime': True})
        self.assertLessEqual(abs(r['base_speed_wpm'] - 330), 2)
        rows1 = {u['unit']: u['dur_mean_ms'] for u in self.ok('GET', '/api/voices/%s/units?q=AA1&limit=3' % k['id'])['units']}
        for u, dm in rows0.items():
            self.assertAlmostEqual(rows1[u] / dm, 220 / 330, places=2)
        st, data = self.req('POST', '/api/voices/%s/identity' % k['id'], {'base_speed_wpm': 3000, 'retime': True})
        self.assertEqual(st, 400)
        self.assertIn('duration factor', data['error'])

    def test_save_project_never_overwrites_another_voice(self):
        old = os.environ.get('VOICEFORGE_WORK')
        os.environ['VOICEFORGE_WORK'] = os.path.join(self.work, 'work_projects')
        try:
            s = self.open('sam')
            a = self.ok('POST', '/api/voices/%s/clone' % s['id'], {'name': 'VF Same Name'})
            b = self.ok('POST', '/api/voices/%s/clone' % s['id'], {'name': 'VF Same Name'})
            pa = self.task(self.ok('POST', '/api/voices/%s/project' % a['id'], {'dir': ''}))['path']
            pb = self.task(self.ok('POST', '/api/voices/%s/project' % b['id'], {'dir': ''}))['path']
            self.assertNotEqual(os.path.normcase(pa), os.path.normcase(pb))          # VF_Same_Name_2.vfvoice
            self.assertEqual(self.task(self.ok('POST', '/api/voices/%s/project' % a['id'], {'dir': ''}))['path'], pa)

            def guid_in(p):
                with open(os.path.join(p, 'voice.json'), encoding='utf-8') as f:
                    return json.load(f)['identity']['guid'].strip('{}').lower()
            self.assertEqual(guid_in(pa), a['guid'].strip('{}').lower())
            st, data = self.req('POST', '/api/voices/%s/project' % b['id'], {'dir': pa})
            self.assertEqual(st, 409)
            self.assertIn('another voice', data['error'])
            self.assertEqual(guid_in(pa), a['guid'].strip('{}').lower())
            mine = os.path.join(self.work, 'mine.vfvoice')                       # someone else's files
            os.makedirs(mine)
            with open(os.path.join(mine, 'notes.txt'), 'w') as f:
                f.write('mine')
            st, data = self.req('POST', '/api/voices/%s/project' % b['id'], {'dir': mine})
            self.assertEqual(st, 409)
            self.assertIn('not a VoiceForge project', data['error'])
            plain = os.path.join(self.work, 'plain_dir')                           # DIR/<Name>.vfvoice is new: fine
            p = self.task(self.ok('POST', '/api/voices/%s/project' % b['id'], {'dir': plain}))['path']
            self.assertEqual(os.path.basename(p), 'VF_Same_Name.vfvoice')
            self.task(self.ok('POST', '/api/voices/%s/project' % b['id'], {'dir': pa, 'overwrite': True}))
            self.assertEqual(guid_in(pa), b['guid'].strip('{}').lower())
        finally:
            if old is None:
                os.environ.pop('VOICEFORGE_WORK', None)
            else:
                os.environ['VOICEFORGE_WORK'] = old

    def test_variants_add_remove(self):
        d = self.open('sam')
        r = self.ok('POST', '/api/voices/%s/variants' % d['id'],
                    {'name': '{name} Radio', 'effects': ['radio', 'gain:2'], 'chr_tag': 'Radio'})
        names = [v['name'] for v in r['variants_detail']]
        self.assertEqual(r['name'], 'Sam Custom')                     # stock voice cloned and renamed first
        self.assertIn('Sam Custom Radio', names)
        added = next(v for v in r['variants_detail'] if v['name'] == 'Sam Custom Radio')
        self.assertEqual(added['chr_tag'], '\\Chr="Radio"\\')
        self.assertEqual(added['base_pitch_hz'], 100)         # Sam's .cfg header says 113 Hz: pinned to the voice
        self.assertTrue(any('stock GUID' in n for n in r['notes']))
        st, data = self.req('POST', '/api/voices/%s/variants' % d['id'], {'name': 'x', 'effects': ['nonsense']})
        self.assertEqual(st, 400)
        r = self.ok('DELETE', '/api/voices/%s/variants/%d' % (d['id'], added['index']))
        self.assertNotIn('Sam Custom Radio', [v['name'] for v in r['variants_detail']])
        st, _ = self.req('DELETE', '/api/voices/%s/variants/99' % d['id'])
        self.assertEqual(st, 400)

    @needs_frontend_data
    def test_units_endpoints(self):
        d = self.open('sam')
        r = self.ok('GET', '/api/voices/%s/units?q=AA1&limit=5' % d['id'])
        self.assertGreater(r['total'], 5)
        self.assertEqual(len(r['units']), 5)
        self.assertTrue(all(u['phone'] == 'AA1' for u in r['units']))
        self.assertIn('AA1', r['phones'])
        uid = r['units'][2]['unit']
        u = self.ok('GET', '/api/voices/%s/units/%d' % (d['id'], uid))
        self.assertEqual(u['label'], 'AA1[3]')
        self.assertEqual(len(u['track']['lsf_hz']), u['n_frames'])
        self.assertEqual(len(u['track']['lsf_hz'][0]), 20)
        self.assertGreater(len(u['pcm']), 100)
        self.assertGreater(u['spectrogram']['frames'], 1)
        self.wav_ok(u['audio'])
        self.assertEqual(self.ok('GET', '/api/voices/%s/units?q=%%23%d' % (d['id'], uid))['units'][0]['unit'], uid)
        st, _ = self.req('GET', '/api/voices/%s/units/999999' % d['id'])
        self.assertEqual(st, 404)
        t = self.ok('POST', '/api/voices/%s/text_units' % d['id'], {'text': 'Hello world', 'engine': 'python'})
        self.assertEqual(t['engine'], 'python')
        self.assertTrue(any(s['phone'] == 'HH' for s in t['segments']))

    def test_unit_replace(self):
        d = self.open('mike')
        r = self.ok('GET', '/api/voices/%s/units?q=IY1&limit=1' % d['id'])
        uid = r['units'][0]['unit']
        sr = 22050
        tt = np.arange(int(0.12 * sr)) / sr
        x = sum(np.sin(2 * np.pi * h * 120 * tt) / h for h in range(1, 20)) * 6000
        wav = write_wav(None, x.astype(np.int16), sr)
        res = self.task(self.ok('POST', '/api/voices/%s/units/%d/replace' % (d['id'], uid),
                                {'wav': base64.b64encode(wav).decode()}))
        self.assertEqual(res['unit'], uid)
        self.assertGreater(res['report']['frames'], 3)
        self.wav_ok(res['audio'])
        det = self.ok('GET', '/api/voices/' + d['id'])
        self.assertTrue(det['modified'])
        self.assertFalse(det['stock_guid'])
        st, data = self.req('POST', '/api/voices/%s/units/%d/replace' % (d['id'], uid), {'wav': base64.b64encode(b'xx').decode()})
        self.assertEqual(st, 400)
        # a silent take (muted microphone) is refused before anything changes
        k = self.open('mike')
        st, data = self.req('POST', '/api/voices/%s/units/%d/replace' % (k['id'], uid),
                            {'wav': base64.b64encode(write_wav(None, np.zeros(5000, np.int16), sr)).decode()})
        self.assertEqual(st, 400)
        self.assertIn('silent', data['error'])
        self.assertFalse(self.ok('GET', '/api/voices/' + k['id'])['modified'])

    @needs_frontend_data
    def test_speak_python_and_design_cheap(self):
        sp = self.task(self.ok('POST', '/api/speak', {'voice': 'sam', 'text': 'Hello there.', 'engine': 'python'}))
        self.assertEqual(sp['engine'], 'python')
        self.assertGreater(sp['seconds'], 0.3)
        self.wav_ok(sp['audio'])
        st, data = self.req('POST', '/api/speak', {'voice': 'sam', 'text': '  '})
        self.assertEqual(st, 400)
        st, data = self.req('POST', '/api/speak', {'voice': 'sam', 'text': 'x', 'engine': 'warp-drive'})
        self.assertEqual(st, 400)
        des = {'pitch_scale': 1.2, 'speed_scale': 0.9, 'loudness_db': 1.0, 'name': 'VF Studio Design',
               'variants': [{'name': '{name} Phone', 'effects': ['telephone']}], 'formant_warp': [], 'excitation_eq': [],
               'gender': '', 'age': None}
        r = self.task(self.ok('POST', '/api/design', {'base': 'mike', 'design': des, 'text': 'Testing one two.',
                                                      'engine': 'python', 'ab': True}))
        self.assertEqual(r['voice']['name'], 'VF Studio Design')
        self.assertEqual(r['preview']['engine'], 'python')
        self.wav_ok(r['preview']['audio'])
        self.wav_ok(r['base_preview']['audio'])
        self.assertEqual(r['report']['pitch']['new_hz'], 136)
        vid = r['voice']['id']
        det = self.ok('GET', '/api/voices/' + vid)
        self.assertIn('VF Studio Design Phone', [v['name'] for v in det['variants_detail']])
        sp = self.task(self.ok('POST', '/api/speak', {'voice': vid, 'text': 'Hi.', 'engine': 'python', 'variant': 'VF Studio Design Phone'}))
        self.wav_ok(sp['audio'])
        st, data = self.req('POST', '/api/design', {'base': 'mike', 'design': {'pitch_scale': 99}})
        self.assertEqual(st, 400)
        st, data = self.req('POST', '/api/design', {'base': 'mike', 'design': {'bogus_field': 1}})
        self.assertEqual(st, 400)
        st, data = self.req('POST', '/api/design', {'base': 'mike', 'design': {'seed': -1, 'breathiness': 0.2}})
        self.assertEqual(st, 400)                                   # refused up front, not at apply time
        self.assertIn('seed', data['error'])
        p = self.task(self.ok('POST', '/api/voices/%s/project' % vid, {'dir': os.path.join(self.work, 'projects')}))
        self.assertTrue(os.path.isfile(os.path.join(p['path'], 'voice.json')))
        lib = self.ok('GET', '/api/library')
        self.assertIn(vid, [v['id'] for v in lib['session']])

    def test_install_plan_scripts(self):
        d = self.open('sam')
        st, data = self.req('POST', '/api/voices/%s/install' % d['id'], {})
        self.assertEqual(st, 400)                                    # stock GUID
        c = self.ok('POST', '/api/voices/%s/clone' % d['id'], {'name': 'VF Studio Install Test'})
        r = self.ok('POST', '/api/voices/%s/install' % c['id'], {'cfg': True})
        staged = os.path.join(self.work, 'work', 'install-staging')
        self.assertTrue(os.path.isdir(staged) and any(n.startswith('vf_studio_install_test')
                                                      for n in os.listdir(staged)),
                        'the voice is staged in the test work folder, not in the real one')
        self.assertIn('snippets', r)
        self.assertIn(c['guid'], r['snippets']['vbscript'])
        if r['ok']:
            st, payload, ctype, disp = self.req('GET', '/api/files/%s?t=%s' % (r['script'], self.studio.token), token=False, raw=True)
            self.assertEqual(st, 200)
            text = payload.decode('utf-8-sig')
            self.assertIn('RunAsAdministrator', text)
            self.assertTrue(r['script_path'].startswith(self.work))
        else:
            self.assertTrue(r['errors'])          # e.g. the engine is not registered on this machine

    def test_adapt_requires_recordings(self):
        d = self.open('sam')
        st, data = self.req('POST', '/api/voices/%s/adapt' % d['id'], {'recordings': []})
        self.assertEqual(st, 400)


@unittest.skipUnless(_have_stock() and _engine(), 'needs the original MS engine (sapi4render) and the pack')
class TestEngine(StudioBase):
    def test_engine_speak_and_ab_design(self):
        sp = self.task(self.ok('POST', '/api/speak', {'voice': 'mary', 'text': 'Hello there.', 'engine': 'engine',
                                                      'variant': 'Mary in Hall'}))
        self.assertEqual(sp['engine'], 'engine')
        self.wav_ok(sp['audio'])
        r = self.task(self.ok('POST', '/api/design', {'base': 'sam', 'design': {'pitch_scale': 1.3, 'name': 'VF AB'},
                                                      'text': 'Testing.', 'engine': 'engine', 'ab': True}))
        self.assertEqual(r['preview']['engine'], 'engine')
        self.assertEqual(r['base_preview']['engine'], 'engine')
        a = self.wav_ok(r['preview']['audio'])
        b = self.wav_ok(r['base_preview']['audio'])
        self.assertNotEqual(a, b)
        o = self.ok('POST', '/api/voices/open', {'source': 'sam'})
        t = self.ok('POST', '/api/voices/%s/text_units' % o['id'], {'text': 'Hello world'})
        self.assertEqual(t['engine'], 'hybrid')
        self.assertEqual([s['unit'] for s in t['segments'] if s['unit']][:4], [263, 2927, 521, 2432])

    def test_adapt_task(self):
        from voiceforge.engines import sapi4
        text = 'Please bring seven small boxes of fresh bread to the kitchen.'
        r = sapi4.render(text, voice='Mary')
        wav = write_wav(None, np.asarray(r.pcm, np.int16), r.rate)
        d = self.ok('POST', '/api/voices/open', {'source': 'sam'})
        res = self.task(self.ok('POST', '/api/voices/%s/adapt' % d['id'],
                                {'recordings': [{'text': text, 'wav': base64.b64encode(wav).decode()}],
                                 'strength': 1.0, 'name': 'VF Studio Adapted'}))
        self.assertEqual(res['voice']['name'], 'VF Studio Adapted')
        self.assertGreater(res['voice']['base_pitch_hz'], 130)
        self.assertIn('global', res['report'])
        self.assertTrue(res['previews'] and 'audio' in res['previews'][0])
        self.wav_ok(res['previews'][0]['audio'])

    def test_installed_library(self):
        r = self.ok('GET', '/api/library/installed?refresh=1')
        self.assertIn('modes', r)
        self.assertTrue(any(m['name'] == 'Sam' for m in r['modes']) or r['errors'])


@unittest.skipUnless(_harness(), 'needs the L&H voices and tools/vfharness')
class TestLH(StudioBase):
    def test_lh_open_design_preview_build_install(self):
        meta = self.ok('GET', '/api/lh/voices')
        self.assertIn('eng', [v['code'] for v in meta['voices']])
        self.assertIn('tilt', meta['vq_fields'])
        d = self.ok('POST', '/api/lh/open', {'voice': 'lh:eng:male'})
        self.assertEqual(len(d['speakers']), 9)
        self.assertIsNotNone(d['voice_quality'])
        st, data = self.req('POST', '/api/lh/%s/design' % d['id'], {'design': {'speakers': [{'index': 1, 'rate': 99}]}})
        self.assertEqual(st, 400)
        st, data = self.req('POST', '/api/lh/%s/design' % d['id'], {'design': {'warp_factor': 2}})
        self.assertEqual(st, 400)
        r = self.ok('POST', '/api/lh/%s/design' % d['id'],
                    {'design': {'pitch_semitones': 3, 'speakers': [{'index': 1, 'rate': -1}],
                                'voice_quality': [{'index': 1, 'tilt': 0.85}]}})
        self.assertEqual(r['design']['pitch_semitones'], 3)
        p = self.task(self.ok('POST', '/api/lh/%s/preview' % d['id'], {'mode': 'phones', 'compare': True}))
        self.wav_ok(p['audio'])
        self.wav_ok(p['original'])
        self.assertTrue(p['changes'])
        py = self.task(self.ok('POST', '/api/lh/%s/preview' % d['id'], {'mode': 'python', 'compare': False}))
        self.wav_ok(py['audio'])
        b = self.task(self.ok('POST', '/api/lh/%s/build' % d['id']))
        self.assertTrue(os.path.isfile(b['path']))
        st, payload, ctype, disp = self.req('GET', '/api/files/%s?t=%s' % (b['file'], self.studio.token), token=False, raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(payload[:2], b'MZ')
        inst = self.ok('POST', '/api/lh/%s/install' % d['id'])
        self.assertIn('plan', inst)
        self.assertIn(d['id'], [x['id'] for x in self.ok('GET', '/api/library')['lh_session']])
        self.ok('DELETE', '/api/lh/' + d['id'])


def _have_lh():
    try:
        return bool(paths.lh_voice_dlls())
    except OSError:
        return False


@unittest.skipUnless(_have_lh(), 'the L&H voices are not available')
class TestLHDesignChecks(StudioBase):
    def test_design_endpoint_checks_every_field(self):
        d = self.ok('POST', '/api/lh/open', {'voice': 'lh:eng:male'})
        for bad in ({'formant_shift': 5}, {'gain_db': 'loud'}, {'formant_shift': 1.1, 'formant_method': 'bogus'},
                    {'breathiness': 3}, {'pitch_table': 'x'}, {'speakers': [{'index': 1, 'rate': 'fast'}]},
                    {'voice_quality': [{'index': 1, 'warp': 2}]}):
            st, data = self.req('POST', '/api/lh/%s/design' % d['id'], {'design': bad})
            self.assertEqual(st, 400, bad)
            self.assertEqual(self.ok('GET', '/api/lh/' + d['id'])['design'], {}, bad)          # nothing stored
        r = self.ok('POST', '/api/lh/%s/design' % d['id'], {'design': {'formant_shift': '1.1', 'gain_db': 2,
                                                                       'formant_method': 'auto'}})
        self.assertEqual(r['design']['formant_shift'], 1.1)
        # a voice without a voice-quality table refuses VQ edits right away
        g = self.ok('POST', '/api/lh/open', {'voice': 'lh:ged:female'})
        self.assertIsNone(g['voice_quality'])
        st, data = self.req('POST', '/api/lh/%s/design' % g['id'], {'design': {'voice_quality': [{'index': 1, 'tilt': 0.9}]}})
        self.assertEqual(st, 400)
        self.assertIn('voice-quality', data['error'])


class TestAppJs(unittest.TestCase):
    def test_node_check(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node is not installed')
        r = subprocess.run([node, '--check', os.path.join(STATIC, 'app.js')], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_endpoints_in_app_js_exist(self):
        with open(os.path.join(STATIC, 'app.js'), encoding='utf-8') as f:
            js = f.read()
        root = tempfile.mkdtemp(prefix='vf_studio_routes_')
        self.addCleanup(shutil.rmtree, root, True)
        api = S.Api(S.Studio(root))
        literal = set(re.findall(r"'(/api/[a-z_/]+)", js))
        samples = {
            '/api/voices/': '/api/voices/v0123abcd', '/api/lh/': '/api/lh/l0123abcd', '/api/tasks/': '/api/tasks/t0123abcd',
            '/api/audio/': '/api/audio/a0123abcd', '/api/files/': '/api/files/f0123abcd',
        }
        for p in sorted(literal):
            probe = samples.get(p, p)
            if probe.endswith('/'):
                continue
            hit = any(rx.match(probe) for _, rx, _ in api.routes)
            self.assertTrue(hit, 'app.js calls %s but the server has no such route' % p)
        for sub in ('/units', '/units/12', '/units/12/replace', '/adapt', '/text_units', '/variants', '/variants/2',
                    '/install', '/identity', '/validate', '/project', '/clone', '/download/zip'):
            self.assertTrue(any(rx.match('/api/voices/v0123abcd' + sub) for _, rx, _ in api.routes), sub)
            self.assertIn(sub.split('/')[1], js)
        for sub in ('/design', '/build', '/preview', '/install'):
            self.assertTrue(any(rx.match('/api/lh/l0123abcd' + sub) for _, rx, _ in api.routes), sub)


if __name__ == '__main__':
    unittest.main()
