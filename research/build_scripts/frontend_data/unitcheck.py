import sys, json
from voiceforge.engines import sapi4
from voiceforge import paths
from voiceforge.ms import MSVoice
BS = chr(92)
texts = ['Hello world, this is a test. Is it 3:45 PM?', 'The quick brown fox jumps over the lazy dog.',
         'I am Merlin, your Windows assistant. How are you today?']
for vn in ('sam', 'mary', 'mike'):
    v = MSVoice.stock(vn)
    tot = ok = 0
    for t in texts:
        r = sapi4.render(t, voice_file=paths.stock_ms_voice(vn), dump_segments=True)
        d = r.segments
        segs = [s for s in d.segments]
        # per-utterance
        for ui, utt in enumerate(d.utterances):
            toks = [BS if rec['name'].startswith(BS) else rec['name'] for rec in utt]
            mine = v.phones_to_units(toks)
            eng = [s for s in segs if s.utt == ui]
            eu = [s.unit for s in eng]
            mu = [m['unit'] for m in mine]
            tot += len(eu); ok += sum(1 for a, b in zip(eu, mu) if a == b)
            if eu != mu:
                print(vn, ui, 'len', len(eu), len(mu))
                print(' eng', [(s.name, s.unit) for s in eng][:30])
                print(' me ', [(m['phone'], m['unit']) for m in mine][:30])
        nonutt = [s for s in segs if s.utt < 0]
        print(vn, 'segments', len(segs), 'non-utt', len(nonutt), 'agree', ok, '/', tot)
