// fxprobe.cpp - lifecycle test client for Fantasia X (32-bit console, test-only).
//
// sapi4render renders one utterance per process. MS Agent keeps one ITTSCentral per character and
// speaks many times, stops speech with ITTSCentral::AudioReset, and finds voices through
// ITTSEnumW/ITTSFindW. fxprobe drives an engine DLL (Fantasia X or a base engine, loaded with
// DllGetClassObject, no registry) through those paths with an in-memory audio destination that
// behaves like sapi4render's "custom" sink, and prints one JSON document:
//
//   fxprobe enum  --engine-dll DLL --engine-clsid {G}
//       every mode (Next with pceltFetched = NULL, as speech.dll calls it), Next(3) batching, Skip,
//       Clone, ITTSFindW::Find for each mode's language + gender, QI of a selected central
//   fxprobe speak --engine-dll DLL --engine-clsid {G} --voice {MODE} --out PREFIX
//                 --text-file T1 [--text-file T2 ...] [--reset-after N] [--reset-after-ms T]
//       one central, the texts spoken one after the other (PREFIX<i>.pcm = raw 16-bit PCM of
//       utterance i); --reset-after N calls AudioReset after N Visual events of the first text,
//       --reset-after-ms T calls it T ms after the first text's TextData (with a small T, while the
//       engine is still making that line: a whole-utterance chain raises no Visual event before).
//       Events: [utt, src, type, qTimeStamp, bm_pos (-1 unless raised inside a bookmark
//       delivery), data].
//   fxprobe agentsim --engine-dll FantasiaX.dll --voice {MODE} --text-file T [--sink custom|mm]
//                    [--speed N] [--pitch N] [--out PREFIX]
//       MS Agent 2.0's exact TTS path (AgentSvr.exe 0x41526e / 0x412395 / 0x415162) through the
//       SAPI 4 runtime's own enumerator (speech.dll CLSID_TTSEnumerator), WITHOUT registering
//       anything: the engine's class object is registered for this process only
//       (CoRegisterClassObject) and speech.dll's RegEnumValueA import is hooked in this process so
//       that the HKLM ...\Voice\TextToSpeech\Engine key it reads lists only the probed engine. The
//       registry is never written. --sink mm plays through speech.dll's MMAudioDest (the sound
//       card, as Agent does) and adds wall-clock times to the events.
#define UNICODE
#define _UNICODE
#define NOMINMAX
#include "../sapi4x.h"
#include <stdio.h>
#include <string>
#include <vector>
#include <deque>

#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "advapi32.lib")

static HWND g_hwnd;
static const UINT WM_PUMP = WM_APP + 7;
static int g_utt = 0;
static int g_bmDepth = 0;
static long long g_bmPos = -1;

static std::string W2U(const wchar_t *w, int n = -1) {
    if (!w) return "";
    int len = WideCharToMultiByte(CP_UTF8, 0, w, n, NULL, 0, NULL, NULL);
    std::string s(len > 0 ? len : 0, '\0');
    if (len > 0) WideCharToMultiByte(CP_UTF8, 0, w, n, &s[0], len, NULL, NULL);
    if (n == -1 && !s.empty() && s.back() == 0) s.pop_back();
    return s;
}
static std::string G(const GUID &g) { wchar_t b[64]; StringFromGUID2(g, b, 64); return W2U(b); }
static std::string J(const std::string &s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += (char)c; }
        else if (c < 0x20) { char b[8]; sprintf_s(b, "\\u%04x", c); o += b; }
        else o += (char)c;
    }
    return o + "\"";
}
static void Die(const char *m, HRESULT hr = 0) { fprintf(stderr, "error: %s (0x%08lx)\n", m, hr); exit(2); }

struct Ev { int utt; std::string src, type; long long ts, bm; std::string data; DWORD ms; };
static std::vector<Ev> g_ev;
static DWORD g_t0 = 0;                 // agentsim: wall clock of TextData
static void Add(const char *src, const char *type, long long ts, const std::string &data) {
    g_ev.push_back({ g_utt, src, type, ts, g_bmDepth > 0 ? g_bmPos : -1, data, g_t0 ? GetTickCount() - g_t0 : 0 });
}

class Notify : public ITTSNotifySinkW {
    LONG r = 1;
public:
    int visual = 0, start = 0, stop = 0;
    STDMETHODIMP QueryInterface(REFIID i, void **p) {
        if (i == IID_IUnknown || i == IID_ITTSNotifySinkW) { *p = this; AddRef(); return S_OK; }
        *p = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&r); }
    STDMETHODIMP_(ULONG) Release() { return InterlockedDecrement(&r); }
    STDMETHODIMP AttribChanged(DWORD a) { Add("tts", "AttribChanged", -1, std::to_string(a)); return S_OK; }
    STDMETHODIMP AudioStart(QWORD t) { start++; Add("tts", "AudioStart", (long long)t, ""); return S_OK; }
    STDMETHODIMP AudioStop(QWORD t) { stop++; Add("tts", "AudioStop", (long long)t, ""); return S_OK; }
    STDMETHODIMP Visual(QWORD t, WCHAR ipa, WCHAR eng, DWORD hints, PTTSMOUTH m) {
        visual++;
        char b[64]; sprintf_s(b, "%u/%u/%lu", (unsigned)ipa, (unsigned)eng, hints);
        Add("tts", "Visual", (long long)t, b);
        (void)m; return S_OK;
    }
};

