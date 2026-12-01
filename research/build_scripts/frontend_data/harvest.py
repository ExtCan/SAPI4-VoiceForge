"""Harvest an English vocabulary and a sentence corpus from text already on this machine.
Writes corpus/vocab.tsv (word<TAB>count, most frequent first), corpus/sentences.txt,
corpus/dll_words.txt. Prints counts and a few samples only."""
import ast, collections, io, os, re, sys, tokenize, random
from voiceforge import paths

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'corpus')
WORD = re.compile(r"[A-Za-z]+(?:'[a-z]+)?")
lib = os.path.dirname(os.__file__)
counts = collections.Counter()
sentences = []

def add_text(t, keep_sent=True):
    for w in WORD.findall(t):
        counts[w.lower()] += 1
    if keep_sent:
        t = re.sub(r'\s+', ' ', t)
        for s in re.split(r'(?<=[.?!])\s+', t):
            s = s.strip()
            if 4 <= len(s.split()) <= 22 and re.fullmatch(r"[A-Z][A-Za-z ,;:'\-]*[a-z][.?!]", s) and '  ' not in s:
                sentences.append(s)

nfiles = 0
for root, dirs, files in os.walk(lib):
    dirs[:] = [d for d in dirs if d not in ('site-packages', 'test', 'tests', 'idlelib', '__pycache__', 'lib2to3', 'tkinter', 'encodings')]
    for fn in files:
        if not fn.endswith('.py'):
            continue
        p = os.path.join(root, fn)
        try:
            src = open(p, encoding='utf-8').read()
            tree = ast.parse(src)
        except Exception:
            continue
        nfiles += 1
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                d = ast.get_docstring(node)
                if d:
                    add_text(d)
        try:
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type == tokenize.COMMENT:
                    add_text(tok.string.lstrip('#'), keep_sent=False)
        except Exception:
            pass
ndoc = 0
ext = paths.extracted_root()
for root, dirs, files in os.walk(ext):
    rel = os.path.relpath(root, ext)
    if rel.startswith('AgtX') and not rel.startswith('AgtX0409'):
        continue
    for fn in files:
        if fn.lower().endswith(('.txt', '.inf')) or 'licen' in fn.lower():
            try:
                add_text(open(os.path.join(root, fn), 'rb').read().decode('latin-1'), keep_sent=False); ndoc += 1
            except Exception:
                pass
here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))   # VoiceForge/
for d in (os.path.join(here, 'docs'), os.path.join(os.path.dirname(here), 'Decompiled', 'notes')):
    for root, dirs, files in os.walk(d):
        for fn in files:
            if fn.endswith('.md'):
                add_text(open(os.path.join(root, fn), encoding='utf-8', errors='replace').read(), keep_sent=False); ndoc += 1
dll = paths.msttssyn_dll(prefer='extracted')
raw = open(dll, 'rb').read()
dllw = sorted(set(m.group().decode().lower() for m in re.finditer(rb'(?<![A-Za-z])[A-Za-z]{2,15}(?![A-Za-z])', raw)))
for w in dllw:
    counts[w] += 1
vocab = [(w, c) for w, c in counts.most_common() if (2 <= len(w) <= 15 or w in ('a', 'i')) and w.isascii()]
os.makedirs(OUT, exist_ok=True)
with open(os.path.join(OUT, 'vocab.tsv'), 'w', encoding='utf-8') as f:
    for w, c in vocab:
        f.write('%s\t%d\n' % (w, c))
with open(os.path.join(OUT, 'dll_words.txt'), 'w', encoding='utf-8') as f:
    f.write('\n'.join(dllw) + '\n')
seen = set(); uniq = []
for s in sentences:
    if s not in seen:
        seen.add(s); uniq.append(s)
random.Random(5).shuffle(uniq)
with open(os.path.join(OUT, 'sentences.txt'), 'w', encoding='utf-8') as f:
    f.write('\n'.join(uniq) + '\n')
print('py files', nfiles, 'docs', ndoc, 'distinct words', len(vocab), 'dll strings', len(dllw), 'sentences', len(uniq))
print('top samples', [w for w, _ in vocab[:8]])
