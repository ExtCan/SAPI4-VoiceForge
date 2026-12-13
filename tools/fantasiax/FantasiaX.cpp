// FantasiaX.cpp - "Fantasia X", a SAPI 4 text-to-speech engine (32-bit in-proc COM DLL) that wraps
// the ORIGINAL engines (Microsoft msttssyn.dll, L&H TruVoice tv_enua.dll, L&H TTS3000 or any other
// SAPI 4 engine) and runs an effect chain on their audio, live, for any SAPI 4 client (MS Agent).
//
// Contract: VoiceForge ARCHITECTURE.md section 11; protocol facts: docs/formats/sapi4.md,
// Decompiled/notes/sapi4-oracle.md (sections 1, 5, 6), docs/formats/fantasiax.md.
//
// How it works
//   * FantasiaX.json (next to the DLL; %FANTASIAX_CONFIG% overrides) lists the modes. Each mode
//     names a base engine (DLL path + DllGetClassObject, or a registered CLSID) and a base mode.
//   * CFxEnum implements ITTSEnumW + ITTSFindW. Next() publishes one TTSMODEINFOW per mode: the base
//     mode's record with our engine CLSID, mode GUID, names, and without TTSFEATURE_PREFERRED.
//   * Select() wraps the client's audio object in CFxAudio (IAudio + IAudioDest) and selects the base
//     mode with that proxy. The returned CFxCentral (ITTSCentralW) forwards every call to the base
//     central; ITTSAttributesW / ITTSDialogsW / ILexPronounce(2)W / IAttributesW are forwarded through
//     generic stdcall thunks (FxDelegate), so pitch, speed, volume, tags and dialogs pass through.
//   * The client's ITTSNotifySink / ITTSBufNotifySink are handed to the base engine unchanged: their
//     qTimeStamps come from IAudio::PosnGet/TotalGet on our proxy, which forwards to the real object.
//   * CFxAudio runs the chain on the PCM. A chain with latency L drops its first L output samples and
//     appends its L-sample tail at UnClaim, so output sample k is the processed input sample k. Every
//     audio bookmark the engine places at input sample P is given to the real destination exactly
//     when P output samples have been written. Lip-sync (Visual), WordPosition and \Mrk\ events
//     therefore fire at the same stream positions as with the base engine alone. An empty chain
//     forwards every audio call verbatim (byte-identical PCM, identical call pattern).
//   * Whole-utterance chains (the emotion styles: laughs, sobs and breaths inserted, the line gets
//     longer) hold the PCM from Claim to UnClaim. At UnClaim the chain runs on the whole utterance,
//     with its text (TextData, one per utterance, FIFO) and the mode's syllable kit ("kit" in
//     FantasiaX.json, a .vfkit file; relative paths from the FantasiaX.json folder); its output is
//     queued and each held bookmark goes to the output position the chain maps its input position
//     to, so the mouth still moves with the words. A bookmark between utterances goes to the end of
//     the output so far. The client hears the line about 0.1-0.5 s later than the base engine alone.
//   * Wave Synth modes (a "wavesynth" chain on a Microsoft reader: Sam, Mary or Mike) are whole-
//     utterance chains too. At Select, msttssyn.dll's BackEnd::Segment is patched in memory (wshook.h)
//     so that the reader's phones (name, length, pitch points, loudness) are copied as it speaks;
//     at UnClaim the chain takes the phones whose samples add up to the utterance and speaks them
//     with the Wave Synth (fxdsp/wsdsp.h): the reader's timing and lip-sync, the Wave Synth's sound.
//
// Nothing here writes the registry. It only reads HKCR\CLSID\{base}\InprocServer32 to find a base
// engine DLL when FantasiaX.json does not name one.
#define UNICODE
#define _UNICODE
#define NOMINMAX
#include "sapi4x.h"
#include "fxjson.h"
#include "fxchain.h"
#ifdef FX_HAVE_FXDSP
#include "wshook.h"
#endif
#include <stdio.h>
#include <stdarg.h>
#include <wctype.h>
#include <string>
#include <vector>
#include <deque>
#include <map>
#include <algorithm>

#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "advapi32.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "uuid.lib")

#define FANTASIAX_VERSION "1.3.0"

static HMODULE g_hInst = NULL;
static CRITICAL_SECTION g_cs;              // module cache, log file
static volatile LONG g_objects = 0;

// =============================================================================================
// logging: %FANTASIAX_LOG% = file (appended); %FANTASIAX_TRACE% = 1 adds every audio call
// =============================================================================================
static int g_logState = -1;                // -1 unknown, 0 off, 1 on, 2 trace
static wchar_t g_logPath[MAX_PATH];

static int LogLevel() {
    if (g_logState >= 0) return g_logState;
    DWORD n = GetEnvironmentVariableW(L"FANTASIAX_LOG", g_logPath, MAX_PATH);
    if (!n || n >= MAX_PATH) { g_logState = 0; return 0; }
    wchar_t t[8];
    DWORD m = GetEnvironmentVariableW(L"FANTASIAX_TRACE", t, 8);
    g_logState = (m && m < 8 && t[0] == L'1') ? 2 : 1;
    return g_logState;
}

static void FxLogV(const char *fmt, va_list ap) {
    char buf[2048];
    SYSTEMTIME st; GetLocalTime(&st);
    int k = _snprintf_s(buf, sizeof buf, _TRUNCATE, "%02u:%02u:%02u.%03u t%05lu ", st.wHour, st.wMinute, st.wSecond,
                        st.wMilliseconds, GetCurrentThreadId());
    if (k < 0) k = 0;
    _vsnprintf_s(buf + k, sizeof buf - k, _TRUNCATE, fmt, ap);
    EnterCriticalSection(&g_cs);
    FILE *f = NULL;
    if (!_wfopen_s(&f, g_logPath, L"ab") && f) { fputs(buf, f); fputs("\r\n", f); fclose(f); }
    LeaveCriticalSection(&g_cs);
}
static void FxLog(const char *fmt, ...) {
    if (LogLevel() < 1) return;
    va_list ap; va_start(ap, fmt); FxLogV(fmt, ap); va_end(ap);
}
static void FxTrace(const char *fmt, ...) {
    if (LogLevel() < 2) return;
    va_list ap; va_start(ap, fmt); FxLogV(fmt, ap); va_end(ap);
}

// =============================================================================================
// small helpers
// =============================================================================================
static std::wstring U2W(const std::string &s) {
    if (s.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), NULL, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), &w[0], n);
    return w;
}
static std::string W2U(const wchar_t *w, size_t n) {
    if (!n) return std::string();
    int len = WideCharToMultiByte(CP_UTF8, 0, w, (int)n, NULL, 0, NULL, NULL);
    std::string s(len, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w, (int)n, &s[0], len, NULL, NULL);
    return s;
}
static std::string W2U(const std::wstring &w) { return W2U(w.data(), w.size()); }
static std::string GuidStr(const GUID &g) {
    wchar_t b[64]; StringFromGUID2(g, b, 64); return W2U(b, wcslen(b));
}
static bool ParseGuid(const std::string &s, GUID *g) {
    std::wstring t = U2W(s);
    if (t.size() == 36) t = L"{" + t + L"}";
    if (t.size() != 38) return false;
    return SUCCEEDED(CLSIDFromString((LPOLESTR)t.c_str(), g));
}
static void CopyW(WCHAR *dst, size_t cap, const std::wstring &src) {
    size_t n = std::min(src.size(), cap - 1);
    memcpy(dst, src.data(), n * sizeof(WCHAR));
    dst[n] = 0;
}
static std::wstring DirOf(const std::wstring &p) {
    size_t i = p.find_last_of(L"\\/");
    return i == std::wstring::npos ? std::wstring(L".") : p.substr(0, i);
}
static std::wstring ModulePath(HMODULE m) {
    wchar_t b[MAX_PATH * 2];
    DWORD n = GetModuleFileNameW(m, b, (DWORD)(sizeof b / sizeof b[0]));
    return std::wstring(b, n);
}
static std::wstring ExpandPath(const std::wstring &p, const std::wstring &relTo) {
    wchar_t b[MAX_PATH * 2];
    DWORD n = ExpandEnvironmentStringsW(p.c_str(), b, (DWORD)(sizeof b / sizeof b[0]));
    std::wstring e = (n && n < sizeof b / sizeof b[0]) ? std::wstring(b) : p;
    bool abs = e.size() > 2 && (e[1] == L':' || (e[0] == L'\\' && e[1] == L'\\'));
    if (!abs && !relTo.empty()) e = relTo + L"\\" + e;
    wchar_t full[MAX_PATH * 2];
    DWORD m = GetFullPathNameW(e.c_str(), (DWORD)(sizeof full / sizeof full[0]), full, NULL);
    return (m && m < sizeof full / sizeof full[0]) ? std::wstring(full) : e;
}
static std::wstring Lower(std::wstring s) { for (auto &c : s) c = (wchar_t)towlower(c); return s; }

