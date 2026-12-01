"""Unpack the 1999-era self-extracting voice installers.

Every installer in the pack is an IExpress/wextract style Win32 executable whose payload is a
Microsoft Cabinet (LZX:21) stored as the PE resource RCDATA/"CABINET".

This module:
  * parses the PE resource directory with no third-party dependencies,
  * pulls the cabinet out (``extract_cabinet``),
  * lists the cabinet's files from the CFFILE table (``list_cabinet``),
  * decompresses it with the first available back-end: the pure-Python LZX decoder in
    ``voiceforge.cab`` (if present), Windows ``expand.exe``, ``7z`` or ``cabextract``.
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass

RT_RCDATA = 10


class InstallerError(Exception):
    pass


def _rva_to_off(sections, rva):
    for va, vsize, raw_off, raw_size in sections:
        if va <= rva < va + max(vsize, raw_size):
            return raw_off + (rva - va)
    raise InstallerError('RVA %#x not in any section' % rva)


def pe_resources(data: bytes):
    """Yield (type, name, lang, bytes) for every resource leaf in a PE image.

    type/name are ints or strings (for named entries)."""
    if data[:2] != b'MZ':
        raise InstallerError('not an MZ executable')
    pe = struct.unpack_from('<I', data, 0x3C)[0]
    if data[pe:pe + 4] != b'PE\0\0':
        raise InstallerError('no PE header')
    nsec = struct.unpack_from('<H', data, pe + 6)[0]
    opt_size = struct.unpack_from('<H', data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from('<H', data, opt)[0]
    ddir = opt + (96 if magic == 0x10B else 112)
    res_rva, res_size = struct.unpack_from('<II', data, ddir + 2 * 8)
    sections = []
    sh = opt + opt_size
    for i in range(nsec):
        vsize, va, raw_size, raw_off = struct.unpack_from('<IIII', data, sh + 40 * i + 8)
        sections.append((va, vsize, raw_off, raw_size))
    if not res_rva:
        return
    base = _rva_to_off(sections, res_rva)

    def name_of(entry_name):
        if entry_name & 0x80000000:
            off = base + (entry_name & 0x7FFFFFFF)
            n = struct.unpack_from('<H', data, off)[0]
            return data[off + 2: off + 2 + 2 * n].decode('utf-16le')
        return entry_name

    def walk(dir_off, path):
        n_named, n_id = struct.unpack_from('<HH', data, base + dir_off + 12)
        for i in range(n_named + n_id):
            nm, off = struct.unpack_from('<II', data, base + dir_off + 16 + 8 * i)
            key = name_of(nm)
            if off & 0x80000000:
                yield from walk(off & 0x7FFFFFFF, path + [key])
            else:
                rva, size = struct.unpack_from('<II', data, base + off)
                o = _rva_to_off(sections, rva)
                p = path + [key]
                while len(p) < 3:
                    p.append(None)
                yield p[0], p[1], p[2], data[o:o + size]

    yield from walk(0, [])


def extract_cabinet(installer_path: str) -> bytes:
    """Return the embedded CABINET resource of an IExpress installer."""
    data = open(installer_path, 'rb').read()
    for typ, name, lang, blob in pe_resources(data):
        if typ == RT_RCDATA and isinstance(name, str) and name.upper() == 'CABINET':
            if blob[:4] != b'MSCF':
                raise InstallerError('CABINET resource is not a cabinet')
            return blob
    raise InstallerError('%s has no RCDATA/CABINET resource' % installer_path)


@dataclass
class CabFile:
    name: str
    size: int
    folder: int
    offset: int      # uncompressed offset inside its folder
    date: int
    time: int
    attribs: int


def list_cabinet(cab: bytes):
    """Parse the CFHEADER/CFFILE tables (no decompression)."""
    if cab[:4] != b'MSCF':
        raise InstallerError('not a cabinet')
    (_, _, cb_cab, _, coff_files, _, minor, major, n_folders, n_files, flags, set_id, i_cab) = \
        struct.unpack_from('<4sIIIIIBBHHHHH', cab, 0)
    off = coff_files
    files = []
    for _ in range(n_files):
        size, uoff, ifolder, date, time, attribs = struct.unpack_from('<IIHHHH', cab, off)
        off += 16
        end = cab.index(b'\0', off)
        name = cab[off:end].decode('cp1252')
        off = end + 1
        files.append(CabFile(name, size, ifolder, uoff, date, time, attribs))
    return files


def _expand_with_tools(cab_path: str, dest: str):
    errors = []
    windir = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
    cands = []
    if windir:
        cands.append([os.path.join(windir, 'System32', 'expand.exe'), cab_path, '-F:*', dest])
    for exe in ('7z', r'C:\Program Files\7-Zip\7z.exe'):
        if shutil.which(exe) or os.path.exists(exe):
            cands.append([shutil.which(exe) or exe, 'x', '-y', '-o' + dest, cab_path])
    if shutil.which('cabextract'):
        cands.append(['cabextract', '-q', '-d', dest, cab_path])
    for cmd in cands:
        if not os.path.exists(cmd[0]) and not shutil.which(cmd[0]):
            continue
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0 and os.listdir(dest):
                return cmd[0]
            errors.append('%s: %s' % (cmd[0], (r.stdout + r.stderr)[-300:]))
        except OSError as e:
            errors.append('%s: %s' % (cmd[0], e))
    raise InstallerError('no cabinet back-end worked:\n' + '\n'.join(errors))


def unpack_installer(installer_path: str, dest: str) -> list[str]:
    """Unpack an installer into ``dest``. Returns the list of extracted file names."""
    cab = extract_cabinet(installer_path)
    os.makedirs(dest, exist_ok=True)
    try:
        from . import cab as pycab  # optional pure-Python LZX back-end
    except ImportError:
        pycab = None
    if pycab is not None:
        names = []
        for name, blob in pycab.extract_all(cab):
            safe = os.path.basename(name.replace('\\', '/'))
            with open(os.path.join(dest, safe), 'wb') as f:
                f.write(blob)
            names.append(safe)
        return names
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, 'payload.cab')
        with open(p, 'wb') as f:
            f.write(cab)
        _expand_with_tools(p, dest)
    return sorted(os.listdir(dest))


def unpack_tree(src_root: str, dest_root: str) -> dict[str, list[str]]:
    """Unpack every *.exe installer below src_root into dest_root/<installer-stem>/."""
    out = {}
    for dirpath, _, files in os.walk(src_root):
        for fn in sorted(files):
            if fn.lower().endswith('.exe'):
                p = os.path.join(dirpath, fn)
                try:
                    extract_cabinet(p)
                except InstallerError:
                    continue
                stem = os.path.splitext(fn)[0]
                out[stem] = unpack_installer(p, os.path.join(dest_root, stem))
    return out


if __name__ == '__main__':
    import sys
    if len(sys.argv) >= 3 and sys.argv[1] == 'list':
        for f in list_cabinet(extract_cabinet(sys.argv[2])):
            print('%9d  %s' % (f.size, f.name))
    elif len(sys.argv) >= 4 and sys.argv[1] == 'unpack':
        print('\n'.join(unpack_installer(sys.argv[2], sys.argv[3])))
    else:
        print('usage: installers.py list <installer.exe> | unpack <installer.exe> <dest>')