class BufNotify : public ITTSBufNotifySink {
    LONG r = 1;
public:
    int done = 0; DWORD doneFlags = 0;
    STDMETHODIMP QueryInterface(REFIID i, void **p) {
        if (i == IID_IUnknown || i == IID_ITTSBufNotifySink) { *p = this; AddRef(); return S_OK; }
        *p = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&r); }
    STDMETHODIMP_(ULONG) Release() { return InterlockedDecrement(&r); }
    STDMETHODIMP TextDataDone(QWORD t, DWORD f) { done++; doneFlags = f; Add("buf", "TextDataDone", (long long)t, std::to_string(f)); return S_OK; }
    STDMETHODIMP TextDataStarted(QWORD t) { Add("buf", "TextDataStarted", (long long)t, ""); return S_OK; }
    STDMETHODIMP BookMark(QWORD t, DWORD m) { Add("buf", "BookMark", (long long)t, std::to_string(m)); return S_OK; }
    STDMETHODIMP WordPosition(QWORD t, DWORD o) { Add("buf", "WordPosition", (long long)t, std::to_string(o)); return S_OK; }
};

// In-memory destination: "plays" instantly from the message loop, bookmarks in stream order with
// the play position set to the bookmark's offset (the protocol of sapi4render's custom sink).
class Sink : public IAudio, public IAudioDest {
    LONG r = 1;
    IAudioDestNotifySink *n = NULL;
    struct BM { long long pos; DWORD id; };
    std::deque<BM> bm, flushed;
    bool claimed = false, started = false, startSent = false, allowStart = false, wantFree = false, posted = false;
public:
    std::vector<BYTE> wfx;
    std::vector<std::vector<BYTE>> pcm;          // per utterance
    long long written = 0, played = 0;
    void Kick() { if (!posted) { posted = true; PostMessage(g_hwnd, WM_PUMP, 0, 0); } }
    bool Idle() { return !claimed && !startSent && bm.empty() && flushed.empty() && played == written; }
    void Pump() {
        posted = false;
        for (int guard = 0; guard < 100000 && n; guard++) {
            if (!flushed.empty()) { DWORD id = flushed.front().id; flushed.pop_front(); n->BookMark(id, TRUE); continue; }
            bool playing = started || claimed;
            if (playing && !startSent && allowStart && (claimed || played < written)) { startSent = true; allowStart = false; n->AudioStart(); continue; }
            if (playing && !bm.empty() && bm.front().pos <= written) {
                played = bm.front().pos; DWORD id = bm.front().id; bm.pop_front();
                g_bmPos = played; g_bmDepth++; n->BookMark(id, FALSE); g_bmDepth--; continue;
            }
            if (playing && played < written) { played = written; if (wantFree) { wantFree = false; n->FreeSpace(0x10000, TRUE); } continue; }
            if (wantFree && playing) { wantFree = false; n->FreeSpace(0x10000, TRUE); continue; }
            if (startSent && !claimed && played == written && bm.empty()) { startSent = false; n->AudioStop(IANSRSN_NODATA); continue; }
            break;
        }
    }
    STDMETHODIMP QueryInterface(REFIID i, void **p) {
        if (i == IID_IUnknown || i == IID_IAudio) *p = static_cast<IAudio *>(this);
        else if (i == IID_IAudioDest) *p = static_cast<IAudioDest *>(this);
        else { *p = NULL; return E_NOINTERFACE; }
        AddRef(); return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&r); }
    STDMETHODIMP_(ULONG) Release() { return InterlockedDecrement(&r); }
    STDMETHODIMP Flush() {
        long long drop = written - played;
        if (drop) { auto &v = pcm[g_utt]; v.resize(v.size() - (size_t)drop); written = played; }
        for (auto &b : bm) flushed.push_back(b);
        bm.clear(); Kick(); return S_OK;
    }
    STDMETHODIMP LevelGet(DWORD *p) { *p = 0xFFFFFFFF; return S_OK; }
    STDMETHODIMP LevelSet(DWORD) { return S_OK; }
    STDMETHODIMP PassNotify(PVOID p, IID i) {
        if (i != IID_IAudioDestNotifySink) return E_NOINTERFACE;
        if (n) n->Release();
        n = (IAudioDestNotifySink *)p; if (n) n->AddRef(); return S_OK;
    }
    STDMETHODIMP PosnGet(PQWORD p) { *p = (QWORD)played; return S_OK; }
    STDMETHODIMP Claim() { claimed = true; allowStart = true; Kick(); return S_OK; }
    STDMETHODIMP UnClaim() { claimed = false; Kick(); return S_OK; }
    STDMETHODIMP Start() { started = true; Kick(); return S_OK; }
    STDMETHODIMP Stop() { started = false; Kick(); return S_OK; }
    STDMETHODIMP TotalGet(PQWORD p) { *p = (QWORD)written; return S_OK; }
    STDMETHODIMP ToFileTime(PQWORD, FILETIME *f) { GetSystemTimeAsFileTime(f); return S_OK; }
    STDMETHODIMP WaveFormatGet(PSDATA d) {
        if (wfx.empty()) { d->pData = NULL; d->dwSize = 0; return FX_AUDERR_NEEDWAVEFORMAT; }
        d->pData = CoTaskMemAlloc(wfx.size()); memcpy(d->pData, wfx.data(), wfx.size()); d->dwSize = (DWORD)wfx.size(); return S_OK;
    }
    STDMETHODIMP WaveFormatSet(SDATA d) { wfx.assign((BYTE *)d.pData, (BYTE *)d.pData + d.dwSize); return S_OK; }
    STDMETHODIMP FreeSpace(DWORD *p, BOOL *e) {
        long long pend = written - played;
        if (p) *p = pend >= 0x10000 ? 0 : (DWORD)(0x10000 - pend);
        if (e) *e = pend == 0;
        if (pend) { wantFree = true; Kick(); }
        return S_OK;
    }
    STDMETHODIMP DataSet(PVOID p, DWORD dw) {
        pcm[g_utt].insert(pcm[g_utt].end(), (BYTE *)p, (BYTE *)p + dw);
        written += dw; if (dw) allowStart = true; Kick(); return S_OK;
    }
    STDMETHODIMP BookMark(DWORD id) { bm.push_back({ written, id }); Kick(); return S_OK; }
};
static Sink *g_sink;

