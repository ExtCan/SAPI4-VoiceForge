// hooks.h - IAT hooks for sapi4render:
//   * registry WRITE GUARD (always on): speech.dll and every engine DLL that
//     gets loaded into the process have RegSetValue*/RegCreateKey*/
//     RegDelete* redirected so that nothing is ever written to the registry
//     (writes return ERROR_ACCESS_DENIED, RegCreateKeyEx becomes a read-only
//     RegOpenKeyEx). This keeps the oracle read-only on the host.
//   * optional API trace (--apitrace): registry reads, LoadLibrary, file opens.
//   * optional FILE OVERLAY (--overlay FROM=TO, since 1.2): engine file calls on a
//     path under FROM use TO instead (writes always; reads when the TO file exists,
//     else the original). Used to point an engine's user lexicon at a scratch copy.
//   * optional FILE SANDBOX (--sandbox): engine writes to any path outside an
//     overlay target are refused ([fileguard] on stderr), so a test cannot touch a
//     real user lexicon even if an engine writes somewhere unexpected.
//   * optional UI suppression (--msgbox yes|no): engine MessageBox calls are
//     answered automatically (TruVoice asks "Save Lexicon in: ... ?").
//
// New modules are hooked as they load via ntdll!LdrRegisterDllNotification,
// so DLLs pulled in by CoCreateInstance (combase) are covered too.
// Only "foreign" modules are patched: anything outside %SystemRoot%\System32
// and %SystemRoot%\SysWOW64 (i.e. speech.dll, lhsp\*, SpeechEngines\*, ...).
#pragma once
#include <windows.h>
#include <tlhelp32.h>
#include <stdio.h>
#include <string>
#include <map>
#include <set>
#include <vector>

