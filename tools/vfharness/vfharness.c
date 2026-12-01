/* vfharness.c - drive an L&H TTS3000 voice-font DLL (<Lang>vm160.dll / <Lang>vf160.dll) directly through
   its vf* API, without the TTS manager, the language core, SAPI or the registry.  32-bit only.

   This is the ground-truth renderer for VoiceForge's L&H toolkit (voiceforge/lh, voiceforge/engines/
   lhharness.py): a rebuilt or edited voice DLL is checked by rendering the same phone input with the
   original and the new DLL and comparing the PCM.  Format/API spec: docs/formats/lh-truvoice.md.

   Usage
     vfharness info   <voice.dll> [--reserve-base]
     vfharness render <voice.dll> --phones STR [options]
     vfharness batch  <jobfile | ->         one job per line, arguments separated by TAB characters,
                                            first argument "info" or "render" (as above)
   Render options
     --phones S       phone/prosody symbols copied into the a2 track (index 1..n), exactly what ENGCT160
                      passes; \xHH escapes, \\ for a backslash.  e.g.  #'mama#
     --a1 S --a3 S --a4 S --a5 S
                      explicit per-phone annotation tracks (same escapes; shorter tracks are padded with
                      the fill byte).  a1 = number of markers before the phone (default 0), a4 =
                      intonation labels (e.g. 'A' = accent), a3/a5 rule annotations; '~' (0x7e) = unset
     --fill H,H,H     fill bytes (hex) for a3,a4,a5 (default 7e,7e,7e)
     --spk N          vfSetSpkr speaker preset 1..9 (default 1)
     --tune A,B       vfTuneSpkr speed A, pitch B, 1..9 (default 5,5)
     --vol V          vfSetVol 0..9 (default: voice default 8)
     --sil S          vfSetSil 0..9 trailing silence S*200 tics (default: voice default 2)
     --effect E       voice effect 0..7 via vfGetCaps(98)
     --loud 0|1       "loud" post gain via vfGetCaps(97)
     --range S,E      vfSetSynthRange(start, end) in samples
     --out F.wav      write an 11025 Hz 16-bit mono WAV
     --pcm F          write raw int16 little-endian samples
     --max-samples N  stop after N samples (default 60 s)
     --dump           add the instance dump: selected segment ids / frames per phone, frame-timing
                      groups, pitch targets (offsets of the debug build; opt builds: see README)
     --reserve-base   reserve the DLL's preferred image base before loading it, which forces the loader
                      to relocate the image (tests the base relocations of a rebuilt DLL)
     --keep           keep the voice loaded after the job (batch mode), so that a later job loads
                      another DLL with the same preferred base next to it (forces a relocation).
                      A job always maps its own DLL fresh (the DLLs keep global state, e.g. noise)

   Output: one JSON object per job on stdout (JSON lines, pure ASCII; other characters as \uXXXX).

   Text encoding: command-line arguments are read as UTF-16 (wmain).  Paths are converted to UTF-8
   internally and opened with the wide APIs, so any path Windows can open works; the phone / track
   arguments of a command line are converted to the ANSI code page (they are bytes of the voice alphabet).
   A batch file / stdin is read as UTF-8: a path that is not valid UTF-8 is read in the ANSI code page
   instead, and phone / track strings are used byte for byte.

   Input limits: at most MAX_INPUT_PHONES (512) phones (and track entries) per job.  The voices keep
   0x500-entry phone arrays, and vfP2Tic's normalised string can be twice as long as the input (Ged: 600
   bytes "ab ab ..." -> 1198 entries; Eng "a#a#..." x1.5); about 1274 plain phones overrun the arrays
   (access violation in 14 of the 18 voices).  Kok also keeps ~320 word / pause groups: 650 bytes of
   "a a a ..." corrupt its heap (0xc0000374, which no handler can catch).  512 leaves room for both.
   Longer input is rejected with an error, never truncated.

   Crashes: a hardware exception inside the voice (e.g. an access violation on a byte outside the voice's
   phone alphabet) is caught and reported as
     {"job":N,...,"ok":false,"crash":"0xc0000005","crash_in":"vfP2Tic","crash_module":"Engvm160.dll",
      "crash_rva":"0x...","crash_access":"write 0x...","error":"the voice DLL crashed ..."}
   The process state is not trusted after that, so the remaining jobs of a batch are not run (each is
   reported with "skipped":true) and the exit code is 3.  Heap corruption (0xc0000374) ends the process
   without a row; the caller sees the exit code.

   Safety: the harness never calls DllRegisterServer.  Every DLL loaded into the process outside the
   Windows system folders gets its ADVAPI32 registry-write imports patched to stubs that refuse
   (RegSetValue*, RegSetKeyValue*, RegDelete* -> ERROR_ACCESS_DENIED; RegCreateKey* -> read-only open),
   A and W variants, every stub with the exact signature of the API it replaces; write-access
   RegOpenKeyEx is demoted to KEY_READ.  Refused calls are counted in "regguard_blocked".

   Exports are fetched by ORDINAL, exactly like ttsmgr32.dll does (sub_62051440):
     1 vfClose 2 vfGenPcm 3 vfGetCaps 4 vfGetSil 5 vfGetSpkr 6 vfGetVersion 7 vfGetVol 8 vfOpen 9 vfP2Tic
     10 vfSetSegDb 11 vfSetSil 12 vfSetSpkr 13 vfSetSynthRange 14 vfSetVol 15 vfTuneSpkr 99 TtsEgGetCodeInfo */
#include <windows.h>
#include <ctype.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAXPH 0x500             /* phone-array capacity of the voice instance */
#define MAX_INPUT_PHONES 512    /* longest accepted input (see "Input limits" above) */
#define WPATH 2048              /* wide path buffers (characters) */
#define ERRSZ 8192
#define SR 11025

/* vfP2Tic input: the index range and per-phone tracks a1..a7 (a2 = the phones).  The European voices read
   a1..a5; the Japanese voices also read a6 (+0x1c) and a7 (+0x20).  One spare pointer to a blank track
   follows, so that no voice can pick up a stray stack value. */