// HKCR\CLSID\{clsid}\InprocServer32 (Default), read only. A 32-bit DLL sees the 32-bit view.
static std::wstring RegisteredServer(const GUID &clsid) {
    wchar_t g[64]; StringFromGUID2(clsid, g, 64);
    std::wstring key = std::wstring(L"CLSID\\") + g + L"\\InprocServer32";
    HKEY h;
    if (RegOpenKeyExW(HKEY_CLASSES_ROOT, key.c_str(), 0, KEY_READ, &h) != ERROR_SUCCESS) return std::wstring();
    wchar_t buf[MAX_PATH * 2]; DWORD sz = sizeof buf, type = 0;
    std::wstring r;
    if (RegQueryValueExW(h, NULL, NULL, &type, (BYTE *)buf, &sz) == ERROR_SUCCESS && (type == REG_SZ || type == REG_EXPAND_SZ)) {
        buf[std::min<size_t>(sz / 2, sizeof buf / 2 - 1)] = 0;
        r = ExpandPath(buf, L"");
    }
    RegCloseKey(h);
    return r;
}

// =============================================================================================
// configuration (FantasiaX.json, docs/formats/fantasiax.md)
// =============================================================================================
struct BaseSpec {
    std::string kind;            // msttssyn | truvoice | clsid
    std::wstring dll;            // resolved path (empty: CoCreateInstance(clsid))
    GUID clsid = GUID_NULL;      // engine CLSID asked from DllGetClassObject / CoCreateInstance
    GUID mode = GUID_NULL;       // base mode GUID
    std::wstring Key() const { return Lower(U2W(kind) + L"|" + dll + L"|" + U2W(GuidStr(clsid))); }
};

struct ModeCfg {
    GUID guid = GUID_NULL;
    std::wstring name, speaker, style;
    int gender = -1, age = -1;
    BaseSpec base;
    std::string chainJson = "[]";
    unsigned seed = 1;
    std::wstring kit;            // the base voice's syllable kit (.vfkit) for the emotion styles (optional)
    bool waveSynth = false;      // a Wave Synth mode: the chain speaks the reader's phones (wshook.h)
};

struct Config {
    std::wstring path;
    std::vector<ModeCfg> modes;
};

static std::wstring ConfigPath() {
    wchar_t b[MAX_PATH * 2];
    DWORD n = GetEnvironmentVariableW(L"FANTASIAX_CONFIG", b, (DWORD)(sizeof b / sizeof b[0]));
    if (n && n < sizeof b / sizeof b[0]) return ExpandPath(b, L"");
    return DirOf(ModulePath(g_hInst)) + L"\\FantasiaX.json";
}

static bool ReadFileBytes(const std::wstring &p, std::string &out) {
    FILE *f = NULL;
    if (_wfopen_s(&f, p.c_str(), L"rb") || !f) return false;
    char buf[65536]; size_t r;
    while ((r = fread(buf, 1, sizeof buf, f)) > 0) out.append(buf, r);
    fclose(f);
    if (out.size() >= 3 && (BYTE)out[0] == 0xEF && (BYTE)out[1] == 0xBB && (BYTE)out[2] == 0xBF) out.erase(0, 3);
    return true;
}

static int ParseGender(const fxjson::Value *v) {
    if (!v) return -1;
    if (v->isNum()) return (int)v->n;
    if (v->isStr()) {
        if (_stricmp(v->s.c_str(), "female") == 0) return GENDER_FEMALE;
        if (_stricmp(v->s.c_str(), "male") == 0) return GENDER_MALE;
        if (_stricmp(v->s.c_str(), "neutral") == 0) return GENDER_NEUTRAL;
    }
    return -1;
}

static bool ParseMode(const fxjson::Value &m, const std::string &text, const std::wstring &cfgDir, ModeCfg &out, std::string &why) {
    if (!m.isObj()) { why = "not an object"; return false; }
    const fxjson::Value *v = m.get("mode_guid");
    if (!v || !v->isStr() || !ParseGuid(v->s, &out.guid) || out.guid == GUID_NULL) { why = "bad or missing mode_guid"; return false; }
    v = m.get("name");
    if (!v || !v->isStr() || v->s.empty()) { why = "missing name"; return false; }
    out.name = U2W(v->s);
    if ((v = m.get("speaker")) && v->isStr()) out.speaker = U2W(v->s);
    if ((v = m.get("style")) && v->isStr()) out.style = U2W(v->s);
    out.gender = ParseGender(m.get("gender"));
    if ((v = m.get("age")) && v->isNum()) out.age = (int)v->n;
    if ((v = m.get("seed")) && v->isNum()) out.seed = (unsigned)v->n;
    if ((v = m.get("kit")) && v->isStr() && !v->s.empty()) out.kit = ExpandPath(U2W(v->s), cfgDir);
    const fxjson::Value *b = m.get("base");
    if (!b || !b->isObj()) { why = "missing base"; return false; }
    v = b->get("kind");
    out.base.kind = (v && v->isStr()) ? v->s : std::string("msttssyn");
    if (out.base.kind == "msttssyn") out.base.clsid = CLSID_MSTTSEngine;
    else if (out.base.kind == "truvoice") out.base.clsid = CLSID_TruVoiceEngine;
    else if (out.base.kind != "clsid") { why = "base.kind must be msttssyn, truvoice or clsid"; return false; }
    if ((v = b->get("clsid")) && v->isStr() && !v->s.empty()) {
        if (!ParseGuid(v->s, &out.base.clsid)) { why = "bad base.clsid"; return false; }
    } else if (out.base.kind == "clsid") { why = "base.kind clsid needs base.clsid"; return false; }
    if (out.base.clsid == CLSID_FantasiaX) { why = "a Fantasia X mode cannot use Fantasia X as its base"; return false; }
    v = b->get("mode_guid");
    if (!v || !v->isStr() || !ParseGuid(v->s, &out.base.mode)) { why = "bad or missing base.mode_guid"; return false; }
    if ((v = b->get("dll")) && v->isStr() && !v->s.empty()) out.base.dll = ExpandPath(U2W(v->s), cfgDir);
    else if (out.base.kind != "clsid") {
        out.base.dll = RegisteredServer(out.base.clsid);
        if (out.base.dll.empty()) { why = "base engine " + GuidStr(out.base.clsid) + " is not registered and base.dll is not given"; return false; }
    }
    if (!out.base.dll.empty() && Lower(out.base.dll) == Lower(ModulePath(g_hInst))) { why = "base.dll is FantasiaX.dll itself"; return false; }
    v = m.get("chain");
    if (v && v->t != fxjson::Value::Null) {
        if (!v->isArr()) { why = "chain must be an array"; return false; }
        out.chainJson = text.substr(v->begin, v->end - v->begin);
    }
    out.waveSynth = FxChainIsWaveSynth(out.chainJson);
    if (out.waveSynth && out.base.clsid != CLSID_MSTTSEngine) {
        why = "the Wave Synth reads with a Microsoft voice (Sam, Mary or Mike): base.kind must be msttssyn";
        return false;
    }
    return true;
}

static void LoadConfig(Config &cfg) {
    cfg.path = ConfigPath();
    std::string text;
    if (!ReadFileBytes(cfg.path, text)) { FxLog("config %s not found: no modes", W2U(cfg.path).c_str()); return; }
    fxjson::Value root; std::string err;
    if (!fxjson::Parse(text, root, err)) { FxLog("config %s: %s", W2U(cfg.path).c_str(), err.c_str()); return; }
    const fxjson::Value *modes = root.get("modes");
    if (!modes || !modes->isArr()) { FxLog("config %s: no \"modes\" array", W2U(cfg.path).c_str()); return; }
    std::wstring dir = DirOf(cfg.path);
    for (size_t i = 0; i < modes->a.size(); i++) {
        ModeCfg m; std::string why;
        if (!ParseMode(modes->a[i], text, dir, m, why)) { FxLog("config mode %u skipped: %s", (unsigned)i, why.c_str()); continue; }
        bool dup = false;
        for (auto &o : cfg.modes) if (o.guid == m.guid) dup = true;
        if (dup) { FxLog("config mode %u skipped: duplicate mode_guid %s", (unsigned)i, GuidStr(m.guid).c_str()); continue; }
        cfg.modes.push_back(m);
    }
    FxLog("config %s: %u mode(s)", W2U(cfg.path).c_str(), (unsigned)cfg.modes.size());
}

// =============================================================================================
// base engines
// =============================================================================================
typedef HRESULT(STDAPICALLTYPE *PFNGETCLASSOBJECT)(REFCLSID, REFIID, LPVOID *);
static std::map<std::wstring, HMODULE> g_mods;   // engine DLLs are never unloaded (1990s engines
                                                  // crash in DLL_PROCESS_DETACH with live threads)

