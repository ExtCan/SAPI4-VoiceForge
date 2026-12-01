"""Which slider makes Male #3 hoarse + breath clip: formant shift, pitch, or both?"""
import sys

from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND

voice = sys.argv[1] if len(sys.argv) > 1 else 'Adult Male #3'
for kw in (dict(effect='hoarse', breathiness=1.0, formant_shift=1.15),
           dict(effect='hoarse', breathiness=1.0, pitch_semitones=4),
           dict(effect='hoarse', formant_shift=1.15, pitch_semitones=4),
           dict(breathiness=1.0, formant_shift=1.15, pitch_semitones=4),
           dict(formant_shift=1.15, pitch_semitones=4),
           dict(effect='whisper', formant_shift=1.15),
           dict(formant_shift=1.15)):
    cv = CharacterVoice(name='X', engine='truvoice', voice=voice, **kw)
    s = BACKEND.settings(cv)['params']
    r = BACKEND.level_report(cv)
    print(kw, 'asp', s['aspiration'], 'vg', s['voice_gain'], '->', r['peak_db'], 'C%d' % r['clipped'], flush=True)
