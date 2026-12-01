"""B5 scratch: flakiness check of sapi4render (mode list stability, render exit codes, teardown faults)."""
import collections
import json
import os
import subprocess
import sys
import time

EXE = sys.argv[1] if len(sys.argv) > 1 else r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge\tools\sapi4render\sapi4render_dev.exe'
N = int(sys.argv[2]) if len(sys.argv) > 2 else 12
OUT = r'G:\MS Agent Beginner Pack V2\Voices\VoiceForge\build_tmp\B5\stress'
os.makedirs(OUT, exist_ok=True)
EXT = r'G:\MS Agent Beginner Pack V2\Voices\Decompiled\extracted'

counts = collections.Counter()
engines = []
for i in range(N):
    r = subprocess.run([EXE, 'list', '--json'], capture_output=True, text=True, encoding='utf-8')
    if r.returncode:
        counts['list_rc%d' % r.returncode] += 1
        continue
    modes = json.loads(r.stdout)['modes']
    per = collections.Counter(m['szMfgName'] for m in modes)
    engines.append((len(modes), dict(per)))
print('list runs:', collections.Counter(n for n, _ in engines), engines[:2])

voices = [['--voice', 'Sam'], ['--voice', 'Mary'], ['--voice-file', os.path.join(EXT, 'vMikeVoiceInstaller', 'male.vce')],
          ['--voice', 'Adult Male #1, American English (TruVoice)'], ['--voice', 'Adult Female #1 British English (L&H)']]
t0 = time.time()
for i in range(N):
    for k, v in enumerate(voices):
        wav = os.path.join(OUT, 's_%d.wav' % k)
        r = subprocess.run([EXE, 'render', '--text', 'Testing, one two three. Short sentence %d.' % i, '--out', wav] + v,
                           capture_output=True, text=True, encoding='utf-8')
        try:
            res = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            res = {}
        key = '%s rc=%d fault=%s status=%s' % (v[-1][-24:], r.returncode, res.get('teardown_fault'), res.get('status'))
        counts[key] += 1
        if r.returncode:
            print('nonzero', key, r.stderr[-300:])
print('renders (%.0fs):' % (time.time() - t0))
for k, c in sorted(counts.items()):
    print('  %3d  %s' % (c, k))