static HRESULT OpenBaseEnum(const BaseSpec &b, ITTSEnumW **pp, std::string &why) {
    *pp = NULL;
    if (b.dll.empty()) {
        HRESULT hr = CoCreateInstance(b.clsid, NULL, CLSCTX_INPROC_SERVER, IID_ITTSEnumW, (void **)pp);
        if (FAILED(hr)) why = "CoCreateInstance(" + GuidStr(b.clsid) + ") failed " + std::to_string((unsigned long)hr);
        return hr;
    }
    HMODULE mod = NULL;
    EnterCriticalSection(&g_cs);
    auto it = g_mods.find(Lower(b.dll));
    if (it != g_mods.end()) mod = it->second;
    LeaveCriticalSection(&g_cs);
    if (!mod) {
        mod = LoadLibraryExW(b.dll.c_str(), NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
        if (!mod) { why = "LoadLibrary(" + W2U(b.dll) + ") failed, error " + std::to_string(GetLastError()); return E_FAIL; }
        EnterCriticalSection(&g_cs);
        g_mods[Lower(b.dll)] = mod;
        LeaveCriticalSection(&g_cs);
    }
    PFNGETCLASSOBJECT pfn = (PFNGETCLASSOBJECT)GetProcAddress(mod, "DllGetClassObject");
    if (!pfn) { why = W2U(b.dll) + " has no DllGetClassObject"; return E_FAIL; }
    IClassFactory *cf = NULL;
    HRESULT hr = pfn(b.clsid, IID_IClassFactory, (void **)&cf);
    if (FAILED(hr) || !cf) { why = "DllGetClassObject(" + GuidStr(b.clsid) + ") failed in " + W2U(b.dll); return FAILED(hr) ? hr : E_FAIL; }
    hr = cf->CreateInstance(NULL, IID_ITTSEnumW, (void **)pp);
    cf->Release();
    if (FAILED(hr)) why = "the base engine gave no ITTSEnumW";
    return hr;
}

// =============================================================================================
// generic forwarding of secondary interfaces (stdcall thunks: replace `this`, jump to the inner
// object's vtable slot). Used for ITTSAttributesW, ITTSDialogsW, ILexPronounceW, ILexPronounce2W,
// IAttributesW: the wrapper does not need their method lists, only that the client calls slots
// that exist on the real interface (it does, it uses that interface).
// =============================================================================================
class CFxCentral;
struct FxDelegate {
    void **vtbl;          // +0
    IUnknown *inner;      // +4: the base engine's interface (the thunks read it here)
    CFxCentral *outer;    // COM identity
    IID iid;
};

#define FX_THUNK(i) \
    static __declspec(naked) void FxThunk##i() { \
        __asm mov eax, [esp + 4] \
        __asm mov eax, [eax + 4] \
        __asm mov [esp + 4], eax \
        __asm mov eax, [eax] \
        __asm jmp dword ptr [eax + (i) * 4] \
    }
FX_THUNK(3) FX_THUNK(4) FX_THUNK(5) FX_THUNK(6) FX_THUNK(7) FX_THUNK(8) FX_THUNK(9) FX_THUNK(10)
FX_THUNK(11) FX_THUNK(12) FX_THUNK(13) FX_THUNK(14) FX_THUNK(15) FX_THUNK(16) FX_THUNK(17) FX_THUNK(18)
FX_THUNK(19) FX_THUNK(20) FX_THUNK(21) FX_THUNK(22) FX_THUNK(23) FX_THUNK(24) FX_THUNK(25) FX_THUNK(26)
FX_THUNK(27) FX_THUNK(28) FX_THUNK(29) FX_THUNK(30) FX_THUNK(31)

static HRESULT STDMETHODCALLTYPE FxDelegateQI(FxDelegate *self, REFIID riid, void **ppv);
static ULONG STDMETHODCALLTYPE FxDelegateAddRef(FxDelegate *self);
static ULONG STDMETHODCALLTYPE FxDelegateRelease(FxDelegate *self);

static void *g_delegateVtbl[32] = {
    (void *)FxDelegateQI, (void *)FxDelegateAddRef, (void *)FxDelegateRelease,
    (void *)FxThunk3, (void *)FxThunk4, (void *)FxThunk5, (void *)FxThunk6, (void *)FxThunk7, (void *)FxThunk8,
    (void *)FxThunk9, (void *)FxThunk10, (void *)FxThunk11, (void *)FxThunk12, (void *)FxThunk13, (void *)FxThunk14,
    (void *)FxThunk15, (void *)FxThunk16, (void *)FxThunk17, (void *)FxThunk18, (void *)FxThunk19, (void *)FxThunk20,
    (void *)FxThunk21, (void *)FxThunk22, (void *)FxThunk23, (void *)FxThunk24, (void *)FxThunk25, (void *)FxThunk26,
    (void *)FxThunk27, (void *)FxThunk28, (void *)FxThunk29, (void *)FxThunk30, (void *)FxThunk31,
};

// ITTSAttributesW / ITTSAttributesA (the same slots): as above, but PitchSet (slot 4) also tells the central,
// whose Wave Synth follows the pitch MS Agent asks the reader for
static HRESULT STDMETHODCALLTYPE FxAttrPitchSet(FxDelegate *self, WORD pitch);
static void *g_attrVtbl[32] = {
    (void *)FxDelegateQI, (void *)FxDelegateAddRef, (void *)FxDelegateRelease,
    (void *)FxThunk3, (void *)FxAttrPitchSet, (void *)FxThunk5, (void *)FxThunk6, (void *)FxThunk7, (void *)FxThunk8,
    (void *)FxThunk9, (void *)FxThunk10, (void *)FxThunk11, (void *)FxThunk12, (void *)FxThunk13, (void *)FxThunk14,
    (void *)FxThunk15, (void *)FxThunk16, (void *)FxThunk17, (void *)FxThunk18, (void *)FxThunk19, (void *)FxThunk20,
    (void *)FxThunk21, (void *)FxThunk22, (void *)FxThunk23, (void *)FxThunk24, (void *)FxThunk25, (void *)FxThunk26,
    (void *)FxThunk27, (void *)FxThunk28, (void *)FxThunk29, (void *)FxThunk30, (void *)FxThunk31,
};

// Interfaces a Fantasia X central forwards to the base central (everything else but IUnknown and
// ITTSCentralW is refused, so e.g. IMarshal never exposes the base object). The ANSI ones matter:
// MS Agent 2.0 sets pitch and speed through ITTSAttributesA (AgentSvr.exe 0x41552f) and treats a
// failed QI as "this voice cannot be used". ITTSCentralA reaches the base central directly; its
// audio still flows through CFxAudio, so the effects apply to it too.
static bool IsForwardedIid(REFIID iid) {
    return iid == IID_ITTSAttributesW || iid == IID_ITTSDialogsW || iid == IID_ILexPronounceW ||
           iid == IID_ILexPronounce2W || iid == IID_IAttributesW ||
           iid == IID_ITTSAttributesA || iid == IID_ITTSDialogsA || iid == IID_ILexPronounceA || iid == IID_ITTSCentralA;
}

// =============================================================================================
// the audio proxy (engine -> us -> the client's real audio destination)
// =============================================================================================
class CFxAudio;

// Wraps the engine's IAudioDestNotifySink when a chain runs, so that space the real destination
// frees lets the proxy push audio it is still holding (see CFxAudio::Pump).
class CFxDestNotify : public IAudioDestNotifySink {
    LONG m_ref = 1;
    IAudioDestNotifySink *m_eng;
    CFxAudio *m_audio;       // not AddRef'd: the audio object owns this notify object
public:
    CFxDestNotify(IAudioDestNotifySink *eng, CFxAudio *a) : m_eng(eng), m_audio(a) { m_eng->AddRef(); InterlockedIncrement(&g_objects); }
    ~CFxDestNotify() { m_eng->Release(); InterlockedDecrement(&g_objects); }
    void Detach() { m_audio = NULL; }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (riid == IID_IUnknown || riid == IID_IAudioDestNotifySink) { *ppv = static_cast<IAudioDestNotifySink *>(this); AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }
    STDMETHODIMP AudioStop(WORD w);
    STDMETHODIMP AudioStart() { return m_eng->AudioStart(); }
    STDMETHODIMP FreeSpace(DWORD b, BOOL eof);
    STDMETHODIMP BookMark(DWORD id, BOOL flushed) { return m_eng->BookMark(id, flushed); }
};

class CFxAudio : public IAudio, public IAudioDest {
    LONG m_ref = 1;
    IUnknown *m_unk = NULL;
    IAudio *m_ra = NULL;
    IAudioDest *m_rd = NULL;
    CRITICAL_SECTION m_cs;
    std::string m_chainJson;
    unsigned m_seed;
    std::string m_modeName;
    bool m_wantChain;                  // the mode has a non-empty chain
    CFxDestNotify *m_notify = NULL;
    // stream state (active chain only)
    int m_sr = 0;
    bool m_pcm16mono = false;
    FxChain *m_chain = NULL;
    int m_lat = 0;
    long long m_in = 0;                // input samples since the stream (re)started (= output positions)
    long long m_chainBase = 0;         // m_in when the chain last started fresh (event positions count from here)
    long long m_skip = 0;              // output samples still to drop (latency compensation)
    long long m_written = 0;           // output samples the real destination accepted
    std::vector<int16_t> m_q;          // processed samples not yet accepted (output positions m_written..)
    size_t m_qHead = 0;
    std::deque<std::pair<long long, DWORD>> m_marks;   // (output position, id) not yet given to the real dest
    bool m_unclaimPending = false;
    int m_carry = -1;                  // odd trailing byte of the last DataSet
    long long m_dataCalls = 0, m_failedWrites = 0;
    bool m_inPump = false;
    std::string m_chainError;
    // whole-utterance mode (a chain with an emotion style): the input is held from Claim to UnClaim
    bool m_utt = false;
    std::wstring m_kit;
    std::vector<int16_t> m_ubuf;                        // the utterance so far
    std::deque<std::pair<long long, DWORD>> m_umarks;   // its bookmarks (utterance input position, id)
    std::deque<std::pair<std::string, double>> m_texts; // TextData texts not used yet, oldest first, with the
                                                        // reader's pitch then (a ratio to its own; Wave Synth)
    long long m_uttBase = 0;                            // m_in where the utterance starts
    bool m_claimed = false;                             // between Claim and UnClaim
    bool m_ws = false;                                  // a Wave Synth mode that hears the reader's phones
    long long m_wsLines = 0, m_wsDry = 0;               // its utterances, and those spoken with the reader's voice
    double m_wsPitch = 0.0;                             // the Wave Synth's pitch for the last line (Hz)
public:
    bool ok = false;