#define NTRK 7
/* default fill byte per track: a1 0 (no markers), a3..a5 '~' (unset); a6/a7 see TRK67_FILL */
#ifndef TRK67_FILL
#define TRK67_FILL 0x00
#endif
#define DEFAULT_FILL(i) ((i) == 0 || (i) == 1 ? 0 : (i) <= 4 ? 0x7e : TRK67_FILL)
typedef struct { int first, last; unsigned char *a[NTRK + 1]; } P2IN;
typedef struct {
  void *markers;            /* +0x00 IN: linked list of embedded commands (NULL = none) */
  int unk[4];               /* +0x04..+0x10 untouched by the voice */
  unsigned char *phones;    /* +0x14 -> inst+0x505 (normalised a2, element [first]) */
  unsigned char *a1;        /* +0x18 -> inst+0x5 */
  short *dur;               /* +0x1c -> inst+0x190c (durations in tics, index i at [i]) */
  int first, last;          /* +0x20, +0x24 */
  int cap;                  /* +0x28 = 0x500 */
  unsigned total;           /* +0x2c total tics incl. trailing silence */
  int pad[32];
} P2OUT;

typedef int (__stdcall *F0)(void);
typedef int (__stdcall *F1)(int);
typedef int (__stdcall *F2)(int, int);
typedef int (__stdcall *F3)(int, int, int);
typedef int (__stdcall *FP2T)(int, P2IN *, P2OUT *);
typedef int (__stdcall *FGEN)(int, short *, int, int *);
typedef int (__stdcall *FCAPS)(int, void *);
typedef int (__stdcall *FGSPK)(int, int *, int *, int *);
typedef int (__stdcall *FGI)(int, int *);
typedef int (__stdcall *FVER)(int *, int *, int *, char *, int);
typedef void (__stdcall *FCODE)(char *);

/* ------------------------------------------------------------------------------------------------ */
/* registry write guard (IAT patching of every non-system module)                                   */
/* ------------------------------------------------------------------------------------------------ */
static LONG g_blocked = 0;

