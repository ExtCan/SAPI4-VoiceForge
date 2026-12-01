"""End-to-end check against the ORIGINAL engine (no install, no registry writes).

Builds a private directory  tmp/engB/  containing a copy of msttssyn.dll, the three stock voices and
a set of custom voices written with header.py + cfbwriter.py, runs oracle/msttsoracle.exe (32-bit)
which loads that private msttssyn.dll and calls ITTSEnumW::Next, and compares every TTSMODEINFOW the
engine returns with header.simulate_enumeration().  Optionally synthesizes with a custom mode.

    py -I engine_test.py [--speak]
"""
import os, sys, json, struct, shutil, subprocess, uuid, importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('ms_header', os.path.join(HERE, 'header.py'))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)
ORACLE = os.path.join(HERE, 'oracle', 'msttsoracle.exe')

# fixed GUIDs so the scenario is reproducible
G_BOB = 'b0b0b0b0-1234-4321-a5a5-000000000001'
G_BOB_WHISPER = 'b0b0b0b0-1234-4321-a5a5-000000000002'
G_BOB_HALL = 'b0b0b0b0-1234-4321-a5a5-000000000003'
G_BOB_ROBOT = 'b0b0b0b0-1234-4321-a5a5-000000000004'
G_CARL = 'b0b0b0b0-1234-4321-a5a5-000000000010'
G_CARL_V1 = 'b0b0b0b0-1234-4321-a5a5-000000000011'
G_CARL_V2 = 'b0b0b0b0-1234-4321-a5a5-000000000012'
G_OLD = 'b0b0b0b0-1234-4321-a5a5-000000000020'
G_BAD = 'b0b0b0b0-1234-4321-a5a5-000000000030'


def build_scenario(d, quirk=False):
    ext, st, dirs = H._data_paths()
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)
    shutil.copy(os.path.join(dirs['sam'], 'msttssyn.dll'), d)
    for v in ('female', 'male', 'sam'):
        for e in ('vce', 'cfg'):
            shutil.copy(os.path.join(dirs[v], '%s.%s' % (v, e)), d)
    male = os.path.join(dirs['male'], 'male.vce')
    female = os.path.join(dirs['female'], 'female.vce')
    sam = os.path.join(dirs['sam'], 'sam.vce')
    vh_m = H.parse_vcheader(dict(H.read_streams(male))['VcHeader'])

    # 1) bob.vce: clone of Mike with a new identity, preference 5 (=> takes PREFERRED from Mike)
    bob = dict(vh_m, mode_guid=G_BOB, mode_name='Bob', speaker='Bob (custom)', base_pitch_hz=95,
               base_speed_wpm=150, preference=5, num_cfg=0)
    H.write_vce_file(os.path.join(d, 'bob.vce'), male, vcheader=bob)
    # 2) bob.cfg: three listed variants + one hidden tag-only variant; overrides pitch on the robot
    cfgs = [H.make_cfg(G_BOB, G_BOB_WHISPER, 'Bob Whisper', chr_tag='\\Chr="Whisper"\\',
                       effects=[{'kind': 'whisper'}, {'kind': 'fir', 'params': {'coefs': [0.25, -0.5, 0.25]}}]),
            H.make_cfg(G_BOB, G_BOB_HALL, 'Bob in Hall', effects=[{'kind': 'reverb', 'params': {'preset': 3}}]),
            H.make_cfg(G_BOB, G_BOB_ROBOT, 'Bob Robot', base_pitch_hz=80, base_speed_wpm=130,
                       speaker='Robot Bob', effects=[{'kind': 'monotone'}, {'kind': 'reverb', 'params': {'preset': 7}}]),
            H.make_cfg(G_BOB, None, 'Bob Echo (tag only)', chr_tag='\\Chr="Echo"\\',
                       effects=[{'kind': 'reverb', 'params': {'preset': 6}}]),
            dict(H.make_cfg(G_BOB, str(uuid.UUID(int=7)), 'Bob bad version'), version=2),        # skipped
            H.make_cfg('0badbad0-0000-0000-0000-000000000000', str(uuid.UUID(int=8)), 'orphan')]  # skipped
    H.write_cfg_file(os.path.join(d, 'bob.cfg'), bob, cfgs)
    if quirk:
        # rejected header (bad format GUID), female, scanned right after bob.vce (pref 5): the engine's
        # stale VcHeader buffer still holds Bob's preference word -> female PC bucket max becomes 5
        qk = dict(vh_m, format_guid=str(uuid.UUID(int=2)), mode_guid=str(uuid.UUID(int=3)), mode_name='Quirk',
                  gender=1, preference=0)
        H.write_vce_file(os.path.join(d, 'bob_quirk.vce'), male, vcheader=qk)
    # 3) carl.vce: female clone with two CFG streams EMBEDDED in the .vce (num_cfg=2, FMT_V2)
    vh_f = H.parse_vcheader(dict(H.read_streams(female))['VcHeader'])
    carl = dict(vh_f, mode_guid=G_CARL, mode_name='Carla', speaker='Carla (custom)', base_pitch_hz=200,
                preference=0, num_cfg=2)
    emb = {'CFG1': H.build_cfg(H.make_cfg(G_CARL, G_CARL_V1, 'Carla Whisper', effects=[{'kind': 'whisper'}])),
           'CFG2': H.build_cfg(H.make_cfg(G_CARL, G_CARL_V2, 'Carla Low', base_pitch_hz=150, gender=1))}
    H.write_vce_file(os.path.join(d, 'carl.vce'), female, vcheader=carl, extra_streams=emb)
    # 4) old.vce: Sam-format header (FMT_V1) => num_cfg/preference ignored even if set
    vh_s = H.parse_vcheader(dict(H.read_streams(sam))['VcHeader'])
    old = dict(vh_s, mode_guid=G_OLD, mode_name='OldFormat', num_cfg=3, preference=99)
    H.write_vce_file(os.path.join(d, 'old.vce'), sam, vcheader=old)
    # 5) bad.vce: unknown format GUID => rejected
    bad = dict(vh_s, format_guid=str(uuid.UUID(int=1)), mode_guid=G_BAD, mode_name='BadFormat')
    H.write_vce_file(os.path.join(d, 'bad.vce'), sam, vcheader=bad)
    return d