    // waveSynth: 0 = not a Wave Synth mode; 1 = one whose reader's phones are heard (wshook.h);
    // -1 = one whose phones cannot be heard (the reader then speaks with its own voice)
    CFxAudio(IUnknown *client, const std::string &chainJson, unsigned seed, const std::string &modeName,
             const std::wstring &kit, int waveSynth)
        : m_chainJson(chainJson), m_seed(seed), m_modeName(modeName), m_kit(kit) {
        InitializeCriticalSection(&m_cs);
        InterlockedIncrement(&g_objects);
        m_wantChain = !FxChainIsEmpty(chainJson) && waveSynth >= 0;
#ifdef FX_HAVE_FXDSP
        m_ws = waveSynth > 0;
        if (m_ws) WsHookOpen(this);
#endif
        if (client) {
            m_unk = client; m_unk->AddRef();
            client->QueryInterface(IID_IAudio, (void **)&m_ra);
            client->QueryInterface(IID_IAudioDest, (void **)&m_rd);
        }
        ok = m_ra && m_rd;
    }
    ~CFxAudio() {
        if (m_notify) { m_notify->Detach(); m_notify->Release(); }
        delete m_chain;
#ifdef FX_HAVE_FXDSP
        if (m_ws) {
            WsHookClose(this);
            FxLog("mode '%s': %lld line(s) spoken by the Wave Synth, %lld with the reader's own voice", m_modeName.c_str(),
                  m_wsLines - m_wsDry, m_wsDry);
        }
#endif
        if (m_ra) m_ra->Release();
        if (m_rd) m_rd->Release();
        if (m_unk) m_unk->Release();
        DeleteCriticalSection(&m_cs);
        InterlockedDecrement(&g_objects);
    }
    bool Active() const { return m_chain != NULL; }
    bool WaveSynth() const { return m_ws; }

    // ITTSCentral::TextData (before the base engine gets it). A whole-utterance chain takes one text
    // per utterance, in order (the engine speaks each TextData as one Claim .. UnClaim); the chain may
    // not exist yet. pitch: the reader's pitch now, as a ratio to its own (a Wave Synth follows it).
    // Returns true when the text was queued for an utterance.
    bool TextEvent(const std::string &utf8, double pitch = 1.0) {
        EnterCriticalSection(&m_cs);
        bool queued = false;
        if (m_wantChain && (!m_chain || m_utt) && m_texts.size() < 64) { m_texts.push_back(std::make_pair(utf8, pitch)); queued = true; }
        if (m_chain && !m_utt) m_chain->Event(FXEV_TEXT, m_in - m_chainBase, utf8.c_str());
        LeaveCriticalSection(&m_cs);
        return queued;
    }
    // the base engine refused that text (it speaks nothing for it)
    void TextRefused() {
        EnterCriticalSection(&m_cs);
        if (!m_texts.empty()) m_texts.pop_back();
        LeaveCriticalSection(&m_cs);
    }
    // AudioReset: the engine drops every queued text
    void ClearTexts() {
        EnterCriticalSection(&m_cs);
        m_texts.clear();
        LeaveCriticalSection(&m_cs);
    }

    // positions restart at 0 and nothing is queued; the chain starts fresh
    void ResetStream() {
        m_in = 0; m_chainBase = 0; m_skip = m_chain ? m_lat : 0; m_written = 0; m_q.clear(); m_qHead = 0; m_carry = -1;
        m_ubuf.clear(); m_umarks.clear(); m_uttBase = 0;
        if (m_chain) m_chain->Reset();
    }

    // (re)creates the chain for the current format (WaveFormatSet)
    void CreateChain() {
        delete m_chain; m_chain = NULL; m_lat = 0; m_utt = false;
        ResetStream();
        if (!m_wantChain || !m_pcm16mono) { m_texts.clear(); return; }
        std::string err; bool empty = false;
        m_chain = FxChainCreate(m_sr, m_chainJson, m_seed, err, &empty);
        if (!m_chain) {
            if (m_chainError != err) FxLog("mode '%s': effects off, passing the audio through: %s", m_modeName.c_str(), err.c_str());
            m_chainError = err;
            m_texts.clear();
            return;
        }
        m_utt = m_chain->IsUtterance();
        if (!m_utt) m_texts.clear();                   // only whole utterances use the queued texts
#ifdef FX_HAVE_FXDSP
        if (m_chain->NeedsSegments() && m_ws) m_chain->SetSegmentSource(&CFxAudio::TakeSegments, this);
#endif
        if (m_utt) {
            // whole utterances: no streaming latency, the output is placed after each run
            m_lat = 0;
            m_skip = 0;
            std::string kerr;
            if (!m_kit.empty() && !m_chain->SetKit(W2U(m_kit), kerr))
                FxLog("mode '%s': kit not used (the styles take the line's own vowel): %s", m_modeName.c_str(), kerr.c_str());
            FxLog("mode '%s': chain (%s) ready, %d Hz, whole utterances%s", m_modeName.c_str(), m_chain->Backend(), m_sr,
                  m_kit.empty() ? "" : ", with a kit");
            return;
        }
        m_lat = m_chain->Latency();
        m_skip = m_lat;
        FxLog("mode '%s': chain (%s) ready, %d Hz, latency %d samples", m_modeName.c_str(), m_chain->Backend(), m_sr, m_lat);
    }

    size_t Queued() const { return m_q.size() - m_qHead; }

#ifdef FX_HAVE_FXDSP
    // FxSegmentSource of a Wave Synth chain: the reader's phones of the utterance (caller holds m_cs)
    static bool TakeSegments(void *ctx, long long n, std::vector<unsigned char> &recs, std::vector<int> &nout, std::string &why) {
        const CFxAudio *a = (const CFxAudio *)ctx;
        std::vector<long long> marks;
        marks.reserve(a->m_umarks.size());
        for (auto &mk : a->m_umarks) marks.push_back(mk.first);      // the utterance's bookmarks: phone boundaries
        bool ok = WsHookTake(ctx, n, marks, recs, nout, why);
        if (ok && LogLevel() >= 2) {
            std::string s;
            for (size_t i = 0; i < nout.size(); i++) {
                char name[17]; memcpy(name, &recs[i * WSHOOK_RECORD_BYTES], 16); name[16] = 0;
                s += std::string(i ? " " : "") + (name[0] ? name : "_") + ":" + std::to_string(nout[i]);
            }
            // FNV-1a of what the Wave Synth reads from the records (the name up to its NUL, unit, length and
            // the points in use), to compare runs: the other bytes are whatever the engine's memory held
            unsigned h = 2166136261u;
            auto mix = [&h](const unsigned char *p, size_t k) { for (size_t i = 0; i < k; i++) { h ^= p[i]; h *= 16777619u; } };
            for (size_t i = 0; i < nout.size(); i++) {
                const unsigned char *r = &recs[i * WSHOOK_RECORD_BYTES];
                size_t nl = 0; while (nl < 16 && r[nl]) nl++;
                int np = 0; memcpy(&np, r + 0x18, 4); np = np < 0 ? 0 : np > 5 ? 5 : np;
                mix(r, nl); mix(r + 0x10, 2); mix(r + 0x14, 8);
                mix(r + 0x1c, 4 * (size_t)np); mix(r + 0x30, 2 * (size_t)np); mix(r + 0x3c, 4 * (size_t)np);
            }
            FxTrace("phones (%u, %lld samples, fnv %08x): %s", (unsigned)nout.size(), n, h, s.c_str());
        }
        return ok;
    }
#endif