static LONG refuse(void) { InterlockedIncrement(&g_blocked); return ERROR_ACCESS_DENIED; }
static LONG WINAPI g_RegSetValueExA(HKEY k, LPCSTR n, DWORD r, DWORD t, const BYTE *d, DWORD c)
{ (void)k; (void)n; (void)r; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetValueExW(HKEY k, LPCWSTR n, DWORD r, DWORD t, const BYTE *d, DWORD c)
{ (void)k; (void)n; (void)r; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetValueA(HKEY k, LPCSTR s, DWORD t, LPCSTR d, DWORD c)
{ (void)k; (void)s; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetValueW(HKEY k, LPCWSTR s, DWORD t, LPCWSTR d, DWORD c)
{ (void)k; (void)s; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetKeyValueA(HKEY k, LPCSTR s, LPCSTR n, DWORD t, LPCVOID d, DWORD c)
{ (void)k; (void)s; (void)n; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegSetKeyValueW(HKEY k, LPCWSTR s, LPCWSTR n, DWORD t, LPCVOID d, DWORD c)
{ (void)k; (void)s; (void)n; (void)t; (void)d; (void)c; return refuse(); }
static LONG WINAPI g_RegDeleteKeyA(HKEY k, LPCSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteKeyW(HKEY k, LPCWSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteKeyExA(HKEY k, LPCSTR s, REGSAM m, DWORD r) { (void)k; (void)s; (void)m; (void)r; return refuse(); }
static LONG WINAPI g_RegDeleteKeyExW(HKEY k, LPCWSTR s, REGSAM m, DWORD r) { (void)k; (void)s; (void)m; (void)r; return refuse(); }
static LONG WINAPI g_RegDeleteTreeA(HKEY k, LPCSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteTreeW(HKEY k, LPCWSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteValueA(HKEY k, LPCSTR s) { (void)k; (void)s; return refuse(); }
static LONG WINAPI g_RegDeleteValueW(HKEY k, LPCWSTR s) { (void)k; (void)s; return refuse(); }
/* RegCreateKey* -> read-only open of an existing key (the refused creation is counted) */
static LONG WINAPI g_RegCreateKeyExA(HKEY k, LPCSTR s, DWORD r, LPSTR c, DWORD o, REGSAM sam, const LPSECURITY_ATTRIBUTES sa,
                                     PHKEY res, LPDWORD disp)
{ (void)r; (void)c; (void)o; (void)sam; (void)sa; InterlockedIncrement(&g_blocked);
  if (disp) *disp = REG_OPENED_EXISTING_KEY; return RegOpenKeyExA(k, s, 0, KEY_READ, res); }
static LONG WINAPI g_RegCreateKeyExW(HKEY k, LPCWSTR s, DWORD r, LPWSTR c, DWORD o, REGSAM sam, const LPSECURITY_ATTRIBUTES sa,
                                     PHKEY res, LPDWORD disp)
{ (void)r; (void)c; (void)o; (void)sam; (void)sa; InterlockedIncrement(&g_blocked);
  if (disp) *disp = REG_OPENED_EXISTING_KEY; return RegOpenKeyExW(k, s, 0, KEY_READ, res); }
static LONG WINAPI g_RegCreateKeyA(HKEY k, LPCSTR s, PHKEY res)
{ InterlockedIncrement(&g_blocked); return RegOpenKeyExA(k, s, 0, KEY_READ, res); }
static LONG WINAPI g_RegCreateKeyW(HKEY k, LPCWSTR s, PHKEY res)
{ InterlockedIncrement(&g_blocked); return RegOpenKeyExW(k, s, 0, KEY_READ, res); }
/* write-access opens are demoted to KEY_READ */
static LONG WINAPI g_RegOpenKeyExA(HKEY k, LPCSTR s, DWORD o, REGSAM sam, PHKEY res)
{ (void)sam; return RegOpenKeyExA(k, s, o, KEY_READ, res); }
static LONG WINAPI g_RegOpenKeyExW(HKEY k, LPCWSTR s, DWORD o, REGSAM sam, PHKEY res)
{ (void)sam; return RegOpenKeyExW(k, s, o, KEY_READ, res); }

/* Every stub has the exact stdcall signature of the API it replaces (a mismatch would unbalance the
   caller's stack).  The 18 voice DLLs import RegCloseKey, RegCreateKeyExA, RegDeleteKeyA,
   RegDeleteValueA, RegOpenKeyExA, RegQueryInfoKeyA and RegSetValueExA; the rest is defence in depth. */
static const struct { const char *name; void *fn; } g_hooks[] = {
  {"RegSetValueExA", (void *)g_RegSetValueExA}, {"RegSetValueExW", (void *)g_RegSetValueExW},
  {"RegSetValueA", (void *)g_RegSetValueA}, {"RegSetValueW", (void *)g_RegSetValueW},
  {"RegSetKeyValueA", (void *)g_RegSetKeyValueA}, {"RegSetKeyValueW", (void *)g_RegSetKeyValueW},
  {"RegDeleteKeyA", (void *)g_RegDeleteKeyA}, {"RegDeleteKeyW", (void *)g_RegDeleteKeyW},
  {"RegDeleteKeyExA", (void *)g_RegDeleteKeyExA}, {"RegDeleteKeyExW", (void *)g_RegDeleteKeyExW},
  {"RegDeleteTreeA", (void *)g_RegDeleteTreeA}, {"RegDeleteTreeW", (void *)g_RegDeleteTreeW},
  {"RegDeleteValueA", (void *)g_RegDeleteValueA}, {"RegDeleteValueW", (void *)g_RegDeleteValueW},
  {"RegCreateKeyExA", (void *)g_RegCreateKeyExA}, {"RegCreateKeyExW", (void *)g_RegCreateKeyExW},
  {"RegCreateKeyA", (void *)g_RegCreateKeyA}, {"RegCreateKeyW", (void *)g_RegCreateKeyW},
  {"RegOpenKeyExA", (void *)g_RegOpenKeyExA}, {"RegOpenKeyExW", (void *)g_RegOpenKeyExW},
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
  if (!m || is_system_module(m)) return;
  nt = (IMAGE_NT_HEADERS *)(b + ((IMAGE_DOS_HEADER *)b)->e_lfanew);
  rva = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT].VirtualAddress;
  if (!rva) return;
  for (d = (IMAGE_IMPORT_DESCRIPTOR *)(b + rva); d->Name; d++) {
    IMAGE_THUNK_DATA *names, *iat; const char *dll = (const char *)(b + d->Name);
    if (_stricmp(dll, "advapi32.dll") && _stricmp(dll, "api-ms-win-core-registry-l1-1-0.dll")) continue;
    names = (IMAGE_THUNK_DATA *)(b + (d->OriginalFirstThunk ? d->OriginalFirstThunk : d->FirstThunk));
    iat = (IMAGE_THUNK_DATA *)(b + d->FirstThunk);
    for (; names->u1.AddressOfData; names++, iat++) {
      int i; const char *fn;
      if (IMAGE_SNAP_BY_ORDINAL(names->u1.Ordinal)) continue;
      fn = (const char *)((IMAGE_IMPORT_BY_NAME *)(b + names->u1.AddressOfData))->Name;
      for (i = 0; i < (int)(sizeof g_hooks / sizeof g_hooks[0]); i++)
        if (!strcmp(fn, g_hooks[i].name)) {
          DWORD old; VirtualProtect(&iat->u1.Function, 4, PAGE_READWRITE, &old);
          iat->u1.Function = (DWORD)(DWORD_PTR)g_hooks[i].fn;
          VirtualProtect(&iat->u1.Function, 4, old, &old);
        }
    }
  }
}

/* LdrRegisterDllNotification: patch every DLL as soon as it is mapped (also the voice's own imports) */
typedef struct { USHORT Length, MaximumLength; PWSTR Buffer; } UNISTR;
typedef struct { ULONG Flags; const UNISTR *FullDllName, *BaseDllName; PVOID DllBase; ULONG SizeOfImage; } LDR_DATA;
typedef VOID (CALLBACK *LDR_CB)(ULONG reason, const LDR_DATA *data, PVOID ctx);
typedef LONG (NTAPI *LDRREG)(ULONG, LDR_CB, PVOID, PVOID *);
static VOID CALLBACK on_dll(ULONG reason, const LDR_DATA *data, PVOID ctx) {
  (void)ctx; if (reason == 1 && data) guard_module((HMODULE)data->DllBase);
}
static void install_guard(void) {
  PVOID cookie; LDRREG reg = (LDRREG)GetProcAddress(GetModuleHandleA("ntdll.dll"), "LdrRegisterDllNotification");
  if (reg) reg(0, on_dll, NULL, &cookie);
}

/* ------------------------------------------------------------------------------------------------ */
/* text helpers                                                                                     */
/* ------------------------------------------------------------------------------------------------ */
/* UTF-8 (or, when that is not valid UTF-8, ANSI) -> UTF-16; 0 when it does not fit */
static int widen(const char *s, wchar_t *out, int cap) {
  int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, -1, out, cap);
  if (n <= 0) n = MultiByteToWideChar(CP_ACP, 0, s, -1, out, cap);
  return n > 0;
}

static char *narrow(const wchar_t *w, UINT cp) {
  int n = WideCharToMultiByte(cp, 0, w, -1, NULL, 0, NULL, NULL);
  char *s = (char *)malloc(n > 0 ? n : 1);
  if (!s) { fprintf(stderr, "out of memory\n"); exit(2); }
  if (n <= 0) s[0] = 0; else WideCharToMultiByte(cp, 0, w, -1, s, n, NULL, NULL);
  return s;
}

static FILE *open_utf8(const char *path, const wchar_t *mode) {
  static wchar_t w[WPATH];
  return widen(path, w, WPATH) ? _wfopen(w, mode) : NULL;
}

/* the JSON text of one job is collected here and printed when the job is complete (a crash in the middle
   of a job then cannot leave half an object on stdout) */
static char *g_sb; static size_t g_sbn, g_sbcap;
static void sb_reset(void) { g_sbn = 0; if (g_sb) g_sb[0] = 0; }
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

/* JSON string of UTF-8 (or ANSI) text, as pure ASCII (\uXXXX for everything else) */
static void jstr(const char *s) {
  static wchar_t w[16384]; int i;
  jp("\"");
  if (widen(s, w, 16384)) {
    for (i = 0; w[i]; i++) {
      unsigned c = w[i];
      if (c == '"' || c == '\\') jp("\\%c", c);
      else if (c < 0x20 || c >= 0x7f) jp("\\u%04x", c);
      else jp("%c", c);
    }
  } else {
    for (; *s; s++) {
      unsigned char c = (unsigned char)*s;
      if (c == '"' || c == '\\') jp("\\%c", c);
      else if (c < 0x20 || c >= 0x7f) jp("\\u%04x", c);
      else jp("%c", c);
    }
  }
  jp("\"");
}

/* \xHH (two hex digits) and \\ escapes; returns the number of bytes, or -1 when s holds more than cap */
static int unescape(const char *s, unsigned char *o, int cap) {
  int n = 0;
  while (*s) {
    unsigned char c;
    if (s[0] == '\\' && s[1] == 'x' && isxdigit((unsigned char)s[2]) && isxdigit((unsigned char)s[3])) {
      char h[3]; h[0] = s[2]; h[1] = s[3]; h[2] = 0; c = (unsigned char)strtoul(h, 0, 16); s += 4;
    } else if (s[0] == '\\' && s[1] == '\\') { c = '\\'; s += 2; }
    else c = (unsigned char)*s++;
    if (n >= cap) return -1;
    o[n++] = c;
  }
  return n;
}

static int write_wav(const char *fn, const short *s, int n) {
  FILE *f; int d = n * 2, r = SR * 2, x, rate = SR; short fmt[2] = {1, 1}, ba[2] = {2, 16};
  f = open_utf8(fn, L"wb"); if (!f) return 0;
  fwrite("RIFF", 1, 4, f); x = 36 + d; fwrite(&x, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
  x = 16; fwrite(&x, 4, 1, f); fwrite(fmt, 2, 2, f);
  fwrite(&rate, 4, 1, f); fwrite(&r, 4, 1, f); fwrite(ba, 2, 2, f);
  fwrite("data", 1, 4, f); fwrite(&d, 4, 1, f); if (n) fwrite(s, 2, n, f); fclose(f);
  return 1;
}

static double now_ms(void) {
  static LARGE_INTEGER fq; LARGE_INTEGER t;
  if (!fq.QuadPart) QueryPerformanceFrequency(&fq);
  QueryPerformanceCounter(&t); return 1000.0 * (double)t.QuadPart / (double)fq.QuadPart;
}

/* preferred base and image size from the file's PE header */
static int pe_header(const wchar_t *path, DWORD *base, DWORD *size) {
  FILE *f = _wfopen(path, L"rb"); unsigned char h[0x400]; DWORD pe;
  if (!f) return 0;
  if (fread(h, 1, sizeof h, f) < 0x200) { fclose(f); return 0; }
  fclose(f);
  pe = *(DWORD *)(h + 0x3c);
  if (pe + 0x60 > sizeof h || memcmp(h + pe, "PE\0\0", 4)) return 0;
  *base = *(DWORD *)(h + pe + 24 + 28); *size = *(DWORD *)(h + pe + 24 + 56);
  return 1;
}

/* Voices kept loaded by --keep.  The voice DLLs keep process-global state between utterances (e.g. the
   excitation noise generator), so every job maps the DLL FRESH: a voice that is still loaded is freed
   first.  That makes every job deterministic and independent of the jobs before it. */
typedef struct { wchar_t path[WPATH]; HMODULE h; } VOICE;
static VOICE g_voices[64]; static int g_nvoices;

static void unload_voice(const wchar_t *path) {
  int i;
  for (i = 0; i < g_nvoices; i++) if (!_wcsicmp(g_voices[i].path, path)) {
    HMODULE h = g_voices[i].h; g_voices[i] = g_voices[--g_nvoices]; FreeLibrary(h); return;
  }
}

static HMODULE load_voice(const char *path, int reserve, int *relocated, DWORD *pref, char *err) {
  static wchar_t wp[WPATH]; DWORD base = 0, size = 0; HMODULE h; void *rsv = NULL;
  if (!widen(path, wp, WPATH)) { _snprintf(err, ERRSZ - 1, "voice DLL path is too long or not convertible"); return NULL; }
  unload_voice(wp);
  if (GetModuleHandleW(wp)) { _snprintf(err, ERRSZ - 1, "%s is still loaded in this process", path); return NULL; }
  if (!pe_header(wp, &base, &size)) { _snprintf(err, ERRSZ - 1, "cannot read PE header of %s", path); return NULL; }
  *pref = base;
  if (reserve) {
    MEMORY_BASIC_INFORMATION mi;
    rsv = VirtualAlloc((void *)(DWORD_PTR)base, size, MEM_RESERVE, PAGE_NOACCESS);
    /* failure is fine when the range is already in use (e.g. by a --keep'ed voice): it forces a relocation too */
    if (!rsv && !(VirtualQuery((void *)(DWORD_PTR)base, &mi, sizeof mi) && mi.State != MEM_FREE)) {
      _snprintf(err, ERRSZ - 1, "could not reserve the preferred base 0x%08lx (error %lu)", base, GetLastError()); return NULL;
    }
  }
  h = LoadLibraryExW(wp, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
  if (rsv) VirtualFree(rsv, 0, MEM_RELEASE);
  if (!h) { _snprintf(err, ERRSZ - 1, "LoadLibrary failed (error %lu)", GetLastError()); return NULL; }
  guard_module(h);
  *relocated = (DWORD)(DWORD_PTR)h != base;
  if (g_nvoices < 64) { wcsncpy(g_voices[g_nvoices].path, wp, WPATH - 1); g_voices[g_nvoices].path[WPATH - 1] = 0; g_voices[g_nvoices++].h = h; }
  return h;
}

static void unload_voice_utf8(const char *path) {
  static wchar_t wp[WPATH];
  if (widen(path, wp, WPATH)) unload_voice(wp);
}

/* ------------------------------------------------------------------------------------------------ */
/* one job                                                                                          */
/* ------------------------------------------------------------------------------------------------ */
typedef struct {
  const char *cmd, *dll, *phones, *tracks[NTRK], *out, *pcm;
  unsigned fill[NTRK]; int spk, ta, tb, vol, sil, effect, loud, rs, re, maxs, dump, reserve, keep;
} JOB;

static int is_byte_option(const char *a) {
  return !strcmp(a, "--phones") || (a[0] == '-' && a[1] == '-' && a[2] == 'a' && a[3] >= '1' && a[3] <= '0' + NTRK && !a[4]);
}

static int parse_job(int argc, char **argv, JOB *j, char *err) {
  int i;
  memset(j, 0, sizeof *j);
  for (i = 0; i < NTRK; i++) j->fill[i] = DEFAULT_FILL(i);
  j->spk = 1; j->ta = 5; j->tb = 5; j->vol = -1; j->sil = -1;
  j->effect = -1; j->loud = -1; j->rs = -1; j->maxs = SR * 60;
  if (argc < 2) { strcpy(err, "need a command and a voice DLL"); return 0; }
  j->cmd = argv[0]; j->dll = argv[1];
  for (i = 2; i < argc; i++) {
    const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
#define NEEDV if (!v) { _snprintf(err, ERRSZ - 1, "%s needs a value", a); return 0; } i++
    if (!strcmp(a, "--phones")) { NEEDV; j->phones = v; }
    else if (a[0] == '-' && a[1] == '-' && a[2] == 'a' && a[3] >= '1' && a[3] <= '0' + NTRK && a[3] != '2' && !a[4]) {
      NEEDV; j->tracks[a[3] - '1'] = v;
    }
    else if (!strcmp(a, "--fill")) {
      /* fill bytes of a3,a4,a5 (and optionally a6,a7) */
      unsigned f[5]; int k, q;
      NEEDV;
      k = sscanf(v, "%x,%x,%x,%x,%x", &f[0], &f[1], &f[2], &f[3], &f[4]);
      if (k != 3 && k != 5) { strcpy(err, "--fill H,H,H[,H,H]"); return 0; }
      for (q = 0; q < k; q++) j->fill[q + 2] = f[q] & 0xff;
    }
    else if (!strcmp(a, "--spk")) { NEEDV; j->spk = atoi(v); }
    else if (!strcmp(a, "--tune")) { NEEDV; if (sscanf(v, "%d,%d", &j->ta, &j->tb) != 2) { strcpy(err, "--tune A,B"); return 0; } }
    else if (!strcmp(a, "--vol")) { NEEDV; j->vol = atoi(v); }
    else if (!strcmp(a, "--sil")) { NEEDV; j->sil = atoi(v); }
    else if (!strcmp(a, "--effect")) { NEEDV; j->effect = atoi(v); }
    else if (!strcmp(a, "--loud")) { NEEDV; j->loud = atoi(v); }
    else if (!strcmp(a, "--range")) { NEEDV; if (sscanf(v, "%d,%d", &j->rs, &j->re) != 2) { strcpy(err, "--range S,E"); return 0; } }
    else if (!strcmp(a, "--out")) { NEEDV; j->out = v; }
    else if (!strcmp(a, "--pcm")) { NEEDV; j->pcm = v; }
    else if (!strcmp(a, "--max-samples")) { NEEDV; j->maxs = atoi(v); }
    else if (!strcmp(a, "--dump")) j->dump = 1;
    else if (!strcmp(a, "--reserve-base")) j->reserve = 1;
    else if (!strcmp(a, "--keep")) j->keep = 1;
    else { _snprintf(err, ERRSZ - 1, "unknown option %s", a); return 0; }
#undef NEEDV
  }
  if (j->maxs <= 0 || j->maxs > SR * 600) j->maxs = SR * 600;
  if (!strcmp(j->cmd, "render") && !j->phones) { strcpy(err, "render needs --phones"); return 0; }
  if (strcmp(j->cmd, "render") && strcmp(j->cmd, "info")) { _snprintf(err, ERRSZ - 1, "unknown command %s", j->cmd); return 0; }
  return 1;
}

/* Instance layout of the loaded voice: the English (debug) and Spanish builds use the offsets of
   lh-truvoice.md 2.2; the other opt builds (Dun, Frf, Ged, Iti, Kok, Rur) have every field from +0x4628 on
   4 bytes lower.  Detected from the code: those offsets appear as 32-bit displacements (0x9150 = frames per
   phone, 0xa0f0 = segment ids) in .text, shifted ones (0x914c, 0xa0ec) in the shifted builds.  The Japanese
   voices use neither (layout unknown, no dump).  Returns the shift (0 or -4) or 1 when unknown. */
static int instance_shift(HMODULE h) {
  BYTE *b = (BYTE *)h; IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(b + ((IMAGE_DOS_HEADER *)b)->e_lfanew);
  IMAGE_SECTION_HEADER *s = IMAGE_FIRST_SECTION(nt); int i, n0 = 0, n4 = 0; DWORD k;
  for (i = 0; i < nt->FileHeader.NumberOfSections; i++, s++) {
    if (!(s->Characteristics & IMAGE_SCN_CNT_CODE)) continue;
    for (k = 0; k + 4 <= s->Misc.VirtualSize; k++) {
      DWORD v = *(DWORD *)(b + s->VirtualAddress + k);
      if (v == 0x9150 || v == 0xa0f0) n0++;
      else if (v == 0x914c || v == 0xa0ec) n4++;
    }
  }
  return n0 > n4 ? 0 : n4 > n0 ? -4 : 1;
}

static void dump_instance(const unsigned char *inst, int first, int last, int shift) {
  int i, k; const short *w; const unsigned char *hi = inst + shift;   /* fields at +0x4628 and above */
  if (shift == 1) { jp(",\"dump_layout\":\"unknown\""); return; }
  jp(",\"dump_layout\":\"%s\",\"dump\":{\"segs\":[", shift ? "shifted-4" : "debug");
  for (i = first; i <= last + 1; i++)
    jp("%s[%d,%d,%d]", i > first ? "," : "", *(const short *)(hi + 0xa0f0 + 2 * i),
       *(const short *)(hi + 0x9150 + 2 * i), inst[0x504 + i]);
  w = (const short *)(hi + 0x9150);
  jp("],\"ntiming\":%d,\"timing\":[", w[0]);
  for (k = 1; k <= w[0] + 1 && k < 0xf00; k++)
    jp("%s[%d,%d]", k > 1 ? "," : "", *(const short *)(hi + 0x554c + 4 * k), *(const short *)(hi + 0x554e + 4 * k));
  jp("],\"pitch\":[");
  for (k = 0; k < 0x280; k++) {
    const short *pr = (const short *)(hi + 0x464a + 6 * k);
    jp("%s[%d,%d,%d]", k ? "," : "", pr[0], pr[1], pr[2]);
    if (k > 0 && pr[1] == 0) break;
  }
  jp("],\"spk_pitch_ofs\":%d}", *(const short *)(hi + 0x554a));
}

static const char *g_stage = "";        /* the voice call in progress (reported when it crashes) */
static JOB g_job;                       /* the job in progress */
static int g_job_parsed;
static DWORD g_crash; static int g_crash_job = -1;
static DWORD_PTR g_crash_ip, g_crash_addr; static int g_crash_rw = -1;   /* where / what the crash touched */

static int crash_filter(EXCEPTION_POINTERS *ep) {
  EXCEPTION_RECORD *er = ep->ExceptionRecord;
  g_crash_ip = (DWORD_PTR)er->ExceptionAddress;
  if (er->ExceptionCode == EXCEPTION_ACCESS_VIOLATION && er->NumberParameters >= 2) {
    g_crash_rw = (int)er->ExceptionInformation[0]; g_crash_addr = er->ExceptionInformation[1];
  }
  return EXCEPTION_EXECUTE_HANDLER;
}
static short *g_pcm;                    /* PCM buffer of the job in progress */

static void job_error(const char *err) { jp(",\"ok\":false,\"error\":"); jstr(err); jp("}\n"); }

static int run_job_body(int argc, char **argv, int jobno) {
  static char err[ERRSZ];
  static unsigned char trk[NTRK + 1][MAXPH + 8];   /* + one blank spare track */
  JOB *j = &g_job; HMODULE h; int relocated = 0, i, r, vh = -1, n = 0; DWORD pref = 0; double t0, t1, t2, t3;
  int total = 0, cap = 0, got = 0, genrc = 0;
  err[0] = 0; g_pcm = NULL; g_job_parsed = 0; g_stage = "parse";
  jp("{\"job\":%d", jobno);
  if (!parse_job(argc, argv, j, err)) { job_error(err); return 1; }
  g_job_parsed = 1;
  jp(",\"cmd\":"); jstr(j->cmd); jp(",\"dll\":"); jstr(j->dll);
  if (!strcmp(j->cmd, "render")) {
    /* the input is checked before the voice is loaded: too long is an error, never truncated */
    memset(trk, 0, sizeof trk);
    n = unescape(j->phones, trk[1], MAX_INPUT_PHONES);
    if (n < 0) {
      _snprintf(err, ERRSZ - 1, "phone string longer than %d phones (the voice keeps 0x%x-entry phone arrays)", MAX_INPUT_PHONES, MAXPH);
      job_error(err); return 1;
    }
    for (i = 0; i < NTRK; i++) {
      int m = 0, k;
      if (i == 1) continue;
      if (j->tracks[i]) m = unescape(j->tracks[i], trk[i], MAX_INPUT_PHONES);
      if (m < 0) { _snprintf(err, ERRSZ - 1, "track a%d longer than %d entries", i + 1, MAX_INPUT_PHONES); job_error(err); return 1; }
      for (k = m; k < n; k++) trk[i][k] = (unsigned char)j->fill[i];
    }
  }
  t0 = now_ms();
  g_stage = "LoadLibrary";
  h = load_voice(j->dll, j->reserve, &relocated, &pref, err);
  t1 = now_ms();
  if (!h) { job_error(err); return 1; }
  jp(",\"preferred_base\":\"0x%08lx\",\"module_base\":\"0x%08lx\",\"relocated\":%s,\"load_ms\":%.1f",
     pref, (DWORD)(DWORD_PTR)h, relocated ? "true" : "false", t1 - t0);
  {
#define P(x) GetProcAddress(h, (LPCSTR)(x))
    F0 vfOpen = (F0)P(8); F1 vfClose = (F1)P(1); FP2T vfP2Tic = (FP2T)P(9); FGEN vfGenPcm = (FGEN)P(2);
    F2 vfSetSpkr = (F2)P(12); F3 vfTuneSpkr = (F3)P(15); FCAPS vfGetCaps = (FCAPS)P(3); FGSPK vfGetSpkr = (FGSPK)P(5);
    FGI vfGetVol = (FGI)P(7), vfGetSil = (FGI)P(4); F2 vfSetVol = (F2)P(14), vfSetSil = (F2)P(11);
    F3 vfSetSynthRange = (F3)P(13); FVER vfGetVersion = (FVER)P(6); FCODE code = (FCODE)P(99);
#undef P
    WORD fc = 0; char ci[64], vtxt[64]; int vmaj = 0, vmin = 0, vbld = 0, opt;
    if (!vfOpen || !vfClose || !vfP2Tic || !vfGenPcm || !vfSetSpkr || !vfTuneSpkr || !vfGetCaps) {
      job_error("missing vf* exports (not an L&H TTS3000 voice DLL)");
      if (!j->keep) unload_voice_utf8(j->dll);
      return 1;
    }
    opt = ((const unsigned char *)vfOpen)[0] != 0x55;
    memset(ci, 0, sizeof ci); memset(vtxt, 0, sizeof vtxt);
    g_stage = "TtsEgGetCodeInfo";
    if (code) { code(ci); jp(",\"code_info\":\""); for (i = 0; i < 32; i++) jp("%02x", (unsigned char)ci[i]); jp("\""); }
    g_stage = "vfGetVersion";
    if (vfGetVersion) { vfGetVersion(&vmaj, &vmin, &vbld, vtxt, 63); jp(",\"version\":[%d,%d,%d,", vmaj, vmin, vbld); jstr(vtxt); jp("]"); }
    g_stage = "vfGetCaps";
    r = vfGetCaps(2, &fc); jp(",\"freq_code\":%u,\"build\":\"%s\"", fc, opt ? "opt" : "debug");
    g_stage = "vfOpen";
    vh = vfOpen(); jp(",\"handle\":%d", vh);
    if (vh <= 0) { job_error("vfOpen failed"); if (!j->keep) unload_voice_utf8(j->dll); return 1; }
    if (!strcmp(j->cmd, "info")) {
      int s = 0, a = 0, b = 0, v = 0, sl = 0;
      g_stage = "vfGetSpkr";
      vfGetSpkr(vh, &s, &a, &b); vfGetVol(vh, &v); vfGetSil(vh, &sl);
      jp(",\"defaults\":{\"spk\":%d,\"tuneA\":%d,\"tuneB\":%d,\"vol\":%d,\"sil\":%d}", s, a, b, v, sl);
      g_stage = "vfClose";
      vfClose(vh);
      jp(",\"regguard_blocked\":%ld,\"ok\":true}\n", g_blocked);
      g_stage = "FreeLibrary";
      if (!j->keep) unload_voice_utf8(j->dll);
      return 0;
    }
    g_stage = "vfSetSpkr"; r = vfSetSpkr(vh, j->spk); jp(",\"set_spkr_rc\":%d", r);
    g_stage = "vfTuneSpkr"; r = vfTuneSpkr(vh, j->ta, j->tb); jp(",\"tune_rc\":%d", r);
    g_stage = "vfSetVol"; if (j->vol >= 0 && vfSetVol) jp(",\"set_vol_rc\":%d", vfSetVol(vh, j->vol));
    g_stage = "vfSetSil"; if (j->sil >= 0 && vfSetSil) jp(",\"set_sil_rc\":%d", vfSetSil(vh, j->sil));
    g_stage = "vfGetCaps(98)";
    if (j->effect >= 0) { int hh = vh, v = j->effect; void *pp[2]; pp[0] = &hh; pp[1] = &v; jp(",\"effect_rc\":%d", vfGetCaps(98, pp)); }
    g_stage = "vfGetCaps(97)";
    if (j->loud >= 0) { int hh = vh, v = j->loud; void *pp[2]; pp[0] = &hh; pp[1] = &v; jp(",\"loud_rc\":%d", vfGetCaps(97, pp)); }
    g_stage = "vfGetCaps(99)";
    { int hh = vh, z = 0; void *pp[2]; pp[0] = &hh; pp[1] = &z; vfGetCaps(99, pp); }   /* as the core does */
    g_stage = "vfGetSpkr";
    { int s = 0, a = 0, b = 0, v = 0, sl = 0; vfGetSpkr(vh, &s, &a, &b); vfGetVol(vh, &v); vfGetSil(vh, &sl);
      jp(",\"state\":{\"spk\":%d,\"tuneA\":%d,\"tuneB\":%d,\"vol\":%d,\"sil\":%d}", s, a, b, v, sl); }
    {
      P2IN in; P2OUT out;
      in.first = 1; in.last = n;
      for (i = 0; i <= NTRK; i++) in.a[i] = trk[i];
      memset(&out, 0, sizeof out);
      t2 = now_ms();
      g_stage = "vfP2Tic";
      r = vfP2Tic(vh, &in, &out);
      jp(",\"nphones_in\":%d,\"p2tic_rc\":%d,\"p2tic_ms\":%.1f", n, r, now_ms() - t2);
      if (r == 0) {
        jp(",\"first\":%d,\"last\":%d,\"total_tics\":%u,\"phones\":[", out.first, out.last, out.total);
        for (i = out.first; i <= out.last; i++) jp("%s[%d,%d]", i > out.first ? "," : "", out.phones[i - out.first], out.dur[i]);
        jp("]");
        g_stage = "dump";
        if (j->dump) dump_instance(out.phones - 0x505, out.first, out.last, instance_shift(h));
      }
    }
    g_stage = "vfSetSynthRange";
    if (j->rs >= 0 && vfSetSynthRange) jp(",\"range_rc\":%d", vfSetSynthRange(vh, j->rs, j->re));
    t3 = now_ms();
    g_stage = "vfGenPcm";
    for (;;) {
      if (total + 1024 > cap) {
        short *np; cap = cap ? cap * 2 : SR * 4; np = (short *)realloc(g_pcm, cap * sizeof(short));
        if (!np) break;
        g_pcm = np;
      }
      got = 0; genrc = vfGenPcm(vh, g_pcm + total, 1024, &got);
      if (genrc != 0 || got <= 0) break;
      total += got; if (total >= j->maxs) { total = j->maxs; break; }
    }
    jp(",\"samples\":%d,\"genpcm_rc\":%d,\"gen_ms\":%.1f,\"rate\":%d", total, genrc, now_ms() - t3, SR);
    g_stage = "vfClose";
    vfClose(vh);
  }
  g_stage = "output";
  if (j->out && strcmp(j->out, "-")) { int ok = write_wav(j->out, g_pcm, total); jp(",\"wav\":"); jstr(j->out); if (!ok) jp(",\"wav_error\":true"); }
  if (j->pcm) {
    FILE *f = open_utf8(j->pcm, L"wb");
    if (f) { if (total) fwrite(g_pcm, 2, total, f); fclose(f); }
    jp(",\"pcm\":"); jstr(j->pcm); if (!f) jp(",\"pcm_error\":true");
  }
  {
    /* FNV-1a over the PCM: cheap identity check in batch comparisons */
    unsigned h32 = 2166136261u; const unsigned char *b = (const unsigned char *)g_pcm;
    for (i = 0; i < total * 2; i++) { h32 ^= b[i]; h32 *= 16777619u; }
    jp(",\"pcm_fnv1a\":\"%08x\"", h32);
  }
  free(g_pcm); g_pcm = NULL;
  g_stage = "FreeLibrary";
  if (!j->keep) unload_voice_utf8(j->dll);
  jp(",\"regguard_blocked\":%ld,\"ok\":true}\n", g_blocked);
  return 0;
}

static void emit(void) { fwrite(g_sb, 1, g_sbn, stdout); fflush(stdout); }

/* returns 0 = ok, 1 = failed, 3 = the voice crashed (or an earlier job did) */
static int run_job(int argc, char **argv, int jobno) {
  int rc = 1; volatile DWORD code = 0;
  sb_reset();
  if (g_crash) {
    jp("{\"job\":%d,\"ok\":false,\"skipped\":true,\"error\":\"not run: job %d crashed the voice DLL (exception 0x%08lx), "
       "the process state is not trusted any more\"}\n", jobno, g_crash_job, g_crash);
    emit();
    return 3;
  }
  __try {
    rc = run_job_body(argc, argv, jobno);
  } __except ((code = GetExceptionCode()), crash_filter(GetExceptionInformation())) {
    rc = -1;
  }
  if (rc == -1) {
    char msg[512]; const char *stage = g_stage;
    g_crash = code ? code : 1; g_crash_job = jobno;
    _snprintf(msg, sizeof msg - 1, "the voice DLL crashed (exception 0x%08lx%s in %s) on this input", g_crash,
              g_crash == EXCEPTION_ACCESS_VIOLATION ? ", access violation" : "", stage);
    msg[sizeof msg - 1] = 0;
    sb_reset();
    jp("{\"job\":%d", jobno);
    if (g_job_parsed) { jp(",\"cmd\":"); jstr(g_job.cmd); jp(",\"dll\":"); jstr(g_job.dll); }
    jp(",\"crash\":\"0x%08lx\",\"crash_in\":", g_crash); jstr(stage);
    {
      HMODULE m = NULL; char mod[MAX_PATH] = "";
      if (GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                             (LPCSTR)g_crash_ip, &m) && m)
        GetModuleFileNameA(m, mod, MAX_PATH);
      jp(",\"crash_ip\":\"0x%08lx\"", (DWORD)g_crash_ip);
      if (m) { const char *b = strrchr(mod, 0x5c); jp(",\"crash_module\":"); jstr(b ? b + 1 : mod); jp(",\"crash_rva\":\"0x%lx\"", (DWORD)(g_crash_ip - (DWORD_PTR)m)); }
      if (g_crash_rw >= 0) jp(",\"crash_access\":\"%s 0x%08lx\"", g_crash_rw == 1 ? "write" : g_crash_rw == 8 ? "execute" : "read", (DWORD)g_crash_addr);
    }
    jp(",\"ok\":false,\"error\":"); jstr(msg); jp("}\n");
    if (g_job_parsed) {
      __try { unload_voice_utf8(g_job.dll); } __except (EXCEPTION_EXECUTE_HANDLER) { }
    }
    rc = 3;
  }
  emit();
  return rc;
}

static int split_tabs(char *line, char **argv, int cap) {
  int n = 0; char *p = line, *e;
  e = p + strlen(p); while (e > p && (e[-1] == '\n' || e[-1] == '\r')) *--e = 0;
  if (!*p) return 0;
  while (n < cap) { argv[n++] = p; p = strchr(p, '\t'); if (!p) break; *p++ = 0; }
  return n;
}

#define LINESZ (1 << 18)

int wmain(int argc, wchar_t **wargv) {
  char **argv; int i, bad = 0;
  setvbuf(stdout, NULL, _IOFBF, 1 << 16);
  SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
  install_guard();
  argv = (char **)calloc((size_t)argc + 1, sizeof(char *));
  if (!argv) return 2;
  for (i = 0; i < argc; i++)   /* phone / track bytes: ANSI as before; everything else UTF-8 */
    argv[i] = narrow(wargv[i], i > 0 && is_byte_option(argv[i - 1]) ? CP_ACP : CP_UTF8);
  if (argc >= 3 && !strcmp(argv[1], "batch")) {
    FILE *f = strcmp(argv[2], "-") ? _wfopen(wargv[2], L"rb") : stdin; char *line = (char *)malloc(LINESZ); char *av[64];
    int n, job = 0;
    if (!f) { fprintf(stderr, "cannot open %s\n", argv[2]); return 2; }
    if (!line) return 2;
    while (fgets(line, LINESZ, f)) {
      size_t len = strlen(line);
      if (len == LINESZ - 1 && line[len - 1] != '\n') {      /* overlong line: drop the rest of it */
        int c; while ((c = fgetc(f)) != EOF && c != '\n') { }
        sb_reset(); jp("{\"job\":%d,\"ok\":false,\"error\":\"job line longer than %d bytes\"}\n", job++, LINESZ - 2); emit();
        bad |= 1;
        continue;
      }
      n = split_tabs(line, av, 64);
      if (n == 0 || av[0][0] == '#') continue;
      bad |= run_job(n, av, job++);
    }
    if (f != stdin) fclose(f);
    free(line);
    return g_crash ? 3 : bad;
  }
  if (argc >= 3 && (!strcmp(argv[1], "render") || !strcmp(argv[1], "info"))) {
    int rc = run_job(argc - 1, argv + 1, 0); return g_crash ? 3 : rc;
  }
  fprintf(stderr,
    "vfharness - drive an L&H TTS3000 voice DLL through its vf* API (no registry, no SAPI)\n"
    "  vfharness info   <voice.dll> [--reserve-base]\n"
    "  vfharness render <voice.dll> --phones STR [--a1/--a3/--a4/--a5 S] [--fill H,H,H] [--spk N] [--tune A,B]\n"
    "                   [--vol V] [--sil S] [--effect E] [--loud 0|1] [--range S,E] [--out F.wav] [--pcm F]\n"
    "                   [--max-samples N] [--dump] [--reserve-base] [--keep]\n"
    "  vfharness batch  <jobfile|->   (one job per line, TAB-separated arguments, UTF-8)\n"
    "Output: one JSON object per job on stdout.  See README.md.\n");
  return 1;
}