static LRESULT CALLBACK WndProc(HWND h, UINT m, WPARAM w, LPARAM l) {
    if (m == WM_PUMP) { g_sink->Pump(); return 0; }
    return DefWindowProc(h, m, w, l);
}
static void PumpMs(double ms) {
    DWORD end = GetTickCount() + (DWORD)ms; MSG msg;
    while ((int)(end - GetTickCount()) > 0) {
        while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); }
        MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
    }
}

typedef HRESULT(STDAPICALLTYPE *PFN)(REFCLSID, REFIID, LPVOID *);
static ITTSEnumW *OpenEnum(const std::wstring &dll, const GUID &clsid) {
    HMODULE m = LoadLibraryExW(dll.c_str(), NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!m) Die("LoadLibrary failed", GetLastError());
    PFN f = (PFN)GetProcAddress(m, "DllGetClassObject");
    IClassFactory *cf = NULL;
    HRESULT hr = f(clsid, IID_IClassFactory, (void **)&cf);
    if (FAILED(hr)) Die("DllGetClassObject", hr);
    ITTSEnumW *e = NULL;
    hr = cf->CreateInstance(NULL, IID_ITTSEnumW, (void **)&e);
    cf->Release();
    if (FAILED(hr)) Die("CreateInstance(ITTSEnumW)", hr);
    return e;
}
static std::wstring ReadText(const std::wstring &p) {
    FILE *f = NULL; if (_wfopen_s(&f, p.c_str(), L"rb") || !f) Die("cannot open text file");
    std::string b; char buf[4096]; size_t r;
    while ((r = fread(buf, 1, sizeof buf, f)) > 0) b.append(buf, r);
    fclose(f);
    if (b.size() >= 3 && (BYTE)b[0] == 0xEF) b.erase(0, 3);
    int n = MultiByteToWideChar(CP_UTF8, 0, b.data(), (int)b.size(), NULL, 0);
    std::wstring w(n, L'\0'); MultiByteToWideChar(CP_UTF8, 0, b.data(), (int)b.size(), &w[0], n);
    return w;
}