def run_enum(d):
    out = os.path.join(d, 'modes.bin')
    p = subprocess.run([ORACLE, os.path.join(d, 'msttssyn.dll'), 'enum', out], capture_output=True, text=True, timeout=120)
    print(p.stdout.strip())
    if p.returncode:
        print(p.stderr)
        return None
    b = open(out, 'rb').read()
    return [b[i:i + 2800] for i in range(0, len(b), 2800)]


def main():
    speak = '--speak' in sys.argv
    if not os.path.exists(ORACLE):
        print('oracle exe missing; build oracle/build.cmd first'); return 2
    d = build_scenario(os.path.join(HERE, 'tmp', 'engB'))
    print('scenario files:', ', '.join(sorted(os.listdir(d))))
    eng = run_enum(d)
    sim = [m for m in H.simulate_enumeration(d, verbose=True) if m['listed']]
    ok = eng is not None and len(eng) == len(sim)
    same = sum(1 for a, s in zip(eng or [], sim) if a == s['modeinfo'])
    ok &= same == len(sim)
    print('[%s] real engine vs simulation: %d engine modes, %d simulated, %d byte-identical'
          % ('PASS' if ok else 'FAIL', len(eng or []), len(sim), same))
    names = [H.parse_modeinfo(m)['mode_name'] for m in eng or []]
    expect_present = ['Bob', 'Bob Whisper', 'Bob in Hall', 'Bob Robot', 'Carla', 'Carla Whisper', 'Carla Low', 'OldFormat']
    expect_absent = ['BadFormat', 'Bob Echo (tag only)', 'Bob bad version', 'orphan']
    c1 = all(n in names for n in expect_present) and not any(n in names for n in expect_absent)
    print('[%s] custom modes listed / rejected as predicted' % ('PASS' if c1 else 'FAIL'))
    pref = {H.parse_modeinfo(m)['mode_name']: bool(H.parse_modeinfo(m)['features'] & 0x4000) for m in eng or []}
    c2 = pref.get('Bob') and not pref.get('Mike') and pref.get('Mary')
    print('[%s] PREFERRED moved from Mike to Bob (pref 5), Mary keeps it: %s' % ('PASS' if c2 else 'FAIL',
          {k: v for k, v in pref.items() if v}))
    ok &= bool(c1 and c2)
    if speak:
        for guid, wav in ((G_BOB, 'bob.wav'), (G_BOB_ROBOT, 'bob_robot.wav'), (G_CARL_V2, 'carla_low.wav')):
            p = subprocess.run([ORACLE, os.path.join(d, 'msttssyn.dll'), 'speak', '{%s}' % guid,
                                os.path.join(d, wav), 'Hello, I am a custom voice built from the Microsoft voice files.'],
                               capture_output=True, text=True, timeout=180)
            print(p.stdout.strip().replace('\n', ' | '), '|', p.stderr.strip().replace('\n', ' | '))
            w = os.path.join(d, wav)
            sz = os.path.getsize(w) if os.path.exists(w) else 0
            print('[%s] synthesized %s (%d bytes)' % ('PASS' if sz > 10000 else 'FAIL', wav, sz))
            ok &= sz > 10000
    # stale-buffer quirk (0x6367e17e updates the preference maxima before checking ReadVcHeader's result)
    dq = build_scenario(os.path.join(HERE, 'tmp', 'engQ'), quirk=True)
    engq = run_enum(dq)
    simq = [m for m in H.simulate_enumeration(dq) if m['listed']]
    sameq = sum(1 for a, s in zip(engq or [], simq) if a == s['modeinfo'])
    prefq = {H.parse_modeinfo(m)['mode_name'] for m in engq or [] if H.parse_modeinfo(m)['features'] & 0x4000}
    c3 = engq is not None and len(engq) == len(simq) == sameq and 'Mary' not in prefq and 'Bob' in prefq
    print('[%s] stale-buffer quirk: rejected female header after Bob(pref 5) removes PREFERRED from Mary; '
          'engine==simulation %d/%d; preferred=%s' % ('PASS' if c3 else 'FAIL', sameq, len(engq or []), sorted(prefq)))
    ok &= bool(c3)
    print('engine_test:', 'ALL PASS' if ok else 'FAILURES')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
