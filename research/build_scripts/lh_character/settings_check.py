"""Settings-only characters: preview (TtsSetSpeechMode steps) vs SAPI attributes and SAPI tags (installed engine)."""
import subprocess, tempfile, os, wave, json
import numpy as np
from voiceforge import character as C, paths
S = paths.tool_exe('sapi4render', build=False)
def sapi(clsid, text, extra=()):
    t = tempfile.mkdtemp()
    tf = os.path.join(t, 't.txt'); open(tf, 'w', encoding='utf-8').write(text); o = os.path.join(t, 'o.wav')
    subprocess.run([S, 'render', '--voice', clsid, '--text-file', tf, '--out', o, *extra], capture_output=True)
    with wave.open(o) as w:
        return np.frombuffer(w.readframes(w.getnframes()), '<i2').copy()
rows = []
for voice, ps, sp in (('ged/female', 4, 1.14), ('eng/male', -6, 0.8), ('frf/male', 2, 1.33), ('spe/female', -2, 0.73),
                      ('iti/male', 8, 1.6), ('dun/female', -8, 0.67)):
    cv = C.CharacterVoice('t', 'tts3000', voice, pitch_semitones=ps, speed=sp)
    text = C.default_text(cv)
    pcm, _ = C.preview(cv, text); ag = C.agent_settings(cv)
    a = sapi(ag['TTSModeID'], text, ('--pitch', str(ag['Pitch']), '--speed', str(ag['Speed'])))
    b = sapi(ag['TTSModeID'], ag['tags'] + text)
    same = lambda x, y: bool(len(x) == len(y) and (x == y).all())
    rows.append(dict(voice=voice, pitch=ps, speed=sp, Pitch=ag['Pitch'], Speed=ag['Speed'], attrs_identical=same(pcm, a),
                     tags_identical=same(pcm, b), n=len(pcm), n_attrs=len(a), n_tags=len(b)))
    print(rows[-1])
json.dump(rows, open(r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\demo\L1\settings_only_fidelity.json', 'w'), indent=1)
