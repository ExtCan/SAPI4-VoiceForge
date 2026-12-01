"""B5 scratch: verify that sapi4render --dump-segments + the bit-exact back end reproduce the engine PCM.

Uses research/ms_dsp/synth.py (RE/test use only).  Usage: py -X utf8 verify_dump.py [exe]
"""
import json
import os
import struct
import subprocess
import sys
import wave

import numpy as np

VF = r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge'
sys.path.insert(0, os.path.join(VF, 'research', 'ms_dsp'))
import synth  # noqa: E402

EXE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(VF, 'tools', 'sapi4render', 'sapi4render_dev.exe')
EXT = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\extracted'
STREAMS = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\streams'
OUT = os.path.join(VF, 'build_tmp', 'B5', 'verify')
os.makedirs(OUT, exist_ok=True)
VOICES = {'sam': ('vSamVoiceInstaller', 'sam'), 'mary': ('vMaryVoiceInstaller', 'female'),
          'mike': ('vMikeVoiceInstaller', 'male')}
TEXTS = [
    'Hello world.',
    'The quick brown fox jumps over the lazy dog.',
    'Hello, my name is Sam. I am a text to speech voice! Is it 3:45 PM?',
    r'\Pit=150\ Hello there. \Spd=220\ This is faster. \Pau=300\ \Rst\ And back to normal.',
    r'\Vol=20000\ Quiet words, \Mrk=3\ then a mark.',
]


def read_wav(p):
    with wave.open(p, 'rb') as w:
        return w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), '<i2')


def segs_from_dump(d):
    out = []
    for s in d['segments']:
        raw = bytes.fromhex(s['raw'])
        name = raw[:16].split(b'\0')[0].decode('latin-1')
        unit = struct.unpack_from('<h', raw, 0x10)[0]
        dur = struct.unpack_from('<f', raw, 0x14)[0]
        n = struct.unpack_from('<i', raw, 0x18)[0]
        t = list(struct.unpack_from('<5f', raw, 0x1c))[:n]
        f0 = list(struct.unpack_from('<5h', raw, 0x30))[:n]
        amp = list(struct.unpack_from('<5f', raw, 0x3c))[:n]
        out.append(synth.Segment(unit, dur, t, f0, amp, name))
    return out


def main():
    allok = True
    for v, (stem, fs) in VOICES.items():
        inv = synth.Inventory(os.path.join(STREAMS, fs + '.vce', 'Inventory.bin'))
        for k, text in enumerate(TEXTS):
            wav = os.path.join(OUT, '%s_%d.wav' % (v, k))
            dump = os.path.join(OUT, '%s_%d_segs.json' % (v, k))
            extra = []
            if k == 2 and v == 'mike':
                extra = ['--pitch', 'x1.3', '--speed', '200']
            r = subprocess.run([EXE, 'render', '--voice-file', os.path.join(EXT, stem, fs + '.vce'), '--text', text,
                                '--out', wav, '--dump-segments', dump] + extra, capture_output=True, text=True)
            if r.returncode:
                print('FAIL render', v, k, r.returncode, r.stderr)
                allok = False
                continue
            d = json.load(open(dump, encoding='utf-8'))
            rate, pcm = read_wav(wav)
            state = synth.SynthState(inv)
            y = synth.render_segments(state, segs_from_dump(d))
            mine = synth.to_pcm16(y)
            same = mine.shape == pcm.shape and np.array_equal(mine, pcm)
            ndiff = int(np.sum(mine[:min(len(mine), len(pcm))] != pcm[:min(len(mine), len(pcm))]))
            allok &= same
            print('%-4s %d %-5s samples engine=%d python=%d diff=%d segs=%d utts=%d consistent=%s cfg=%s' % (
                v, k, 'OK' if same else 'FAIL', len(pcm), len(mine), ndiff, len(d['segments']), len(d['utterances']),
                d['consistent'], d['cfg_events']))
    print('ALL OK' if allok else 'SOME FAILED')


if __name__ == '__main__':
    main()
