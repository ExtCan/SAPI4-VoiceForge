/* lhtext.c - L&H TTS3000 TEXT -> speech without SAPI, without the registry and without an installed TTS3000.
   32-bit only.  Part of VoiceForge (voiceforge/engines/lhtext.py is the Python front end).

   It loads the TTS manager ttsmgr32.dll of the pack's extracted language folder and drives it through its own
   SAPI-independent API, exactly like the SAPI 4 wrapper LHSAPI30.DLL does (call sequence recorded on the
   installed engine, see docs/formats/lh-truvoice.md section 13):

     TtsInitialize(&ch, 0, &sysinfo)     ch = 6000 + slot
     TtsSetFreq(ch, 11)                  11 kHz output (the voices' native rate, 11025 Hz)
     TtsSelectEngine(ch, language, 1)    1-based index into HKLM\SOFTWARE\L&H\TTS\V6.0\Engines
     TtsSelectVoice(ch, voice)           1-based index into ...\Voice\<KEY> (voice-name values)
     TtsSetSpeechMode(ch, 1, volume, speaker, speed, pitch, silence, -1)    -1 = unchanged
     TtsGenPcmBuf(ch, text, len, 0, 1, 1000, buf, &got, &flag)             first block (bytes)
     TtsGenNextPcmBuf(ch, 4000, buf, 0, &got, &flag)  until it returns -100 (end of text)
     TtsUninitialize(ch)

   The manager, the language core (<LNG>CT160.dll), G2P, text pre-processing and the voice DLL read their
   configuration from the registry.  lhtext serves those reads from a VIRTUAL registry (a text file, --reg):
   every non-system module loaded into the process gets its ADVAPI32 registry imports patched (IAT) to
   functions that answer keys inside the configured ROOTs from the file, never from the real registry.  Keys
   outside the ROOTs are read from the real registry, read-only.  Writes are always refused (counted in
   "regguard_blocked").  Nothing is ever written to the registry or to system folders.

   Usage
     lhtext render --reg REG.txt --mgr DIR\ttsmgr32.dll --text-file T.txt --out F.wav|--pcm F [options]
       --engine N        language index (default 1)          --voice N     voice index (default 1)
       --volume V        0..9 (default 9, as LHSAPI30)       --speaker S   vfSetSpkr preset 1..9 (default 1)
       --speed A         1..9 (default 5)                     --pitch B     1..9 (default 5)
       --silence S       0..9 trailing silence (default: engine default)
       --dll-dir D       extra DLL search folder (runtime DLLs shipped with the pack, e.g. msvcirt.dll)
       --dump-p2tic      add the exact input/output of every vfP2Tic call (the core's phone and
                         annotation tracks a1..a5 and the voice's durations) to the JSON summary
       --trace-reg       add every registry access to the JSON summary (debugging a configuration)
       --max-seconds N   stop after N seconds of audio (default 600)
     lhtext list --reg REG.txt --mgr DIR\ttsmgr32.dll      engines and voices the manager sees

   Text: the file is read as UTF-8 and converted to the ANSI code page of the language (--codepage, default
   1252; 1251 Russian, 932 Japanese, 949 Korean).  L&H inline commands (ESC + letter + digit, e.g. "\x1bI7" =
   pitch step 7) pass through unchanged.

   Registry file (UTF-8, one item per line, '#' comments):
     ROOT HKLM\SOFTWARE\L&H                  everything below is virtual
     KEY  HKLM\SOFTWARE\L&H\TTS\V6.0\Engines  start a key (parents are created implicitly)
     VAL  British English=C:\x\ENGCT160.dll  a REG_SZ value of the current KEY ("@" = default value)
     DWORD Name=123                           a REG_DWORD value
   HKCR may be written as HKCR or HKLM\SOFTWARE\Classes.

   Output: one JSON object on stdout (ASCII).  Exit code 0 ok, 1 usage, 2 error, 3 crash. */
#include <windows.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SR 11025
#define WPATH 2048

/* ------------------------------------------------------------------------------------------------ */
/* JSON output buffer                                                                               */
/* ------------------------------------------------------------------------------------------------ */
static char *g_sb; static size_t g_sbn, g_sbcap;
static void jp(const char *fmt, ...) {
  for (;;) {
    va_list ap; int k = -1; size_t room = g_sbcap - g_sbn;
    if (g_sb) { va_start(ap, fmt); k = vsnprintf(g_sb + g_sbn, room, fmt, ap); va_end(ap); }
    if (k >= 0 && (size_t)k < room) { g_sbn += (size_t)k; return; }
    g_sbcap = g_sbcap ? 2 * g_sbcap : (1 << 16);
    if (k >= 0 && g_sbcap < g_sbn + (size_t)k + 1) g_sbcap = g_sbn + (size_t)k + 1;
    g_sb = (char *)realloc(g_sb, g_sbcap);
    if (!g_sb) { fprintf(stderr, "out of memory\n"); exit(2); }
  }
}
/* JSON string of bytes (ANSI / raw), as ASCII with \u00XX escapes */
static void jbytes(const unsigned char *s, int n) {
  int i; jp("\"");
  for (i = 0; i < n; i++) {
    unsigned c = s[i];
    if (c == '"' || c == '\\') jp("\\%c", c);
    else if (c < 0x20 || c >= 0x7f) jp("\\u%04x", c);
    else jp("%c", c);
  }
  jp("\"");
}
static void jstr(const char *s) { jbytes((const unsigned char *)s, (int)strlen(s)); }

/* ------------------------------------------------------------------------------------------------ */
/* virtual registry                                                                                 */
/* ------------------------------------------------------------------------------------------------ */
typedef struct { char *name; DWORD type; BYTE *data; DWORD size; } VVAL;
typedef struct VKEY { char *path; char *leaf; int parent; int *kids; int nkids, capkids; VVAL *vals; int nvals, capvals; } VKEY;
static VKEY *g_keys; static int g_nkeys, g_capkeys;
static char **g_roots; static int g_nroots;
static int g_trace_reg; static LONG g_blocked;
#define VH_BASE 0x7E000000u
#define IS_VH(h) (((DWORD)(DWORD_PTR)(h) & 0xFFF00000u) == VH_BASE)
#define VH_IDX(h) ((int)((DWORD)(DWORD_PTR)(h) & 0xFFFFF))

static char *xstrdup(const char *s) { size_t n = strlen(s) + 1; char *d = (char *)malloc(n); if (!d) exit(2); memcpy(d, s, n); return d; }

/* canonical path: upper-case root name (HKLM/HKCU/HKCR/HKU), single backslashes, no trailing one;
   HKLM\SOFTWARE\Classes\X -> HKCR\X */