    // Give the real destination every bookmark that is due and as much queued audio as it takes.
    // Caller holds m_cs. Bookmarks are placed at exactly their output position.
    void Pump() {
        if (m_inPump) return;                  // the real destination called back into us (same thread)
        m_inPump = true;
        std::vector<int16_t> chunk;
        for (;;) {
            while (!m_marks.empty() && m_marks.front().first <= m_written) {
                DWORD id = m_marks.front().second;
                m_marks.pop_front();
                FxTrace("-> real BookMark(%lu) at %lld", id, m_written);
                m_rd->BookMark(id);
            }
            size_t avail = Queued();
            if (!avail) break;
            long long lim = m_written + (long long)avail;
            if (!m_marks.empty() && m_marks.front().first < lim) lim = m_marks.front().first;
            DWORD n = (DWORD)(lim - m_written);
            // a private copy: a callback during DataSet may append to (and reallocate) the queue
            chunk.assign(m_q.begin() + (ptrdiff_t)m_qHead, m_q.begin() + (ptrdiff_t)(m_qHead + n));
            HRESULT hr = m_rd->DataSet(chunk.data(), n * 2);
            if (FAILED(hr)) {
                // the destination is full: write what it says fits, keep the rest for later
                DWORD fr = 0; BOOL eof = FALSE;
                if (FAILED(m_rd->FreeSpace(&fr, &eof))) fr = 0;
                DWORD k = std::min<DWORD>(n, fr / 2);
                m_failedWrites++;
                if (!k || FAILED(m_rd->DataSet(chunk.data(), k * 2))) {
                    FxTrace("real destination full (hr 0x%08lx); %u samples queued", hr, (unsigned)avail);
                    break;
                }
                n = k;
            }
            m_qHead += n;
            m_written += n;
        }
        m_inPump = false;
        if (m_qHead && m_qHead == m_q.size()) { m_q.clear(); m_qHead = 0; }
        else if (m_qHead > 65536) { m_q.erase(m_q.begin(), m_q.begin() + (ptrdiff_t)m_qHead); m_qHead = 0; }
        if (m_unclaimPending && !Queued() && m_marks.empty()) {
            m_unclaimPending = false;
            FxTrace("-> real UnClaim (deferred)");
            m_ra->UnClaim();
        }
    }

    // processed samples -> queue (dropping the first `latency` samples of a chain)
    void Emit(const int16_t *s, int n) {
        if (m_skip > 0) {
            int d = (int)std::min<long long>(m_skip, n);
            m_skip -= d; s += d; n -= d;
        }
        if (n > 0) m_q.insert(m_q.end(), s, s + n);
    }

    // End of an utterance (UnClaim): the chain's tail goes into the queue, so output position ==
    // input position again for everything written; then a fresh chain for the next utterance (its
    // first `latency` outputs are dropped again, so the mapping input k -> output k continues).
    void Drain() {
        m_carry = -1;                                             // a lone odd byte cannot be a sample
        if (m_chain) {
            std::vector<int16_t> tail((size_t)m_lat + 1);
            int got = m_chain->Flush(tail.data(), m_lat);         // the tail; the chain is fresh afterwards
            Emit(tail.data(), got);
            if (m_chain->Faults()) FxLog("mode '%s': fxdsp reported %d look-ahead fault(s)", m_modeName.c_str(), m_chain->Faults());
            m_skip = m_lat;
            m_chainBase = m_in;
        }
        long long end = m_written + (long long)Queued();
        for (auto &mk : m_marks) if (mk.first > end) mk.first = end;   // a mark past the end goes at the end
    }

    // End of an utterance in whole-utterance mode: run it, queue the (longer) output after what is
    // queued already and place every held bookmark at its mapped output position.
    void RunUtterance() {
        m_carry = -1;
        long long n = (long long)m_ubuf.size();
        long long base = m_written + (long long)Queued();     // output position of the utterance's first sample
        bool haveText = !m_texts.empty();                     // this utterance's TextData
        std::string text;
        double pitch = 1.0;
        if (haveText) { text = m_texts.front().first; pitch = m_texts.front().second; m_texts.pop_front(); }
        if (n > 0 || !m_umarks.empty()) {
            if (haveText) m_chain->Event(FXEV_TEXT, 0, text.c_str());
            if (haveText && m_chain->NeedsSegments()) {        // a Wave Synth: the reader's pitch for this text
                double hz = m_chain->SetPitchScale(pitch);
                if (hz != m_wsPitch && (m_wsPitch != 0.0 || pitch != 1.0))
                    FxLog("mode '%s': the pitch asked for is %.2f times the reader's own: the Wave Synth speaks at %.1f Hz",
                          m_modeName.c_str(), pitch, hz);
                m_wsPitch = hz;
            }
            DWORD t0 = GetTickCount();
            long long m = m_chain->Utterance(m_ubuf.data(), n);
            bool ok = m >= 0;
            if (ok) {
                size_t at = m_q.size();
                m_q.resize(at + (size_t)m);
                long long got = m_chain->Read(0, m_q.data() + at, m);
                if (got != m) { m_q.resize(at + (size_t)(got > 0 ? got : 0)); m = got > 0 ? got : 0; }
            } else {
                m_q.insert(m_q.end(), m_ubuf.begin(), m_ubuf.end());     // cannot happen; pass it through
                m = n;
                FxLog("mode '%s': the utterance run failed; passing it through", m_modeName.c_str());
            }
            for (auto &mk : m_umarks) {
                long long p = ok ? m_chain->MapPos(mk.first) : mk.first;
                if (p > m) p = m;
                m_marks.push_back(std::make_pair(base + p, mk.second));
            }
            FxTrace("utterance: %lld samples in, %lld out, %u bookmark(s), %lu ms", n, m, (unsigned)m_umarks.size(),
                    GetTickCount() - t0);
            std::string note = ok ? m_chain->Note() : std::string();
            if (m_chain->NeedsSegments() && n > 0) { m_wsLines++; if (!note.empty()) m_wsDry++; }
            if (!note.empty()) FxLog("mode '%s': %s", m_modeName.c_str(), note.c_str());
            if (m_chain->Faults()) FxLog("mode '%s': fxdsp reported fault(s) %d", m_modeName.c_str(), m_chain->Faults());
        }
        m_ubuf.clear();
        m_umarks.clear();
        m_uttBase = m_in;
    }