static int CmdEnum(ITTSEnumW *e) {
    std::vector<TTSMODEINFOW> all;
    e->Reset();
    for (;;) {                          // speech.dll's call: Next(1, buf, NULL), stop on S_FALSE
        TTSMODEINFOW m; memset(&m, 0, sizeof m);
        HRESULT hr = e->Next(1, &m, NULL);
        if (hr != S_OK) break;
        all.push_back(m);
        if (all.size() > 500) break;
    }
    e->Reset();
    TTSMODEINFOW b3[3]; ULONG got = 0; HRESULT h3 = e->Next(3, b3, &got);
    bool batchOk = got == std::min<size_t>(3, all.size()) && (got == 0 || b3[0].gModeID == all[0].gModeID);
    e->Reset(); HRESULT hs = e->Skip(1);
    TTSMODEINFOW m2; memset(&m2, 0, sizeof m2); got = 0; e->Next(1, &m2, &got);
    bool skipOk = all.size() < 2 || (SUCCEEDED(hs) && got == 1 && m2.gModeID == all[1].gModeID);
    ITTSEnumW *c = NULL; HRESULT hc = e->Clone(&c);
    bool cloneOk = false;
    if (SUCCEEDED(hc) && c) {
        TTSMODEINFOW m3; memset(&m3, 0, sizeof m3); got = 0; c->Next(1, &m3, &got);
        cloneOk = all.size() < 3 || (got == 1 && m3.gModeID == all[2].gModeID);   // the clone continues at the copied position
        c->Release();
    }
    ITTSFindW *f = NULL; HRESULT hf = e->QueryInterface(IID_ITTSFindW, (void **)&f);
    printf("{\"modes\":[");
    for (size_t i = 0; i < all.size(); i++)
        printf("%s{\"guid\":%s,\"name\":%s,\"engine\":%s,\"lang\":%u,\"gender\":%u,\"features\":%lu,\"interfaces\":%lu}", i ? "," : "",
               J(G(all[i].gModeID)).c_str(), J(W2U(all[i].szModeName)).c_str(), J(G(all[i].gEngineID)).c_str(),
               all[i].language.LanguageID, all[i].wGender, all[i].dwFeatures, all[i].dwInterfaces);
    printf("],\"next3_hr\":\"0x%08lx\",\"next3_ok\":%s,\"skip_ok\":%s,\"clone_ok\":%s,\"find_qi\":\"0x%08lx\",\"find\":[",
           h3, batchOk ? "true" : "false", skipOk ? "true" : "false", cloneOk ? "true" : "false", hf);
    for (size_t i = 0; f && i < all.size(); i++) {
        TTSMODEINFOW want; memset(&want, 0, sizeof want);
        want.gModeID = all[i].gModeID;
        TTSMODEINFORANK rk; memset(&rk, 0, sizeof rk); rk.dwModeID = 10;
        TTSMODEINFOW got1; memset(&got1, 0, sizeof got1);
        HRESULT hr = f->Find(&want, &rk, &got1);
        printf("%s{\"hr\":\"0x%08lx\",\"match\":%s}", i ? "," : "", hr, SUCCEEDED(hr) && got1.gModeID == all[i].gModeID ? "true" : "false");
    }
    printf("]");
    if (f) f->Release();
    // QI of a selected central (first mode)
    if (!all.empty()) {
        g_sink = new Sink(); g_sink->pcm.resize(1);
        ITTSCentralW *ct = NULL;
        HRESULT hr = e->Select(all[0].gModeID, &ct, static_cast<IAudio *>(g_sink));
        printf(",\"select_hr\":\"0x%08lx\"", hr);
        if (SUCCEEDED(hr) && ct) {
            TTSMODEINFOW mg; memset(&mg, 0, sizeof mg);
            ct->ModeGet(&mg);
            printf(",\"modeget_same\":%s,\"qi\":{", memcmp(&mg, &all[0], sizeof mg) == 0 ? "true" : "false");
            struct { const char *n; const IID *i; } q[] = { { "ITTSAttributesW", &IID_ITTSAttributesW }, { "ITTSDialogsW", &IID_ITTSDialogsW },
                { "ILexPronounceW", &IID_ILexPronounceW }, { "ILexPronounce2W", &IID_ILexPronounce2W }, { "IAttributesW", &IID_IAttributesW },
                { "ITTSAttributesA", &IID_ITTSAttributesA }, { "ITTSDialogsA", &IID_ITTSDialogsA }, { "ILexPronounceA", &IID_ILexPronounceA },
                { "ITTSCentralA", &IID_ITTSCentralA }, { "ITTSNotifySinkW", &IID_ITTSNotifySinkW } };
            IUnknown *ident = NULL; ct->QueryInterface(IID_IUnknown, (void **)&ident);
            for (size_t i = 0; i < sizeof q / sizeof q[0]; i++) {
                IUnknown *p = NULL;
                HRESULT h = ct->QueryInterface(*q[i].i, (void **)&p);
                bool sameId = false;
                if (p) { IUnknown *u = NULL; p->QueryInterface(IID_IUnknown, (void **)&u); sameId = u == ident; if (u) u->Release(); }
                printf("%s%s:{\"hr\":\"0x%08lx\",\"identity\":%s}", i ? "," : "", J(q[i].n).c_str(), h, sameId ? "true" : "false");
                if (p) p->Release();
            }
            printf("}");
            // W and A attribute interfaces (same slots; MS Agent uses the A one: SpeedSet, PitchSet)
            const IID *ai[2] = { &IID_ITTSAttributesW, &IID_ITTSAttributesA };
            const char *an[2] = { "attr", "attrA" };
            for (int k = 0; k < 2; k++) {
                ITTSAttributesW *a = NULL;
                if (SUCCEEDED(ct->QueryInterface(*ai[k], (void **)&a)) && a) {
                    WORD pitch = 0; DWORD speed = 0; HRESULT h1 = a->PitchGet(&pitch), h2 = a->SpeedGet(&speed);
                    HRESULT h3s = a->PitchSet((WORD)(pitch + 10)); WORD p2 = 0; a->PitchGet(&p2);
                    HRESULT h4 = a->SpeedSet(speed + 5); DWORD s2 = 0; a->SpeedGet(&s2);
                    a->PitchSet(pitch); a->SpeedSet(speed);
                    printf(",\"%s\":{\"pitch\":%u,\"speed\":%lu,\"hr\":\"0x%08lx/0x%08lx/0x%08lx/0x%08lx\",\"pitch_after_set\":%u,\"speed_after_set\":%lu}",
                           an[k], pitch, speed, h1, h2, h3s, h4, p2, s2);
                    a->Release();
                }
            }
            if (ident) ident->Release();
            PumpMs(150);
            ct->Release();
            PumpMs(100);
        }
    }
    printf("}\n");
    return 0;
}