namespace hooks {

static bool g_apitrace = false;
static CRITICAL_SECTION g_cs;
static std::set<HMODULE> *g_hooked;
static std::map<HKEY, std::string> *g_keyNames;
static volatile LONG g_blockedWrites = 0;
static wchar_t g_sys32[MAX_PATH], g_wow64[MAX_PATH], g_selfPath[MAX_PATH];

// Optional callback run once for every foreign module (after its registry
// hooks are in place, before any of its code other than DllMain runs).
// sapi4render uses it to instrument msttssyn.dll (--dump-segments, --isolated).
typedef void (*ModuleLoadedFn)(HMODULE mod, const wchar_t *path);
static ModuleLoadedFn g_onModuleLoaded = NULL;

static void Log(const char *fmt, ...) {
    if (!g_apitrace) return;
    va_list ap; va_start(ap, fmt);
    EnterCriticalSection(&g_cs);
    fprintf(stderr, "[api t%05lu] ", GetCurrentThreadId());
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    LeaveCriticalSection(&g_cs);
    va_end(ap);
}
static void Warn(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    EnterCriticalSection(&g_cs);
    fprintf(stderr, "[regguard] ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    LeaveCriticalSection(&g_cs);
    va_end(ap);
}

static std::string KeyName(HKEY k) {
    switch ((ULONG_PTR)k) {
    case (ULONG_PTR)HKEY_CLASSES_ROOT: return "HKCR";
    case (ULONG_PTR)HKEY_CURRENT_USER: return "HKCU";
    case (ULONG_PTR)HKEY_LOCAL_MACHINE: return "HKLM";
    case (ULONG_PTR)HKEY_USERS: return "HKU";
    }
    EnterCriticalSection(&g_cs);
    std::string r;
    auto it = g_keyNames->find(k);
    if (it != g_keyNames->end()) r = it->second;
    else { char b[32]; sprintf_s(b, "hkey:%p", (void *)k); r = b; }
    LeaveCriticalSection(&g_cs);
    return r;
}
static std::string A(LPCSTR s) { return s ? std::string(s) : std::string("(null)"); }
static std::string W(LPCWSTR s) {
    if (!s) return "(null)";
    int n = WideCharToMultiByte(CP_UTF8, 0, s, -1, NULL, 0, NULL, NULL);
    std::string r(n > 0 ? n - 1 : 0, '\0');
    if (n > 1) WideCharToMultiByte(CP_UTF8, 0, s, -1, &r[0], n, NULL, NULL);
    return r;
}
static void Remember(HKEY parent, const std::string &sub, HKEY res) {
    std::string p = KeyName(parent) + "\\" + sub;
    EnterCriticalSection(&g_cs); (*g_keyNames)[res] = p; LeaveCriticalSection(&g_cs);
}

// overlay-only keys (defined with the --reg-override overlay below)
static bool IsFake(HKEY k);
static LONG FakeOpen(HKEY k, const std::string &sub, LONG err, PHKEY res);
static std::string SA(LPCSTR s) { return s ? std::string(s) : std::string(); }
static std::string SW(LPCWSTR s) { return s ? W(s) : std::string(); }

// ---- registry write guard ----
static LONG WINAPI H_RegSetValueExA(HKEY k, LPCSTR n, DWORD r, DWORD t, const BYTE *d, DWORD c) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegSetValueExA(%s, %s)", KeyName(k).c_str(), A(n).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegSetValueExW(HKEY k, LPCWSTR n, DWORD r, DWORD t, const BYTE *d, DWORD c) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegSetValueExW(%s, %s)", KeyName(k).c_str(), W(n).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegSetValueA(HKEY k, LPCSTR s, DWORD t, LPCSTR d, DWORD c) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegSetValueA(%s, %s)", KeyName(k).c_str(), A(s).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegSetValueW(HKEY k, LPCWSTR s, DWORD t, LPCWSTR d, DWORD c) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegSetValueW(%s, %s)", KeyName(k).c_str(), W(s).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegDeleteKeyA(HKEY k, LPCSTR s) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegDeleteKeyA(%s, %s)", KeyName(k).c_str(), A(s).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegDeleteKeyW(HKEY k, LPCWSTR s) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegDeleteKeyW(%s, %s)", KeyName(k).c_str(), W(s).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegDeleteValueA(HKEY k, LPCSTR s) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegDeleteValueA(%s, %s)", KeyName(k).c_str(), A(s).c_str()); return ERROR_ACCESS_DENIED;
}
static LONG WINAPI H_RegDeleteValueW(HKEY k, LPCWSTR s) {
    InterlockedIncrement(&g_blockedWrites);
    Warn("blocked RegDeleteValueW(%s, %s)", KeyName(k).c_str(), W(s).c_str()); return ERROR_ACCESS_DENIED;
}
static const REGSAM kWriteBits = KEY_SET_VALUE | KEY_CREATE_SUB_KEY | KEY_CREATE_LINK | DELETE | WRITE_DAC | WRITE_OWNER;
static LONG WINAPI H_RegCreateKeyExA(HKEY k, LPCSTR s, DWORD r, LPSTR cls, DWORD opt, REGSAM sam, LPSECURITY_ATTRIBUTES sa, PHKEY res, LPDWORD disp) {
    REGSAM ro = KEY_READ | (sam & KEY_WOW64_RES);
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExA(k, s, 0, ro, res);
    if (disp) *disp = REG_OPENED_EXISTING_KEY;
    if (e == ERROR_SUCCESS) Remember(k, A(s), *res);
    else if ((e = FakeOpen(k, SA(s), e, res)) == ERROR_SUCCESS) {}
    else { InterlockedIncrement(&g_blockedWrites); Warn("blocked RegCreateKeyExA(%s, %s) (key does not exist; not created)", KeyName(k).c_str(), A(s).c_str()); }
    Log("RegCreateKeyExA->open(%s, %s) = %ld", KeyName(k).c_str(), A(s).c_str(), e);
    return e;
}
static LONG WINAPI H_RegCreateKeyExW(HKEY k, LPCWSTR s, DWORD r, LPWSTR cls, DWORD opt, REGSAM sam, LPSECURITY_ATTRIBUTES sa, PHKEY res, LPDWORD disp) {
    REGSAM ro = KEY_READ | (sam & KEY_WOW64_RES);
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExW(k, s, 0, ro, res);
    if (disp) *disp = REG_OPENED_EXISTING_KEY;
    if (e == ERROR_SUCCESS) Remember(k, W(s), *res);
    else if ((e = FakeOpen(k, SW(s), e, res)) == ERROR_SUCCESS) {}
    else { InterlockedIncrement(&g_blockedWrites); Warn("blocked RegCreateKeyExW(%s, %s) (key does not exist; not created)", KeyName(k).c_str(), W(s).c_str()); }
    Log("RegCreateKeyExW->open(%s, %s) = %ld", KeyName(k).c_str(), W(s).c_str(), e);
    return e;
}
static LONG WINAPI H_RegCreateKeyA(HKEY k, LPCSTR s, PHKEY res) {
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExA(k, s, 0, KEY_READ, res);
    if (e == ERROR_SUCCESS) Remember(k, A(s), *res);
    else if ((e = FakeOpen(k, SA(s), e, res)) == ERROR_SUCCESS) {}
    else { InterlockedIncrement(&g_blockedWrites); Warn("blocked RegCreateKeyA(%s, %s)", KeyName(k).c_str(), A(s).c_str()); }
    return e;
}
static LONG WINAPI H_RegCreateKeyW(HKEY k, LPCWSTR s, PHKEY res) {
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExW(k, s, 0, KEY_READ, res);
    if (e == ERROR_SUCCESS) Remember(k, W(s), *res);
    else if ((e = FakeOpen(k, SW(s), e, res)) == ERROR_SUCCESS) {}
    else { InterlockedIncrement(&g_blockedWrites); Warn("blocked RegCreateKeyW(%s, %s)", KeyName(k).c_str(), W(s).c_str()); }
    return e;
}
// RegOpenKeyEx with write access would succeed on HKCU; demote to read so a
// later RegSetValue through the handle fails (and is blocked anyway).
static LONG WINAPI H_RegOpenKeyExA(HKEY k, LPCSTR s, DWORD o, REGSAM sam, PHKEY res) {
    REGSAM ro = (sam & kWriteBits) ? (KEY_READ | (sam & KEY_WOW64_RES)) : sam;
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExA(k, s, o, ro, res);
    if (e == ERROR_SUCCESS) Remember(k, A(s), *res);
    else e = FakeOpen(k, SA(s), e, res);
    Log("RegOpenKeyExA(%s, %s, sam=%lx) = %ld", KeyName(k).c_str(), A(s).c_str(), sam, e);
    return e;
}
static LONG WINAPI H_RegOpenKeyExW(HKEY k, LPCWSTR s, DWORD o, REGSAM sam, PHKEY res) {
    REGSAM ro = (sam & kWriteBits) ? (KEY_READ | (sam & KEY_WOW64_RES)) : sam;
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExW(k, s, o, ro, res);
    if (e == ERROR_SUCCESS) Remember(k, W(s), *res);
    else e = FakeOpen(k, SW(s), e, res);
    Log("RegOpenKeyExW(%s, %s, sam=%lx) = %ld", KeyName(k).c_str(), W(s).c_str(), sam, e);
    return e;
}
static LONG WINAPI H_RegOpenKeyA(HKEY k, LPCSTR s, PHKEY res) {
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExA(k, s, 0, KEY_READ, res);
    if (e == ERROR_SUCCESS) Remember(k, A(s), *res);
    else e = FakeOpen(k, SA(s), e, res);
    Log("RegOpenKeyA(%s, %s) = %ld", KeyName(k).c_str(), A(s).c_str(), e);
    return e;
}
static LONG WINAPI H_RegOpenKeyW(HKEY k, LPCWSTR s, PHKEY res) {
    LONG e = IsFake(k) ? ERROR_FILE_NOT_FOUND : RegOpenKeyExW(k, s, 0, KEY_READ, res);
    if (e == ERROR_SUCCESS) Remember(k, W(s), *res);
    else e = FakeOpen(k, SW(s), e, res);
    Log("RegOpenKeyW(%s, %s) = %ld", KeyName(k).c_str(), W(s).c_str(), e);
    return e;
}
// ---- trace-only ----
// ---- read-only value overlay (--reg-override "KEYPATH|VALUE=DATA") ----
// Lets the oracle point an engine at unregistered files (e.g. an L&H voice
// CLSID's MiscInfo\Name -> a custom voice DLL) without touching the registry.
struct Override { std::string key, value, data; };
static std::vector<Override> *g_overrides;
static bool IEq(const std::string &a, const std::string &b) { return _stricmp(a.c_str(), b.c_str()) == 0; }
static const Override *FindOverride(HKEY k, const char *value) {
    if (!g_overrides || g_overrides->empty() || !value) return NULL;
    std::string kn = KeyName(k);
    for (const Override &o : *g_overrides)
        if (IEq(o.key, kn) && IEq(o.value, value)) return &o;
    return NULL;
}
static LONG ApplyOverride(const Override *o, LPDWORD t, LPBYTE d, LPDWORD c) {
    DWORD need = (DWORD)o->data.size() + 1;
    if (t) *t = REG_SZ;
    if (!c) return d ? ERROR_INVALID_PARAMETER : ERROR_SUCCESS;
    if (!d) { *c = need; return ERROR_SUCCESS; }
    if (*c < need) { *c = need; return ERROR_MORE_DATA; }
    memcpy(d, o->data.c_str(), need); *c = need;
    return ERROR_SUCCESS;
}
// Keys that only exist in the overlay (1.2): opening a missing key that has --reg-override values
// returns a private fake handle (an address inside this exe, never a real handle), so an engine can
// be shown e.g. HKCU\Software\L&H\TruVoice\TextToSpeech\Dictionary "ENGLISH" without creating it.
static std::set<HKEY> *g_fakeKeys;
static char g_fakeKeySlots[512];
static volatile LONG g_fakeKeyN = 0;
static bool IsFake(HKEY k) {
    if (!g_fakeKeys) return false;
    EnterCriticalSection(&g_cs); bool f = g_fakeKeys->count(k) != 0; LeaveCriticalSection(&g_cs);
    return f;
}
static bool OverrideKeyExists(const std::string &full) {
    if (!g_overrides) return false;
    for (const Override &o : *g_overrides) {
        if (IEq(o.key, full)) return true;
        if (o.key.size() > full.size() && o.key[full.size()] == '\\' && _strnicmp(o.key.c_str(), full.c_str(), full.size()) == 0) return true;
    }
    return false;
}
static HKEY MakeFake(const std::string &full) {
    LONG n = InterlockedIncrement(&g_fakeKeyN);
    HKEY h = (HKEY)&g_fakeKeySlots[(n * 2) % sizeof g_fakeKeySlots];
    EnterCriticalSection(&g_cs);
    if (!g_fakeKeys) g_fakeKeys = new std::set<HKEY>();
    g_fakeKeys->insert(h);
    (*g_keyNames)[h] = full;
    LeaveCriticalSection(&g_cs);
    Warn("override key %s (not in the registry; read-only overlay)", full.c_str());
    return h;
}
// after a failed open of KEY\sub: a fake handle when the overlay has values at or below it
static LONG FakeOpen(HKEY k, const std::string &sub, LONG err, PHKEY res) {
    if (!res || (err != ERROR_FILE_NOT_FOUND && !IsFake(k))) return err;
    std::string full = KeyName(k) + (sub.empty() ? "" : "\\" + sub);
    if (!OverrideKeyExists(full)) return IsFake(k) ? ERROR_FILE_NOT_FOUND : err;
    *res = MakeFake(full);
    return ERROR_SUCCESS;
}
static void AddOverride(const std::string &spec) {   // "HKCR\CLSID\{..}\MiscInfo|Name=C:\x.dll"
    if (!g_overrides) g_overrides = new std::vector<Override>();
    size_t bar = spec.find('|'), eq = spec.find('=', bar == std::string::npos ? 0 : bar);
    if (bar == std::string::npos || eq == std::string::npos) { fprintf(stderr, "bad --reg-override '%s'\n", spec.c_str()); exit(2); }
    g_overrides->push_back({ spec.substr(0, bar), spec.substr(bar + 1, eq - bar - 1), spec.substr(eq + 1) });
}
static LONG WINAPI H_RegQueryValueExA(HKEY k, LPCSTR n, LPDWORD r, LPDWORD t, LPBYTE d, LPDWORD c) {
    if (const Override *o = FindOverride(k, n)) {
        LONG e = ApplyOverride(o, t, d, c);
        Warn("override RegQueryValueExA(%s, %s) -> %s", KeyName(k).c_str(), A(n).c_str(), o->data.c_str());
        return e;
    }
    if (IsFake(k)) return ERROR_FILE_NOT_FOUND;
    LONG e = RegQueryValueExA(k, n, r, t, d, c);
    if (g_apitrace) {
        std::string v;
        if (e == ERROR_SUCCESS && d && t && (*t == REG_SZ || *t == REG_EXPAND_SZ) && c) v = std::string((char *)d, strnlen((char *)d, *c));
        else if (e == ERROR_SUCCESS && d && t && *t == REG_DWORD) { char b[16]; sprintf_s(b, "0x%lx", *(DWORD *)d); v = b; }
        Log("RegQueryValueExA(%s, %s) = %ld %s", KeyName(k).c_str(), A(n).c_str(), e, v.c_str());
    }
    return e;
}
static LONG WINAPI H_RegQueryValueExW(HKEY k, LPCWSTR n, LPDWORD r, LPDWORD t, LPBYTE d, LPDWORD c) {
    if (IsFake(k)) return ERROR_FILE_NOT_FOUND;
    LONG e = RegQueryValueExW(k, n, r, t, d, c);
    Log("RegQueryValueExW(%s, %s) = %ld", KeyName(k).c_str(), W(n).c_str(), e);
    return e;
}
static LONG WINAPI H_RegEnumKeyExA(HKEY k, DWORD i, LPSTR n, LPDWORD cn, LPDWORD r, LPSTR cl, LPDWORD ccl, PFILETIME ft) {
    if (IsFake(k)) return ERROR_NO_MORE_ITEMS;
    LONG e = RegEnumKeyExA(k, i, n, cn, r, cl, ccl, ft);
    Log("RegEnumKeyExA(%s, %lu) = %ld %s", KeyName(k).c_str(), i, e, e == ERROR_SUCCESS ? A(n).c_str() : "");
    return e;
}
static LONG WINAPI H_RegEnumKeyA(HKEY k, DWORD i, LPSTR n, DWORD cn) {
    if (IsFake(k)) return ERROR_NO_MORE_ITEMS;
    LONG e = RegEnumKeyA(k, i, n, cn);
    Log("RegEnumKeyA(%s, %lu) = %ld %s", KeyName(k).c_str(), i, e, e == ERROR_SUCCESS ? A(n).c_str() : "");
    return e;
}
static LONG WINAPI H_RegEnumValueA(HKEY k, DWORD i, LPSTR n, LPDWORD cn, LPDWORD r, LPDWORD t, LPBYTE d, LPDWORD c) {
    DWORD cn0 = cn ? *cn : 0, c0 = c ? *c : 0;
    if (IsFake(k)) {                                  // the overlay's values of this key, in order
        std::string kn = KeyName(k);
        DWORD idx = 0;
        for (const Override &o : *g_overrides) {
            if (!IEq(o.key, kn)) continue;
            if (idx++ != i) continue;
            if (!n || !cn || *cn <= o.value.size()) { if (cn) *cn = (DWORD)o.value.size() + 1; return ERROR_MORE_DATA; }
            memcpy(n, o.value.c_str(), o.value.size() + 1); *cn = (DWORD)o.value.size();
            return ApplyOverride(&o, t, d, c);
        }
        return ERROR_NO_MORE_ITEMS;
    }
    LONG e = RegEnumValueA(k, i, n, cn, r, t, d, c);
    if (e == ERROR_MORE_DATA && n && cn && g_overrides && !g_overrides->empty()) {
        // the real data did not fit; fetch just the name and see whether we override it
        DWORD cn2 = cn0;
        if (RegEnumValueA(k, i, n, &cn2, NULL, NULL, NULL, NULL) == ERROR_SUCCESS) {
            if (const Override *o = FindOverride(k, n)) {
                *cn = cn2; if (c) *c = c0;
                e = ApplyOverride(o, t, d, c);
                Warn("override RegEnumValueA(%s, %s) -> %s", KeyName(k).c_str(), n, o->data.c_str());
            }
        }
    } else if (e == ERROR_SUCCESS && n) {
        if (const Override *o = FindOverride(k, n)) {
            if (c) *c = c0;
            e = ApplyOverride(o, t, d, c);
            Warn("override RegEnumValueA(%s, %s) -> %s", KeyName(k).c_str(), n, o->data.c_str());
        }
    }
    Log("RegEnumValueA(%s, %lu) = %ld %s", KeyName(k).c_str(), i, e, e == ERROR_SUCCESS ? A(n).c_str() : "");
    return e;
}
static LONG WINAPI H_RegCloseKey(HKEY k) {
    if (IsFake(k)) {
        EnterCriticalSection(&g_cs); g_fakeKeys->erase(k); LeaveCriticalSection(&g_cs);
        return ERROR_SUCCESS;
    }
    return RegCloseKey(k);
}
static LONG WINAPI H_RegQueryInfoKeyA(HKEY k, LPSTR cl, LPDWORD ccl, LPDWORD r, LPDWORD nsub, LPDWORD maxsub, LPDWORD maxcl,
                                      LPDWORD nval, LPDWORD maxname, LPDWORD maxdata, LPDWORD sd, PFILETIME ft) {
    if (IsFake(k)) {
        DWORD n = 0, mn = 0, md = 0;
        std::string kn = KeyName(k);
        for (const Override &o : *g_overrides)
            if (IEq(o.key, kn)) { n++; mn = max(mn, (DWORD)o.value.size()); md = max(md, (DWORD)o.data.size() + 1); }
        if (cl && ccl && *ccl) cl[0] = 0;
        if (ccl) *ccl = 0;
        if (nsub) *nsub = 0;
        if (maxsub) *maxsub = 0;
        if (maxcl) *maxcl = 0;
        if (nval) *nval = n;
        if (maxname) *maxname = mn;
        if (maxdata) *maxdata = md;
        if (sd) *sd = 0;
        if (ft) { ft->dwLowDateTime = 0; ft->dwHighDateTime = 0; }
        return ERROR_SUCCESS;
    }
    return RegQueryInfoKeyA(k, cl, ccl, r, nsub, maxsub, maxcl, nval, maxname, maxdata, sd, ft);
}
static HMODULE WINAPI H_LoadLibraryA(LPCSTR s) { HMODULE h = LoadLibraryA(s); Log("LoadLibraryA(%s) = %p err=%lu", A(s).c_str(), h, h ? 0 : GetLastError()); return h; }
static HMODULE WINAPI H_LoadLibraryW(LPCWSTR s) { HMODULE h = LoadLibraryW(s); Log("LoadLibraryW(%s) = %p", W(s).c_str(), h); return h; }
static HMODULE WINAPI H_LoadLibraryExA(LPCSTR s, HANDLE f, DWORD fl) { HMODULE h = LoadLibraryExA(s, f, fl); Log("LoadLibraryExA(%s) = %p", A(s).c_str(), h); return h; }

// ---- file overlay / sandbox (--overlay FROM=TO, --sandbox) ----
// Paths are compared case-insensitively on directory boundaries after GetFullPathNameW.
// A redirected ANSI call is re-issued through the wide API (CreateFileW, _wfopen of
// msvcrt.dll itself, ...), so overlay targets may be any Unicode path; OpenFile/_lopen/
// _lcreat have no wide form and need an ANSI-representable (or 8.3) target.
struct FileOverlay { std::wstring from, to; };
static std::vector<FileOverlay> *g_fileOverlays;
static bool g_sandbox = false;
static int  g_msgbox = 0;                  // 0 = leave MessageBox alone, 1 = answer yes/ok, 2 = answer no/cancel
static volatile LONG g_blockedFileWrites = 0, g_msgboxCount = 0;
static std::vector<std::string> *g_fileLog;   // JSON objects (overlay hits, blocked writes, message boxes)

static std::wstring g_tempDirW;            // --temp-dir: where msvcrt tmpnam() names point (sandbox-writable)
static char g_tempDirA[MAX_PATH];
static volatile LONG g_tmpSeq = 0;
static bool FileHooksOn() { return g_apitrace || g_sandbox || !g_tempDirW.empty() || (g_fileOverlays && !g_fileOverlays->empty()); }

static std::string JStr(const std::string &s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += (char)c; }
        else if (c < 0x20) { char b[8]; sprintf_s(b, "\\u%04x", c); o += b; }
        else o += (char)c;
    }
    return o + "\"";
}
static void FileEvent(const char *op, const std::wstring &path, const std::wstring &use, const char *action) {
    EnterCriticalSection(&g_cs);
    if (!g_fileLog) g_fileLog = new std::vector<std::string>();
    if (g_fileLog->size() < 2000)
        g_fileLog->push_back(std::string("{\"op\":\"") + op + "\",\"action\":\"" + action + "\",\"path\":" + JStr(W(path.c_str())) +
                             ",\"use\":" + JStr(W(use.c_str())) + "}");
    LeaveCriticalSection(&g_cs);
}
static std::wstring AcpToW(LPCSTR s) {
    if (!s) return std::wstring();
    int n = MultiByteToWideChar(CP_ACP, 0, s, -1, NULL, 0);
    std::wstring w(n > 0 ? n - 1 : 0, L'\0');
    if (n > 1) MultiByteToWideChar(CP_ACP, 0, s, -1, &w[0], n);
    return w;
}
// ANSI form of a wide path (the 8.3 short form when the long one is not representable).
static bool WToAcp(const std::wstring &w, std::string *out) {
    BOOL bad = FALSE;
    int n = WideCharToMultiByte(CP_ACP, WC_NO_BEST_FIT_CHARS, w.c_str(), -1, NULL, 0, NULL, &bad);
    if (n > 0 && !bad) {
        out->assign(n - 1, '\0');
        WideCharToMultiByte(CP_ACP, WC_NO_BEST_FIT_CHARS, w.c_str(), -1, &(*out)[0], n, NULL, NULL);
        return true;
    }
    wchar_t sp[MAX_PATH * 2];
    DWORD k = GetShortPathNameW(w.c_str(), sp, MAX_PATH * 2);
    if (!k || k >= MAX_PATH * 2) return false;
    bad = FALSE;
    n = WideCharToMultiByte(CP_ACP, WC_NO_BEST_FIT_CHARS, sp, -1, NULL, 0, NULL, &bad);
    if (n <= 0 || bad) return false;
    out->assign(n - 1, '\0');
    WideCharToMultiByte(CP_ACP, WC_NO_BEST_FIT_CHARS, sp, -1, &(*out)[0], n, NULL, NULL);
    return true;
}
static std::wstring NormPath(const std::wstring &p) {
    wchar_t buf[MAX_PATH * 4];
    DWORD n = GetFullPathNameW(p.c_str(), MAX_PATH * 4, buf, NULL);
    std::wstring r = (n && n < MAX_PATH * 4) ? std::wstring(buf, n) : p;
    for (auto &c : r) if (c == L'/') c = L'\\';
    while (r.size() > 3 && r.back() == L'\\') r.pop_back();
    return r;
}
static bool UnderPrefix(const std::wstring &full, const std::wstring &prefix, std::wstring *rest) {
    if (prefix.empty() || full.size() < prefix.size()) return false;
    if (_wcsnicmp(full.c_str(), prefix.c_str(), prefix.size()) != 0) return false;
    if (full.size() > prefix.size() && full[prefix.size()] != L'\\') return false;
    if (rest) *rest = full.substr(prefix.size());
    return true;
}
static bool IsDevicePath(const std::wstring &p) {
    return p.size() >= 4 && p[0] == L'\\' && p[1] == L'\\' && (p[2] == L'.' || p[2] == L'?') && p[3] == L'\\';
}
static void AddFileOverlay(const std::string &specUtf8) {    // "FROM=TO" (UTF-8)
    if (!g_fileOverlays) g_fileOverlays = new std::vector<FileOverlay>();
    size_t eq = specUtf8.find('=');
    if (eq == std::string::npos || eq == 0 || eq + 1 >= specUtf8.size()) {
        fprintf(stderr, "bad --overlay '%s' (need FROM=TO)\n", specUtf8.c_str()); exit(2);
    }
    auto u2w = [](const std::string &s) {
        int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, NULL, 0);
        std::wstring w(n > 0 ? n - 1 : 0, L'\0');
        if (n > 1) MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, &w[0], n);
        return w;
    };
    g_fileOverlays->push_back({ NormPath(u2w(specUtf8.substr(0, eq))), NormPath(u2w(specUtf8.substr(eq + 1))) });
}
static bool PathExists(const std::wstring &p) { return GetFileAttributesW(p.c_str()) != INVALID_FILE_ATTRIBUTES; }
// Create the missing parent folders of `target` (an overlay target: `root` itself, a file or a
// folder, or something below it). Only folders from root's parent downwards are created, and
// never `target` itself (the engine call creates that: a file, or a folder by CreateDirectory).
static void EnsureParents(const std::wstring &root, const std::wstring &target) {
    size_t top = root.find_last_of(L'\\');
    if (top == std::wstring::npos) return;
    size_t last = target.find_last_of(L'\\');
    if (last == std::wstring::npos || last < top) return;
    for (size_t i = top; i <= last; i++)
        if (i == last || target[i] == L'\\') {
            std::wstring d = target.substr(0, i);
            if (d.size() > 3) CreateDirectoryW(d.c_str(), NULL);
        }
}
// Decide which path an engine file call uses. false = blocked by the sandbox.
// `dirTarget`: the call creates/removes the path itself (CreateDirectory), so only its parents are made.
static bool ResolvePath(const char *op, const std::wstring &path, bool write, std::wstring *use, bool *changed) {
    *use = path; *changed = false;
    if (!g_tempDirW.empty() && !path.empty() && UnderPrefix(NormPath(path), g_tempDirW, NULL)) return true;
    if (path.empty() || IsDevicePath(path) || !g_fileOverlays) {
        if (write && g_sandbox && !path.empty() && !IsDevicePath(path)) goto blocked;
        return true;
    }
    {
        std::wstring full = NormPath(path), rest;
        for (const FileOverlay &ov : *g_fileOverlays) {
            if (UnderPrefix(full, ov.to, NULL)) return true;      // already inside an overlay target
            if (!UnderPrefix(full, ov.from, &rest)) continue;
            std::wstring target = ov.to + rest;
            if (write) {
                EnsureParents(ov.to, target);
                *use = target; *changed = true;
                FileEvent(op, path, target, "overlay");
                Log("%s overlay %s -> %s", op, W(path.c_str()).c_str(), W(target.c_str()).c_str());
                return true;
            }
            if (PathExists(target)) {
                *use = target; *changed = true;
                FileEvent(op, path, target, "overlay");
                Log("%s overlay %s -> %s", op, W(path.c_str()).c_str(), W(target.c_str()).c_str());
                return true;
            }
            FileEvent(op, path, path, "read-original");
            return true;                                        // read: overlay copy absent -> original
        }
    }
    if (!write || !g_sandbox) return true;
blocked:
    InterlockedIncrement(&g_blockedFileWrites);
    FileEvent(op, path, L"", "blocked");
    Warn("[fileguard] blocked %s(%s)", op, W(path.c_str()).c_str());
    return false;
}
static bool ResolveA(const char *op, LPCSTR s, bool write, std::wstring *use, bool *changed) {
    return ResolvePath(op, AcpToW(s), write, use, changed);
}
static const DWORD kFileWriteBits = GENERIC_WRITE | GENERIC_ALL | FILE_WRITE_DATA | FILE_APPEND_DATA | DELETE |
                                    FILE_WRITE_ATTRIBUTES | FILE_WRITE_EA | WRITE_DAC | WRITE_OWNER;