    // ---- IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_IAudio) *ppv = static_cast<IAudio *>(this);
        else if (riid == IID_IAudioDest) *ppv = static_cast<IAudioDest *>(this);
        else {
            // anything else (e.g. IAudioMultiMediaDevice) is the client's object itself
            HRESULT hr = m_unk ? m_unk->QueryInterface(riid, ppv) : E_NOINTERFACE;
            FxTrace("audio QI %s -> forwarded 0x%08lx", GuidStr(riid).c_str(), hr);
            return hr;
        }
        AddRef(); return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }

    // ---- IAudio
    STDMETHODIMP Flush() {
        EnterCriticalSection(&m_cs);
#ifdef FX_HAVE_FXDSP
        if (m_ws) WsHookFlush(this);           // the reader drops what it had made: so do its phones
#endif
        bool unclaim = false;
        if (m_chain || Queued() || !m_marks.empty()) {
            // held bookmarks go to the real destination, whose Flush reports them as flushed
            for (auto &mk : m_marks) m_rd->BookMark(mk.second);
            for (auto &mk : m_umarks) m_rd->BookMark(mk.second);
            m_marks.clear();
            m_umarks.clear();
            m_texts.clear();
            unclaim = m_unclaimPending; m_unclaimPending = false;
            ResetStream();
        }
        LeaveCriticalSection(&m_cs);
        if (unclaim) m_ra->UnClaim();
        FxTrace("Flush");
        return m_ra->Flush();
    }
    STDMETHODIMP LevelGet(DWORD *p) { return m_ra->LevelGet(p); }
    STDMETHODIMP LevelSet(DWORD d) { return m_ra->LevelSet(d); }
    STDMETHODIMP PassNotify(PVOID pv, IID iid) {
        EnterCriticalSection(&m_cs);
        if (m_notify) { m_notify->Detach(); m_notify->Release(); m_notify = NULL; }
        PVOID use = pv;
        if (pv && iid == IID_IAudioDestNotifySink && m_wantChain) {
            m_notify = new CFxDestNotify((IAudioDestNotifySink *)pv, this);
            use = static_cast<IAudioDestNotifySink *>(m_notify);
        }
        LeaveCriticalSection(&m_cs);
        HRESULT hr = m_ra->PassNotify(use, iid);
        FxTrace("PassNotify %s -> 0x%08lx", pv ? "sink" : "NULL", hr);
        return hr;
    }
    STDMETHODIMP PosnGet(PQWORD p) { return m_ra->PosnGet(p); }
    STDMETHODIMP Claim() {
        EnterCriticalSection(&m_cs);
        bool pending = m_unclaimPending;
        m_unclaimPending = false;            // the real destination stays claimed
        m_claimed = true;
        LeaveCriticalSection(&m_cs);
        FxTrace("Claim%s", pending ? " (cancels a deferred UnClaim)" : "");
        return pending ? S_OK : m_ra->Claim();
    }
    STDMETHODIMP UnClaim() {
        EnterCriticalSection(&m_cs);
        m_claimed = false;
        bool defer = false;
        if (m_chain || Queued() || !m_marks.empty()) {
            if (m_chain && m_utt) RunUtterance();
            else Drain();
            Pump();
            if (Queued() || !m_marks.empty()) { m_unclaimPending = true; defer = true; }
        }
        LeaveCriticalSection(&m_cs);
        FxTrace("UnClaim%s", defer ? " (deferred until the queued audio is accepted)" : "");
        return defer ? S_OK : m_ra->UnClaim();
    }
    STDMETHODIMP Start() { return m_ra->Start(); }
    STDMETHODIMP Stop() { return m_ra->Stop(); }
    STDMETHODIMP TotalGet(PQWORD p) { return m_ra->TotalGet(p); }
    STDMETHODIMP ToFileTime(PQWORD pq, FILETIME *pft) { return m_ra->ToFileTime(pq, pft); }
    STDMETHODIMP WaveFormatGet(PSDATA pd) { return m_ra->WaveFormatGet(pd); }
    STDMETHODIMP WaveFormatSet(SDATA d) {
        HRESULT hr = m_ra->WaveFormatSet(d);
        if (SUCCEEDED(hr) && d.pData && d.dwSize >= 16) {
            const WAVEFORMATEX *f = (const WAVEFORMATEX *)d.pData;
            EnterCriticalSection(&m_cs);
            m_sr = (int)f->nSamplesPerSec;
            m_pcm16mono = f->wFormatTag == WAVE_FORMAT_PCM && f->nChannels == 1 && f->wBitsPerSample == 16;
            if (m_wantChain && !m_pcm16mono)
                FxLog("mode '%s': audio format %u ch %u bit is not 16-bit mono PCM; effects off", m_modeName.c_str(),
                      f->nChannels, f->wBitsPerSample);
            CreateChain();
            LeaveCriticalSection(&m_cs);
        }
        return hr;
    }

    // ---- IAudioDest
    STDMETHODIMP FreeSpace(DWORD *pdw, BOOL *pfEOF) {
        HRESULT hr = m_rd->FreeSpace(pdw, pfEOF);
        EnterCriticalSection(&m_cs);
        if (SUCCEEDED(hr) && (m_chain || Queued())) {
            if (Queued()) Pump();
            size_t q = Queued() * 2;
            if (pdw) *pdw = *pdw > q ? *pdw - (DWORD)q : 0;
            if (pfEOF && q) *pfEOF = FALSE;
        }
        LeaveCriticalSection(&m_cs);
        return hr;
    }
    STDMETHODIMP DataSet(PVOID pv, DWORD dw) {
        EnterCriticalSection(&m_cs);
        if (!m_chain) {
            LeaveCriticalSection(&m_cs);
            return m_rd->DataSet(pv, dw);
        }
        m_dataCalls++;
        const BYTE *p = (const BYTE *)pv;
        std::vector<int16_t> in;
        in.reserve(dw / 2 + 1);
        DWORD i = 0;
        if (m_carry >= 0 && dw) { in.push_back((int16_t)(m_carry | (p[0] << 8))); m_carry = -1; i = 1; }
        for (; i + 1 < dw; i += 2) in.push_back((int16_t)(p[i] | (p[i + 1] << 8)));
        if (i < dw) m_carry = p[i];
        if (m_utt) {
            m_ubuf.insert(m_ubuf.end(), in.begin(), in.end());
            m_in += (long long)in.size();
            Pump();                                    // the previous utterance may still be going out
            LeaveCriticalSection(&m_cs);
            return S_OK;
        }
        std::vector<int16_t> out(in.size());
        const int block = 4096;
        for (size_t k = 0; k < in.size(); k += block) {
            int n = (int)std::min<size_t>(block, in.size() - k);
            m_chain->Process(in.data() + k, n, out.data() + k);
        }
        Emit(out.data(), (int)out.size());
        m_in += (long long)in.size();
        Pump();
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }
    STDMETHODIMP BookMark(DWORD id) {
        EnterCriticalSection(&m_cs);
        if (!m_chain) { LeaveCriticalSection(&m_cs); return m_rd->BookMark(id); }
        if (m_utt && !m_claimed && m_ubuf.empty() && m_umarks.empty()) {
            // between utterances (the engines put one after UnClaim): at the end of the output so far
            long long at = m_written + (long long)Queued();
            m_marks.push_back(std::make_pair(at, id));
            FxTrace("BookMark(%lu) between utterances, at output %lld", id, at);
            Pump();
            LeaveCriticalSection(&m_cs);
            return S_OK;
        }
        if (m_utt) {
            // its output position is known once the utterance has run (RunUtterance)
            m_umarks.push_back(std::make_pair(m_in - m_uttBase, id));
            m_chain->Event(FXEV_MARK, m_in - m_uttBase, NULL);
            FxTrace("BookMark(%lu) at utterance input %lld (held)", id, m_in - m_uttBase);
            Pump();
            LeaveCriticalSection(&m_cs);
            return S_OK;
        }
        // input sample m_in is output sample m_in (latency compensated): place it there
        m_marks.push_back(std::make_pair(m_in, id));
        m_chain->Event(FXEV_MARK, m_in - m_chainBase, NULL);
        FxTrace("BookMark(%lu) at input %lld (written %lld, queued %u)", id, m_in, m_written, (unsigned)Queued());
        Pump();
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }

    // from CFxDestNotify: the real destination has room again
    void OnRealEvent() {
        EnterCriticalSection(&m_cs);
        if (Queued() || !m_marks.empty() || m_unclaimPending) Pump();
        LeaveCriticalSection(&m_cs);
    }
};

STDMETHODIMP CFxDestNotify::AudioStop(WORD w) {
    if (m_audio) m_audio->OnRealEvent();
    return m_eng->AudioStop(w);
}
STDMETHODIMP CFxDestNotify::FreeSpace(DWORD b, BOOL eof) {
    if (m_audio) m_audio->OnRealEvent();
    return m_eng->FreeSpace(b, eof);
}

// The pitch tags of a tagged text, as Microsoft's readers keep them: \Pit=N\ asks for pitch N until the next
// tag (also in later texts), \Rst\ for the reader's own pitch `own` again. now: the pitch asked for before
// the text, then after it. line: the line's pitch, for the Wave Synth, which sets the middle of each line's
// intonation from it: the pitch asked for at each spoken character (not a space, not in a tag), averaged on
// a log scale, to 1/1000 Hz. A line without tags, or with them only before its first word, gets just that
// pitch; one that changes in the middle gets what lies in the middle of its intonation
// (voiceforge.wavesynth.native.tag_pitch does the same in Python).
static void TagPitch(const WCHAR *w, size_t n, double own, double &now, double &line) {
    std::vector<std::pair<double, size_t>> runs;            // (pitch, spoken characters), in the text's order
    auto spoken = [&](WCHAR c) {
        if (iswspace(c)) return;
        if (runs.empty() || runs.back().first != now) runs.push_back(std::make_pair(now, (size_t)0));
        runs.back().second++;
    };
    for (size_t i = 0; i < n; i++) {
        if (w[i] != L'\\') { spoken(w[i]); continue; }
        size_t j = i + 1;
        while (j < n && w[j] != L'\\') j++;
        if (j >= n) {                                        // no closing backslash: not a tag, spoken
            for (; i < n; i++) spoken(w[i]);
            break;
        }
        std::wstring t;
        for (size_t k = i + 1; k < j; k++) if (!iswspace(w[k])) t += (WCHAR)towlower(w[k]);
        if (t.compare(0, 4, L"pit=") == 0 && t.size() > 4) {
            double v = _wtof(t.c_str() + 4);
            if (v > 0 && v < 65536) now = v;
        } else if (t == L"rst") {
            now = own;
        }
        i = j;
    }
    line = runs.empty() ? now : runs[0].first;
    bool mixed = false;
    for (auto &r : runs) mixed = mixed || r.first != line;
    if (mixed) {
        double sum = 0;
        size_t count = 0;
        for (auto &r : runs) { sum += (double)r.second * log(r.first); count += r.second; }
        // to 1/1000 Hz: the same number as in Python, whose log and exp may differ in the last bit
        line = floor(exp(sum / (double)count) * 1000.0 + 0.5) / 1000.0;
    }
}