static int CmdSpeak(ITTSEnumW *e, const GUID &mode, const std::vector<std::wstring> &texts, const std::wstring &out, int resetAfter,
                    int resetAfterMs) {
    g_sink = new Sink();
    g_sink->pcm.resize(texts.size());
    ITTSCentralW *c = NULL;
    HRESULT hr = e->Select(mode, &c, static_cast<IAudio *>(g_sink));
    if (FAILED(hr) || !c) Die("Select", hr);
    Notify *tn = new Notify(); DWORD key = 0;
    c->Register(static_cast<ITTSNotifySinkW *>(tn), IID_ITTSNotifySinkW, &key);
    std::vector<std::string> status;
    for (size_t u = 0; u < texts.size(); u++) {
        g_utt = (int)u;
        BufNotify *bn = new BufNotify();
        SDATA d; d.pData = (PVOID)texts[u].c_str(); d.dwSize = (DWORD)((texts[u].size() + 1) * 2);
        int vis0 = tn->visual, stop0 = tn->stop;
        hr = c->TextData(CHARSET_TEXT, TTSDATAFLAG_TAGGED, d, static_cast<ITTSBufNotifySink *>(bn), IID_ITTSBufNotifySink);
        if (FAILED(hr)) Die("TextData", hr);
        DWORD t0 = GetTickCount(), quiet = 0; size_t nev = g_ev.size();
        bool didReset = false;
        std::string st = "timeout";
        MSG msg;
        while (GetTickCount() - t0 < 60000) {
            while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); }
            if (u == 0 && !didReset && ((resetAfter > 0 && tn->visual - vis0 >= resetAfter) ||
                                        (resetAfterMs >= 0 && GetTickCount() - t0 >= (DWORD)resetAfterMs))) {
                didReset = true;
                HRESULT hrr = c->AudioReset();
                Add("app", "AudioReset", -1, std::to_string((unsigned long)hrr));
            }
            bool done = bn->done > 0 && tn->stop - stop0 >= 1 && g_sink->Idle();
            if (g_ev.size() != nev) { nev = g_ev.size(); quiet = GetTickCount(); }
            if (done && GetTickCount() - quiet > 300) { st = "done"; break; }
            MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
        }
        status.push_back(st + (didReset ? "+reset" : ""));
        bn->Release();
        std::wstring p = out + std::to_wstring(u) + L".pcm";
        FILE *f = NULL;
        if (!_wfopen_s(&f, p.c_str(), L"wb") && f) { fwrite(g_sink->pcm[u].data(), 1, g_sink->pcm[u].size(), f); fclose(f); }
    }
    c->UnRegister(key);
    PumpMs(150);
    c->Release();
    PumpMs(100);
    printf("{\"status\":[");
    for (size_t i = 0; i < status.size(); i++) printf("%s%s", i ? "," : "", J(status[i]).c_str());
    printf("],\"bytes\":[");
    for (size_t i = 0; i < texts.size(); i++) printf("%s%u", i ? "," : "", (unsigned)g_sink->pcm[i].size());
    printf("],\"events\":[\n");
    for (size_t i = 0; i < g_ev.size(); i++) {
        const Ev &v = g_ev[i];
        printf("%s[%d,%s,%s,%lld,%lld,%s]\n", i ? "," : "", v.utt, J(v.src).c_str(), J(v.type).c_str(), v.ts, v.bm, J(v.data).c_str());
    }
    printf("]}\n");
    return 0;
}

// ---------------------------------------------------------------------------------------------
// agentsim: speech.dll's enumerator with an in-process, read-only view of the Engine key
// ---------------------------------------------------------------------------------------------
typedef LONG(WINAPI *PFN_OPEN)(HKEY, LPCSTR, DWORD, REGSAM, PHKEY);
typedef LONG(WINAPI *PFN_ENUM)(HKEY, DWORD, LPSTR, LPDWORD, LPDWORD, LPDWORD, LPBYTE, LPDWORD);
typedef LONG(WINAPI *PFN_CLOSE)(HKEY);
static PFN_OPEN g_realOpen; static PFN_ENUM g_realEnum; static PFN_CLOSE g_realClose;
static HKEY g_engineKey = NULL;
static char g_injName[] = "FxProbeEngine";
static char g_injData[64];
static int g_enumCalls = 0;