static void canon(const char *in, char *out, int cap) {
  int n = 0; const char *p = in;
  while (*p == '\\') p++;
  for (; *p && n < cap - 1; p++) {
    if (*p == '/' ) { if (n && out[n - 1] != '\\') out[n++] = '\\'; continue; }
    if (*p == '\\' && n && out[n - 1] == '\\') continue;
    out[n++] = *p;
  }
  while (n && out[n - 1] == '\\') n--;
  out[n] = 0;
  if (!_strnicmp(out, "HKEY_LOCAL_MACHINE", 18)) { memmove(out + 4, out + 18, strlen(out + 18) + 1); memcpy(out, "HKLM", 4); }
  else if (!_strnicmp(out, "HKEY_CURRENT_USER", 17)) { memmove(out + 4, out + 17, strlen(out + 17) + 1); memcpy(out, "HKCU", 4); }
  else if (!_strnicmp(out, "HKEY_CLASSES_ROOT", 17)) { memmove(out + 4, out + 17, strlen(out + 17) + 1); memcpy(out, "HKCR", 4); }
  if (!_strnicmp(out, "HKLM\\SOFTWARE\\CLASSES", 21) && (out[21] == 0 || out[21] == '\\')) {
    memmove(out + 4, out + 21, strlen(out + 21) + 1); memcpy(out, "HKCR", 4);
  }
}

static int in_root(const char *cpath) {
  int i;
  for (i = 0; i < g_nroots; i++) {
    size_t n = strlen(g_roots[i]);
    if (!_strnicmp(cpath, g_roots[i], n) && (cpath[n] == 0 || cpath[n] == '\\')) return 1;
  }
  return 0;
}

static int find_key(const char *cpath) {
  int i; for (i = 0; i < g_nkeys; i++) if (!_stricmp(g_keys[i].path, cpath)) return i;
  return -1;
}

static int add_key(const char *cpath) {
  int k = find_key(cpath), parent = -1; char tmp[1024]; char *bs;
  if (k >= 0) return k;
  strncpy(tmp, cpath, sizeof tmp - 1); tmp[sizeof tmp - 1] = 0;
  bs = strrchr(tmp, '\\');
  if (bs) { *bs = 0; parent = add_key(tmp); }
  if (g_nkeys == g_capkeys) { g_capkeys = g_capkeys ? 2 * g_capkeys : 64; g_keys = (VKEY *)realloc(g_keys, g_capkeys * sizeof(VKEY)); if (!g_keys) exit(2); }
  k = g_nkeys++;
  memset(&g_keys[k], 0, sizeof(VKEY));
  g_keys[k].path = xstrdup(cpath);
  bs = strrchr(g_keys[k].path, '\\'); g_keys[k].leaf = bs ? bs + 1 : g_keys[k].path;
  g_keys[k].parent = parent;
  if (parent >= 0) {
    VKEY *p = &g_keys[parent];
    if (p->nkids == p->capkids) { p->capkids = p->capkids ? 2 * p->capkids : 8; p->kids = (int *)realloc(p->kids, p->capkids * sizeof(int)); if (!p->kids) exit(2); }
    p->kids[p->nkids++] = k;
  }
  return k;
}

static void add_val(int k, const char *name, DWORD type, const void *data, DWORD size) {
  VKEY *K = &g_keys[k]; VVAL *v; int i;
  for (i = 0; i < K->nvals; i++) if (!_stricmp(K->vals[i].name, name)) break;
  if (i == K->nvals) {
    if (K->nvals == K->capvals) { K->capvals = K->capvals ? 2 * K->capvals : 8; K->vals = (VVAL *)realloc(K->vals, K->capvals * sizeof(VVAL)); if (!K->vals) exit(2); }
    K->nvals++; K->vals[i].name = xstrdup(name);
  } else free(K->vals[i].data);
  v = &K->vals[i]; v->type = type; v->size = size; v->data = (BYTE *)malloc(size ? size : 1);
  if (!v->data) exit(2);
  memcpy(v->data, data, size);
}

/* UTF-8 -> ANSI (the L&H modules are ANSI) */
static char *to_ansi(const char *u8, UINT cp) {
  int n = MultiByteToWideChar(CP_UTF8, 0, u8, -1, NULL, 0); wchar_t *w; char *a; int m;
  if (n <= 0) return xstrdup(u8);
  w = (wchar_t *)malloc(n * sizeof(wchar_t)); if (!w) exit(2);
  MultiByteToWideChar(CP_UTF8, 0, u8, -1, w, n);
  m = WideCharToMultiByte(cp, 0, w, -1, NULL, 0, NULL, NULL);
  a = (char *)malloc(m > 0 ? m : 1); if (!a) exit(2);
  if (m > 0) WideCharToMultiByte(cp, 0, w, -1, a, m, NULL, NULL); else a[0] = 0;
  free(w); return a;
}

static int load_reg(const wchar_t *file, char *err) {
  FILE *f = _wfopen(file, L"rb"); char line[4096]; int cur = -1, lineno = 0;
  if (!f) { strcpy(err, "cannot open the registry file"); return 0; }
  while (fgets(line, sizeof line, f)) {
    char *s = line, *e, *eq; char cp[1024];
    lineno++;
    if (lineno == 1 && (BYTE)s[0] == 0xEF && (BYTE)s[1] == 0xBB && (BYTE)s[2] == 0xBF) s += 3;
    e = s + strlen(s); while (e > s && (e[-1] == '\n' || e[-1] == '\r')) *--e = 0;
    while (*s == ' ' || *s == '\t') s++;
    if (!*s || *s == '#') continue;
    { char *a = to_ansi(s, CP_ACP); strncpy(line, a, sizeof line - 1); line[sizeof line - 1] = 0; free(a); s = line; }
    if (!strncmp(s, "ROOT ", 5)) {
      canon(s + 5, cp, sizeof cp);
      g_roots = (char **)realloc(g_roots, (g_nroots + 1) * sizeof(char *)); if (!g_roots) exit(2);
      g_roots[g_nroots++] = xstrdup(cp); add_key(cp);
    } else if (!strncmp(s, "KEY ", 4)) {
      canon(s + 4, cp, sizeof cp); cur = add_key(cp);
    } else if (!strncmp(s, "VAL ", 4) || !strncmp(s, "DWORD ", 6)) {
      int isdw = s[0] == 'D'; char *nm = s + (isdw ? 6 : 4);
      if (cur < 0) { sprintf(err, "line %d: value before any KEY", lineno); fclose(f); return 0; }
      eq = strchr(nm, '=');
      if (!eq) { sprintf(err, "line %d: VAL needs name=data", lineno); fclose(f); return 0; }
      *eq = 0;
      if (!strcmp(nm, "@")) nm[0] = 0;
      if (isdw) { DWORD d = (DWORD)strtoul(eq + 1, NULL, 0); add_val(cur, nm, REG_DWORD, &d, 4); }
      else add_val(cur, nm, REG_SZ, eq + 1, (DWORD)strlen(eq + 1) + 1);
    } else { sprintf(err, "line %d: unknown item", lineno); fclose(f); return 0; }
  }
  fclose(f);
  return 1;
}

/* real handles opened through the hooks, with their paths (for relative opens) */
typedef struct { HKEY h; char *path; } RH;
static RH *g_rh; static int g_nrh, g_caprh;
static CRITICAL_SECTION g_cs;