// =============================================================================================
// the central (one per Select)
// =============================================================================================
class CFxCentral : public ITTSCentralW {
    LONG m_ref = 1;
    ITTSCentralW *m_base;
    CFxAudio *m_audio;            // may be NULL (client passed an object without IAudio/IAudioDest)
    TTSMODEINFOW m_mi;
    std::vector<FxDelegate *> m_dels;
    CRITICAL_SECTION m_cs;
    // a Wave Synth mode follows the pitch the client asks the reader for, as the reader keeps it: from
    // ITTSAttributes::PitchSet (MS Agent's pitch for the character) and the \Pit=N\ tags of the texts
    // queued so far (a tag lasts until the next one; \Rst\ is the reader's own pitch again). The reader's
    // own pitch is read before the client can change it; 0: not followed.
    double m_pitch0 = 0, m_pitchNow = 0;
public:
    CFxCentral(ITTSCentralW *base, CFxAudio *audio, const TTSMODEINFOW &mi) : m_base(base), m_audio(audio), m_mi(mi) {
        InitializeCriticalSection(&m_cs);
        InterlockedIncrement(&g_objects);
        if (m_audio) m_audio->AddRef();
        ITTSAttributesW *attr = NULL;
        WORD p = 0;
        if (m_audio && m_audio->WaveSynth() && SUCCEEDED(m_base->QueryInterface(IID_ITTSAttributesW, (void **)&attr)) && attr) {
            if (SUCCEEDED(attr->PitchGet(&p)) && p) m_pitch0 = m_pitchNow = p;
            attr->Release();
        }
    }
    ~CFxCentral() {
        for (auto *d : m_dels) { d->inner->Release(); delete d; }
        m_base->Release();                    // the engine releases its audio object (our proxy) here
        if (m_audio) m_audio->Release();
        DeleteCriticalSection(&m_cs);
        InterlockedDecrement(&g_objects);
    }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (!ppv) return E_POINTER;
        *ppv = NULL;
        if (riid == IID_IUnknown || riid == IID_ITTSCentralW) { *ppv = static_cast<ITTSCentralW *>(this); AddRef(); return S_OK; }
        if (!IsForwardedIid(riid)) { FxTrace("central QI %s -> E_NOINTERFACE", GuidStr(riid).c_str()); return E_NOINTERFACE; }
        EnterCriticalSection(&m_cs);
        FxDelegate *found = NULL;
        for (auto *d : m_dels) if (d->iid == riid) found = d;
        if (!found) {
            IUnknown *inner = NULL;
            HRESULT hr = m_base->QueryInterface(riid, (void **)&inner);
            if (FAILED(hr) || !inner) { LeaveCriticalSection(&m_cs); return FAILED(hr) ? hr : E_NOINTERFACE; }
            bool attr = riid == IID_ITTSAttributesW || riid == IID_ITTSAttributesA;
            found = new FxDelegate{ attr ? g_attrVtbl : g_delegateVtbl, inner, this, riid };
            m_dels.push_back(found);
        }
        LeaveCriticalSection(&m_cs);
        *ppv = found;
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }

    // ITTSAttributes::PitchSet went to the reader: the texts queued after it start at this pitch (also when
    // the reader refuses it: the Wave Synth is not bound to the reader's range)
    void OnPitchSet(WORD pitch, HRESULT hr) {
        if (!m_pitch0 || !pitch) return;
        EnterCriticalSection(&m_cs);
        m_pitchNow = pitch;
        LeaveCriticalSection(&m_cs);
        FxTrace("PitchSet(%u) -> 0x%08lx", (unsigned)pitch, hr);
    }

    STDMETHODIMP Inject(LPCWSTR tag) { return m_base->Inject(tag); }
    STDMETHODIMP ModeGet(PTTSMODEINFOW p) { if (!p) return E_POINTER; *p = m_mi; return S_OK; }
    STDMETHODIMP Phoneme(VOICECHARSET cs, DWORD fl, SDATA t, PSDATA out) { return m_base->Phoneme(cs, fl, t, out); }
    STDMETHODIMP PosnGet(PQWORD p) { return m_base->PosnGet(p); }
    STDMETHODIMP TextData(VOICECHARSET cs, DWORD fl, SDATA t, PVOID sink, IID iid) {
        bool queued = false;
        if (m_audio && t.pData && t.dwSize >= 2) {
            const WCHAR *w = (const WCHAR *)t.pData; size_t n = t.dwSize / 2;
            while (n && !w[n - 1]) n--;
            double pitch = 1.0;                // the line's pitch asked for (TagPitch), over the reader's own
            if (m_pitch0) {
                EnterCriticalSection(&m_cs);
                double line = m_pitchNow;
                if (fl & TTSDATAFLAG_TAGGED) TagPitch(w, n, m_pitch0, m_pitchNow, line);
                pitch = line / m_pitch0;
                LeaveCriticalSection(&m_cs);
            }
            queued = m_audio->TextEvent(W2U(w, n), pitch);
        }
        HRESULT hr = m_base->TextData(cs, fl, t, sink, iid);
        if (FAILED(hr) && queued) m_audio->TextRefused();
        return hr;
    }
    STDMETHODIMP ToFileTime(PQWORD pq, FILETIME *pft) { return m_base->ToFileTime(pq, pft); }
    STDMETHODIMP AudioPause() { return m_base->AudioPause(); }
    STDMETHODIMP AudioResume() { return m_base->AudioResume(); }
    STDMETHODIMP AudioReset() { if (m_audio) m_audio->ClearTexts(); return m_base->AudioReset(); }
    STDMETHODIMP Register(PVOID sink, IID iid, DWORD *key) { return m_base->Register(sink, iid, key); }
    STDMETHODIMP UnRegister(DWORD key) { return m_base->UnRegister(key); }
};

static HRESULT STDMETHODCALLTYPE FxDelegateQI(FxDelegate *self, REFIID riid, void **ppv) { return self->outer->QueryInterface(riid, ppv); }
static HRESULT STDMETHODCALLTYPE FxAttrPitchSet(FxDelegate *self, WORD pitch) {
    typedef HRESULT(STDMETHODCALLTYPE * PitchSetFn)(IUnknown *, WORD);
    HRESULT hr = ((PitchSetFn)(*(void ***)self->inner)[4])(self->inner, pitch);
    self->outer->OnPitchSet(pitch, hr);
    return hr;
}
static ULONG STDMETHODCALLTYPE FxDelegateAddRef(FxDelegate *self) { return self->outer->AddRef(); }
static ULONG STDMETHODCALLTYPE FxDelegateRelease(FxDelegate *self) { return self->outer->Release(); }

// =============================================================================================
// the enumerator: ITTSEnumW + ITTSFindW
// =============================================================================================
struct FxMode {
    ModeCfg cfg;
    TTSMODEINFOW mi;          // published record
    ITTSEnumW *baseEnum;      // owned by the ModeSet
};

struct ModeSet {
    LONG ref = 1;
    Config cfg;
    std::vector<FxMode> modes;
    std::vector<ITTSEnumW *> enums;
    ModeSet() { InterlockedIncrement(&g_objects); }
    ~ModeSet() { for (auto *e : enums) e->Release(); InterlockedDecrement(&g_objects); }
    void AddRef() { InterlockedIncrement(&ref); }
    void Release() { if (!InterlockedDecrement(&ref)) delete this; }

    static bool FindBaseMode(ITTSEnumW *e, const GUID &g, TTSMODEINFOW *out) {
        e->Reset();
        for (int i = 0; i < 4096; i++) {
            TTSMODEINFOW m; ULONG got = 0;
            memset(&m, 0, sizeof m);
            HRESULT hr = e->Next(1, &m, &got);
            if (hr != S_OK || got != 1) break;
            if (m.gModeID == g) { *out = m; e->Reset(); return true; }
        }
        e->Reset();
        return false;
    }

    void Build() {
        LoadConfig(cfg);
        std::map<std::wstring, ITTSEnumW *> byKey;
        for (auto &mc : cfg.modes) {
            ITTSEnumW *e = NULL;
            auto it = byKey.find(mc.base.Key());
            if (it != byKey.end()) e = it->second;
            else {
                std::string why;
                if (FAILED(OpenBaseEnum(mc.base, &e, why)) || !e) {
                    FxLog("mode '%s' not listed: %s", W2U(mc.name).c_str(), why.c_str());
                    byKey[mc.base.Key()] = NULL;
                    continue;
                }
                byKey[mc.base.Key()] = e;
                enums.push_back(e);
            }
            if (!e) continue;
            TTSMODEINFOW bm;
            if (!FindBaseMode(e, mc.base.mode, &bm)) {
                FxLog("mode '%s' not listed: the base engine has no mode %s", W2U(mc.name).c_str(), GuidStr(mc.base.mode).c_str());
                continue;
            }
            FxMode fm;
            fm.cfg = mc;
            fm.baseEnum = e;
            fm.mi = bm;
            fm.mi.gEngineID = CLSID_FantasiaX;
            CopyW(fm.mi.szMfgName, TTSI_NAMELEN, L"VoiceForge");
            CopyW(fm.mi.szProductName, TTSI_NAMELEN, L"Fantasia X");
            fm.mi.gModeID = mc.guid;
            CopyW(fm.mi.szModeName, TTSI_NAMELEN, mc.name);
            if (!mc.speaker.empty()) CopyW(fm.mi.szSpeaker, TTSI_NAMELEN, mc.speaker);
            // a style of its own keeps ITTSFind (MS Agent's language/gender/age/style search for
            // characters without a TTSModeID) preferring the original mode over the effect mode
            std::wstring style = mc.style.empty() ? std::wstring(bm.szStyle) + L" (Fantasia X)" : mc.style;
            CopyW(fm.mi.szStyle, TTSI_STYLELEN, style);
            if (mc.gender >= 0) fm.mi.wGender = (WORD)mc.gender;
            if (mc.age >= 0) fm.mi.wAge = (WORD)mc.age;
            fm.mi.dwFeatures &= ~TTSFEATURE_PREFERRED;
            modes.push_back(fm);
        }
    }

    const FxMode *Find(const GUID &g) const {
        for (auto &m : modes) if (m.cfg.guid == g) return &m;
        return NULL;
    }
};

// The module of a base engine that OpenBaseEnum loaded (NULL when it came from CoCreateInstance)
static HMODULE BaseModule(const BaseSpec &b) {
    if (b.dll.empty()) return NULL;
    EnterCriticalSection(&g_cs);
    auto it = g_mods.find(Lower(b.dll));
    HMODULE m = it != g_mods.end() ? it->second : NULL;
    LeaveCriticalSection(&g_cs);
    return m;
}