static LONG WINAPI HookOpen(HKEY root, LPCSTR sub, DWORD opt, REGSAM sam, PHKEY out) {
    LONG r = g_realOpen(root, sub, opt, sam, out);
    if (r == ERROR_SUCCESS && root == HKEY_LOCAL_MACHINE && sub && !_stricmp(sub, "Software\\Voice\\TextToSpeech\\Engine")) g_engineKey = *out;
    return r;
}
static LONG WINAPI HookClose(HKEY k) { if (k == g_engineKey) g_engineKey = NULL; return g_realClose(k); }
// speech.dll 0x6357482f: RegEnumValueA(engineKey, i, name[0x80], &nameLen, 0, &type, data[0x40], &dataLen)
static LONG WINAPI HookEnum(HKEY k, DWORD i, LPSTR name, LPDWORD nameLen, LPDWORD res, LPDWORD type, LPBYTE data, LPDWORD dataLen) {
    if (!g_engineKey || k != g_engineKey) return g_realEnum(k, i, name, nameLen, res, type, data, dataLen);
    g_enumCalls++;
    if (i > 0) return ERROR_NO_MORE_ITEMS;           // only the probed engine
    DWORD nl = (DWORD)strlen(g_injName), dl = (DWORD)strlen(g_injData) + 1;
    if (!nameLen || *nameLen <= nl || (data && dataLen && *dataLen < dl)) return ERROR_MORE_DATA;
    memcpy(name, g_injName, nl + 1); *nameLen = nl;
    if (type) *type = REG_SZ;
    if (data && dataLen) { memcpy(data, g_injData, dl); *dataLen = dl; }
    return ERROR_SUCCESS;
}
static bool PatchIat(HMODULE mod, const char *fn, void *hook, void **orig) {
    BYTE *base = (BYTE *)mod;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    void *want = (void *)GetProcAddress(GetModuleHandleW(L"advapi32.dll"), fn);
    for (IMAGE_IMPORT_DESCRIPTOR *d = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress); d->Name; d++) {
        if (_stricmp((char *)(base + d->Name), "ADVAPI32.dll")) continue;
        IMAGE_THUNK_DATA *t = (IMAGE_THUNK_DATA *)(base + d->FirstThunk);
        IMAGE_THUNK_DATA *o = d->OriginalFirstThunk ? (IMAGE_THUNK_DATA *)(base + d->OriginalFirstThunk) : NULL;
        for (int k = 0; t[k].u1.Function; k++) {
            bool hit = (void *)t[k].u1.Function == want;
            if (!hit && o && !(o[k].u1.Ordinal & IMAGE_ORDINAL_FLAG))
                hit = !strcmp((char *)((IMAGE_IMPORT_BY_NAME *)(base + o[k].u1.AddressOfData))->Name, fn);
            if (!hit) continue;
            DWORD old; VirtualProtect(&t[k].u1.Function, sizeof(void *), PAGE_READWRITE, &old);
            *orig = (void *)t[k].u1.Function;
            t[k].u1.Function = (DWORD)(DWORD_PTR)hook;
            VirtualProtect(&t[k].u1.Function, sizeof(void *), old, &old);
            return true;
        }
    }
    return false;
}

S4_GUID(IID_IAudioMultiMediaDevice, 0xB68AD320, 0xC743, 0x11CD, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);