static void rh_add(HKEY h, const char *path) {
  EnterCriticalSection(&g_cs);
  if (g_nrh == g_caprh) { g_caprh = g_caprh ? 2 * g_caprh : 64; g_rh = (RH *)realloc(g_rh, g_caprh * sizeof(RH)); if (!g_rh) exit(2); }
  g_rh[g_nrh].h = h; g_rh[g_nrh].path = xstrdup(path); g_nrh++;
  LeaveCriticalSection(&g_cs);
}
static void rh_del(HKEY h) {
  int i; EnterCriticalSection(&g_cs);
  for (i = g_nrh - 1; i >= 0; i--) if (g_rh[i].h == h) { free(g_rh[i].path); g_rh[i] = g_rh[--g_nrh]; break; }
  LeaveCriticalSection(&g_cs);
}
/* path of a handle: predefined, virtual or tracked real; NULL when unknown */
static int path_of(HKEY h, char *out, int cap) {
  DWORD v = (DWORD)(DWORD_PTR)h; int i, ok = 0;
  if (v == 0x80000000u) { strcpy(out, "HKCR"); return 1; }
  if (v == 0x80000001u) { strcpy(out, "HKCU"); return 1; }
  if (v == 0x80000002u) { strcpy(out, "HKLM"); return 1; }
  if (v == 0x80000003u) { strcpy(out, "HKU"); return 1; }
  if (IS_VH(h)) { int k = VH_IDX(h); if (k < g_nkeys) { strncpy(out, g_keys[k].path, cap - 1); out[cap - 1] = 0; return 1; } return 0; }
  EnterCriticalSection(&g_cs);
  for (i = g_nrh - 1; i >= 0; i--) if (g_rh[i].h == h) { strncpy(out, g_rh[i].path, cap - 1); out[cap - 1] = 0; ok = 1; break; }
  LeaveCriticalSection(&g_cs);
  return ok;
}

/* registry trace (JSON fragments collected for the summary) */
static char *g_rt; static size_t g_rtn, g_rtcap; static int g_rtcount;
static void rtrace(const char *op, const char *path, const char *name, LONG rc) {
  char buf[1400]; int n, i, m = 0; char esc[1300];
  if (!g_trace_reg || g_rtcount > 4000) return;
  for (i = 0; path && path[i] && m < 600; i++) { if (path[i] == '"' || path[i] == '\\') esc[m++] = '\\'; esc[m++] = (path[i] >= 0x20 && path[i] < 0x7f) ? path[i] : '?'; }
  esc[m++] = '|';
  for (i = 0; name && name[i] && m < 1280; i++) { if (name[i] == '"' || name[i] == '\\') esc[m++] = '\\'; esc[m++] = (name[i] >= 0x20 && name[i] < 0x7f) ? name[i] : '?'; }
  esc[m] = 0;
  n = _snprintf(buf, sizeof buf - 1, "%s[\"%s\",\"%s\",%ld]", g_rtcount ? "," : "", op, esc, rc); buf[sizeof buf - 1] = 0;
  if (n < 0) return;
  EnterCriticalSection(&g_cs);
  if (g_rtn + n + 1 > g_rtcap) { g_rtcap = (g_rtcap + n + 1) * 2; g_rt = (char *)realloc(g_rt, g_rtcap); if (!g_rt) exit(2); }
  memcpy(g_rt + g_rtn, buf, n + 1); g_rtn += n; g_rtcount++;
  LeaveCriticalSection(&g_cs);
}

static LONG open_common(HKEY h, const char *sub, PHKEY res, const char *op) {
  char base[1024], full[2048];
  if (!res) return ERROR_INVALID_PARAMETER;
  if (!path_of(h, base, sizeof base)) {
    /* an untracked real handle (opened outside the hooks): plain read-only open */
    LONG rc = RegOpenKeyExA(h, sub, 0, KEY_READ, res);
    rtrace(op, "?", sub, rc);
    return rc;
  }
  if (sub && *sub) _snprintf(full, sizeof full - 1, "%s\\%s", base, sub); else strcpy(full, base);
  full[sizeof full - 1] = 0;
  { char c[2048]; canon(full, c, sizeof c); strcpy(full, c); }
  if (in_root(full)) {
    int k = find_key(full);
    if (k < 0) { rtrace(op, full, "", ERROR_FILE_NOT_FOUND); *res = NULL; return ERROR_FILE_NOT_FOUND; }
    *res = (HKEY)(DWORD_PTR)(VH_BASE | (DWORD)k); rtrace(op, full, "", 0); return ERROR_SUCCESS;
  }
  if (IS_VH(h)) { *res = NULL; return ERROR_FILE_NOT_FOUND; }
  {
    LONG rc = RegOpenKeyExA(h, sub, 0, KEY_READ, res);
    if (rc == ERROR_SUCCESS) rh_add(*res, full);
    rtrace(op, full, "(real)", rc);
    return rc;
  }
}

static LONG WINAPI v_RegOpenKeyExA(HKEY k, LPCSTR s, DWORD o, REGSAM sam, PHKEY res) { (void)o; (void)sam; return open_common(k, s, res, "open"); }
static LONG WINAPI v_RegOpenKeyA(HKEY k, LPCSTR s, PHKEY res) { return open_common(k, s, res, "open"); }
static LONG WINAPI v_RegCreateKeyExA(HKEY k, LPCSTR s, DWORD r, LPSTR c, DWORD o, REGSAM sam, const LPSECURITY_ATTRIBUTES sa, PHKEY res, LPDWORD disp)
{ LONG rc; (void)r; (void)c; (void)o; (void)sam; (void)sa; InterlockedIncrement(&g_blocked);
  rc = open_common(k, s, res, "create"); if (disp) *disp = REG_OPENED_EXISTING_KEY; return rc; }
static LONG WINAPI v_RegCreateKeyA(HKEY k, LPCSTR s, PHKEY res) { InterlockedIncrement(&g_blocked); return open_common(k, s, res, "create"); }
static LONG WINAPI v_RegCloseKey(HKEY k) {
  if (IS_VH(k)) return ERROR_SUCCESS;
  if ((DWORD)(DWORD_PTR)k >= 0x80000000u && (DWORD)(DWORD_PTR)k <= 0x80000006u) return ERROR_SUCCESS;
  rh_del(k); return RegCloseKey(k);
}

static VVAL *vfind(int k, const char *name) {
  int i; const char *n = name ? name : "";
  for (i = 0; i < g_keys[k].nvals; i++) if (!_stricmp(g_keys[k].vals[i].name, n)) return &g_keys[k].vals[i];
  return NULL;
}
static LONG give(const VVAL *v, LPDWORD type, LPBYTE data, LPDWORD cb) {
  if (type) *type = v->type;
  if (!cb) return data ? ERROR_INVALID_PARAMETER : ERROR_SUCCESS;
  if (data && *cb < v->size) { *cb = v->size; return ERROR_MORE_DATA; }
  if (data) memcpy(data, v->data, v->size);
  *cb = v->size; return ERROR_SUCCESS;
}

