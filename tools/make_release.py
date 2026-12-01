#!/usr/bin/env python
"""Build the Windows release zip: ``dist/VoiceForge-<version>-win.zip``.

    py -X utf8 tools/make_release.py                 # build the zip from the current tree
    py -X utf8 tools/make_release.py --build-tools   # first build missing helper programs with MSVC
    py -X utf8 tools/make_release.py --check FILE    # only run the content checks on an existing zip

The zip holds one folder, ``VoiceForge-<version>/``, with:

* ``VoiceForge.exe`` (the desktop program launcher, tools/launcher);
* the ``voiceforge`` package (no caches, and none of the engine-derived data that
  ``voiceforge setup`` builds on the user's computer);
* the helper programs in ``tools/`` (built binaries plus their sources and build scripts):
  sapi4render.exe, vfharness.exe, lhtext.exe, agentspeak.exe, FantasiaX.dll + FantasiaX.json and the
  effect library fxdsp64.dll;
* README.md, LICENSE, CHANGELOG.md, CONTRIBUTING.md, ARCHITECTURE.md, pyproject.toml and ``docs/`` (with the
  screenshots).

Never included: build_tmp/, research/, tests/, dist/, caches, development and test builds of the
tools, and anything listed in docs/LEGAL_AUDIT.md (Microsoft or L&H files, voice data, audio,
disassembly, engine-derived tables). The finished zip is checked against those rules; a violation
deletes the zip and exits with status 1. Prints a short summary only.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import re
import subprocess
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: files at the top of the release folder
TOP_FILES = ['README.md', 'LICENSE', 'CHANGELOG.md', 'CONTRIBUTING.md', 'ARCHITECTURE.md', 'pyproject.toml']
#: the binaries of the release: (path, how to build it). Nothing else with a PE header may be in the zip.
BINARIES = [
    ('VoiceForge.exe', r'tools\launcher\build.cmd'),
    ('tools/sapi4render/sapi4render.exe', r'tools\sapi4render\build.cmd'),
    ('tools/vfharness/vfharness.exe', r'tools\vfharness\build.cmd'),
    ('tools/lhtext/lhtext.exe', r'tools\lhtext\build.cmd'),
    ('tools/agentspeak/agentspeak.exe', r'tools\agentspeak\build.cmd'),
    ('tools/fantasiax/fxdsp/fxdsp64.dll', r'tools\fantasiax\fxdsp\build.cmd'),
    ('tools/fantasiax/FantasiaX.dll', r'tools\fantasiax\build.cmd'),
]
#: text files of tools/ that ship (sources, build scripts, docs, the starter config)
TOOL_TEXT = ('*.c', '*.cpp', '*.h', '*.cmd', '*.bat', '*.rc', '*.def', '*.manifest', '*.md', '*.py', '*.json')
#: never shipped, whatever the folder
EXCLUDE_DIRS = {'__pycache__', 'obj', 'build_tmp', 'research', 'tests', 'dist', '.git', '.github', 'tmp', 'corpus'}
EXCLUDE_FILES = ('*.pyc', '*.pyo', '*_dev.exe', '*_dev.dll', '*_prev.exe', '*_prev.dll', '*.obj', '*.lib', '*.exp',
                 '*.res', '*.pdb', '*.ilk', 'firstrun.json', '.vfsetup*', 'Thumbs.db', 'desktop.ini')
#: engine-derived data that "voiceforge setup" builds locally (docs/LEGAL_AUDIT.md)
ENGINE_DERIVED = ('voiceforge/ms/data/lexicon.tsv.gz', 'voiceforge/ms/data/lts.json.gz',
                  'voiceforge/ms/data/frontend_tables.json.gz', 'voiceforge/ms/data/firstrun.json')
#: extensions that must never be in the zip (voice data, audio, disassembly, raw dumps)
FORBIDDEN_EXT = ('.vce', '.cfg', '.wav', '.lwv', '.mp3', '.ogg', '.flac', '.asm', '.lst', '.lss', '.cod', '.f32',
                 '.i8', '.i16', '.pcm', '.raw', '.bin', '.npz', '.npy', '.lex', '.dic', '.dcb', '.acs', '.acf',
                 '.aca', '.cab', '.msi', '.ocx', '.sys')
#: names of original engine files: never shipped, in any folder, in any case
THIRD_PARTY_NAMES = {'msttssyn.dll', 'msttssyn_copy.dll', 'speech.dll', 'tv_enua.dll', 'ttsmgr32.dll',
                     'lhsapi30.dll', 'agentsvr.exe', 'agentctl.dll', 'agentdpv.dll', 'agentanm.dll',
                     'spchtel.dll', 'sapi.dll', 'delttsul.exe'}
MAX_FILE = 4 * 1024 * 1024


def version() -> str:
    with open(os.path.join(ROOT, 'voiceforge', '__init__.py'), encoding='utf-8') as f:
        m = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", f.read(), re.M)
    if not m:
        raise SystemExit('voiceforge/__init__.py has no __version__')
    return m.group(1)


def _excluded(rel: str) -> bool:
    parts = rel.split('/')
    if any(p in EXCLUDE_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    if any(fnmatch.fnmatch(name, pat) for pat in EXCLUDE_FILES):
        return True
    if rel in ENGINE_DERIVED or rel.lower().endswith(FORBIDDEN_EXT):
        return True
    return False


def _walk(sub: str):
    base = os.path.join(ROOT, sub)
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith('.'))
        for fn in sorted(files):
            p = os.path.join(root, fn)
            yield os.path.relpath(p, ROOT).replace(os.sep, '/'), p


def collect() -> list:
    """[(path in the release folder, source path)], sorted."""
    out = {}
    for name in TOP_FILES:
        p = os.path.join(ROOT, name)
        if not os.path.isfile(p):
            raise SystemExit('missing %s' % name)
        out[name] = p
    for rel, p in _walk('voiceforge'):
        if not _excluded(rel):
            out[rel] = p
    for rel, p in _walk('docs'):
        if not _excluded(rel):
            out[rel] = p
    for rel, p in _walk('tools'):
        name = rel.rsplit('/', 1)[-1]
        if rel == 'tools/make_release.py':
            continue
        if not _excluded(rel) and any(fnmatch.fnmatch(name, pat) for pat in TOOL_TEXT):
            out[rel] = p
    missing = []
    for rel, _ in BINARIES:
        p = os.path.join(ROOT, rel.replace('/', os.sep))
        if os.path.isfile(p):
            out[rel] = p
        else:
            missing.append(rel)
    if missing:
        raise SystemExit('missing built binaries (run with --build-tools, or build them with their build.cmd): '
                         + ', '.join(missing))
    return sorted(out.items())


def build_tools(force: bool = False) -> None:
    for rel, script in BINARIES:
        p = os.path.join(ROOT, rel.replace('/', os.sep))
        if os.path.isfile(p) and not force:
            continue
        print('building %s ...' % rel, flush=True)
        r = subprocess.run(['cmd', '/c', os.path.join(ROOT, script)], cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0 or not os.path.isfile(p):
            tail = '\n'.join((r.stdout + r.stderr).strip().splitlines()[-8:])
            raise SystemExit('building %s failed:\n%s' % (rel, tail))


def check_zip(path: str, top: str = '') -> list:
    """Problems with the zip's content (empty list = fine)."""
    problems = []
    allowed_pe = {(top + rel) for rel, _ in BINARIES}
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        for n in names:
            if n.endswith('/'):
                continue
            low = n.lower()
            rel = n[len(top):] if top and n.startswith(top) else n
            base = low.rsplit('/', 1)[-1]
            info = z.getinfo(n)
            head = z.open(n).read(4)
            if base in THIRD_PARTY_NAMES:
                problems.append('third-party engine file: %s' % n)
            if low.endswith(FORBIDDEN_EXT):
                problems.append('forbidden file type: %s' % n)
            if rel in ENGINE_DERIVED:
                problems.append('engine-derived data: %s' % n)
            if head[:2] == b'MZ' and n not in allowed_pe:
                problems.append('unexpected executable: %s' % n)
            if head[:4] == b'RIFF':
                problems.append('RIFF (audio) file: %s' % n)
            if any(seg in EXCLUDE_DIRS for seg in rel.split('/')[:-1]):
                problems.append('excluded folder: %s' % n)
            if info.file_size > MAX_FILE:
                problems.append('unexpectedly large file (%d bytes): %s' % (info.file_size, n))
        data = [n for n in names if n.startswith(top + 'voiceforge/ms/data/') and not n.endswith('/')]
        if data != [top + 'voiceforge/ms/data/prosody_model.json.gz']:
            problems.append('voiceforge/ms/data must hold only prosody_model.json.gz, found: %s' % data)
        for rel, _ in BINARIES:
            if top + rel not in names:
                problems.append('missing binary: %s' % rel)
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--out', default=os.path.join(ROOT, 'dist'), help='output folder (default dist/)')
    ap.add_argument('--build-tools', action='store_true', help='build missing helper programs first (MSVC)')
    ap.add_argument('--rebuild-tools', action='store_true', help='rebuild every helper program first (MSVC)')
    ap.add_argument('--check', metavar='ZIP', help='only check an existing release zip')
    args = ap.parse_args(argv)
    ver = version()
    top = 'VoiceForge-%s/' % ver
    if args.check:
        probs = check_zip(args.check, top)
        for p in probs:
            print('PROBLEM:', p)
        print('%s: %s' % (args.check, 'OK' if not probs else '%d problem(s)' % len(probs)))
        return 1 if probs else 0
    if args.build_tools or args.rebuild_tools:
        build_tools(force=args.rebuild_tools)
    files = collect()
    os.makedirs(args.out, exist_ok=True)
    zpath = os.path.join(args.out, 'VoiceForge-%s-win.zip' % ver)
    tmp = zpath + '.part'
    t0 = time.time()
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, src in files:
            st = os.stat(src)
            zi = zipfile.ZipInfo(top + rel, date_time=time.localtime(max(st.st_mtime, 315532800))[:6])
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            with open(src, 'rb') as f:
                z.writestr(zi, f.read(), compresslevel=9)
    probs = check_zip(tmp, top)
    if probs:
        os.remove(tmp)
        for p in probs:
            print('PROBLEM:', p)
        print('release NOT built: %d problem(s)' % len(probs))
        return 1
    os.replace(tmp, zpath)
    h = hashlib.sha256()
    with open(zpath, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    with open(zpath + '.sha256', 'w', encoding='ascii', newline='\n') as f:
        f.write('%s  %s\n' % (h.hexdigest(), os.path.basename(zpath)))
    n_bin = len(BINARIES)
    print('built %s: %d files (%d binaries), %.1f MB, sha256 %s..., %.0f s'
          % (os.path.relpath(zpath, ROOT), len(files), n_bin, os.path.getsize(zpath) / 1e6, h.hexdigest()[:16],
             time.time() - t0))
    return 0


if __name__ == '__main__':
    sys.exit(main())