static int CmdAgentSim(const std::wstring &dll, const GUID &clsid, const GUID &mode, const std::wstring &text,
                       const std::wstring &sinkKind, long speed, long pitch, const std::wstring &out) {
    // 1. the engine's class object, for this process only
    HMODULE m = LoadLibraryExW(dll.c_str(), NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!m) Die("LoadLibrary engine", GetLastError());
    PFN f = (PFN)GetProcAddress(m, "DllGetClassObject");
    IClassFactory *cf = NULL;
    HRESULT hr = f(clsid, IID_IClassFactory, (void **)&cf);
    if (FAILED(hr)) Die("DllGetClassObject", hr);
    DWORD cookie = 0;
    hr = CoRegisterClassObject(clsid, cf, CLSCTX_INPROC_SERVER, REGCLS_MULTIPLEUSE, &cookie);
    if (FAILED(hr)) Die("CoRegisterClassObject", hr);
    // 2. speech.dll (the registered TTS enumerator) with the read-only Engine-key view
    wchar_t sp[MAX_PATH] = L"C:\\WINDOWS\\speech\\Speech.dll";
    HKEY h; DWORD sz = sizeof sp;
    if (!RegOpenKeyExW(HKEY_CLASSES_ROOT, L"CLSID\\{D67C0280-C743-11CD-80E5-00AA003E4B50}\\InprocServer32", 0, KEY_READ, &h)) {
        RegQueryValueExW(h, NULL, NULL, NULL, (BYTE *)sp, &sz); RegCloseKey(h);
    }
    HMODULE speech = LoadLibraryW(sp);
    if (!speech) Die("speech.dll (SAPI 4 runtime) not installed", GetLastError());
    if (!PatchIat(speech, "RegOpenKeyExA", (void *)HookOpen, (void **)&g_realOpen) ||
        !PatchIat(speech, "RegEnumValueA", (void *)HookEnum, (void **)&g_realEnum) ||
        !PatchIat(speech, "RegCloseKey", (void *)HookClose, (void **)&g_realClose)) Die("cannot hook speech.dll's registry imports");
    std::string cs = G(clsid);
    strcpy_s(g_injData, cs.c_str());
    // 3. AgentSvr 0x41a4d7: CoCreateInstance(CLSID_TTSEnumerator, CLSCTX_INPROC_SERVER, ITTSEnumW)
    ITTSEnumW *e = NULL;
    hr = CoCreateInstance(CLSID_TTSEnumerator, NULL, CLSCTX_INPROC_SERVER, IID_ITTSEnumW, (void **)&e);
    if (FAILED(hr)) Die("CoCreateInstance(CLSID_TTSEnumerator)", hr);
    // 4. AgentSvr 0x412395: Next(1) until gModeID matches
    std::vector<std::string> listed; TTSMODEINFOW mi; bool found = false;
    for (int i = 0; i < 500; i++) {
        TTSMODEINFOW t; ULONG got = 0; memset(&t, 0, sizeof t);
        if (e->Next(1, &t, &got) == 1 || !got) break;
        listed.push_back(W2U(t.szModeName));
        if (t.gModeID == mode && !found) { mi = t; found = true; }
    }
    if (!found) Die("the mode is not listed by speech.dll's enumerator");
    // 5. the audio destination
    g_sink = new Sink(); g_sink->pcm.resize(1);
    IUnknown *audio = static_cast<IAudio *>(g_sink);
    IUnknown *mm = NULL;
    if (sinkKind == L"mm") {
        hr = CoCreateInstance(CLSID_MMAudioDest, NULL, CLSCTX_INPROC_SERVER, IID_IAudioMultiMediaDevice, (void **)&mm);
        if (FAILED(hr)) Die("CoCreateInstance(CLSID_MMAudioDest)", hr);
        typedef HRESULT(STDMETHODCALLTYPE *PFNDEV)(IUnknown *, DWORD);
        ((PFNDEV)(*(void ***)mm)[5])(mm, (DWORD)-1);          // AgentSvr 0x412c7b: DeviceNumSet(WAVE_MAPPER)
        audio = mm;
    }
    // 6. AgentSvr 0x41550c: Select through speech.dll
    ITTSCentralW *c = NULL;
    hr = e->Select(mi.gModeID, &c, audio);
    printf("{\"listed\":[");
    for (size_t i = 0; i < listed.size(); i++) printf("%s%s", i ? "," : "", J(listed[i]).c_str());
    printf("],\"engine_enum_calls\":%d,\"select_hr\":\"0x%08lx\"", g_enumCalls, hr);
    if (FAILED(hr) || !c) { printf("}\n"); return 3; }
    TTSMODEINFOW mg; memset(&mg, 0, sizeof mg); c->ModeGet(&mg);
    printf(",\"central_engine\":%s", J(G(mg.gEngineID)).c_str());
    // 7. AgentSvr 0x41552f: QI ITTSAttributesA (failure = Agent cannot use the voice)
    ITTSAttributesW *a = NULL;
    HRESULT hra = c->QueryInterface(IID_ITTSAttributesA, (void **)&a);
    printf(",\"attributesA_hr\":\"0x%08lx\"", hra);
    // 8. AgentSvr 0x41556e: Register(ITTSNotifySinkW)
    Notify *tn = new Notify(); DWORD key = 0;
    HRESULT hrr = c->Register(static_cast<ITTSNotifySinkW *>(tn), IID_ITTSNotifySinkW, &key);
    printf(",\"register_hr\":\"0x%08lx\"", hrr);
    // 9. AgentSvr 0x4155da / 0x4155f7: SpeedSet, PitchSet through ITTSAttributesA
    if (a && speed > 0) printf(",\"speedset_hr\":\"0x%08lx\"", a->SpeedSet((DWORD)speed));
    if (a && pitch > 0) printf(",\"pitchset_hr\":\"0x%08lx\"", a->PitchSet((WORD)pitch));
    // 10. AgentSvr 0x415205: TextData(CHARSET_TEXT, TTSDATAFLAG_TAGGED, text, ITTSBufNotifySink)
    BufNotify *bn = new BufNotify();
    SDATA d; d.pData = (PVOID)text.c_str(); d.dwSize = (DWORD)((text.size() + 1) * 2);
    g_t0 = GetTickCount();
    hr = c->TextData(CHARSET_TEXT, TTSDATAFLAG_TAGGED, d, static_cast<ITTSBufNotifySink *>(bn), IID_ITTSBufNotifySink);
    printf(",\"textdata_hr\":\"0x%08lx\"", hr);
    std::string st = "timeout";
    DWORD quiet = GetTickCount(); size_t nev = 0; MSG msg;
    while (SUCCEEDED(hr) && GetTickCount() - g_t0 < 60000) {
        while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); }
        if (g_ev.size() != nev) { nev = g_ev.size(); quiet = GetTickCount(); }
        bool done = bn->done > 0 && tn->stop >= 1 && (sinkKind == L"mm" || g_sink->Idle());
        if (done && GetTickCount() - quiet > 300) { st = "done"; break; }
        MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
    }
    DWORD total = GetTickCount() - g_t0;
    c->UnRegister(key);
    PumpMs(200);
    if (a) a->Release();
    c->Release();
    PumpMs(200);
    e->Release();
    if (mm) mm->Release();
    PumpMs(100);
    if (sinkKind != L"mm") {
        std::wstring p = out + L"0.pcm"; FILE *fp = NULL;
        if (!_wfopen_s(&fp, p.c_str(), L"wb") && fp) { fwrite(g_sink->pcm[0].data(), 1, g_sink->pcm[0].size(), fp); fclose(fp); }
    }
    printf(",\"status\":%s,\"wall_ms\":%lu,\"bytes\":%u,\"events\":[\n", J(st).c_str(), total, (unsigned)g_sink->pcm[0].size());
    for (size_t i = 0; i < g_ev.size(); i++) {
        const Ev &v = g_ev[i];
        printf("%s[%d,%s,%s,%lld,%lld,%s,%lu]\n", i ? "," : "", v.utt, J(v.src).c_str(), J(v.type).c_str(), v.ts, v.bm, J(v.data).c_str(), v.ms);
    }
    printf("]}\n");
    CoRevokeClassObject(cookie);
    return st == "done" ? 0 : 3;
}

