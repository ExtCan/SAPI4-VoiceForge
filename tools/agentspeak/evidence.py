"""Collect evidence that MS Agent lip-syncs VoiceForge LWV files (developer script).

Runs a fixed set of Agent tests through :mod:`voiceforge.agent.msagent` with character-window
captures (no desktop pixels), measures the mouth with :func:`msagent.mouth_activity`, and writes
``summary.json`` plus one contact sheet per test (PIL, dev-only dependency) to the output folder.

    py -X utf8 tools/agentspeak/evidence.py [OUT_DIR] [--quick]

Tests:
  tts_merlin      Merlin, his own TTS voice (stock text-to-speech lip-sync)
  tts_genie_sam   Genie with Microsoft Sam's mode {C5C35D60-...} and \\Pit=\\ \\Spd=\\ tags
  lwv_calib       Merlin + an LWV with 7 phones x 0.5 s, one per Agent mouth, over a steady tone:
                  expect closed -> wide1 -> wide2 -> wide3 -> wide4 -> medium -> narrow -> closed
  lwv_closed      Robby + the same tone with every phone 'm': expect a still mouth
  wav_tone        Merlin + the same tone as a plain WAV: shows what Agent does without phonemes
  lwv_sam         Merlin + Sam's render of a sentence with the engine's own phone/word timings
  lwv_truvoice    Peedy + a TruVoice render (11025 Hz)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

import numpy as np                                   # noqa: E402

from voiceforge.agent import lwv, msagent           # noqa: E402

SAM = '{C5C35D60-DA44-11D1-B1F1-0000F803E456}'
TV_M1 = '{CA141FD0-AC7F-11D1-97A3-006008273000}'


def calib_audio(sr: int = 22050, seg_s: float = 0.5):
    """A steady 180 Hz tone with 3 Hz tremolo, 0.5 s silence at both ends."""
    seg = int(seg_s * sr)
    n = seg * 9
    t = np.arange(n) / sr
    x = 0.4 * np.sin(2 * np.pi * 180 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))
    x[:seg] = 0
    x[-seg:] = 0
    return (x * 32767).astype(np.int16), sr, seg


def sheet(result: msagent.SpeakResult, out_png: str, region=None) -> None:
    """Contact sheet: one tile per change of the mouth region (first frame of each run)."""
    from PIL import Image, ImageDraw
    caps = [c for c in result.captures if c['phase'] in ('pre', 'speak', 'post')]
    if not caps:
        return
    t0, _ = result.speak_window()
    t0 = t0 or caps[0]['t_ms']
    tiles, prev = [], None
    for c in caps:
        a = msagent.read_png(c['file'])
        key = (a if region is None else a[region[1]:region[3], region[0]:region[2]]) // 16
        k = key.tobytes()
        if k != prev:
            tiles.append(('%+d ms %s' % (c['t_ms'] - t0, c['phase'][0]), Image.fromarray(a)))
        prev = k
    tiles = tiles[:48]
    w, h = tiles[0][1].size
    cols = min(12, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    img = Image.new('RGB', (cols * w, rows * (h + 12)), 'white')
    d = ImageDraw.Draw(img)
    for i, (label, im) in enumerate(tiles):
        x, y = (i % cols) * w, (i // cols) * (h + 12)
        img.paste(im, (x, y + 12))
        d.text((x + 2, y), label, fill='black')
    img.save(out_png)


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith('--')]
    out = os.path.abspath(args[0]) if args else os.path.join(tempfile.gettempdir(), 'voiceforge_agent_evidence')
    quick = '--quick' in argv
    os.makedirs(out, exist_ok=True)
    if not msagent.available(build=True):
        print('MS Agent or agentspeak.exe not available')
        return 1
    pcm, sr, seg = calib_audio()
    calib = os.path.join(out, 'calib7.lwv')
    order = [0, 1, 2, 3, 4, 5, 6]
    lwv.write_lwv(calib, pcm, sr, 'one two three four five six seven',
                  {'phones': [{'start': seg * (i + 1), 'end': seg * (i + 2), 'mouth': m} for i, m in enumerate(order)],
                   'words': [{'word': w, 'start': seg * (i + 1), 'end': seg * (i + 2)}
                             for i, w in enumerate('one two three four five six seven'.split())]})
    closed = os.path.join(out, 'closed.lwv')
    lwv.write_lwv(closed, pcm, sr, None, {'phones': [{'start': 0, 'end': len(pcm), 'ipa': 'm'}]})
    tone = os.path.join(out, 'tone.wav')
    from voiceforge import wavio
    wavio.write_wav(tone, pcm, sr)
    tests = [
        ('tts_merlin', 'Merlin', dict(text='Hello, I am Merlin and my mouth follows my voice.')),
        ('tts_genie_sam', 'Genie', dict(text='Sam is speaking for the Genie today.', tts_mode_guid=SAM,
                                        language=1033, pitch=120, speed=160)),
        ('lwv_calib', 'Merlin', dict(audio=calib)),
        ('lwv_closed', 'Robby', dict(audio=closed)),
        ('wav_tone', 'Merlin', dict(audio=tone)),
    ]
    if not quick:
        from voiceforge.engines import sapi4
        for name, voice, char, text in (('lwv_sam', 'Sam', 'Merlin', 'Hello there, I am testing my mouth.'),
                                        ('lwv_truvoice', TV_M1, 'Peedy', 'Peedy says hello to everyone.')):
            r = sapi4.render(text, voice=voice, events=True, dump_segments=(voice == 'Sam'))
            path = os.path.join(out, name + '.lwv')
            lwv.write_lwv(path, r.pcm, r.rate, text, lwv.timeline_from_render(r))
            tests.append((name, char, dict(audio=path)))
    summary = {}
    for name, char, kw in tests:
        cap = os.path.join(out, 'frames_' + name)
        res = msagent.speak(char, position=(300, 300), capture_dir=cap, capture_ms=30, capture_max=400, **kw)
        act = msagent.mouth_activity(res)
        summary[name] = {'character': char, 'ok': res.ok, 'speak_ms': round(res.speak_ms),
                         'frames': act['frames'], 'changed_frames': act['changed_frames'],
                         'distinct_mouth_images': act['distinct'], 'region': act['region'],
                         'capture_source': res.summary.get('capture_source'),
                         'balloon': any(e.get('event') == 'BalloonVisibleState' and e.get('visible') for e in res.events)}
        if name == 'lwv_calib':
            info = lwv.read_lwv(calib)
            summary[name]['expected_track'] = ''.join(str(m) for m in info.mouth_track())
        try:
            sheet(res, os.path.join(out, 'sheet_%s.png' % name), act['region'])
        except ImportError:
            pass
        print(name, json.dumps(summary[name]))
    with open(os.path.join(out, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
