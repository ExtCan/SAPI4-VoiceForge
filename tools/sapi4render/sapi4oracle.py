"""sapi4oracle - Python front end for sapi4render.exe (SAPI 4 reference renderer).

Importable (numpy only) and a CLI:

    py -I sapi4oracle.py list [--json]
    py -I sapi4oracle.py render --voice Sam --text "Hello." --out x.wav [--pitch x1.2] [--speed 200] ...
    py -I sapi4oracle.py summary x.json            # words / phonemes with sample positions
    py -I sapi4oracle.py segments x.json --tsv     # phoneme segmentation table
    py -I sapi4oracle.py reference [--outdir DIR] [--only ms,tv,lh,lhx] [--force]
    py -I sapi4oracle.py selftest

The renderer itself is the 32-bit C++ program sapi4render.exe next to this file
(build with build.cmd). Everything here only shells out to it and parses the
WAV / JSON sidecars it writes.
"""
import os
import sys
import json
import wave
import hashlib
import subprocess
import re
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
# %VOICEFORGE_SAPI4RENDER% selects another build (e.g. sapi4render_dev.exe), as in voiceforge.engines.sapi4
EXE = os.environ.get('VOICEFORGE_SAPI4RENDER') or os.path.join(HERE, 'sapi4render.exe')
ROOT = os.path.abspath(os.path.join(HERE, '..', '..', '..'))          # ...\Voices
DECOMPILED = os.path.join(ROOT, 'Decompiled')
REFERENCE_DIR = os.path.join(DECOMPILED, 'reference', 'sapi4oracle')
RESEARCH_OUT = os.path.join(DECOMPILED, 'research_out', 'sapi4_oracle')
EXTRACTED = os.path.join(DECOMPILED, 'extracted')

MS_ENGINE = '{E0725551-286F-11D0-8E73-00A0C9083363}'
TRUVOICE_ENGINE = '{CA141FD0-AC7F-11D1-97A3-0060082730FF}'
TTS3000_ENGINE = '{5FB67320-BF4B-11D1-AF19-444553540000}'


class RenderError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# running the exe
# ---------------------------------------------------------------------------
def _engine_args(engine_dll=None, engine_clsid=None, voice_dir=None, voice_file=None):
    a = []
    if engine_dll:
        a += ['--engine-dll', engine_dll]
    if engine_clsid:
        a += ['--engine-clsid', engine_clsid]
    if voice_dir:
        a += ['--voice-dir', voice_dir]
    if voice_file:
        a += ['--voice-file', voice_file]
    return a


def _run(args, timeout=300):
    if not os.path.exists(EXE):
        raise RenderError('sapi4render.exe not built: run build.cmd in ' + HERE)
    p = subprocess.run([EXE] + args, capture_output=True, timeout=timeout)
    out = p.stdout.decode('utf-8', 'replace')
    err = p.stderr.decode('utf-8', 'replace')
    return p.returncode, out, err


def list_modes(**engine):
    rc, out, err = _run(['list', '--json'] + _engine_args(**engine))
    if rc != 0:
        raise RenderError('list failed rc=%d: %s' % (rc, err.strip()))
    return json.loads(out)['modes']


def attrs(voice, **engine):
    rc, out, err = _run(['attrs', '--voice', voice] + _engine_args(**engine))
    if rc != 0:
        raise RenderError('attrs failed rc=%d: %s' % (rc, err.strip()))
    return json.loads(out)


def phonemes(voice, text, **engine):
    rc, out, err = _run(['phonemes', '--voice', voice, '--text', text] + _engine_args(**engine))
    if rc != 0:
        raise RenderError('phonemes failed rc=%d: %s' % (rc, err.strip()))
    return json.loads(out)


def render(voice, text, out_wav, events=None, tsv=None, sink='custom', pitch=None, speed=None,
           volume=None, tags=True, charset='text', timeout=120, extra=(), dump_segments=None, **engine):
    """Render `text` with SAPI4 mode `voice` (name or {GUID}; None with voice_file) to `out_wav`.

    pitch/speed/volume: absolute engine units (int) or a relative factor as
    the string 'x0.8'. dump_segments: path for the MS engine's synthesis
    segment dump (see README). Returns the summary dict printed by the exe.
    """
    args = ['render', '--text', text, '--out', out_wav, '--sink', sink,
            '--charset', charset, '--timeout', str(timeout)]
    if voice:
        args += ['--voice', voice]
    if events:
        args += ['--events', events]
    if tsv:
        args += ['--tsv', tsv]
    if dump_segments:
        args += ['--dump-segments', dump_segments]
    for name, v in (('--pitch', pitch), ('--speed', speed), ('--volume', volume)):
        if v is not None:
            args += [name, str(v)]
    if not tags:
        args.append('--no-tags')
    args += list(extra)
    args += _engine_args(**engine)
    rc, out, err = _run(args, timeout=timeout + 60)
    line = out.strip().splitlines()[-1] if out.strip() else ''
    try:
        res = json.loads(line)
    except ValueError:
        raise RenderError('render failed rc=%d: %s %s' % (rc, out.strip(), err.strip()))
    res['rc'] = rc
    res['stderr'] = err.strip()
    if rc != 0:
        raise RenderError('render rc=%d: %s %s' % (rc, line, err.strip()))
    return res


# ---------------------------------------------------------------------------
# reading results
# ---------------------------------------------------------------------------
def read_wav(path):
    """-> (rate, int16 numpy array [n] mono or [n, ch])."""
    with wave.open(path, 'rb') as w:
        rate, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        a = np.frombuffer(raw, dtype='<i2')
    elif sw == 1:
        a = (np.frombuffer(raw, dtype=np.uint8).astype(np.int16) - 128) * 256
    else:
        raise ValueError('unsupported sample width %d' % sw)
    if ch > 1:
        a = a.reshape(-1, ch)
    return rate, a


def load_events(path):
    with open(path, 'rb') as f:
        return json.loads(f.read().decode('utf-8'))


def _block_align(ev):
    fmt = ev.get('wave', {}).get('format') or {}
    return fmt.get('nBlockAlign') or 2, fmt.get('nSamplesPerSec') or 22050


