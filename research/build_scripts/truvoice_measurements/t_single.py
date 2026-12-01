"""One-mode engines: list, render, gender tags, phone twin, GUID refusal of unlisted slots."""
from h import *  # noqa: F401,F403
from voiceforge.character import CharacterVoice
from voiceforge.tv.backend import BACKEND
from voiceforge.tv.render import list_modes, render_result

for voice, eff in (('Adult Female #2', None), ('Adult Male #3', None), ('Adult Female #1', 'telephone')):
    cv = CharacterVoice(name='Solo Test', engine='truvoice', voice=voice, effect=eff, pitch_semitones=1)
    d, s = BACKEND.make_dll(cv)
    modes = list_modes(d)
    print(voice, eff, 'count', d.mode_count, 'listed', len(modes), [(m['name'], m['guid'][-4:], m.get('wGender')) for m in modes][:3])
    r = render_result('Hello there. \\Vce=Gender=Male\\ Now male. \\Vce=Gender=Female\\ Now female.',
                      mode=s['mode_index'], dll=d)
    print('  render', r.rate, '%.2f s' % r.seconds, r.summary.get('voice'))
    pcm, _ = BACKEND.preview(cv, 'Testing one two three.')
    print('  preview', len(pcm))
# an unlisted slot is refused by the engine
cv = CharacterVoice(name='Solo Test', engine='truvoice', voice='Adult Male #1')
d, s = BACKEND.make_dll(cv)
import subprocess
from voiceforge.tv.render import resolve, _run
p, _ = resolve(d)
rc, out, err = _run(['render', '--engine-dll', p, '--engine-clsid', d.engine_clsid, '--voice', E.mode_guid(d.engine_clsid, 3),
                     '--text-file', __file__, '--out', 'x.wav'], 60)
print('unlisted slot 3 rc', rc, err.strip()[-120:])