int wmain(int argc, wchar_t **argv) {
    if (argc < 2) { fprintf(stderr, "usage: fxprobe enum|speak|agentsim --engine-dll DLL --engine-clsid {G} [--voice {G}] [--text-file T]... [--out PREFIX] [--reset-after N] [--reset-after-ms T]\n"); return 1; }
    std::wstring cmd = argv[1], dll, out = L"fxprobe_";
    GUID clsid = CLSID_FantasiaX, mode = GUID_NULL;
    std::vector<std::wstring> texts; int resetAfter = 0, resetAfterMs = -1; long speed = 0, pitch = 0; std::wstring sinkKind = L"custom";
    for (int i = 2; i < argc; i++) {
        std::wstring a = argv[i];
        auto need = [&]() -> std::wstring { if (i + 1 >= argc) Die("missing value"); return argv[++i]; };
        if (a == L"--engine-dll") dll = need();
        else if (a == L"--engine-clsid") { if (FAILED(CLSIDFromString(need().c_str(), &clsid))) Die("bad clsid"); }
        else if (a == L"--voice") { if (FAILED(CLSIDFromString(need().c_str(), &mode))) Die("bad mode guid"); }
        else if (a == L"--text-file") texts.push_back(ReadText(need()));
        else if (a == L"--out") out = need();
        else if (a == L"--reset-after") resetAfter = _wtoi(need().c_str());
        else if (a == L"--reset-after-ms") resetAfterMs = _wtoi(need().c_str());
        else if (a == L"--sink") sinkKind = need();
        else if (a == L"--speed") speed = _wtol(need().c_str());
        else if (a == L"--pitch") pitch = _wtol(need().c_str());
        else Die("unknown option");
    }
    CoInitialize(NULL);
    WNDCLASSW wc = {}; wc.lpfnWndProc = WndProc; wc.hInstance = GetModuleHandle(NULL); wc.lpszClassName = L"fxprobe";
    RegisterClassW(&wc);
    g_hwnd = CreateWindowW(L"fxprobe", L"", 0, 0, 0, 0, 0, HWND_MESSAGE, NULL, wc.hInstance, NULL);
    int rc;
    if (cmd == L"agentsim") {
        if (texts.empty()) Die("agentsim needs --text-file");
        rc = CmdAgentSim(dll, clsid, mode, texts[0], sinkKind, speed, pitch, out);
    } else {
        ITTSEnumW *e = OpenEnum(dll, clsid);
        rc = cmd == L"enum" ? CmdEnum(e) : CmdSpeak(e, mode, texts, out, resetAfter, resetAfterMs);
    }
    fflush(stdout);
    TerminateProcess(GetCurrentProcess(), rc);   // 1990s engines may crash in DLL_PROCESS_DETACH
    return rc;
}