// A Wave Synth mode needs the reader's phones: 1 when they can be heard (the engine is patched in
// memory, wshook.h), -1 when not (the mode then speaks with the reader's own voice), 0 for other modes.
static int WaveSynthReady(const FxMode *m) {
    if (!m->cfg.waveSynth) return 0;
#ifdef FX_HAVE_FXDSP
    std::string why;
    HMODULE mod = BaseModule(m->cfg.base);
    if (!mod) why = "its engine was not loaded from a file";
    else if (WsHookInstall(mod, why)) {
        static volatile LONG said = 0;
        if (!InterlockedExchange(&said, 1)) FxLog("Wave Synth: hearing the phones of %s", W2U(ModulePath(mod)).c_str());
        return 1;
    }
    FxLog("mode '%s': the Wave Synth cannot hear the reader's phones (%s); it speaks with the reader's own voice",
          W2U(m->cfg.name).c_str(), why.c_str());
#else
    FxLog("mode '%s': this FantasiaX.dll has no Wave Synth (built without the effect library); it speaks with the reader's own voice",
          W2U(m->cfg.name).c_str());
#endif
    return -1;
}

static HRESULT SelectMode(ModeSet *set, const GUID &g, ITTSCentralW **pp, IUnknown *audio) {
    if (!pp) return E_POINTER;
    *pp = NULL;
    const FxMode *m = set->Find(g);
    if (!m) { FxLog("Select %s: not a Fantasia X mode", GuidStr(g).c_str()); return E_INVALIDARG; }
    int ws = WaveSynthReady(m);
    CFxAudio *proxy = new CFxAudio(audio, m->cfg.chainJson, m->cfg.seed, W2U(m->cfg.name), m->cfg.kit, ws);
    IUnknown *give = audio;
    if (proxy->ok) give = static_cast<IAudio *>(proxy);
    else {
        FxLog("mode '%s': the client's audio object has no IAudio/IAudioDest; effects off", W2U(m->cfg.name).c_str());
        proxy->Release(); proxy = NULL;
    }
    ITTSCentralW *base = NULL;
    HRESULT hr = m->baseEnum->Select(m->cfg.base.mode, &base, give);
    if (FAILED(hr) || !base) {
        FxLog("mode '%s': base Select(%s) failed 0x%08lx", W2U(m->cfg.name).c_str(), GuidStr(m->cfg.base.mode).c_str(), hr);
        if (proxy) proxy->Release();
        return FAILED(hr) ? hr : E_FAIL;
    }
    CFxCentral *c = new CFxCentral(base, proxy, m->mi);
    if (proxy) proxy->Release();              // the central and the engine hold their own references
    FxLog("Select '%s' -> base %s", W2U(m->cfg.name).c_str(), GuidStr(m->cfg.base.mode).c_str());
    *pp = c;
    return S_OK;
}

class CFxEnum : public ITTSEnumW, public ITTSFindW {
    LONG m_ref = 1;
    ModeSet *m_set;
    ULONG m_pos = 0;
public:
    explicit CFxEnum(ModeSet *s) : m_set(s) { InterlockedIncrement(&g_objects); }
    ~CFxEnum() { m_set->Release(); InterlockedDecrement(&g_objects); }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_ITTSEnumW) *ppv = static_cast<ITTSEnumW *>(this);
        else if (riid == IID_ITTSFindW) *ppv = static_cast<ITTSFindW *>(this);
        else { *ppv = NULL; return E_NOINTERFACE; }
        AddRef(); return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }

    // ITTSEnumW
    STDMETHODIMP Next(ULONG celt, PTTSMODEINFOW rgelt, ULONG *pFetched) {
        if (!rgelt && celt) return E_POINTER;
        ULONG n = 0;
        while (n < celt && m_pos < m_set->modes.size()) rgelt[n++] = m_set->modes[m_pos++].mi;
        if (pFetched) *pFetched = n;
        return n == celt ? S_OK : S_FALSE;
    }
    STDMETHODIMP Skip(ULONG celt) {
        ULONG left = (ULONG)m_set->modes.size() - m_pos;
        if (celt > left) { m_pos = (ULONG)m_set->modes.size(); return S_FALSE; }
        m_pos += celt; return S_OK;
    }
    STDMETHODIMP Reset() { m_pos = 0; return S_OK; }
    STDMETHODIMP Clone(ITTSEnumW **pp) {
        if (!pp) return E_POINTER;
        m_set->AddRef();
        CFxEnum *c = new CFxEnum(m_set);
        c->m_pos = m_pos;
        *pp = static_cast<ITTSEnumW *>(c);
        return S_OK;
    }
    STDMETHODIMP Select(GUID g, PITTSCENTRALW *pp, LPUNKNOWN audio) { return SelectMode(m_set, g, pp, audio); }

    // ITTSFindW: weighted match (TTSMODEINFORANK weights; a NULL rank weighs every field the
    // template fills with 1). Ties go to the first mode.
    STDMETHODIMP Find(PTTSMODEINFOW want, PTTSMODEINFORANK rank, PTTSMODEINFOW out) {
        if (!want || !out) return E_POINTER;
        if (m_set->modes.empty()) return E_FAIL;
        TTSMODEINFORANK r1;
        if (!rank) { DWORD *p = (DWORD *)&r1; for (size_t i = 0; i < sizeof r1 / 4; i++) p[i] = 1; rank = &r1; }
        long best = -1; size_t bi = 0;
        for (size_t i = 0; i < m_set->modes.size(); i++) {
            const TTSMODEINFOW &m = m_set->modes[i].mi;
            long s = 0;
            if (want->gEngineID != GUID_NULL && want->gEngineID == m.gEngineID) s += rank->dwEngineID;
            if (want->gModeID != GUID_NULL && want->gModeID == m.gModeID) s += rank->dwModeID;
            if (want->szMfgName[0] && !_wcsicmp(want->szMfgName, m.szMfgName)) s += rank->dwMfgName;
            if (want->szProductName[0] && !_wcsicmp(want->szProductName, m.szProductName)) s += rank->dwProductName;
            if (want->szModeName[0] && !_wcsicmp(want->szModeName, m.szModeName)) s += rank->dwModeName;
            if (want->language.LanguageID && want->language.LanguageID == m.language.LanguageID) s += rank->dwLanguage;
            if (want->language.szDialect[0] && !_wcsicmp(want->language.szDialect, m.language.szDialect)) s += rank->dwDialect;
            if (want->szSpeaker[0] && !_wcsicmp(want->szSpeaker, m.szSpeaker)) s += rank->dwSpeaker;
            if (want->szStyle[0] && !_wcsicmp(want->szStyle, m.szStyle)) s += rank->dwStyle;
            if (want->wGender == m.wGender) s += rank->dwGender;
            if (want->wAge && want->wAge == m.wAge) s += rank->dwAge;
            if (want->dwFeatures && (m.dwFeatures & want->dwFeatures) == want->dwFeatures) s += rank->dwFeatures;
            if (want->dwInterfaces && (m.dwInterfaces & want->dwInterfaces) == want->dwInterfaces) s += rank->dwInterfaces;
            if (want->dwEngineFeatures && (m.dwEngineFeatures & want->dwEngineFeatures) == want->dwEngineFeatures) s += rank->dwEngineFeatures;
            if (s > best) { best = s; bi = i; }
        }
        *out = m_set->modes[bi].mi;
        return S_OK;
    }
    // ITTSEnumW::Select and ITTSFindW::Select have the same name and signature: the one override
    // above serves both vtables.
};

// =============================================================================================
// class factory + exports
// =============================================================================================
class CFxFactory : public IClassFactory {
public:
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_IClassFactory) { *ppv = this; return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return 2; }
    STDMETHODIMP_(ULONG) Release() { return 1; }
    STDMETHODIMP CreateInstance(IUnknown *outer, REFIID riid, void **ppv) {
        if (!ppv) return E_POINTER;
        *ppv = NULL;
        if (outer) return CLASS_E_NOAGGREGATION;
        ModeSet *s = new ModeSet();
        s->Build();
        CFxEnum *e = new CFxEnum(s);
        HRESULT hr = e->QueryInterface(riid, ppv);
        e->Release();
        FxLog("CreateInstance(%s) -> 0x%08lx, %u mode(s)", GuidStr(riid).c_str(), hr, (unsigned)s->modes.size());
        return hr;
    }
    STDMETHODIMP LockServer(BOOL) { return S_OK; }
};
static CFxFactory g_factory;

extern "C" HRESULT STDAPICALLTYPE DllGetClassObject(REFCLSID clsid, REFIID riid, LPVOID *ppv) {
    if (!ppv) return E_POINTER;
    *ppv = NULL;
    if (clsid != CLSID_FantasiaX) return CLASS_E_CLASSNOTAVAILABLE;
    return g_factory.QueryInterface(riid, ppv);
}

// The base engines this DLL loads are never unloaded, so it stays loaded too.
extern "C" HRESULT STDAPICALLTYPE DllCanUnloadNow(void) { return S_FALSE; }

// Diagnostics: "FantasiaX <version> (FantasiaX-backends: builtin[+fxdsp])".
extern "C" const char *__stdcall FantasiaXVersion(void) {
    static std::string s = std::string("FantasiaX " FANTASIAX_VERSION " (") + FxChainBackends() + ")";
    return s.c_str();
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_hInst = h;
        InitializeCriticalSection(&g_cs);
        DisableThreadLibraryCalls(h);
    }
    return TRUE;
}