static LONG WINAPI v_RegQueryValueExA(HKEY k, LPCSTR n, LPDWORD r, LPDWORD type, LPBYTE data, LPDWORD cb) {
  (void)r;
  if (IS_VH(k)) {
    VVAL *v = vfind(VH_IDX(k), n); LONG rc = v ? give(v, type, data, cb) : ERROR_FILE_NOT_FOUND;
    rtrace("query", g_keys[VH_IDX(k)].path, n ? n : "", rc); return rc;
  }
  { LONG rc = RegQueryValueExA(k, n, NULL, type, data, cb);
    if (g_trace_reg) { char p[1024] = "?"; path_of(k, p, sizeof p); rtrace("query(real)", p, n ? n : "", rc); }
    return rc; }
}
static LONG WINAPI v_RegQueryValueA(HKEY k, LPCSTR sub, LPSTR data, PLONG cb) {
  HKEY h = NULL; LONG rc; DWORD c, t;
  if (!IS_VH(k) && !(sub && *sub)) return RegQueryValueA(k, sub, data, cb);
  rc = open_common(k, sub, &h, "open");
  if (rc != ERROR_SUCCESS) return rc;
  c = cb ? (DWORD)*cb : 0;
  rc = v_RegQueryValueExA(h, "", NULL, &t, (LPBYTE)data, cb ? &c : NULL);
  if (cb) *cb = (LONG)c;
  v_RegCloseKey(h);
  return rc;
}
static LONG WINAPI v_RegEnumValueA(HKEY k, DWORD i, LPSTR name, LPDWORD cname, LPDWORD r, LPDWORD type, LPBYTE data, LPDWORD cb) {
  VKEY *K; VVAL *v; LONG rc; DWORD nl;
  if (!IS_VH(k)) return RegEnumValueA(k, i, name, cname, r, type, data, cb);
  K = &g_keys[VH_IDX(k)];
  if (i >= (DWORD)K->nvals) return ERROR_NO_MORE_ITEMS;
  v = &K->vals[i]; nl = (DWORD)strlen(v->name);
  if (!name || !cname) return ERROR_INVALID_PARAMETER;
  if (*cname <= nl) { *cname = nl; return ERROR_MORE_DATA; }
  rc = give(v, type, data, cb);
  if (rc != ERROR_SUCCESS) return rc;
  memcpy(name, v->name, nl + 1); *cname = nl;
  rtrace("enumval", K->path, v->name, 0);
  return ERROR_SUCCESS;
}
static LONG WINAPI v_RegEnumKeyExA(HKEY k, DWORD i, LPSTR name, LPDWORD cname, LPDWORD r, LPSTR cls, LPDWORD ccls, PFILETIME ft) {
  VKEY *K; const char *leaf; DWORD nl;
  if (!IS_VH(k)) return RegEnumKeyExA(k, i, name, cname, r, cls, ccls, ft);
  K = &g_keys[VH_IDX(k)];
  if (i >= (DWORD)K->nkids) return ERROR_NO_MORE_ITEMS;
  leaf = g_keys[K->kids[i]].leaf; nl = (DWORD)strlen(leaf);
  if (!name || !cname) return ERROR_INVALID_PARAMETER;
  if (*cname <= nl) { *cname = nl; return ERROR_MORE_DATA; }
  memcpy(name, leaf, nl + 1); *cname = nl;
  if (cls && ccls && *ccls) cls[0] = 0;
  if (ccls) *ccls = 0;
  if (ft) memset(ft, 0, sizeof *ft);
  rtrace("enumkey", K->path, leaf, 0);
  return ERROR_SUCCESS;
}
static LONG WINAPI v_RegEnumKeyA(HKEY k, DWORD i, LPSTR name, DWORD cch) {
  DWORD c = cch;
  if (!IS_VH(k)) return RegEnumKeyA(k, i, name, cch);
  return v_RegEnumKeyExA(k, i, name, &c, NULL, NULL, NULL, NULL);
}
static LONG WINAPI v_RegQueryInfoKeyA(HKEY k, LPSTR cls, LPDWORD ccls, LPDWORD r, LPDWORD nsub, LPDWORD maxsub, LPDWORD maxcls,
                                     LPDWORD nval, LPDWORD maxvn, LPDWORD maxvl, LPDWORD sd, PFILETIME ft) {
  VKEY *K; int i; DWORD ms = 0, mvn = 0, mvl = 0;
  if (!IS_VH(k)) return RegQueryInfoKeyA(k, cls, ccls, r, nsub, maxsub, maxcls, nval, maxvn, maxvl, sd, ft);
  K = &g_keys[VH_IDX(k)];
  for (i = 0; i < K->nkids; i++) { DWORD l = (DWORD)strlen(g_keys[K->kids[i]].leaf); if (l > ms) ms = l; }
  for (i = 0; i < K->nvals; i++) { DWORD l = (DWORD)strlen(K->vals[i].name); if (l > mvn) mvn = l; if (K->vals[i].size > mvl) mvl = K->vals[i].size; }
  if (cls && ccls && *ccls) cls[0] = 0;
  if (ccls) *ccls = 0;
  if (nsub) *nsub = (DWORD)K->nkids;
  if (maxsub) *maxsub = ms;
  if (maxcls) *maxcls = 0;
  if (nval) *nval = (DWORD)K->nvals;
  if (maxvn) *maxvn = mvn;
  if (maxvl) *maxvl = mvl;
  if (sd) *sd = 0;
  if (ft) memset(ft, 0, sizeof *ft);
  rtrace("info", K->path, "", 0);
  return ERROR_SUCCESS;
}