def words(ev):
    """Word events: [{'word', 'char_offset', 'sample', 'time_s'}] in stream order."""
    ba, rate = _block_align(ev)
    out = []
    for e in ev['events']:
        if e['type'] == 'WordPosition':
            sp = e.get('stream_pos', e.get('qTimeStamp', 0))
            out.append({'word': e.get('word', ''), 'char_offset': e['char_offset'],
                        'sample': sp // ba, 'time_s': sp / ba / rate})
    return out


def bookmarks(ev):
    ba, rate = _block_align(ev)
    return [{'mark': e['mark'], 'sample': e.get('stream_pos', 0) // ba}
            for e in ev['events'] if e['type'] == 'BookMark' and e['src'] == 'buf']


def segments(ev):
    """Phoneme/viseme segmentation from ITTSNotifySink::Visual events.

    Each Visual event marks the START of a phoneme at stream_pos; a segment
    ends where the next one starts (the last ends at the end of the audio).
    Several events at the same position (TruVoice batches) are kept; their
    duration is then 0 except for the last one.
    """
    ba, rate = _block_align(ev)
    total = ev.get('wave', {}).get('data_bytes', 0) // ba
    vis = [e for e in ev['events'] if e['type'] == 'Visual']
    vis.sort(key=lambda e: (e.get('stream_pos', 0), e['seq']))
    segs = []
    for i, e in enumerate(vis):
        start = e.get('stream_pos', 0) // ba
        end = vis[i + 1].get('stream_pos', 0) // ba if i + 1 < len(vis) else total
        segs.append({'ipa': e['ipa']['ch'], 'ipa_cp': e['ipa']['cp'], 'engine': e['engine']['ch'],
                     'engine_cp': e['engine']['cp'], 'start': start, 'end': max(start, end),
                     'start_s': start / rate, 'dur_s': max(0, end - start) / rate,
                     'hints': e.get('hints', 0), 'mouth': e.get('mouth')})
    return segs


def summary(ev):
    ba, rate = _block_align(ev)
    lines = ['mode: %s  (%s)' % (ev['mode']['szModeName'], ev['mode']['gModeID']),
             'text: %s' % ev['text'],
             'wave: %d Hz, %d bytes, %.3f s, status=%s' % (rate, ev['wave']['data_bytes'],
                                                         ev['wave']['seconds'], ev['status'])]
    lines.append('words: ' + '  '.join('%s@%.3f' % (w['word'], w['time_s']) for w in words(ev)))
    segs = segments(ev)
    lines.append('phonemes (ipa/engine@start_s+dur): ' +
                 ' '.join('%s/%s@%.3f+%.3f' % (s['ipa'] or '_', s['engine'].strip() or '_', s['start_s'], s['dur_s'])
                          for s in segs))
    bms = bookmarks(ev)
    if bms:
        lines.append('bookmarks: ' + ' '.join('%d@%d' % (b['mark'], b['sample']) for b in bms))
    return '\n'.join(lines)


def md5_pcm(path):
    rate, a = read_wav(path)
    return hashlib.md5(a.tobytes()).hexdigest()


def rms_db(a):
    a = a.astype(np.float64)
    r = np.sqrt(np.mean(a * a)) if a.size else 0.0
    return 20 * np.log10(max(r, 1e-9) / 32768.0)


# ---------------------------------------------------------------------------
# reference set
# ---------------------------------------------------------------------------
def slug(s):
    s = s.lower().replace('#', '').replace('&', 'and')
    s = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
    return s


LH_PHRASES = {   # LanguageID -> (hello template, pangram-ish sentence)
    0x0409: ('Hello, my name is {name}. I am a text to speech voice.', 'The quick brown fox jumps over the lazy dog.'),
    0x0809: ('Hello, my name is {name}. I am a text to speech voice.', 'The quick brown fox jumps over the lazy dog.'),
    0x0407: ('Hallo, mein Name ist {name}. Ich bin eine Sprachausgabe.', 'Victor jagt zwölf Boxkämpfer quer über den großen Sylter Deich.'),
    0x040C: ('Bonjour, je m\'appelle {name}. Je suis une voix de synthèse vocale.', 'Portez ce vieux whisky au juge blond qui fume.'),
    0x0410: ('Ciao, mi chiamo {name}. Sono una voce di sintesi vocale.', 'Quel vituperabile xenofobo zelante assaggia il whisky ed esclama alleluja.'),
    0x0413: ('Hallo, mijn naam is {name}. Ik ben een spraaksynthesizer.', 'Pa\'s wijze lynx bezag vroom het fikse aquaduct.'),
    0x040A: ('Hola, me llamo {name}. Soy una voz de síntesis de habla.', 'El veloz murciélago hindú comía feliz cardillo y kiwi.'),
    0x0416: ('Olá, meu nome é {name}. Eu sou uma voz de síntese de fala.', 'Um pequeno jabuti xereta viu dez cegonhas felizes.'),
    0x0419: ('Здравствуйте, меня зовут {name}. Я синтезатор речи.', 'Съешь же ещё этих мягких французских булок, да выпей чаю.'),
    0x0411: ('こんにちは、私の名前は{name}です。私は音声合成の声です。', 'いろはにほへと ちりぬるを わかよたれそ つねならむ。'),
    0x0412: ('안녕하세요, 제 이름은 {name}입니다. 저는 음성 합성 목소리입니다.', '다람쥐 헌 쳇바퀴에 타고파.'),
}

EN_ITEMS = [
    # (item id, text template, settings dict)
    ('vowel_ah', 'ah', {}),
    ('vowel_ee', 'ee', {}),
    ('vowel_oo', 'oo', {}),
    ('vowels', 'ah, ee, oo.', {}),
    # sustained vowels through IPA phonetic input (MS engine only: TTSFEATURE_IPATEXTDATA)
    ('sustain_a_ipa', 'ɑɑɑɑɑɑ', {'charset': 'ipa', 'groups': ('ms',)}),
    ('sustain_i_ipa', 'iiiiii', {'charset': 'ipa', 'groups': ('ms',)}),
    ('sustain_u_ipa', 'uuuuuu', {'charset': 'ipa', 'groups': ('ms',)}),
    ('pangram', 'The quick brown fox jumps over the lazy dog.', {}),
    ('hello', 'Hello, my name is {name}. I am a text to speech voice.', {}),
    ('digits', 'My number is 555 0123. One two three four five six seven eight nine ten. 1 2 3 4 5 6 7 8 9 10. The year 1999 cost $42.50.', {}),
    ('pangram_pitch_low', 'The quick brown fox jumps over the lazy dog.', {'pitch': 'x0.6'}),
    ('pangram_pitch_high', 'The quick brown fox jumps over the lazy dog.', {'pitch': 'x1.6'}),
    ('pangram_speed_slow', 'The quick brown fox jumps over the lazy dog.', {'speed': 'x0.6'}),
    ('pangram_speed_fast', 'The quick brown fox jumps over the lazy dog.', {'speed': 'x1.6'}),
    ('tags', r'\Mrk=1\ Normal pitch. \Pit={pit_hi}\ \Mrk=2\ High pitch tag. \Rst\ \Spd={spd_lo}\ \Mrk=3\ Slow speed tag. '
             r'\Rst\ \Vol=16384\ \Mrk=4\ Quiet volume tag. \Rst\ \Mrk=5\ Say \Prn=tomato=təˈmeɪtoʊ\ again.', {}),
]


def _voice_name(m):
    if m['gEngineID'] == MS_ENGINE:
        return m['szModeName'].split(' ')[0]
    return m['szSpeaker'] or m['szModeName']


def _group(m):
    e = m['gEngineID']
    if e == MS_ENGINE:
        return 'ms'
    if e == TRUVOICE_ENGINE:
        return 'tv'
    if e == TTS3000_ENGINE:
        return 'lh' if m['LanguageID'] in (0x0409, 0x0809) else 'lhx'
    return 'other'


def _voice_slug(m):
    g = _group(m)
    if g == 'ms':
        return 'ms_' + slug(m['szModeName'])
    if g == 'tv':
        return 'tv_' + slug(m['szModeName'].split(',')[0])                 # tv_adult_male_1
    if g in ('lh', 'lhx'):
        return 'lh_%04x_' % m['LanguageID'] + slug(m['szModeName'].replace('(L&H)', ''))
    return 'x_' + slug(m['szModeName'])


MS_MAIN = ('Sam', 'Mary', 'Mike')

# CMU/PhoneFile phone -> IPA used to drive the MS engine through CHARSET_IPAPHONETIC.
# Note the engine's IPA *input* table: ASCII 'g' (not U+0261), 'h' (not U+0266), AW/AY spelled with ɑ;
# 'aʊ', 'aɪ', 'ɡ', 'ɦ', 'ɝ', 'ɜ' are silently dropped.
MS_PHONES_IPA = [
    ('AA', 'ɑ'), ('AE', 'æ'), ('AH', 'ʌ'), ('AO', 'ɔ'), ('AW', 'ɑʊ'), ('AY', 'ɑɪ'), ('EH', 'ɛ'), ('ER', 'ˈɚ'),
    ('EY', 'eɪ'), ('IH', 'ɪ'), ('IY', 'i'), ('OW', 'oʊ'), ('OY', 'ɔɪ'), ('UH', 'ʊ'), ('UW', 'u'), ('AX', 'ə'),
    ('AXR', 'ɚ'), ('B', 'b'), ('CH', 'tʃ'), ('D', 'd'), ('DH', 'ð'), ('F', 'f'), ('G', 'g'), ('HH', 'h'),
    ('JH', 'dʒ'), ('K', 'k'), ('L', 'l'), ('M', 'm'), ('N', 'n'), ('NG', 'ŋ'), ('P', 'p'), ('R', 'ɹ'),
    ('S', 's'), ('SH', 'ʃ'), ('T', 't'), ('TH', 'θ'), ('V', 'v'), ('W', 'w'), ('Y', 'j'), ('Z', 'z'), ('ZH', 'ʒ'),
]


def ms_phone_map(voice='Sam', out=None, tmp=None):
    """Drive the MS engine with IPA input, one phone at a time (vowels alone, consonants as ɑCɑ),
    and record what it reports back in ITTSNotifySink::Visual (engine char, IPA char, TTSMOUTH)."""
    tmp = tmp or os.path.join(RESEARCH_OUT, 'phone_map_tmp')
    os.makedirs(tmp, exist_ok=True)
    rows = []
    for ph, ipa in MS_PHONES_IPA:
        vowel = ph[0] in 'AEIOU'
        txt = ipa if vowel else 'ɑ' + ipa + 'ɑ'
        wav = os.path.join(tmp, '%s_%s.wav' % (slug(voice), ph))
        evj = wav[:-4] + '.json'
        render(voice, txt, wav, events=evj, charset='ipa')
        segs = [s for s in segments(load_events(evj)) if s['engine_cp'] != 32]
        if not vowel and len(segs) >= 3:
            segs = segs[1:-1]           # strip the ɑ context
        rows.append({'phone': ph, 'ipa_in': ipa, 'text': txt,
                     'reported': [{'engine': s['engine'], 'engine_cp': s['engine_cp'], 'ipa': s['ipa'],
                                   'ipa_u': 'U+%04X' % s['ipa_cp'], 'dur_ms': round(s['dur_s'] * 1000, 1),
                                   'mouth': s['mouth']} for s in segs]})
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, 'w', encoding='utf-8') as f:
            json.dump({'voice': voice, 'phones': rows}, f, indent=1, ensure_ascii=False)
    return rows


def phoneme_tables(refdir=REFERENCE_DIR, out=None):
    """Collect every (IPA, engine-phoneme, mouth) triple seen in the reference renders.

    Returns {engine_group: {"phonemes": {engine_char: {...}}, "mouth_varies_by_voice": [...]}}.
    Used to document the phoneme alphabets and viseme (TTSMOUTH) tables of each engine.
    """
    idx = json.load(open(os.path.join(refdir, 'index.json'), encoding='utf-8'))['items']
    groups = {}
    for it in idx:
        if it.get('status') != 'done':
            continue
        ev = load_events(os.path.join(refdir, it['events']))
        g = {MS_ENGINE: 'ms', TRUVOICE_ENGINE: 'truvoice', TTS3000_ENGINE: 'tts3000'}.get(it['engine'], 'other')
        if g == 'tts3000':
            g += '_%04x' % ev['mode']['LanguageID']
        tab = groups.setdefault(g, {})
        for s in segments(ev):
            key = '%s|%s' % (s['engine_cp'], s['ipa_cp'])
            e = tab.setdefault(key, {'engine': s['engine'], 'engine_cp': s['engine_cp'], 'ipa': s['ipa'],
                                     'ipa_cp': s['ipa_cp'], 'count': 0, 'mouths': {}, 'voices': set(),
                                     'dur_s': []})
            e['count'] += 1
            e['voices'].add(it['voice_slug'])
            e['dur_s'].append(s['dur_s'])
            m = json.dumps(s['mouth'], sort_keys=True)
            e['mouths'].setdefault(m, set()).add(it['voice_slug'])
    res = {}
    for g, tab in sorted(groups.items()):
        rows = []
        for k, e in sorted(tab.items(), key=lambda kv: (kv[1]['engine_cp'], kv[1]['ipa_cp'])):
            d = np.array(e['dur_s'])
            rows.append({'engine': e['engine'], 'engine_cp': e['engine_cp'], 'ipa': e['ipa'], 'ipa_cp': e['ipa_cp'],
                         'ipa_u': 'U+%04X' % e['ipa_cp'], 'count': e['count'], 'n_voices': len(e['voices']),
                         'median_dur_ms': round(float(np.median(d)) * 1000, 1),
                         'mouth_shapes': [{'mouth': json.loads(m), 'voices': sorted(v)} for m, v in e['mouths'].items()]})
        res[g] = {'n_symbols': len(rows), 'mouth_unique_per_symbol': all(len(r['mouth_shapes']) == 1 for r in rows),
                  'symbols': rows}
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(res, f, indent=1, ensure_ascii=False)
    return res


def build_reference(outdir=REFERENCE_DIR, only=('ms', 'msv', 'tv', 'lh', 'lhx'), force=False, log=lambda s: print(s, flush=True)):
    os.makedirs(outdir, exist_ok=True)
    modes = list_modes()
    with open(os.path.join(outdir, 'modes.json'), 'w', encoding='utf-8') as f:
        json.dump({'source': 'sapi4render list (CLSID_TTSEnumerator)', 'count': len(modes), 'modes': modes},
                  f, indent=1, ensure_ascii=False)
    index_path = os.path.join(outdir, 'index.json')
    index = []
    if os.path.exists(index_path) and not force:
        try:
            index = json.load(open(index_path, encoding='utf-8'))['items']
        except Exception:
            index = []
    have = {(i['voice_slug'], i['item']) for i in index if i.get('status') == 'done'}
    jobs = []
    for m in modes:
        g = _group(m)
        vs = _voice_slug(m)
        name = _voice_name(m)
        if g == 'ms' and m['szModeName'] not in MS_MAIN:
            if 'msv' in only:     # MS variants (whisper / hall / RoboSoft ...): pangram + hello only
                for it in EN_ITEMS:
                    if it[0] in ('pangram', 'hello'):
                        jobs.append((m, vs, it[0], it[1].format(name=m['szModeName']), it[2]))
            continue
        if g not in only:
            continue
        if g == 'lhx':
            hello, pang = LH_PHRASES.get(m['LanguageID'], LH_PHRASES[0x0409])
            jobs.append((m, vs, 'hello', hello.format(name=name), {}))
            jobs.append((m, vs, 'pangram', pang, {}))
            continue
        for item, text, st in EN_ITEMS:
            if g not in st.get('groups', (g,)):
                continue
            jobs.append((m, vs, item, text, {k: v for k, v in st.items() if k != 'groups'}))
    attrs_cache = {}
    t0 = time.time()
    for n, (m, vs, item, text, st) in enumerate(jobs):
        if (vs, item) in have:
            continue
        d = os.path.join(outdir, vs)
        os.makedirs(d, exist_ok=True)
        if vs not in attrs_cache:
            try:
                attrs_cache[vs] = attrs(m['gModeID'])
                with open(os.path.join(d, 'attributes.json'), 'w', encoding='utf-8') as f:
                    json.dump(attrs_cache[vs], f, indent=1, ensure_ascii=False)
            except RenderError as e:
                attrs_cache[vs] = None
                log('attrs failed for %s: %s' % (vs, e))
        a = attrs_cache[vs] or {}
        dflt = a.get('default', {})
        rng = a.get('ranges', {})
        name = _voice_name(m)
        pit_hi = int(min((dflt.get('pitch') or 100) * 1.5, (rng.get('pitch') or {}).get('max', 1e9)))
        spd_lo = int(max((dflt.get('speed') or 150) * 0.6, (rng.get('speed') or {}).get('min', 0)))
        txt = text.format(name=name, pit_hi=pit_hi, spd_lo=spd_lo) if '{' in text else text
        wav = os.path.join(d, item + '.wav')
        evj = os.path.join(d, item + '.json')
        tsv = os.path.join(d, item + '.tsv')
        rec = {'voice_slug': vs, 'item': item, 'mode_name': m['szModeName'], 'gModeID': m['gModeID'],
               'engine': m['gEngineID'], 'text': txt, 'settings': st, 'wav': os.path.relpath(wav, outdir),
               'events': os.path.relpath(evj, outdir), 'tsv': os.path.relpath(tsv, outdir)}
        try:
            r = render(m['gModeID'], txt, wav, events=evj, tsv=tsv, timeout=120, **st)
            rate, pcm = read_wav(wav)
            ev = load_events(evj)
            rec.update({'status': r['status'], 'rate': rate, 'samples': int(pcm.shape[0]),
                        'seconds': round(pcm.shape[0] / rate, 4), 'md5_pcm': hashlib.md5(pcm.tobytes()).hexdigest(),
                        'rms_dbfs': round(rms_db(pcm), 2), 'n_visual': r['visual'], 'n_words': r['words'],
                        'attributes_used': ev.get('attributes_used'), 'attribute_sets': ev.get('attribute_sets')})
        except (RenderError, subprocess.TimeoutExpired, OSError, ValueError) as e:
            rec.update({'status': 'error', 'error': str(e)[:500]})
        index = [i for i in index if not (i['voice_slug'] == vs and i['item'] == item)] + [rec]
        log('[%3d/%d %5.0fs] %-40s %-20s %s %s' % (n + 1, len(jobs), time.time() - t0, vs, item, rec['status'],
                                                  rec.get('seconds', rec.get('error', ''))))
        with open(index_path, 'w', encoding='utf-8') as f:
            json.dump({'generator': 'sapi4oracle.py reference', 'exe': EXE, 'items': index}, f, indent=1, ensure_ascii=False)
    write_reference_readme(outdir, index)
    return index


def write_reference_readme(outdir, index=None):
    if index is None:
        index = json.load(open(os.path.join(outdir, 'index.json'), encoding='utf-8'))['items']
    voices = {}
    for it in index:
        voices.setdefault(it['voice_slug'], []).append(it)
    items = []
    for it in index:
        if it['item'] not in items:
            items.append(it['item'])
    L = ['# SAPI 4 reference renders (sapi4oracle)', '',
         'Rendered by `VoiceForge/tools/sapi4render` (sapi4render.exe + sapi4oracle.py `reference`) with the',
         'ORIGINAL installed engines through SAPI 4, using the in-memory audio sink (PCM byte-identical to',
         "SAPI 4's own AudioDestFile). Each `<voice>/<item>.wav` has a `.json` sidecar (all engine",
         'notifications: phonemes/visemes with mouth shapes, word positions, bookmarks, exact PCM positions)',
         'and a `.tsv` view of the same events. `attributes.json` per voice = ITTSAttributes defaults/ranges.',
         '`index.json` lists every render (text, settings, md5 of the PCM, duration, RMS, event counts);',
         '`modes.json` is the full SAPI 4 mode list at render time. Spec: `Decompiled/notes/sapi4-oracle.md`.', '',
         'Regenerate: `py -I VoiceForge/tools/sapi4render/sapi4oracle.py reference --force`.', '',
         '## Items', '']
    texts = {}
    for it in index:
        texts.setdefault(it['item'], (it['text'], it['settings']))
    for k in items:
        t, st = texts[k]
        L.append('* `%s`: `%s`%s' % (k, t if len(t) < 220 else t[:217] + '...',
                                   ('  settings ' + json.dumps(st, ensure_ascii=False)) if st else ''))
    L += ['', '(`hello`/`pangram` for non-English L&H voices are in the voice\'s language; `xF` = factor of the',
          'engine default, clamped by the engine; the value actually used is in each sidecar `attributes_used`.)', '',
          '## Voices', '', '| folder | SAPI 4 mode | engine | renders | Hz |', '|---|---|---|---|---|']
    eng = {MS_ENGINE: 'Microsoft TTS (msttssyn.dll)', TRUVOICE_ENGINE: 'L&H TruVoice (tv_enua.dll)',
           TTS3000_ENGINE: 'L&H TTS3000 (lhsapi30.dll)'}
    for vs, its in voices.items():
        L.append('| `%s` | %s | %s | %d | %s |' % (vs, its[0]['mode_name'], eng.get(its[0]['engine'], its[0]['engine']),
                                                 len(its), its[0].get('rate', '')))
    with open(os.path.join(outdir, 'README.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(L) + '\n')


# ---------------------------------------------------------------------------
# control-tag support matrix
# ---------------------------------------------------------------------------
TAG_BASE = 'Hello there. How are you today?'
TAG_VARIANTS = [
    ('base', TAG_BASE),
    ('Pau', r'Hello there. \Pau=1000\ How are you today?'),
    ('Pit', r'\Pit={pit}\ ' + TAG_BASE),
    ('Spd', r'\Spd={spd}\ ' + TAG_BASE),
    ('Vol', r'\Vol=8192\ ' + TAG_BASE),
    ('Mrk', r'Hello \Mrk=7\ there. How \Mrk=8\ are you today?'),
    ('Emp', r'Hello \Emp\ there. How are you today?'),
    ('Chr_Whisper', r'\Chr=Whisper\ ' + TAG_BASE),
    ('Chr_Monotone', r'\Chr=Monotone\ ' + TAG_BASE),
    ('RmS', r'\RmS=1\ Hello \RmS=0\ there. How are you today?'),
    ('Prn', r'Hello \Prn=there=ðɛɹ\ How are you today?'),
    ('Vce', r'\Vce=Gender=Female\ ' + TAG_BASE),
    ('Rst', r'\Spd={spd}\ Hello there. \Rst\ How are you today?'),
]


def _measure(wav, evj):
    rate, pcm = read_wav(wav)
    ev = load_events(evj)
    nz = np.nonzero(np.abs(pcm.astype(np.int32)) > 200)[0]
    active = (nz[-1] - nz[0]) / rate if nz.size else 0.0
    return {'seconds': round(pcm.shape[0] / rate, 3), 'active_s': round(float(active), 3),
            'f0_hz': round(estimate_f0(rate, pcm), 1), 'rms_dbfs': round(rms_db(pcm), 2),
            'words': len(words(ev)), 'bookmarks': [b['mark'] for b in bookmarks(ev)],
            'visual': len(segments(ev)), 'ipa': ''.join(s['ipa'] for s in segments(ev))}


def tag_matrix(voices, outdir=None, log=print):
    outdir = outdir or os.path.join(RESEARCH_OUT, 'tag_matrix')
    os.makedirs(outdir, exist_ok=True)
    res = {}
    for v in voices:
        a = attrs(v)
        d, rg = a['default'], a['ranges']
        pit = int(min(d['pitch'] * 1.5, rg['pitch']['max']))
        spd = int(max(d['speed'] * 0.5, rg['speed']['min']))
        row = {'defaults': d, 'ranges': rg}
        for name, tmpl in TAG_VARIANTS:
            txt = tmpl.format(pit=pit, spd=spd)
            wav = os.path.join(outdir, '%s_%s.wav' % (slug(v), name))
            evj = wav[:-4] + '.json'
            try:
                render(v, txt, wav, events=evj)
                row[name] = dict(_measure(wav, evj), text=txt)
            except RenderError as e:
                row[name] = {'error': str(e)[:300], 'text': txt}
        b = row['base']
        for name, _ in TAG_VARIANTS[1:]:
            r = row[name]
            if 'error' in r:
                continue
            r['d_seconds'] = round(r['seconds'] - b['seconds'], 3)
            r['f0_ratio'] = round(r['f0_hz'] / b['f0_hz'], 3) if b['f0_hz'] else None
            r['d_rms_db'] = round(r['rms_dbfs'] - b['rms_dbfs'], 2)
            r['same_phonemes'] = r['ipa'] == b['ipa']
        res[v] = row
        log('%s: ' % v + ', '.join('%s(dt=%+.2f f0x%.2f dB%+.1f w=%d mk=%s ph=%s)' % (
            n, row[n].get('d_seconds', 0), row[n].get('f0_ratio') or 0, row[n].get('d_rms_db', 0), row[n].get('words', 0),
            row[n].get('bookmarks', []), 'same' if row[n].get('same_phonemes') else 'diff')
            for n, _ in TAG_VARIANTS[1:] if 'error' not in row[n]))
    with open(os.path.join(outdir, 'tag_matrix.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, indent=1, ensure_ascii=False)
    return res


# ---------------------------------------------------------------------------
# self test
# ---------------------------------------------------------------------------
def registry_snapshot():
    """Read-only dump {path\\value: (type, data)} of the registry areas the engines touch."""
    import winreg
    roots = [(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Voice'), (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\L&H'),
             (winreg.HKEY_CURRENT_USER, r'Software\Voice'), (winreg.HKEY_CURRENT_USER, r'Software\L&H'),
             (winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Whisper')]
    for c in (MS_ENGINE, TRUVOICE_ENGINE, TTS3000_ENGINE, '{D67C0280-C743-11CD-80E5-00AA003E4B50}',
              '{D4623720-E4B9-11CF-8D56-00A0C9034A7E}'):
        roots.append((winreg.HKEY_CLASSES_ROOT, 'CLSID\\' + c))
    out = {}

    def walk(h, path, tag):
        try:
            k = winreg.OpenKey(h, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_32KEY)
        except OSError:
            out[tag + path] = None
            return
        with k:
            i = 0
            while True:
                try:
                    n, v, t = winreg.EnumValue(k, i)
                except OSError:
                    break
                out[tag + path + '\\' + n] = (t, v if not isinstance(v, bytes) else hashlib.md5(v).hexdigest())
                i += 1
            subs = []
            i = 0
            while True:
                try:
                    subs.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
        for s in subs:
            walk(h, path + '\\' + s, tag)

    for h, p in roots:
        walk(h, p, '%x:' % h)
    return out


def selftest(tmp=None, log=print):
    tmp = tmp or os.path.join(RESEARCH_OUT, 'selftest')
    os.makedirs(tmp, exist_ok=True)
    results = []
    sam_hash = None
    snap_before = registry_snapshot()

    def check(name, cond, detail=''):
        results.append((name, bool(cond), detail))
        log('%s  %-58s %s' % ('PASS' if cond else 'FAIL', name, detail))
        return cond

    modes = list_modes()
    names = {m['szModeName'] for m in modes}
    by = {}
    for m in modes:
        by.setdefault(m['gEngineID'], []).append(m)
    check('enumerator lists Sam, Mary, Mike', {'Sam', 'Mary', 'Mike'} <= names, '%d modes total' % len(modes))
    check('enumerator lists TruVoice American English modes', len(by.get(TRUVOICE_ENGINE, [])) >= 2,
          '%d TruVoice modes' % len(by.get(TRUVOICE_ENGINE, [])))
    check('enumerator lists L&H TTS3000 modes (needs registry read-only guard)', len(by.get(TTS3000_ENGINE, [])) >= 2,
          '%d TTS3000 modes' % len(by.get(TTS3000_ENGINE, [])))
    sam = [m for m in modes if m['szModeName'] == 'Sam'][0]
    check('TTSMODEINFOW layout: Sam fields', sam['gModeID'] == '{C5C35D60-DA44-11D1-B1F1-0000F803E456}' and
          sam['szSpeaker'] == 'Second Male Voice' and sam['wGender'] == 2 and sam['wAge'] == 30 and
          sam['LanguageID'] == 0x409 and sam['dwFeatures'] == '0x0001A1FF', sam['dwFeatures'])

    text = 'Hello world.'
    voices = ['Sam', 'Mary', 'Mike']
    for eng in (TRUVOICE_ENGINE, TTS3000_ENGINE):
        en = [m for m in by.get(eng, []) if m['LanguageID'] in (0x409, 0x809)]
        voices += [m['szModeName'] for m in en[:1]]
    for v in voices:
        s = slug(v)
        wav = os.path.join(tmp, s + '.wav')
        evj = os.path.join(tmp, s + '.json')
        try:
            r = render(v, text, wav, events=evj)
        except RenderError as e:
            check('render %s' % v, False, str(e)[:200])
            continue
        rate, pcm = read_wav(wav)
        ev = load_events(evj)
        ws = words(ev)
        sg = segments(ev)
        ipa = ''.join(x['ipa'] for x in sg)
        pos = [x['start'] for x in sg]
        check('render %s: done, audible, 0.5-3 s' % v,
              r['status'] == 'done' and rms_db(pcm) > -40 and 0.5 < pcm.shape[0] / rate < 3.0,
              '%d Hz %.2fs %.1f dBFS' % (rate, pcm.shape[0] / rate, rms_db(pcm)))
        check('render %s: 2 WordPosition events at chars 0 and 6' % v,
              [w['char_offset'] for w in ws] == [0, 6], str([(w['word'], w['sample']) for w in ws]))
        check('render %s: Visual phonemes contain h,l,w,d in order, monotonic' % v,
              re.search('[hɦ].*l.*w.*d', ipa) is not None and pos == sorted(pos) and pos[-1] < pcm.shape[0],
              ipa)
        if v == 'Sam':
            # every Visual timestamp of the MS engine must coincide with one of the bookmarks it placed
            bm_pos = {e['pos'] for e in ev['events'] if e['src'] == 'audio' and e['type'] == 'BookMark'}
            vis_ts = {e['qTimeStamp'] for e in ev['events'] if e['type'] == 'Visual'}
            check('MS engine: Visual qTimeStamp == IAudioDest::BookMark byte offsets', vis_ts <= bm_pos,
                  '%d/%d matched' % (len(vis_ts & bm_pos), len(vis_ts)))
    # determinism + sink equivalence (custom in-memory sink vs speech.dll AudioDestFile)
    for v in ('Sam', voices[3] if len(voices) > 3 else None):
        if not v:
            continue
        a = os.path.join(tmp, 'det_a.wav')
        b = os.path.join(tmp, 'det_b.wav')
        c = os.path.join(tmp, 'det_file.wav')
        render(v, 'The quick brown fox.', a)
        render(v, 'The quick brown fox.', b)
        render(v, 'The quick brown fox.', c, sink='file')
        ha, hb, hc = md5_pcm(a), md5_pcm(b), md5_pcm(c)
        if v == 'Sam':
            sam_hash = ha
        check('%s: deterministic (two renders identical)' % v, ha == hb, ha)
        check('%s: custom sink PCM == speech.dll AudioDestFile PCM' % v, ha == hc, hc)
    # attributes / pitch effect
    at = attrs('Sam')
    check('ITTSAttributes Sam default pitch 100 / speed 150 (= VcHeader 0x8D8 / 0x8D6)',
          at['default']['pitch'] == 100 and at['default']['speed'] == 150, json.dumps(at['default']))
    lo = os.path.join(tmp, 'sam_lo.wav')
    hi = os.path.join(tmp, 'sam_hi.wav')
    render('Sam', 'aaah', lo, pitch=60)
    render('Sam', 'aaah', hi, pitch=180)
    f_lo, f_hi = estimate_f0(*read_wav(lo)), estimate_f0(*read_wav(hi))
    check('PitchSet changes F0 (Sam 60 vs 180)', f_hi > 1.8 * f_lo, 'median F0 %.0f Hz vs %.0f Hz' % (f_lo, f_hi))
    # unregistered voice loading through the engine DLL directly
    sam_dir = os.path.join(EXTRACTED, 'vSamVoiceInstaller')
    if os.path.isdir(sam_dir):
        ml = list_modes(engine_dll=os.path.join(sam_dir, 'msttssyn.dll'))
        check('--engine-dll extracted msttssyn.dll enumerates its own folder', [m['szModeName'] for m in ml] == ['Sam'],
              str([m['szModeName'] for m in ml]))
        ml2 = list_modes(engine_dll=os.path.join(sam_dir, 'msttssyn.dll'),
                         voice_dir=os.path.join(EXTRACTED, 'vMaryVoiceInstaller'))
        check('--voice-dir redirects the *.vce/*.cfg scan (Mary folder)', 'Mary' in [m['szModeName'] for m in ml2],
              str([m['szModeName'] for m in ml2]))
        d1 = os.path.join(tmp, 'direct_sam.wav')
        render('Sam', 'The quick brown fox.', d1, voice_file=os.path.join(sam_dir, 'sam.vce'))
        check('--voice-file extracted sam.vce renders identical PCM to registered Sam', md5_pcm(d1) == sam_hash,
              md5_pcm(d1))
        # runtime-free mode: the engine's speech.dll helpers are blocked, speech.dll must never load
        d2 = os.path.join(tmp, 'isolated_sam.wav')
        r2 = render(None, 'The quick brown fox.', d2, voice_file=os.path.join(sam_dir, 'sam.vce'),
                    extra=['--isolated', '--engine-dll', os.path.join(sam_dir, 'msttssyn.dll')])
        check('--isolated (no SAPI 4 runtime): identical PCM, speech.dll not loaded',
              md5_pcm(d2) == sam_hash and r2.get('speech_dll_loaded') is False, md5_pcm(d2))
        # segment dump: the engine's own synthesis segments account for every PCM sample
        d3 = os.path.join(tmp, 'dump_sam.wav')
        sj = os.path.join(tmp, 'dump_sam_segs.json')
        render(None, 'Hello world.', d3, voice_file=os.path.join(sam_dir, 'sam.vce'), dump_segments=sj)
        sd = load_events(sj)
        names = [s['name'] for s in sd['segments']]
        units = [s['unit'] for s in sd['segments']]
        check('--dump-segments: segments cover the PCM; Sam "Hello" = units 263 2927 521 2432',
              sd['instrumented'] and sd['consistent'] and sd['pcm_samples'] == read_wav(d3)[1].shape[0] and
              names[:5] == ['SIL', 'HH', 'EH0', 'L', 'OW1'] and units[1:5] == [263, 2927, 521, 2432],
              ' '.join(names))
    # the mode list must be stable (an ASLR re-use of an unloaded DLL's address used to leave the
    # AT&T / L&H engines unpatched by the registry guard, so they intermittently listed 0 modes)
    counts = [len(list_modes()) for _ in range(4)]
    check('enumerator mode count stable over 4 runs', len(set(counts)) == 1, str(counts))
    # L&H TTS3000: point the British male voice CLSID at the (extracted) female voice DLL
    lh_dir = os.path.join(EXTRACTED, 'lhttseng')
    if os.path.exists(os.path.join(lh_dir, 'Engvf160.dll')):
        v = 'Adult Male #1 British English (L&H)'
        w0 = os.path.join(tmp, 'lh_m.wav')
        w1 = os.path.join(tmp, 'lh_m_as_f.wav')
        render(v, 'Hello there, how are you?', w0)
        render(v, 'Hello there, how are you?', w1,
               extra=['--lh-voice-dll', '{227A0E41-A92A-11d1-B17B-0020AFED142E}=' + os.path.join(lh_dir, 'Engvf160.dll')])
        f0, f1 = estimate_f0(*read_wav(w0)), estimate_f0(*read_wav(w1))
        check('--lh-voice-dll overlay loads another L&H voice DLL (F0 up)', f1 > 1.4 * f0, '%.0f Hz -> %.0f Hz' % (f0, f1))
    snap_after = registry_snapshot()
    check('registry unchanged (Voice, L&H, CLSIDs of engines; 32-bit view)', snap_after == snap_before,
          '%d values compared' % len(snap_before))
    ok = all(r[1] for r in results)
    log('SELFTEST %s (%d/%d checks passed)' % ('PASSED' if ok else 'FAILED', sum(r[1] for r in results), len(results)))
    return ok


def estimate_f0(rate, pcm, fmin=40.0, fmax=500.0):
    """Median autocorrelation F0 over voiced frames (numpy only)."""
    x = pcm.astype(np.float64)
    if x.ndim > 1:
        x = x[:, 0]
    n = int(0.04 * rate)
    hop = n // 2
    lo, hi = int(rate / fmax), int(rate / fmin)
    f0s = []
    thr = 0.1 * np.max(np.abs(x)) if x.size else 0
    for s in range(0, len(x) - n - hi, hop):
        fr = x[s:s + n + hi]
        if np.sqrt(np.mean(fr[:n] ** 2)) < thr * 0.3:
            continue
        fr = fr - fr.mean()
        ac = np.correlate(fr, fr[:n], mode='valid')[:hi + 1]
        if ac[0] <= 0:
            continue
        k = lo + int(np.argmax(ac[lo:hi + 1]))
        if ac[k] / ac[0] > 0.5:
            f0s.append(rate / k)
    return float(np.median(f0s)) if f0s else 0.0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog='sapi4oracle', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list')
    p.add_argument('--json', action='store_true')
    p.add_argument('--engine-dll')
    p.add_argument('--voice-dir')
    p = sub.add_parser('render')
    p.add_argument('--voice', help='mode name or {GUID} (optional with --voice-file)')
    p.add_argument('--text', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--events')
    p.add_argument('--tsv')
    p.add_argument('--dump-segments', help='MS engine: write the synthesis segment dump (JSON)')
    p.add_argument('--sink', default='custom')
    p.add_argument('--pitch')
    p.add_argument('--speed')
    p.add_argument('--volume')
    p.add_argument('--no-tags', action='store_true')
    p.add_argument('--charset', default='text')
    p.add_argument('--engine-dll')
    p.add_argument('--voice-dir')
    p.add_argument('--voice-file')
    p = sub.add_parser('summary')
    p.add_argument('events')
    p = sub.add_parser('segments')
    p.add_argument('events')
    p.add_argument('--tsv', action='store_true')
    p = sub.add_parser('reference')
    p.add_argument('--outdir', default=REFERENCE_DIR)
    p.add_argument('--only', default='ms,msv,tv,lh,lhx')
    p.add_argument('--force', action='store_true')
    p = sub.add_parser('selftest')
    p.add_argument('--tmp')
    p = sub.add_parser('tagmatrix')
    p.add_argument('voices', nargs='*')
    p.add_argument('--outdir')
    p = sub.add_parser('phonemap')
    p.add_argument('--voice', default='Sam')
    p.add_argument('--out')
    p = sub.add_parser('phonetables')
    p.add_argument('--refdir', default=REFERENCE_DIR)
    p.add_argument('--out', default=os.path.join(RESEARCH_OUT, 'phoneme_viseme_tables.json'))
    a = ap.parse_args(argv)
    if a.cmd == 'phonemap':
        out = a.out or os.path.join(RESEARCH_OUT, 'ms_phone_map_%s.json' % slug(a.voice))
        for r in ms_phone_map(a.voice, out):
            print('%-4s %-3s -> %s' % (r['phone'], r['ipa_in'], ' '.join('%s/%s(%.0fms)' % (x['engine'], x['ipa'] or '_', x['dur_ms']) for x in r['reported'])))
        return 0
    if a.cmd == 'phonetables':
        res = phoneme_tables(a.refdir, a.out)
        for g, t in res.items():
            print('%-14s %3d symbols, one mouth shape per symbol: %s' % (g, t['n_symbols'], t['mouth_unique_per_symbol']))
            print('   ' + ' '.join('%s=%s' % (r['engine'].strip() or '_', r['ipa'] or '_') for r in t['symbols']))
        return 0
    if a.cmd == 'tagmatrix':
        tag_matrix(a.voices or ['Sam', 'Mary', 'Mike', 'Adult Male #1, American English (TruVoice)',
                                'Adult Female #1, American English (TruVoice)', 'Adult Male #1 British English (L&H)'],
                   outdir=a.outdir)
        return 0
    if a.cmd == 'list':
        ms = list_modes(engine_dll=a.engine_dll, voice_dir=a.voice_dir)
        if a.json:
            print(json.dumps(ms, indent=1, ensure_ascii=False))
        else:
            for m in ms:
                print('%s  %-45s %-22s lang=%04x g=%d age=%d %s' % (m['gModeID'], m['szModeName'], m['szSpeaker'],
                                                                     m['LanguageID'], m['wGender'], m['wAge'], m['szProductName']))
        return 0
    if a.cmd == 'render':
        if not a.voice and not a.voice_file:
            ap.error('render needs --voice or --voice-file')
        r = render(a.voice, a.text, a.out, events=a.events, tsv=a.tsv, sink=a.sink, pitch=a.pitch, speed=a.speed,
                   volume=a.volume, tags=not a.no_tags, charset=a.charset, engine_dll=a.engine_dll,
                   voice_dir=a.voice_dir, voice_file=a.voice_file, dump_segments=a.dump_segments)
        print(json.dumps(r, ensure_ascii=False))
        if a.events:
            print(summary(load_events(a.events)))
        return 0
    if a.cmd == 'summary':
        print(summary(load_events(a.events)))
        return 0
    if a.cmd == 'segments':
        sg = segments(load_events(a.events))
        if a.tsv:
            print('start\tend\tipa\tengine\thints\tmouth')
            for s in sg:
                print('%d\t%d\t%s\t%s\t%d\t%s' % (s['start'], s['end'], s['ipa'], s['engine'], s['hints'], json.dumps(s['mouth'])))
        else:
            print(json.dumps(sg, indent=1, ensure_ascii=False))
        return 0
    if a.cmd == 'reference':
        build_reference(a.outdir, only=tuple(a.only.split(',')), force=a.force)
        return 0
    if a.cmd == 'selftest':
        return 0 if selftest(a.tmp) else 1
    return 2


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    sys.exit(_main(sys.argv[1:]))