static bool CreateIsWrite(DWORD acc, DWORD disp, const std::wstring &p) {
    if (acc & kFileWriteBits) return true;
    if (disp == CREATE_NEW || disp == CREATE_ALWAYS || disp == TRUNCATE_EXISTING) return true;
    if (disp == OPEN_ALWAYS && !PathExists(p)) return true;
    return false;
}
static HANDLE WINAPI H_CreateFileA(LPCSTR s, DWORD a, DWORD sh, LPSECURITY_ATTRIBUTES sa, DWORD cd, DWORD fl, HANDLE t) {
    std::wstring use; bool ch;
    std::wstring ws = AcpToW(s);
    if (!ResolvePath("CreateFileA", ws, CreateIsWrite(a, cd, ws), &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return INVALID_HANDLE_VALUE; }
    HANDLE h = ch ? CreateFileW(use.c_str(), a, sh, sa, cd, fl, t) : CreateFileA(s, a, sh, sa, cd, fl, t);
    DWORD err = h == INVALID_HANDLE_VALUE ? GetLastError() : 0;
    Log("CreateFileA(%s, acc=%lx, disp=%lu) = %p err=%lu", A(s).c_str(), a, cd, h, err);
    SetLastError(err);
    return h;
}
static HANDLE WINAPI H_CreateFileW(LPCWSTR s, DWORD a, DWORD sh, LPSECURITY_ATTRIBUTES sa, DWORD cd, DWORD fl, HANDLE t) {
    std::wstring use; bool ch;
    std::wstring ws = s ? s : L"";
    if (!ResolvePath("CreateFileW", ws, CreateIsWrite(a, cd, ws), &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return INVALID_HANDLE_VALUE; }
    HANDLE h = CreateFileW(ch ? use.c_str() : s, a, sh, sa, cd, fl, t);
    DWORD err = h == INVALID_HANDLE_VALUE ? GetLastError() : 0;
    Log("CreateFileW(%s, acc=%lx, disp=%lu) = %p err=%lu", W(s).c_str(), a, cd, h, err);
    SetLastError(err);
    return h;
}
static HFILE WINAPI H_OpenFile(LPCSTR s, LPOFSTRUCT o, UINT st) {
    if (st & OF_PARSE) return OpenFile(s, o, st);
    bool write = (st & (OF_WRITE | OF_READWRITE | OF_CREATE | OF_DELETE)) != 0;
    std::wstring use; bool ch;
    if (!ResolveA("OpenFile", s, write, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); if (o) o->nErrCode = ERROR_ACCESS_DENIED; return HFILE_ERROR; }
    std::string a;
    if (ch && !WToAcp(use, &a)) { Warn("[fileguard] overlay target not ANSI-representable: %s", W(use.c_str()).c_str()); SetLastError(ERROR_PATH_NOT_FOUND); return HFILE_ERROR; }
    HFILE h = OpenFile(ch ? a.c_str() : s, o, st);
    Log("OpenFile(%s, style=%x) = %d", A(s).c_str(), st, h);
    return h;
}
static HFILE WINAPI H__lopen(LPCSTR s, int mode) {
    std::wstring use; bool ch; std::string a;
    if (!ResolveA("_lopen", s, (mode & (OF_WRITE | OF_READWRITE)) != 0, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return HFILE_ERROR; }
    if (ch && !WToAcp(use, &a)) { SetLastError(ERROR_PATH_NOT_FOUND); return HFILE_ERROR; }
    return _lopen(ch ? a.c_str() : s, mode);
}
static HFILE WINAPI H__lcreat(LPCSTR s, int attr) {
    std::wstring use; bool ch; std::string a;
    if (!ResolveA("_lcreat", s, true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return HFILE_ERROR; }
    if (ch && !WToAcp(use, &a)) { SetLastError(ERROR_PATH_NOT_FOUND); return HFILE_ERROR; }
    return _lcreat(ch ? a.c_str() : s, attr);
}
static BOOL WINAPI H_CreateDirectoryA(LPCSTR s, LPSECURITY_ATTRIBUTES sa) {
    std::wstring use; bool ch;
    if (!ResolveA("CreateDirectoryA", s, true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return ch ? CreateDirectoryW(use.c_str(), sa) : CreateDirectoryA(s, sa);
}
static BOOL WINAPI H_CreateDirectoryW(LPCWSTR s, LPSECURITY_ATTRIBUTES sa) {
    std::wstring use; bool ch;
    if (!ResolvePath("CreateDirectoryW", s ? s : L"", true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return CreateDirectoryW(ch ? use.c_str() : s, sa);
}
static BOOL WINAPI H_RemoveDirectoryA(LPCSTR s) {
    std::wstring use; bool ch;
    if (!ResolveA("RemoveDirectoryA", s, true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return ch ? RemoveDirectoryW(use.c_str()) : RemoveDirectoryA(s);
}
static BOOL WINAPI H_DeleteFileA(LPCSTR s) {
    std::wstring use; bool ch;
    if (!ResolveA("DeleteFileA", s, true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return ch ? DeleteFileW(use.c_str()) : DeleteFileA(s);
}
static BOOL WINAPI H_DeleteFileW(LPCWSTR s) {
    std::wstring use; bool ch;
    if (!ResolvePath("DeleteFileW", s ? s : L"", true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return DeleteFileW(ch ? use.c_str() : s);
}
static BOOL WINAPI H_MoveFileA(LPCSTR s, LPCSTR d) {
    std::wstring us, ud; bool cs, cd;
    if (!ResolveA("MoveFileA", s, true, &us, &cs) || !ResolveA("MoveFileA", d, true, &ud, &cd)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return (cs || cd) ? MoveFileW(us.c_str(), ud.c_str()) : MoveFileA(s, d);
}
static BOOL WINAPI H_MoveFileExA(LPCSTR s, LPCSTR d, DWORD fl) {
    std::wstring us, ud; bool cs, cd = false;
    if (!ResolveA("MoveFileExA", s, true, &us, &cs) || (d && !ResolveA("MoveFileExA", d, true, &ud, &cd))) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return (cs || cd) ? MoveFileExW(us.c_str(), d ? ud.c_str() : NULL, fl) : MoveFileExA(s, d, fl);
}
static BOOL WINAPI H_CopyFileA(LPCSTR s, LPCSTR d, BOOL f) {
    std::wstring us, ud; bool cs, cd;
    if (!ResolveA("CopyFileA", s, false, &us, &cs) || !ResolveA("CopyFileA", d, true, &ud, &cd)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return (cs || cd) ? CopyFileW(us.c_str(), ud.c_str(), f) : CopyFileA(s, d, f);
}
static DWORD WINAPI H_GetFileAttributesA(LPCSTR s) {
    std::wstring use; bool ch;
    ResolveA("GetFileAttributesA", s, false, &use, &ch);
    return ch ? GetFileAttributesW(use.c_str()) : GetFileAttributesA(s);
}
static DWORD WINAPI H_GetFileAttributesW(LPCWSTR s) {
    std::wstring use; bool ch;
    ResolvePath("GetFileAttributesW", s ? s : L"", false, &use, &ch);
    return GetFileAttributesW(ch ? use.c_str() : s);
}
static BOOL WINAPI H_SetFileAttributesA(LPCSTR s, DWORD at) {
    std::wstring use; bool ch;
    if (!ResolveA("SetFileAttributesA", s, true, &use, &ch)) { SetLastError(ERROR_ACCESS_DENIED); return FALSE; }
    return ch ? SetFileAttributesW(use.c_str(), at) : SetFileAttributesA(s, at);
}
static HANDLE WINAPI H_FindFirstFileA(LPCSTR s, LPWIN32_FIND_DATAA fd) {
    // a pattern "DIR\*.x": use the overlay folder when it exists (reads never merge the two)
    std::string pat = s ? s : "";
    size_t sl = pat.find_last_of("\\/");
    if (sl != std::string::npos && g_fileOverlays && !g_fileOverlays->empty()) {
        std::wstring use; bool ch;
        ResolveA("FindFirstFileA", pat.substr(0, sl).c_str(), false, &use, &ch);
        std::string a;
        if (ch && WToAcp(use, &a)) return FindFirstFileA((a + pat.substr(sl)).c_str(), fd);
    }
    return FindFirstFileA(s, fd);
}

// msvcrt.dll file functions: a redirected call goes to msvcrt.dll's own wide variant, so the
// FILE* / descriptor belongs to the CRT the engine uses (our exe has its own static CRT).
typedef FILE *(__cdecl *PFN_wfopen)(const wchar_t *, const wchar_t *);
typedef FILE *(__cdecl *PFN_fopen)(const char *, const char *);
typedef int(__cdecl *PFN_wopen)(const wchar_t *, int, ...);
typedef int(__cdecl *PFN_open)(const char *, int, ...);
typedef int(__cdecl *PFN_wpath)(const wchar_t *);
typedef int(__cdecl *PFN_path)(const char *);
typedef int(__cdecl *PFN_wpath2)(const wchar_t *, const wchar_t *);
typedef int(__cdecl *PFN_path2)(const char *, const char *);
typedef int(__cdecl *PFN_waccess)(const wchar_t *, int);
typedef int(__cdecl *PFN_access)(const char *, int);
typedef int *(__cdecl *PFN_errno)(void);
static HMODULE g_msvcrt;
template <class T> static T Crt(const char *name) {
    if (!g_msvcrt) g_msvcrt = LoadLibraryA("msvcrt.dll");
    return (T)GetProcAddress(g_msvcrt, name);
}
static void CrtErr(int e) { PFN_errno f = Crt<PFN_errno>("_errno"); if (f) *f() = e; }
static std::wstring WMode(const char *m) { return AcpToW(m ? m : "r"); }
static bool ModeWrites(const char *m) { return m && (strchr(m, 'w') || strchr(m, 'a') || strchr(m, '+')); }
static FILE *__cdecl H_fopen(const char *s, const char *m) {
    std::wstring use; bool ch;
    if (!ResolveA("fopen", s, ModeWrites(m), &use, &ch)) { CrtErr(13); return NULL; }
    FILE *f = ch ? Crt<PFN_wfopen>("_wfopen")(use.c_str(), WMode(m).c_str()) : Crt<PFN_fopen>("fopen")(s, m);
    Log("fopen(%s, %s) = %p", A(s).c_str(), m ? m : "", f);
    return f;
}
static FILE *__cdecl H__wfopen(const wchar_t *s, const wchar_t *m) {
    std::wstring use; bool ch;
    std::string ma = W(m);
    if (!ResolvePath("_wfopen", s ? s : L"", ModeWrites(ma.c_str()), &use, &ch)) { CrtErr(13); return NULL; }
    return Crt<PFN_wfopen>("_wfopen")(ch ? use.c_str() : s, m);
}
static int __cdecl H__open(const char *s, int fl, int pm) {
    std::wstring use; bool ch;
    bool write = (fl & (0x0001 | 0x0002 | 0x0100 | 0x0200 | 0x0008)) != 0;   // _O_WRONLY|_O_RDWR|_O_CREAT|_O_TRUNC|_O_APPEND
    if (!ResolveA("_open", s, write, &use, &ch)) { CrtErr(13); return -1; }
    return ch ? Crt<PFN_wopen>("_wopen")(use.c_str(), fl, pm) : Crt<PFN_open>("_open")(s, fl, pm);
}
#define CRT_PATH_HOOK(name, wname, write)                                                     \
    static int __cdecl H_##name(const char *s) {                                              \
        std::wstring use; bool ch;                                                            \
        if (!ResolveA(#name, s, write, &use, &ch)) { CrtErr(13); return -1; }                 \
        return ch ? Crt<PFN_wpath>(wname)(use.c_str()) : Crt<PFN_path>(#name)(s);              \
    }
CRT_PATH_HOOK(_mkdir, "_wmkdir", true)
CRT_PATH_HOOK(_rmdir, "_wrmdir", true)
CRT_PATH_HOOK(remove, "_wremove", true)
CRT_PATH_HOOK(_unlink, "_wunlink", true)
static int __cdecl H_rename(const char *s, const char *d) {
    std::wstring us, ud; bool cs, cd;
    if (!ResolveA("rename", s, true, &us, &cs) || !ResolveA("rename", d, true, &ud, &cd)) { CrtErr(13); return -1; }
    return (cs || cd) ? Crt<PFN_wpath2>("_wrename")(us.c_str(), ud.c_str()) : Crt<PFN_path2>("rename")(s, d);
}
// tmpnam(): L&H ttsdct32.dll (GenerateUDct) asks for "\sXXX." scratch names in the root of the
// current drive and keeps them in 56-byte buffers (0x6209fe20, 0x6209fe58). With --temp-dir the
// names point into that folder instead (only when they fit in 55 characters).
typedef char *(__cdecl *PFN_tmpnam)(char *);
static char *__cdecl H_tmpnam(char *buf) {
    if (!g_tempDirA[0]) return Crt<PFN_tmpnam>("tmpnam")(buf);
    static char sbuf[MAX_PATH];
    char name[MAX_PATH];
    sprintf_s(name, "%s\\s%lx.tmp", g_tempDirA, (unsigned long)InterlockedIncrement(&g_tmpSeq));
    if (strlen(name) > 55) return Crt<PFN_tmpnam>("tmpnam")(buf);
    char *dst = buf ? buf : sbuf;
    strcpy(dst, name);
    Log("tmpnam -> %s", dst);
    return dst;
}
static void SetTempDir(const std::string &utf8) {
    int n = MultiByteToWideChar(CP_UTF8, 0, utf8.c_str(), -1, NULL, 0);
    std::wstring w(n > 0 ? n - 1 : 0, L'\0');
    if (n > 1) MultiByteToWideChar(CP_UTF8, 0, utf8.c_str(), -1, &w[0], n);
    CreateDirectoryW(w.c_str(), NULL);
    g_tempDirW = NormPath(w);
    std::string a;
    if (!WToAcp(g_tempDirW, &a) || a.size() >= MAX_PATH) { fprintf(stderr, "--temp-dir %s: not ANSI-representable\n", utf8.c_str()); exit(2); }
    strcpy_s(g_tempDirA, a.c_str());
}
static int __cdecl H__access(const char *s, int mode) {
    std::wstring use; bool ch;
    if (!ResolveA("_access", s, (mode & 2) != 0, &use, &ch)) { CrtErr(13); return -1; }
    return ch ? Crt<PFN_waccess>("_waccess")(use.c_str(), mode) : Crt<PFN_access>("_access")(s, mode);
}

// ---- UI suppression (--msgbox yes|no) ----
static int MsgAnswer(UINT type) {
    switch (type & 0xF) {
    case MB_OKCANCEL:          return g_msgbox == 1 ? IDOK : IDCANCEL;
    case MB_ABORTRETRYIGNORE:  return g_msgbox == 1 ? IDIGNORE : IDABORT;
    case MB_YESNOCANCEL:       return g_msgbox == 1 ? IDYES : IDCANCEL;
    case MB_YESNO:             return g_msgbox == 1 ? IDYES : IDNO;
    case MB_RETRYCANCEL:       return IDCANCEL;
    case 6 /*MB_CANCELTRYCONTINUE*/: return g_msgbox == 1 ? 11 /*IDCONTINUE*/ : IDCANCEL;
    }
    return IDOK;
}
static void MsgEvent(const std::string &cap, const std::string &txt, UINT type, int ans) {
    InterlockedIncrement(&g_msgboxCount);
    Warn("[msgbox] \"%s\": \"%s\" -> %d", cap.c_str(), txt.c_str(), ans);
    EnterCriticalSection(&g_cs);
    if (!g_fileLog) g_fileLog = new std::vector<std::string>();
    if (g_fileLog->size() < 2000) {
        char b[64]; sprintf_s(b, ",\"type\":%u,\"answer\":%d}", type, ans);
        g_fileLog->push_back("{\"op\":\"MessageBox\",\"action\":\"answered\",\"caption\":" + JStr(cap) + ",\"text\":" + JStr(txt) + b);
    }
    LeaveCriticalSection(&g_cs);
}
static int WINAPI H_MessageBoxA(HWND h, LPCSTR t, LPCSTR c, UINT ty) {
    if (!g_msgbox) return MessageBoxA(h, t, c, ty);
    int a = MsgAnswer(ty); MsgEvent(W(AcpToW(c).c_str()), W(AcpToW(t).c_str()), ty, a); return a;
}
static int WINAPI H_MessageBoxW(HWND h, LPCWSTR t, LPCWSTR c, UINT ty) {
    if (!g_msgbox) return MessageBoxW(h, t, c, ty);
    int a = MsgAnswer(ty); MsgEvent(W(c), W(t), ty, a); return a;
}
static int WINAPI H_MessageBoxExA(HWND h, LPCSTR t, LPCSTR c, UINT ty, WORD l) {
    if (!g_msgbox) return MessageBoxExA(h, t, c, ty, l);
    int a = MsgAnswer(ty); MsgEvent(W(AcpToW(c).c_str()), W(AcpToW(t).c_str()), ty, a); return a;
}
static int WINAPI H_MessageBoxExW(HWND h, LPCWSTR t, LPCWSTR c, UINT ty, WORD l) {
    if (!g_msgbox) return MessageBoxExW(h, t, c, ty, l);
    int a = MsgAnswer(ty); MsgEvent(W(c), W(t), ty, a); return a;
}

static HRESULT WINAPI H_CoCreateInstance(REFCLSID c, LPUNKNOWN o, DWORD ctx, REFIID iid, LPVOID *pv) {
    HRESULT hr = CoCreateInstance(c, o, ctx, iid, pv);
    wchar_t g[64], i[64];
    StringFromGUID2(c, g, 64); StringFromGUID2(iid, i, 64);
    Log("CoCreateInstance(%s, ctx=%lx, iid=%s) = 0x%08lx", W(g).c_str(), ctx, W(i).c_str(), (unsigned long)hr);
    return hr;
}

// hook classes: when each hook is installed
enum { HK_ALWAYS = 0, HK_TRACE = 1, HK_FILE = 2, HK_MSGBOX = 3 };
struct HookDef { const char *dll; const char *fn; void *repl; int cls; };
static const HookDef kHooks[] = {
    { "ADVAPI32.dll", "RegSetValueExA", (void *)H_RegSetValueExA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegSetValueExW", (void *)H_RegSetValueExW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegSetValueA", (void *)H_RegSetValueA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegSetValueW", (void *)H_RegSetValueW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegDeleteKeyA", (void *)H_RegDeleteKeyA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegDeleteKeyW", (void *)H_RegDeleteKeyW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegDeleteValueA", (void *)H_RegDeleteValueA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegDeleteValueW", (void *)H_RegDeleteValueW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegCreateKeyExA", (void *)H_RegCreateKeyExA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegCreateKeyExW", (void *)H_RegCreateKeyExW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegCreateKeyA", (void *)H_RegCreateKeyA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegCreateKeyW", (void *)H_RegCreateKeyW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegOpenKeyExA", (void *)H_RegOpenKeyExA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegOpenKeyExW", (void *)H_RegOpenKeyExW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegOpenKeyA", (void *)H_RegOpenKeyA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegOpenKeyW", (void *)H_RegOpenKeyW, HK_ALWAYS },
    { "ADVAPI32.dll", "RegQueryValueExA", (void *)H_RegQueryValueExA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegQueryValueExW", (void *)H_RegQueryValueExW, HK_TRACE },
    { "ADVAPI32.dll", "RegEnumKeyExA", (void *)H_RegEnumKeyExA, HK_TRACE },
    { "ADVAPI32.dll", "RegEnumKeyA", (void *)H_RegEnumKeyA, HK_TRACE },
    { "ADVAPI32.dll", "RegEnumValueA", (void *)H_RegEnumValueA, HK_ALWAYS },
    { "ADVAPI32.dll", "RegCloseKey", (void *)H_RegCloseKey, HK_ALWAYS },
    { "ADVAPI32.dll", "RegQueryInfoKeyA", (void *)H_RegQueryInfoKeyA, HK_ALWAYS },
    { "KERNEL32.dll", "LoadLibraryA", (void *)H_LoadLibraryA, HK_TRACE },
    { "KERNEL32.dll", "LoadLibraryW", (void *)H_LoadLibraryW, HK_TRACE },
    { "KERNEL32.dll", "LoadLibraryExA", (void *)H_LoadLibraryExA, HK_TRACE },
    { "ole32.dll", "CoCreateInstance", (void *)H_CoCreateInstance, HK_TRACE },
    // file overlay / sandbox (also the --apitrace file log)
    { "KERNEL32.dll", "CreateFileA", (void *)H_CreateFileA, HK_FILE },
    { "KERNEL32.dll", "CreateFileW", (void *)H_CreateFileW, HK_FILE },
    { "KERNEL32.dll", "OpenFile", (void *)H_OpenFile, HK_FILE },
    { "KERNEL32.dll", "_lopen", (void *)H__lopen, HK_FILE },
    { "KERNEL32.dll", "_lcreat", (void *)H__lcreat, HK_FILE },
    { "KERNEL32.dll", "CreateDirectoryA", (void *)H_CreateDirectoryA, HK_FILE },
    { "KERNEL32.dll", "CreateDirectoryW", (void *)H_CreateDirectoryW, HK_FILE },
    { "KERNEL32.dll", "RemoveDirectoryA", (void *)H_RemoveDirectoryA, HK_FILE },
    { "KERNEL32.dll", "DeleteFileA", (void *)H_DeleteFileA, HK_FILE },
    { "KERNEL32.dll", "DeleteFileW", (void *)H_DeleteFileW, HK_FILE },
    { "KERNEL32.dll", "MoveFileA", (void *)H_MoveFileA, HK_FILE },
    { "KERNEL32.dll", "MoveFileExA", (void *)H_MoveFileExA, HK_FILE },
    { "KERNEL32.dll", "CopyFileA", (void *)H_CopyFileA, HK_FILE },
    { "KERNEL32.dll", "GetFileAttributesA", (void *)H_GetFileAttributesA, HK_FILE },
    { "KERNEL32.dll", "GetFileAttributesW", (void *)H_GetFileAttributesW, HK_FILE },
    { "KERNEL32.dll", "SetFileAttributesA", (void *)H_SetFileAttributesA, HK_FILE },
    { "KERNEL32.dll", "FindFirstFileA", (void *)H_FindFirstFileA, HK_FILE },
    { "MSVCRT.dll", "fopen", (void *)H_fopen, HK_FILE },
    { "MSVCRT.dll", "_wfopen", (void *)H__wfopen, HK_FILE },
    { "MSVCRT.dll", "_open", (void *)H__open, HK_FILE },
    { "MSVCRT.dll", "_mkdir", (void *)H__mkdir, HK_FILE },
    { "MSVCRT.dll", "_rmdir", (void *)H__rmdir, HK_FILE },
    { "MSVCRT.dll", "remove", (void *)H_remove, HK_FILE },
    { "MSVCRT.dll", "_unlink", (void *)H__unlink, HK_FILE },
    { "MSVCRT.dll", "rename", (void *)H_rename, HK_FILE },
    { "MSVCRT.dll", "_access", (void *)H__access, HK_FILE },
    { "MSVCRT.dll", "tmpnam", (void *)H_tmpnam, HK_FILE },
    // UI suppression
    { "USER32.dll", "MessageBoxA", (void *)H_MessageBoxA, HK_MSGBOX },
    { "USER32.dll", "MessageBoxW", (void *)H_MessageBoxW, HK_MSGBOX },
    { "USER32.dll", "MessageBoxExA", (void *)H_MessageBoxExA, HK_MSGBOX },
    { "USER32.dll", "MessageBoxExW", (void *)H_MessageBoxExW, HK_MSGBOX },
};
static bool HookEnabled(int cls) {
    switch (cls) {
    case HK_ALWAYS: return true;
    case HK_TRACE: return g_apitrace;
    case HK_FILE: return FileHooksOn();
    case HK_MSGBOX: return g_msgbox != 0;
    }
    return false;
}

static int PatchModule(HMODULE mod) {
    BYTE *base = (BYTE *)mod;
    IMAGE_DOS_HEADER *dos = (IMAGE_DOS_HEADER *)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return 0;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    IMAGE_DATA_DIRECTORY &dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return 0;
    int n = 0;
    for (IMAGE_IMPORT_DESCRIPTOR *imp = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress); imp->Name; imp++) {
        const char *dll = (const char *)(base + imp->Name);
        if (!imp->OriginalFirstThunk) continue;   // need the name table
        IMAGE_THUNK_DATA *thunk = (IMAGE_THUNK_DATA *)(base + imp->FirstThunk);
        IMAGE_THUNK_DATA *names = (IMAGE_THUNK_DATA *)(base + imp->OriginalFirstThunk);
        for (int i = 0; names[i].u1.AddressOfData; i++) {
            if (IMAGE_SNAP_BY_ORDINAL(names[i].u1.Ordinal)) continue;
            const char *fn = (const char *)((IMAGE_IMPORT_BY_NAME *)(base + names[i].u1.AddressOfData))->Name;
            for (const HookDef &h : kHooks) {
                if (!HookEnabled(h.cls)) continue;
                if (_stricmp(dll, h.dll) || strcmp(fn, h.fn)) continue;
                DWORD old;
                if (VirtualProtect(&thunk[i].u1.Function, sizeof(DWORD), PAGE_READWRITE, &old)) {
                    thunk[i].u1.Function = (DWORD)(DWORD_PTR)h.repl;
                    VirtualProtect(&thunk[i].u1.Function, sizeof(DWORD), old, &old);
                    n++;
                }
            }
        }
    }
    return n;
}

static bool IsForeign(const wchar_t *path) {
    if (!path || !*path) return false;
    if (!_wcsnicmp(path, g_sys32, wcslen(g_sys32))) return false;
    if (!_wcsnicmp(path, g_wow64, wcslen(g_wow64))) return false;
    // our own executable, whatever it is called (sapi4render.exe, sapi4render_dev.exe, ...)
    if (g_selfPath[0] && !_wcsicmp(path, g_selfPath)) return false;
    return true;
}

static void HookIfForeign(HMODULE mod, const wchar_t *path) {
    if (!IsForeign(path)) return;
    EnterCriticalSection(&g_cs);
    bool fresh = g_hooked->insert(mod).second;
    LeaveCriticalSection(&g_cs);
    if (!fresh) return;
    int n = PatchModule(mod);
    Log("hooked %d imports in %s", n, W(path).c_str());
    if (g_onModuleLoaded) g_onModuleLoaded(mod, path);
}

static void HookLoadedModules() {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, GetCurrentProcessId());
    if (snap == INVALID_HANDLE_VALUE) return;
    MODULEENTRY32W me; me.dwSize = sizeof me;
    for (BOOL ok = Module32FirstW(snap, &me); ok; ok = Module32NextW(snap, &me))
        HookIfForeign(me.hModule, me.szExePath);
    CloseHandle(snap);
}

// ---- LdrRegisterDllNotification ----
typedef struct { USHORT Length, MaximumLength; PWSTR Buffer; } UNICODE_STR;
typedef struct { ULONG Flags; const UNICODE_STR *FullDllName; const UNICODE_STR *BaseDllName; PVOID DllBase; ULONG SizeOfImage; } LDR_DLL_LOADED_DATA;
typedef VOID(CALLBACK *PLDR_DLL_NOTIFICATION_FUNCTION)(ULONG reason, const void *data, PVOID ctx);
typedef LONG(NTAPI *PFN_LdrRegisterDllNotification)(ULONG, PLDR_DLL_NOTIFICATION_FUNCTION, PVOID, PVOID *);

static VOID CALLBACK OnDll(ULONG reason, const void *data, PVOID) {
    const LDR_DLL_LOADED_DATA *d = (const LDR_DLL_LOADED_DATA *)data;   // same layout for both reasons
    if (reason == 2) {   // LDR_DLL_NOTIFICATION_REASON_UNLOADED
        // Forget the base address: with ASLR a later DLL can be mapped at the same
        // address and must be patched again. (Without this the AT&T engine, which is
        // loaded after L&H TTS3000 has freed a helper DLL, was intermittently left
        // unpatched, failed its KEY_ALL_ACCESS registry opens and listed 0 modes.)
        EnterCriticalSection(&g_cs);
        g_hooked->erase((HMODULE)d->DllBase);
        LeaveCriticalSection(&g_cs);
        return;
    }
    if (reason != 1) return;   // LDR_DLL_NOTIFICATION_REASON_LOADED
    if (!d->FullDllName || !d->FullDllName->Buffer) return;
    std::wstring p(d->FullDllName->Buffer, d->FullDllName->Length / 2);
    HookIfForeign((HMODULE)d->DllBase, p.c_str());
}

static void Install(bool apitrace) {
    g_apitrace = apitrace;
    InitializeCriticalSection(&g_cs);
    g_hooked = new std::set<HMODULE>();
    g_keyNames = new std::map<HKEY, std::string>();
    GetSystemDirectoryW(g_sys32, MAX_PATH);
    GetSystemWow64DirectoryW(g_wow64, MAX_PATH);
    if (!g_wow64[0]) wcscpy_s(g_wow64, g_sys32);
    GetModuleFileNameW(NULL, g_selfPath, MAX_PATH);
    PFN_LdrRegisterDllNotification reg = (PFN_LdrRegisterDllNotification)GetProcAddress(GetModuleHandleA("ntdll.dll"), "LdrRegisterDllNotification");
    PVOID cookie = NULL;
    if (reg) reg(0, OnDll, NULL, &cookie);
    else fprintf(stderr, "warning: LdrRegisterDllNotification unavailable; registry guard covers already-loaded modules only\n");
    HookLoadedModules();
}

} // namespace hooks