/* refused writes (exact signatures) */
static LONG refuse(void) { InterlockedIncrement(&g_blocked); return ERROR_ACCESS_DENIED; }
static LONG WINAPI g_RegSetValueExA(HKEY k, LPCSTR n, DWORD r, DWORD t, const BYTE *d, DWORD c) { (void)k; (void)n; (void)r; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetValueExW(HKEY k, LPCWSTR n, DWORD r, DWORD t, const BYTE *d, DWORD c) { (void)k; (void)n; (void)r; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetValueA(HKEY k, LPCSTR s, DWORD t, LPCSTR d, DWORD c) { (void)k; (void)s; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetValueW(HKEY k, LPCWSTR s, DWORD t, LPCWSTR d, DWORD c) { (void)k; (void)s; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetKeyValueA(HKEY k, LPCSTR s, LPCSTR n, DWORD t, LPCVOID d, DWORD c) { (void)k; (void)s; (void)n; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetKeyValueW(HKEY k, LPCWSTR s, LPCWSTR n, DWORD t, LPCVOID d, DWORD c) { (void)k; (void)s; (void)n; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegDeleteKeyA(HKEY k, LPCSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteKeyW(HKEY k, LPCWSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteKeyExA(HKEY k, LPCSTR s, REGSAM m, DWORD r) { (void)k; (void)s; (void)m; (void)r; return refuse(); }
static LONG WINAPI g_RegDeleteKeyExW(HKEY k, LPCWSTR s, REGSAM m, DWORD r) { (void)k; (void)s; (void)m; (void)r; return refuse(); }
static LONG WINAPI g_RegDeleteTreeA(HKEY k, LPCSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteTreeW(HKEY k, LPCWSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteValueA(HKEY k, LPCSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteValueW(HKEY k, LPCWSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegFlushKey(HKEY k) { (void)k; return ERROR_SUCCESS; }
static LONG WINAPI g_RegCreateKeyExW(HKEY k, LPCWSTR s, DWORD r, LPWSTR c, DWORD o, REGSAM sam, const LPSECURITY_ATTRIBUTES sa, PHKEY res, LPDWORD disp)
{ (void)r; (void)c; (void)o; (void)sam; (void)sa; InterlockedIncrement(&g_blocked);
  if (IS_VH(k)) return ERROR_ACCESS_DENIED;
  if (disp) *disp = REG_OPENED_EXISTING_KEY; return RegOpenKeyExW(k, s, 0, KEY_READ, res); }
static LONG WINAPI g_RegOpenKeyExW(HKEY k, LPCWSTR s, DWORD o, REGSAM sam, PHKEY res)
{ (void)sam; if (IS_VH(k)) return ERROR_FILE_NOT_FOUND; return RegOpenKeyExW(k, s, o, KEY_READ, res); }

/* GetProcAddress hook: wraps the voice DLL's vfP2Tic (ordinal 9) for --dump-p2tic */
typedef struct { int first, last; unsigned char *a[8]; } P2IN;
typedef struct { void *markers; int unk[4]; unsigned char *phones; unsigned char *a1; short *dur; int first, last, cap; unsigned total; } P2OUT;
typedef int (__stdcall *FP2T)(int, P2IN *, P2OUT *);
static FP2T g_real_p2tic; static int g_dump_p2tic, g_np2tic; static char *g_p2; static size_t g_p2n, g_p2cap;
static int g_track_count = 5;
static void p2cat(const char *s) {
  size_t n = strlen(s);
  if (g_p2n + n + 1 > g_p2cap) { g_p2cap = (g_p2cap + n + 1) * 2; g_p2 = (char *)realloc(g_p2, g_p2cap); if (!g_p2) exit(2); }
  memcpy(g_p2 + g_p2n, s, n + 1); g_p2n += n;
}
static void p2bytes(const unsigned char *b, int n) {
  int i; char t[8]; p2cat("\"");
  for (i = 0; i < n; i++) {
    unsigned c = b[i];
    if (c == '"' || c == '\\') { t[0] = '\\'; t[1] = (char)c; t[2] = 0; }
    else if (c < 0x20 || c >= 0x7f) sprintf(t, "\\u%04x", c);
    else { t[0] = (char)c; t[1] = 0; }
    p2cat(t);
  }
  p2cat("\"");
}
static int __stdcall w_p2tic(int h, P2IN *in, P2OUT *out) {
  int rc, n, t, i; char num[64];
  n = (in->last & 0xffff) - (in->first & 0xffff) + 1;
  if (g_dump_p2tic && n > 0 && n <= 0x500 && g_np2tic < 200) {
    p2cat(g_np2tic ? ",{" : "{");
    sprintf(num, "\"first\":%d,\"last\":%d", in->first & 0xffff, in->last & 0xffff); p2cat(num);
    for (t = 0; t < g_track_count; t++) {
      unsigned char *p = in->a[t];
      sprintf(num, ",\"a%d\":", t + 1); p2cat(num);
      if (p && !IsBadReadPtr(p, n)) p2bytes(p, n); else p2cat("null");
    }
  }
  rc = g_real_p2tic(h, in, out);
  if (g_dump_p2tic && n > 0 && n <= 0x500 && g_np2tic < 200) {
    sprintf(num, ",\"rc\":%d", rc); p2cat(num);
    if (rc == 0 && out->phones && out->dur && out->last >= out->first && out->last - out->first < 0x500) {
      p2cat(",\"phones\":"); p2bytes(out->phones, out->last - out->first + 1);
      p2cat(",\"dur\":[");
      for (i = out->first; i <= out->last; i++) { sprintf(num, "%s%d", i > out->first ? "," : "", out->dur[i]); p2cat(num); }
      sprintf(num, "],\"total_tics\":%u", out->total); p2cat(num);
    }
    p2cat("}");
    g_np2tic++;
  }
  return rc;
}
static FARPROC WINAPI v_GetProcAddress(HMODULE m, LPCSTR name) {
  FARPROC f = GetProcAddress(m, name);
  if (f && g_dump_p2tic && (DWORD_PTR)name == 9 && GetProcAddress(m, "vfP2Tic") == f) {
    g_real_p2tic = (FP2T)f; return (FARPROC)w_p2tic;
  }
  return f;
}

static const struct { const char *dll, *name; void *fn; } g_hooks[] = {
  {"advapi32", "RegOpenKeyExA", (void *)v_RegOpenKeyExA}, {"advapi32", "RegOpenKeyA", (void *)v_RegOpenKeyA},
  {"advapi32", "RegCreateKeyExA", (void *)v_RegCreateKeyExA}, {"advapi32", "RegCreateKeyA", (void *)v_RegCreateKeyA},
  {"advapi32", "RegCloseKey", (void *)v_RegCloseKey}, {"advapi32", "RegQueryValueExA", (void *)v_RegQueryValueExA},
  {"advapi32", "RegQueryValueA", (void *)v_RegQueryValueA}, {"advapi32", "RegEnumValueA", (void *)v_RegEnumValueA},
  {"advapi32", "RegEnumKeyExA", (void *)v_RegEnumKeyExA}, {"advapi32", "RegEnumKeyA", (void *)v_RegEnumKeyA},
  {"advapi32", "RegQueryInfoKeyA", (void *)v_RegQueryInfoKeyA},
  {"advapi32", "RegSetValueExA", (void *)g_RegSetValueExA}, {"advapi32", "RegSetValueExW", (void *)g_RegSetValueExW},
  {"advapi32", "RegSetValueA", (void *)g_RegSetValueA}, {"advapi32", "RegSetValueW", (void *)g_RegSetValueW},
  {"advapi32", "RegSetKeyValueA", (void *)g_RegSetKeyValueA}, {"advapi32", "RegSetKeyValueW", (void *)g_RegSetKeyValueW},
  {"advapi32", "RegDeleteKeyA", (void *)g_RegDeleteKeyA}, {"advapi32", "RegDeleteKeyW", (void *)g_RegDeleteKeyW},
  {"advapi32", "RegDeleteKeyExA", (void *)g_RegDeleteKeyExA}, {"advapi32", "RegDeleteKeyExW", (void *)g_RegDeleteKeyExW},
  {"advapi32", "RegDeleteTreeA", (void *)g_RegDeleteTreeA}, {"advapi32", "RegDeleteTreeW", (void *)g_RegDeleteTreeW},
  {"advapi32", "RegDeleteValueA", (void *)g_RegDeleteValueA}, {"advapi32", "RegDeleteValueW", (void *)g_RegDeleteValueW},
  {"advapi32", "RegFlushKey", (void *)g_RegFlushKey},
  {"advapi32", "RegCreateKeyExW", (void *)g_RegCreateKeyExW}, {"advapi32", "RegOpenKeyExW", (void *)g_RegOpenKeyExW},
  {"kernel32", "GetProcAddress", (void *)v_GetProcAddress},
};

static int is_system_module(HMODULE m) {
  wchar_t p[WPATH], sys[MAX_PATH], wow[MAX_PATH]; size_t ls, lw;
  if (!GetModuleFileNameW(m, p, WPATH)) return 1;
  sys[0] = wow[0] = 0;
  GetSystemDirectoryW(sys, MAX_PATH); GetSystemWow64DirectoryW(wow, MAX_PATH);
  ls = wcslen(sys); lw = wcslen(wow);
  return (ls && _wcsnicmp(p, sys, ls) == 0) || (lw && _wcsnicmp(p, wow, lw) == 0);
}

static void guard_module(HMODULE m) {
  BYTE *b = (BYTE *)m; IMAGE_NT_HEADERS *nt; IMAGE_IMPORT_DESCRIPTOR *d; DWORD rva;
  if (!m || m == GetModuleHandleW(NULL) || is_system_module(m)) return;
  nt = (IMAGE_NT_HEADERS *)(b + ((IMAGE_DOS_HEADER *)b)->e_lfanew);
  rva = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT].VirtualAddress;
  if (!rva) return;
  for (d = (IMAGE_IMPORT_DESCRIPTOR *)(b + rva); d->Name; d++) {
    IMAGE_THUNK_DATA *names, *iat; const char *dll = (const char *)(b + d->Name); const char *fam;
    if (!_stricmp(dll, "advapi32.dll") || !_stricmp(dll, "api-ms-win-core-registry-l1-1-0.dll")) fam = "advapi32";
    else if (!_stricmp(dll, "kernel32.dll")) fam = "kernel32";
    else continue;
    names = (IMAGE_THUNK_DATA *)(b + (d->OriginalFirstThunk ? d->OriginalFirstThunk : d->FirstThunk));
    iat = (IMAGE_THUNK_DATA *)(b + d->FirstThunk);
    for (; names->u1.AddressOfData; names++, iat++) {
      int i; const char *fn;
      if (IMAGE_SNAP_BY_ORDINAL(names->u1.Ordinal)) continue;
      fn = (const char *)((IMAGE_IMPORT_BY_NAME *)(b + names->u1.AddressOfData))->Name;
      for (i = 0; i < (int)(sizeof g_hooks / sizeof g_hooks[0]); i++)
        if (!strcmp(fam, g_hooks[i].dll) && !strcmp(fn, g_hooks[i].name)) {
          DWORD old; VirtualProtect(&iat->u1.Function, 4, PAGE_READWRITE, &old);
          iat->u1.Function = (DWORD)(DWORD_PTR)g_hooks[i].fn;
          VirtualProtect(&iat->u1.Function, 4, old, &old);
        }
    }
  }
}

typedef struct { USHORT Length, MaximumLength; PWSTR Buffer; } UNISTR;
typedef struct { ULONG Flags; const UNISTR *FullDllName, *BaseDllName; PVOID DllBase; ULONG SizeOfImage; } LDR_DATA;
typedef VOID (CALLBACK *LDR_CB)(ULONG reason, const LDR_DATA *data, PVOID ctx);
typedef LONG (NTAPI *LDRREG)(ULONG, LDR_CB, PVOID, PVOID *);
static char *g_loaded; static size_t g_loadedn, g_loadedcap; static int g_nloaded;
static VOID CALLBACK on_dll(ULONG reason, const LDR_DATA *data, PVOID ctx) {
  (void)ctx;
  if (reason == 1 && data) {
    guard_module((HMODULE)data->DllBase);
    if (data->FullDllName && data->FullDllName->Buffer && g_nloaded < 200) {
      char tmp[WPATH * 2]; int n = WideCharToMultiByte(CP_UTF8, 0, data->FullDllName->Buffer, data->FullDllName->Length / 2, tmp, sizeof tmp - 1, NULL, NULL);
      if (n > 0) {
        tmp[n] = 0;
        if (g_loadedn + n + 4 > g_loadedcap) { g_loadedcap = (g_loadedcap + n + 4) * 2; g_loaded = (char *)realloc(g_loaded, g_loadedcap); if (!g_loaded) exit(2); }
        memcpy(g_loaded + g_loadedn, tmp, n + 1); g_loadedn += n + 1; g_nloaded++;
      }
    }
  }
}
static void install_guard(void) {
  PVOID cookie; LDRREG reg = (LDRREG)GetProcAddress(GetModuleHandleA("ntdll.dll"), "LdrRegisterDllNotification");
  if (reg) reg(0, on_dll, NULL, &cookie);
}

/* ------------------------------------------------------------------------------------------------ */
/* ttsmgr32 API                                                                                     */
/* ------------------------------------------------------------------------------------------------ */
typedef int (__stdcall *T_Init)(int *, int, void *);
typedef int (__stdcall *T_Uninit)(int);
typedef int (__stdcall *T_SetFreq)(int, int);
typedef int (__stdcall *T_SelEng)(int, int, int);
typedef int (__stdcall *T_SelVoice)(int, int);
typedef int (__stdcall *T_SetMode)(int, int, int, int, int, int, int, int);
typedef int (__stdcall *T_GetMode)(int, int *, int *, int *, int *, int *, int *);
typedef int (__stdcall *T_GenBuf)(int, const char *, int, int, int, int, void *, int *, int *);
typedef int (__stdcall *T_GenNext)(int, int, void *, int, int *, int *);
typedef int (__stdcall *T_EngInfo)(int, int, void *);
typedef int (__stdcall *T_VoiceInfoEx)(int, void *);

typedef struct {
  const char *cmd; const wchar_t *reg, *mgr, *text_file, *out, *pcm, *dlldir;
  int engine, voice, volume, speaker, speed, pitch, silence, dump_p2tic, max_seconds, codepage;
} OPTS;

static const char *g_stage = "start";

static int write_wav(const wchar_t *fn, const short *s, int n) {
  FILE *f = _wfopen(fn, L"wb"); int d = n * 2, r = SR * 2, x, rate = SR; short fmt[2] = {1, 1}, ba[2] = {2, 16};
  if (!f) return 0;
  fwrite("RIFF", 1, 4, f); x = 36 + d; fwrite(&x, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
  x = 16; fwrite(&x, 4, 1, f); fwrite(fmt, 2, 2, f);
  fwrite(&rate, 4, 1, f); fwrite(&r, 4, 1, f); fwrite(ba, 2, 2, f);
  fwrite("data", 1, 4, f); fwrite(&d, 4, 1, f); if (n) fwrite(s, 2, n, f); fclose(f);
  return 1;
}

static char *read_text(const wchar_t *fn, UINT cp, char *err) {
  FILE *f = _wfopen(fn, L"rb"); long n; char *u8, *a;
  if (!f) { strcpy(err, "cannot open the text file"); return NULL; }
  fseek(f, 0, SEEK_END); n = ftell(f); fseek(f, 0, SEEK_SET);
  u8 = (char *)malloc(n + 1); if (!u8) exit(2);
  n = (long)fread(u8, 1, n, f); u8[n] = 0; fclose(f);
  if (n >= 3 && (BYTE)u8[0] == 0xEF && (BYTE)u8[1] == 0xBB && (BYTE)u8[2] == 0xBF) memmove(u8, u8 + 3, n - 2);
  a = to_ansi(u8, cp); free(u8);
  return a;
}

static int run(OPTS *o) {
  static char err[2048]; HMODULE mgr; int ch = 0, rc, i;
  static BYTE sysinfo[8192];
  T_Init Init; T_Uninit Uninit; T_SetFreq SetFreq; T_SelEng SelEng; T_SelVoice SelVoice; T_SetMode SetMode;
  T_GetMode GetMode; T_GenBuf GenBuf; T_GenNext GenNext; T_EngInfo EngInfo; T_VoiceInfoEx VoiceInfoEx;
  err[0] = 0;
  g_stage = "registry file";
  if (!load_reg(o->reg, err)) { jp(",\"ok\":false,\"error\":"); jstr(err); return 2; }
  jp(",\"reg_keys\":%d,\"reg_roots\":%d", g_nkeys, g_nroots);
  if (o->dlldir) SetDllDirectoryW(o->dlldir);
  g_stage = "LoadLibrary(ttsmgr32)";
  mgr = LoadLibraryExW(o->mgr, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
  if (!mgr) { jp(",\"ok\":false,\"error\":\"cannot load the TTS manager (error %lu)\"", GetLastError()); return 2; }
  guard_module(mgr);
#define G(t, n, x) n = (t)GetProcAddress(mgr, x)
  G(T_Init, Init, "TtsInitialize"); G(T_Uninit, Uninit, "TtsUninitialize"); G(T_SetFreq, SetFreq, "TtsSetFreq");
  G(T_SelEng, SelEng, "TtsSelectEngine"); G(T_SelVoice, SelVoice, "TtsSelectVoice");
  G(T_SetMode, SetMode, "TtsSetSpeechMode"); G(T_GetMode, GetMode, "TtsGetSpeechMode");
  G(T_GenBuf, GenBuf, "TtsGenPcmBuf"); G(T_GenNext, GenNext, "TtsGenNextPcmBuf");
#undef G
  EngInfo = (T_EngInfo)GetProcAddress(mgr, "TtsGetEngineInfo");
  VoiceInfoEx = (T_VoiceInfoEx)GetProcAddress(mgr, "TtsGetVoiceInfoEx");
  (void)EngInfo; (void)VoiceInfoEx;
  if (!Init || !Uninit || !SetFreq || !SelEng || !SelVoice || !SetMode || !GetMode || !GenBuf || !GenNext) {
    jp(",\"ok\":false,\"error\":\"ttsmgr32.dll lacks the expected Tts* exports\""); return 2;
  }
  g_stage = "TtsInitialize";
  rc = Init(&ch, 0, sysinfo);
  jp(",\"init_rc\":%d,\"channel\":%d", rc, ch);
  if (rc != 0) { jp(",\"ok\":false,\"error\":\"TtsInitialize failed (%d): no language core found through the registry file\"", rc); return 2; }
  if (!strcmp(o->cmd, "list")) {
    /* engines: TtsSelectEngine probing; voices: TtsSelectVoice probing (cheap and robust) */
    int e, v, mv[6];
    jp(",\"engines\":[");
    for (e = 1; e <= 16; e++) {
      g_stage = "TtsSelectEngine";
      if (SelEng(ch, e, 1) != 0) break;
      jp("%s{\"index\":%d,\"voices\":[", e > 1 ? "," : "", e);
      for (v = 1; v <= 16; v++) { g_stage = "TtsSelectVoice"; if (SelVoice(ch, v) != 0) break; jp("%s%d", v > 1 ? "," : "", v); }
      jp("]}");
    }
    jp("]");
    memset(mv, 0, sizeof mv);
    Uninit(ch);
    jp(",\"ok\":true");
    return 0;
  }
  g_stage = "TtsSetFreq"; rc = SetFreq(ch, 11); jp(",\"setfreq_rc\":%d", rc);
  g_stage = "TtsSelectEngine"; rc = SelEng(ch, o->engine, 1); jp(",\"select_engine_rc\":%d", rc);
  if (rc != 0) { Uninit(ch); jp(",\"ok\":false,\"error\":\"TtsSelectEngine(%d) failed (%d)\"", o->engine, rc); return 2; }
  g_stage = "TtsSelectVoice"; rc = SelVoice(ch, o->voice); jp(",\"select_voice_rc\":%d", rc);
  if (rc != 0) { Uninit(ch); jp(",\"ok\":false,\"error\":\"TtsSelectVoice(%d) failed (%d): the voice DLL did not load\"", o->voice, rc); return 2; }
  g_stage = "TtsSetFreq"; SetFreq(ch, 11); SetFreq(ch, 11);
  g_stage = "TtsSetSpeechMode";
  rc = SetMode(ch, 1, o->volume, o->speaker, o->speed, o->pitch, o->silence, -1);
  jp(",\"set_mode_rc\":%d", rc);
  {
    int m[6] = {0, 0, 0, 0, 0, 0};
    g_stage = "TtsGetSpeechMode";
    GetMode(ch, &m[0], &m[1], &m[2], &m[3], &m[4], &m[5]);
    jp(",\"mode\":{\"volume\":%d,\"speaker\":%d,\"speed\":%d,\"pitch\":%d,\"silence\":%d,\"m6\":%d}", m[0], m[1], m[2], m[3], m[4], m[5]);
  }
  {
    char *text = read_text(o->text_file, (UINT)o->codepage, err); int len, got = 0, flag[16], total = 0, cap = SR * 4, limit;
    BYTE *buf; short *pcm;
    if (!text) { Uninit(ch); jp(",\"ok\":false,\"error\":"); jstr(err); return 2; }
    len = (int)strlen(text);
    if (!len) { Uninit(ch); jp(",\"ok\":false,\"error\":\"empty text\""); return 2; }
    buf = (BYTE *)calloc(1, 8192); pcm = (short *)malloc(cap * sizeof(short));
    if (!buf || !pcm) exit(2);
    limit = o->max_seconds * SR;
    memset(flag, 0, sizeof flag);
    g_stage = "TtsGenPcmBuf";
    rc = GenBuf(ch, text, len, 0, 1, 1000, buf, &got, flag);
    jp(",\"genbuf_rc\":%d,\"text_bytes\":%d", rc, len);
    if (rc != 0) { Uninit(ch); jp(",\"ok\":false,\"error\":\"TtsGenPcmBuf failed (%d)\"", rc); return 2; }
    for (i = 0; ; i++) {
      int ns = got / 2;
      if (ns > 0) {
        if (total + ns > cap) { while (total + ns > cap) cap *= 2; pcm = (short *)realloc(pcm, cap * sizeof(short)); if (!pcm) exit(2); }
        memcpy(pcm + total, buf, ns * 2); total += ns;
      }
      if (total >= limit) { total = limit; jp(",\"truncated\":true"); break; }
      got = 0; memset(flag, 0, sizeof flag);
      g_stage = "TtsGenNextPcmBuf";
      rc = GenNext(ch, 4000, buf, 0, &got, flag);
      if (rc == -100) { if (got > 0) continue; break; }
      if (rc != 0) { jp(",\"gennext_rc\":%d", rc); break; }
      if (i > 2000000) break;
    }
    jp(",\"gen_rc\":%d,\"blocks\":%d,\"samples\":%d,\"rate\":%d", rc, i + 1, total, SR);
    g_stage = "TtsUninitialize";
    Uninit(ch);
    g_stage = "output";
    if (o->out && !write_wav(o->out, pcm, total)) jp(",\"wav_error\":true");
    if (o->pcm) { FILE *f = _wfopen(o->pcm, L"wb"); if (f) { if (total) fwrite(pcm, 2, total, f); fclose(f); } else jp(",\"pcm_error\":true"); }
    {
      unsigned h32 = 2166136261u; const unsigned char *b = (const unsigned char *)pcm;
      for (i = 0; i < total * 2; i++) { h32 ^= b[i]; h32 *= 16777619u; }
      jp(",\"pcm_fnv1a\":\"%08x\"", h32);
    }
    if (rc != -100 && rc != 0) { jp(",\"ok\":false,\"error\":\"TtsGenNextPcmBuf failed (%d)\"", rc); return 2; }
    if (!total) { jp(",\"ok\":false,\"error\":\"the engine produced no audio\""); return 2; }
  }
  return 0;
}

static wchar_t *wdup(const wchar_t *s) { size_t n = wcslen(s) + 1; wchar_t *d = (wchar_t *)malloc(n * 2); if (!d) exit(2); memcpy(d, s, n * 2); return d; }

int wmain(int argc, wchar_t **wargv) {
  OPTS o; int i, rc = 1;
  setvbuf(stdout, NULL, _IOFBF, 1 << 16);
  SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
  InitializeCriticalSection(&g_cs);
  memset(&o, 0, sizeof o);
  o.engine = 1; o.voice = 1; o.volume = 9; o.speaker = 1; o.speed = 5; o.pitch = 5; o.silence = -1; o.max_seconds = 600; o.codepage = 1252;
  if (argc < 2 || (wcscmp(wargv[1], L"render") && wcscmp(wargv[1], L"list"))) goto usage;
  o.cmd = wcscmp(wargv[1], L"render") ? "list" : "render";
  for (i = 2; i < argc; i++) {
    const wchar_t *a = wargv[i], *v = i + 1 < argc ? wargv[i + 1] : NULL;
#define NEEDV if (!v) goto usage; i++
    if (!wcscmp(a, L"--reg")) { NEEDV; o.reg = wdup(v); }
    else if (!wcscmp(a, L"--mgr")) { NEEDV; o.mgr = wdup(v); }
    else if (!wcscmp(a, L"--text-file")) { NEEDV; o.text_file = wdup(v); }
    else if (!wcscmp(a, L"--out")) { NEEDV; o.out = wdup(v); }
    else if (!wcscmp(a, L"--pcm")) { NEEDV; o.pcm = wdup(v); }
    else if (!wcscmp(a, L"--dll-dir")) { NEEDV; o.dlldir = wdup(v); }
    else if (!wcscmp(a, L"--engine")) { NEEDV; o.engine = _wtoi(v); }
    else if (!wcscmp(a, L"--voice")) { NEEDV; o.voice = _wtoi(v); }
    else if (!wcscmp(a, L"--volume")) { NEEDV; o.volume = _wtoi(v); }
    else if (!wcscmp(a, L"--speaker")) { NEEDV; o.speaker = _wtoi(v); }
    else if (!wcscmp(a, L"--speed")) { NEEDV; o.speed = _wtoi(v); }
    else if (!wcscmp(a, L"--pitch")) { NEEDV; o.pitch = _wtoi(v); }
    else if (!wcscmp(a, L"--silence")) { NEEDV; o.silence = _wtoi(v); }
    else if (!wcscmp(a, L"--max-seconds")) { NEEDV; o.max_seconds = _wtoi(v); }
    else if (!wcscmp(a, L"--codepage")) { NEEDV; o.codepage = _wtoi(v); }
    else if (!wcscmp(a, L"--tracks")) { NEEDV; g_track_count = _wtoi(v); if (g_track_count < 5) g_track_count = 5; if (g_track_count > 7) g_track_count = 7; }
    else if (!wcscmp(a, L"--dump-p2tic")) o.dump_p2tic = 1;
    else if (!wcscmp(a, L"--trace-reg")) g_trace_reg = 1;
    else goto usage;
#undef NEEDV
  }
  if (!o.reg || !o.mgr || (!strcmp(o.cmd, "render") && !o.text_file)) goto usage;
  if (o.max_seconds <= 0 || o.max_seconds > 3600) o.max_seconds = 3600;
  g_dump_p2tic = o.dump_p2tic;
  install_guard();
  jp("{\"cmd\":\"%s\"", o.cmd);
  __try {
    rc = run(&o);
  } __except (EXCEPTION_EXECUTE_HANDLER) {
    jp(",\"ok\":false,\"crash\":\"0x%08lx\",\"crash_in\":", GetExceptionCode()); jstr(g_stage);
    jp(",\"error\":\"the L&H engine crashed in %s\"", g_stage);
    rc = 3;
  }
  if (rc == 0 && strcmp(o.cmd, "list")) jp(",\"ok\":true");
  jp(",\"regguard_blocked\":%ld", g_blocked);
  if (g_dump_p2tic) { jp(",\"p2tic\":["); if (g_p2) jp("%s", g_p2); jp("]"); }
  if (g_trace_reg) { jp(",\"reg_trace\":["); if (g_rt) jp("%s", g_rt); jp("]"); }
  {
    size_t k = 0; int first = 1; jp(",\"modules\":[");
    while (g_loaded && k < g_loadedn) { jp("%s", first ? "" : ","); jstr(g_loaded + k); first = 0; k += strlen(g_loaded + k) + 1; }
    jp("]");
  }
  jp("}\n");
  fwrite(g_sb, 1, g_sbn, stdout); fflush(stdout);
  /* the L&H modules leave threads and global state behind: end the process without DLL detach */
  TerminateProcess(GetCurrentProcess(), (UINT)rc);
  return rc;
usage:
  fprintf(stderr,
    "lhtext - L&H TTS3000 text to speech without SAPI or registry (virtual registry file)\n"
    "  lhtext render --reg REG.txt --mgr DIR\\ttsmgr32.dll --text-file T.txt (--out F.wav | --pcm F)\n"
    "         [--engine N] [--voice N] [--volume V] [--speaker S] [--speed A] [--pitch B] [--silence S]\n"
    "         [--codepage CP] [--dll-dir D] [--dump-p2tic] [--tracks 5|7] [--trace-reg] [--max-seconds N]\n"
    "  lhtext list   --reg REG.txt --mgr DIR\\ttsmgr32.dll\n");
  return 1;
}
