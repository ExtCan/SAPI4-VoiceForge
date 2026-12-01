// sapi4render.cpp - SAPI 4 TTS reference renderer / oracle (32-bit console).
//
// Uses the installed SAPI 4 runtime (speech.dll) or an engine DLL loaded
// directly (DllGetClassObject) to
//   * list TTS modes (TTSMODEINFOW),
//   * render text to a 16-bit PCM WAV through either our own in-memory
//     IAudio/IAudioDest sink ("custom", default), speech.dll's
//     CLSID_AudioDestFile ("file"), or a logging proxy around AudioDestFile
//     ("proxy"),
//   * log every notification (ITTSNotifySink2W, ITTSBufNotifySink) and every
//     engine<->audio-object call to a JSON + TSV sidecar.
//
// Build: build.cmd (MSVC x86).  See README.md for usage.
#define UNICODE
#define _UNICODE
#include "sapi4.h"
#include "hooks.h"
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string>
#include <vector>
#include <deque>
#include <algorithm>

#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "advapi32.lib")

#define SAPI4RENDER_VERSION "1.2"

// ===========================================================================
// options / globals
// ===========================================================================
static bool         g_trace = false;
static LARGE_INTEGER g_qpf, g_qp0;
static std::wstring g_text;            // exact buffer handed to TextData (incl. tags)
static HWND         g_hwnd = NULL;     // message-only window for deferred audio work
static const UINT   WM_SINK_PUMP = WM_APP + 1;

static double NowMs() {
    LARGE_INTEGER t; QueryPerformanceCounter(&t);
    return (double)(t.QuadPart - g_qp0.QuadPart) * 1000.0 / (double)g_qpf.QuadPart;
}

static void Trace(const char *fmt, ...) {
    if (!g_trace) return;
    va_list ap; va_start(ap, fmt);
    fprintf(stderr, "[%9.2f t%05lu] ", NowMs(), GetCurrentThreadId());
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

static void Die(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    fprintf(stderr, "error: ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
    exit(2);
}

// ===========================================================================
// string helpers
// ===========================================================================
static std::string W2U(const wchar_t *w, int n = -1) {
    if (!w) return std::string();
    if (n == 0) return std::string();
    int len = WideCharToMultiByte(CP_UTF8, 0, w, n, NULL, 0, NULL, NULL);
    if (len <= 0) return std::string();
    std::string s(len, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w, n, &s[0], len, NULL, NULL);
    if (n == -1 && !s.empty() && s.back() == '\0') s.pop_back();
    return s;
}
static std::string W2U(const std::wstring &w) { return W2U(w.c_str(), (int)w.size()); }

static std::wstring U2W(const char *s, int n = -1) {
    int len = MultiByteToWideChar(CP_UTF8, 0, s, n, NULL, 0);
    if (len <= 0) return std::wstring();
    std::wstring w(len, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s, n, &w[0], len);
    if (n == -1 && !w.empty() && w.back() == L'\0') w.pop_back();
    return w;
}

static std::string GuidStr(const GUID &g) {
    wchar_t b[64]; StringFromGUID2(g, b, 64); return W2U(b);
}
static bool ParseGuid(const std::wstring &s, GUID *g) {
    if (s.size() < 36) return false;
    std::wstring t = s;
    if (t[0] != L'{') t = L"{" + t + L"}";
    return SUCCEEDED(IIDFromString((LPOLESTR)t.c_str(), g));
}

static std::string J(const std::string &s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        switch (c) {
        case '"': o += "\\\""; break;
        case '\\': o += "\\\\"; break;
        case '\n': o += "\\n"; break;
        case '\r': o += "\\r"; break;
        case '\t': o += "\\t"; break;
        default:
            if (c < 0x20) { char b[8]; sprintf_s(b, "\\u%04x", c); o += b; }
            else o += (char)c;
        }
    }
    return o + "\"";
}
static std::string J(const std::wstring &s) { return J(W2U(s)); }
static std::string JW(const WCHAR *s, size_t maxlen) {
    size_t n = 0; while (n < maxlen && s[n]) n++;
    return J(W2U(s, (int)n));
}
static std::string Fmt(const char *fmt, ...) {
    char buf[4096];
    va_list ap; va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    return buf;
}
static std::string U64(QWORD v) { return Fmt("%llu", (unsigned long long)v); }

static std::string CharJson(WCHAR c) {
    // {"cp":"U+0251","ch":"ɑ"}
    std::string ch;
    if (c >= 0x20) { WCHAR b[2] = { c, 0 }; ch = W2U(b); }
    return Fmt("{\"cp\":%u,\"u\":\"U+%04X\",\"ch\":", (unsigned)c, (unsigned)c) + J(ch) + "}";
}

static const char *HrName(HRESULT hr) {
    switch ((DWORD)hr) {
    case 0: return "S_OK";
    case 1: return "S_FALSE";
    case 0x80004001: return "E_NOTIMPL";
    case 0x80004002: return "E_NOINTERFACE";
    case 0x80004003: return "E_POINTER";
    case 0x80004005: return "E_FAIL";
    case 0x80070057: return "E_INVALIDARG";
    case 0x8007000E: return "E_OUTOFMEMORY";
    case 0x80040154: return "REGDB_E_CLASSNOTREG";
    }
    return "";
}

// ===========================================================================
// event log
// ===========================================================================
struct Ev {
    double ms;          // wall clock since start of render
    DWORD tid;
    std::string src;    // "tts" (ITTSNotifySink), "buf" (ITTSBufNotifySink), "audio" (engine->audio), "dest" (audio->engine)
    std::string type;
    bool hasTs;
    QWORD ts;           // qTimeStamp as delivered by the engine
    QWORD written;      // bytes the engine had written to the sink at callback time (custom/proxy)
    QWORD played;       // bytes "played" (custom sink) at callback time
    bool hasBm;         // event raised synchronously inside an IAudioDestNotifySink::BookMark callback
    QWORD bmPos;        // ... whose bookmark sits at this byte offset of the PCM stream
    std::string extra;  // JSON fragment: "k":v,...
};
static std::vector<Ev> g_ev;
static CRITICAL_SECTION g_evcs;
static volatile QWORD g_curWritten = 0, g_curPlayed = 0;
static DWORD g_mainTid = 0;
static int   g_bmDepth = 0;      // >0 while we are delivering a BookMark to the engine (main thread)
static QWORD g_bmPos = 0;
static const HRESULT AUDERR_NEEDWAVEFORMAT = (HRESULT)0x80040302;  // value returned by speech.dll's AudioDestFile
static double g_lastEventMs = 0;

static void AddEv(const char *src, const char *type, bool hasTs, QWORD ts, const std::string &extra) {
    Ev e;
    e.ms = NowMs(); e.tid = GetCurrentThreadId();
    e.src = src; e.type = type; e.hasTs = hasTs; e.ts = ts;
    EnterCriticalSection(&g_evcs);
    e.written = g_curWritten; e.played = g_curPlayed; e.extra = extra;
    e.hasBm = (g_bmDepth > 0 && e.tid == g_mainTid); e.bmPos = e.hasBm ? g_bmPos : 0;
    g_ev.push_back(e);
    if (strcmp(src, "audio") != 0 || strcmp(type, "DataSet") != 0) g_lastEventMs = e.ms;
    LeaveCriticalSection(&g_evcs);
    if (g_trace) {
        if (hasTs) Trace("%-5s %-16s ts=%llu w=%llu %s", src, type, (unsigned long long)ts, (unsigned long long)e.written, extra.c_str());
        else       Trace("%-5s %-16s w=%llu %s", src, type, (unsigned long long)e.written, extra.c_str());
    }
}

// ===========================================================================
// ITTSNotifySink2W
// ===========================================================================
static std::string MouthJson(PTTSMOUTH m) {
    if (!m) return "null";
    return Fmt("{\"height\":%u,\"width\":%u,\"upturn\":%u,\"jaw\":%u,\"teeth_upper\":%u,\"teeth_lower\":%u,\"tongue\":%u,\"lip_tension\":%u}",
               m->bMouthHeight, m->bMouthWidth, m->bMouthUpturn, m->bJawOpen,
               m->bTeethUpperVisible, m->bTeethLowerVisible, m->bTonguePosn, m->bLipTension);
}

class CTTSNotify : public ITTSNotifySink2W {
    LONG m_ref = 1;
public:
    volatile LONG nAudioStart = 0, nAudioStop = 0, nVisual = 0, nError = 0;
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (riid == IID_IUnknown || riid == IID_ITTSNotifySinkW || riid == IID_ITTSNotifySink2W) {
            *ppv = static_cast<ITTSNotifySink2W *>(this); AddRef(); return S_OK;
        }
        Trace("CTTSNotify::QI %s -> E_NOINTERFACE", GuidStr(riid).c_str());
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }
    STDMETHODIMP AttribChanged(DWORD dwAttribute) {
        AddEv("tts", "AttribChanged", false, 0, Fmt("\"attribute\":%lu", dwAttribute)); return S_OK;
    }
    STDMETHODIMP AudioStart(QWORD qTimeStamp) {
        InterlockedIncrement(&nAudioStart); AddEv("tts", "AudioStart", true, qTimeStamp, ""); return S_OK;
    }
    STDMETHODIMP AudioStop(QWORD qTimeStamp) {
        InterlockedIncrement(&nAudioStop); AddEv("tts", "AudioStop", true, qTimeStamp, ""); return S_OK;
    }
    STDMETHODIMP Visual(QWORD qTimeStamp, WCHAR cIPA, WCHAR cEngine, DWORD dwHints, PTTSMOUTH pMouth) {
        InterlockedIncrement(&nVisual);
        AddEv("tts", "Visual", true, qTimeStamp,
              "\"ipa\":" + CharJson(cIPA) + ",\"engine\":" + CharJson(cEngine) +
              Fmt(",\"hints\":%lu,\"mouth\":", dwHints) + MouthJson(pMouth));
        return S_OK;
    }
    STDMETHODIMP Error(LPUNKNOWN pError) {
        InterlockedIncrement(&nError);
        AddEv("tts", "Error", false, 0, Fmt("\"ptr\":\"%p\"", pError)); return S_OK;
    }
    STDMETHODIMP Warning(LPUNKNOWN pWarning) {
        AddEv("tts", "Warning", false, 0, Fmt("\"ptr\":\"%p\"", pWarning)); return S_OK;
    }
    STDMETHODIMP VisualFuture(DWORD dwMs, QWORD qTimeStamp, WCHAR cIPA, WCHAR cEngine, DWORD dwHints, PTTSMOUTH pMouth) {
        AddEv("tts", "VisualFuture", true, qTimeStamp,
              Fmt("\"ms_ahead\":%lu,", dwMs) + "\"ipa\":" + CharJson(cIPA) + ",\"engine\":" + CharJson(cEngine) +
              Fmt(",\"hints\":%lu,\"mouth\":", dwHints) + MouthJson(pMouth));
        return S_OK;
    }
};

// ===========================================================================
// ITTSBufNotifySink
// ===========================================================================
static std::string WordAt(DWORD byteOffset) {
    size_t ci = byteOffset / sizeof(WCHAR);
    if (ci >= g_text.size()) return std::string();
    size_t e = ci;
    while (e < g_text.size() && !iswspace(g_text[e]) && e - ci < 64) e++;
    return W2U(g_text.substr(ci, e - ci));
}

class CBufNotify : public ITTSBufNotifySink {
    LONG m_ref = 1;
public:
    volatile LONG nDone = 0, nStarted = 0, nWord = 0, nMark = 0;
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (riid == IID_IUnknown || riid == IID_ITTSBufNotifySink) { *ppv = this; AddRef(); return S_OK; }
        Trace("CBufNotify::QI %s -> E_NOINTERFACE", GuidStr(riid).c_str());
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }
    STDMETHODIMP TextDataDone(QWORD qTimeStamp, DWORD dwFlags) {
        InterlockedIncrement(&nDone);
        AddEv("buf", "TextDataDone", true, qTimeStamp, Fmt("\"flags\":%lu", dwFlags)); return S_OK;
    }
    STDMETHODIMP TextDataStarted(QWORD qTimeStamp) {
        InterlockedIncrement(&nStarted);
        AddEv("buf", "TextDataStarted", true, qTimeStamp, ""); return S_OK;
    }
    STDMETHODIMP BookMark(QWORD qTimeStamp, DWORD dwMarkNum) {
        InterlockedIncrement(&nMark);
        AddEv("buf", "BookMark", true, qTimeStamp, Fmt("\"mark\":%lu", dwMarkNum)); return S_OK;
    }
    STDMETHODIMP WordPosition(QWORD qTimeStamp, DWORD dwByteOffset) {
        InterlockedIncrement(&nWord);
        AddEv("buf", "WordPosition", true, qTimeStamp,
              Fmt("\"byte_offset\":%lu,\"char_offset\":%lu,\"word\":", dwByteOffset, dwByteOffset / 2) + J(WordAt(dwByteOffset)));
        return S_OK;
    }
};

// ===========================================================================
// WAVEFORMATEX helpers
// ===========================================================================
static std::string WfxJson(const std::vector<BYTE> &w) {
    if (w.size() < 16) return "null";
    const WAVEFORMATEX *f = (const WAVEFORMATEX *)w.data();
    return Fmt("{\"wFormatTag\":%u,\"nChannels\":%u,\"nSamplesPerSec\":%lu,\"nAvgBytesPerSec\":%lu,\"nBlockAlign\":%u,\"wBitsPerSample\":%u,\"cbSize\":%u,\"bytes\":%u}",
               f->wFormatTag, f->nChannels, f->nSamplesPerSec, f->nAvgBytesPerSec, f->nBlockAlign, f->wBitsPerSample,
               w.size() >= 18 ? f->cbSize : 0, (unsigned)w.size());
}

static bool WriteWav(const std::wstring &path, const std::vector<BYTE> &wfx, const BYTE *pcm, size_t n) {
    FILE *f = NULL;
    if (_wfopen_s(&f, path.c_str(), L"wb") || !f) return false;
    std::vector<BYTE> fmt = wfx;
    if (fmt.size() < 16) {
        WAVEFORMATEX d = { WAVE_FORMAT_PCM, 1, 22050, 44100, 2, 16, 0 };
        fmt.assign((BYTE *)&d, (BYTE *)&d + 16);
    }
    const WAVEFORMATEX *pf = (const WAVEFORMATEX *)fmt.data();
    size_t fmtLen = 16;
    if (pf->wFormatTag != WAVE_FORMAT_PCM && fmt.size() >= 18) fmtLen = 18 + pf->cbSize;
    if (fmtLen > fmt.size()) fmtLen = fmt.size();
    DWORD riffLen = (DWORD)(4 + 8 + fmtLen + 8 + n + (n & 1));
    fwrite("RIFF", 1, 4, f); fwrite(&riffLen, 4, 1, f); fwrite("WAVE", 1, 4, f);
    DWORD fl = (DWORD)fmtLen; fwrite("fmt ", 1, 4, f); fwrite(&fl, 4, 1, f); fwrite(fmt.data(), 1, fmtLen, f);
    DWORD dl = (DWORD)n; fwrite("data", 1, 4, f); fwrite(&dl, 4, 1, f);
    if (n) fwrite(pcm, 1, n, f);
    if (n & 1) fputc(0, f);
    fclose(f);
    return true;
}

// Minimal RIFF reader (used to report what AudioDestFile wrote)
static bool ReadWav(const std::wstring &path, std::vector<BYTE> &wfx, std::vector<BYTE> &pcm) {
    FILE *f = NULL;
    if (_wfopen_s(&f, path.c_str(), L"rb") || !f) return false;
    std::vector<BYTE> all;
    BYTE buf[65536]; size_t r;
    while ((r = fread(buf, 1, sizeof buf, f)) > 0) all.insert(all.end(), buf, buf + r);
    fclose(f);
    if (all.size() < 12 || memcmp(all.data(), "RIFF", 4) || memcmp(all.data() + 8, "WAVE", 4)) return false;
    size_t p = 12;
    while (p + 8 <= all.size()) {
        DWORD len = *(DWORD *)(all.data() + p + 4);
        const BYTE *d = all.data() + p + 8;
        size_t avail = all.size() - (p + 8);
        if (len > avail) len = (DWORD)avail;
        if (!memcmp(all.data() + p, "fmt ", 4)) wfx.assign(d, d + len);
        else if (!memcmp(all.data() + p, "data", 4)) pcm.assign(d, d + len);
        p += 8 + len + (len & 1);
    }
    return true;
}

// ===========================================================================
// Custom audio destination: IAudio + IAudioDest, captures PCM in memory.
//
// Behaves like a sound card that plays infinitely fast: queued data is
// "played" from the main thread's message loop (never re-entrantly inside an
// engine call), bookmarks fire in stream order with the play position set
// exactly to the bookmark's byte offset, and IAudio::PosnGet reports that
// position. See notes/sapi4-oracle.md for the protocol observed.
// ===========================================================================
class CAudioSink : public IAudio, public IAudioDest {
    LONG m_ref = 1;
    CRITICAL_SECTION m_cs;
    struct BM { QWORD pos; DWORD id; };
    std::deque<BM> m_bm;
    std::deque<BM> m_flushedBm;
    IAudioDestNotifySink *m_notify = NULL;
    bool m_claimed = false, m_started = false, m_startSent = false, m_wantFree = false, m_everClaimed = false;
    bool m_startAllowed = false;   // one AudioStart per Claim (re-armed by Claim or by new data)
    bool m_pumpPosted = false;
    DWORD m_level = 0xFFFFFFFF;
    FILETIME m_ftBase;
public:
    std::vector<BYTE> wfx;
    std::vector<BYTE> pcm;
    QWORD written = 0, played = 0;
    DWORD bufSize = 0x10000;   // bytes reported by FreeSpace when empty
    bool autoStart = false;    // treat Claim as Start (engines that never call Start)
    int  nClaim = 0, nUnClaim = 0, nStart = 0, nStop = 0, nFlush = 0, nAudioStopSent = 0, nDataSet = 0, nBookMark = 0;
    std::vector<std::pair<QWORD, DWORD>> levelChanges;

    CAudioSink() { InitializeCriticalSection(&m_cs); GetSystemTimeAsFileTime(&m_ftBase); }
    ~CAudioSink() { if (m_notify) m_notify->Release(); DeleteCriticalSection(&m_cs); }

    bool Claimed() { EnterCriticalSection(&m_cs); bool c = m_claimed; LeaveCriticalSection(&m_cs); return c; }
    bool EverClaimed() { return m_everClaimed; }
    bool Idle() {
        EnterCriticalSection(&m_cs);
        bool idle = !m_claimed && !m_startSent && m_bm.empty() && m_flushedBm.empty() && played == written;
        LeaveCriticalSection(&m_cs);
        return idle;
    }
    void Kick() {
        if (!g_hwnd) return;
        if (!m_pumpPosted) { m_pumpPosted = true; PostMessage(g_hwnd, WM_SINK_PUMP, 0, (LPARAM)this); }
    }
    void SyncPos() { g_curWritten = written; g_curPlayed = played; }

    // Called on the main (STA) thread only.
    void Pump() {
        m_pumpPosted = false;
        for (int guard = 0; guard < 100000; guard++) {
            enum { NONE, START, MARK, FLUSHMARK, FREE, STOP } act = NONE;
            DWORD id = 0; DWORD freeBytes = 0;
            IAudioDestNotifySink *n = NULL;
            EnterCriticalSection(&m_cs);
            n = m_notify;
            bool playing = m_started || (autoStart && m_claimed);
            if (n) {
                if (!m_flushedBm.empty()) { id = m_flushedBm.front().id; m_flushedBm.pop_front(); act = FLUSHMARK; }
                else if (playing && !m_startSent && m_startAllowed && (m_claimed || played < written)) {
                    m_startSent = true; m_startAllowed = false; act = START;
                }
                else if (playing && !m_bm.empty() && m_bm.front().pos <= written) {
                    played = m_bm.front().pos; id = m_bm.front().id; m_bm.pop_front(); act = MARK;
                } else if (playing && played < written) {
                    played = written;
                    if (m_wantFree) { m_wantFree = false; freeBytes = bufSize; act = FREE; }
                    else { SyncPos(); LeaveCriticalSection(&m_cs); continue; }
                } else if (m_wantFree && playing) {
                    m_wantFree = false; freeBytes = bufSize; act = FREE;
                } else if (m_startSent && !m_claimed && played == written && m_bm.empty()) {
                    m_startSent = false; act = STOP;
                }
            }
            SyncPos();
            if (n) n->AddRef();
            LeaveCriticalSection(&m_cs);
            switch (act) {
            case NONE: if (n) n->Release(); return;
            case START: AddEv("dest", "AudioStart", false, 0, ""); n->AudioStart(); break;
            case MARK:
                g_bmPos = played; g_bmDepth++;
                AddEv("dest", "BookMark", false, 0, Fmt("\"id\":%lu,\"flushed\":0", id));
                n->BookMark(id, FALSE);
                g_bmDepth--;
                break;
            case FLUSHMARK: AddEv("dest", "BookMark", false, 0, Fmt("\"id\":%lu,\"flushed\":1", id)); n->BookMark(id, TRUE); break;
            case FREE: AddEv("dest", "FreeSpace", false, 0, Fmt("\"bytes\":%lu,\"eof\":1", freeBytes)); n->FreeSpace(freeBytes, TRUE); break;
            case STOP: nAudioStopSent++; AddEv("dest", "AudioStop", false, 0, "\"reason\":0"); n->AudioStop(IANSRSN_NODATA); break;
            }
            n->Release();
        }
    }

    // IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (riid == IID_IUnknown || riid == IID_IAudio) *ppv = static_cast<IAudio *>(this);
        else if (riid == IID_IAudioDest) *ppv = static_cast<IAudioDest *>(this);
        else {
            AddEv("audio", "QueryInterface", false, 0, "\"iid\":" + J(GuidStr(riid)) + ",\"result\":\"E_NOINTERFACE\"");
            *ppv = NULL; return E_NOINTERFACE;
        }
        AddRef(); return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }

    // IAudio
    STDMETHODIMP Flush() {
        EnterCriticalSection(&m_cs);
        nFlush++;
        QWORD dropped = written - played;
        if (dropped) { pcm.resize((size_t)played); written = played; }
        for (auto &b : m_bm) m_flushedBm.push_back(b);
        m_bm.clear();
        SyncPos();
        LeaveCriticalSection(&m_cs);
        AddEv("audio", "Flush", false, 0, "\"dropped\":" + U64(dropped));
        Kick();
        return S_OK;
    }
    STDMETHODIMP LevelGet(DWORD *p) {
        if (!p) return E_POINTER;
        *p = m_level; AddEv("audio", "LevelGet", false, 0, Fmt("\"level\":%lu", m_level)); return S_OK;
    }
    STDMETHODIMP LevelSet(DWORD d) {
        m_level = d; levelChanges.push_back(std::make_pair(written, d));
        AddEv("audio", "LevelSet", false, 0, Fmt("\"level\":%lu", d)); return S_OK;
    }
    STDMETHODIMP PassNotify(PVOID pv, IID iid) {
        AddEv("audio", "PassNotify", false, 0, "\"iid\":" + J(GuidStr(iid)));
        if (iid != IID_IAudioDestNotifySink) return E_NOINTERFACE;
        EnterCriticalSection(&m_cs);
        if (m_notify) m_notify->Release();
        m_notify = (IAudioDestNotifySink *)pv;
        if (m_notify) m_notify->AddRef();
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }
    STDMETHODIMP PosnGet(PQWORD p) {
        if (!p) return E_POINTER;
        EnterCriticalSection(&m_cs); *p = played; LeaveCriticalSection(&m_cs);
        if (g_trace) Trace("audio PosnGet -> %llu", (unsigned long long)*p);
        return S_OK;
    }
    STDMETHODIMP Claim() {
        EnterCriticalSection(&m_cs); m_claimed = true; m_everClaimed = true; m_startAllowed = true; nClaim++; LeaveCriticalSection(&m_cs);
        AddEv("audio", "Claim", false, 0, ""); Kick(); return S_OK;
    }
    STDMETHODIMP UnClaim() {
        EnterCriticalSection(&m_cs); m_claimed = false; nUnClaim++; LeaveCriticalSection(&m_cs);
        AddEv("audio", "UnClaim", false, 0, ""); Kick(); return S_OK;
    }
    STDMETHODIMP Start() {
        EnterCriticalSection(&m_cs); m_started = true; nStart++; LeaveCriticalSection(&m_cs);
        AddEv("audio", "Start", false, 0, ""); Kick(); return S_OK;
    }
    STDMETHODIMP Stop() {
        EnterCriticalSection(&m_cs); m_started = false; nStop++; LeaveCriticalSection(&m_cs);
        AddEv("audio", "Stop", false, 0, ""); Kick(); return S_OK;
    }
    STDMETHODIMP TotalGet(PQWORD p) {
        if (!p) return E_POINTER;
        EnterCriticalSection(&m_cs); *p = written; LeaveCriticalSection(&m_cs);
        if (g_trace) Trace("audio TotalGet -> %llu", (unsigned long long)*p);
        return S_OK;
    }
    STDMETHODIMP ToFileTime(PQWORD pq, FILETIME *pft) {
        if (!pq || !pft) return E_POINTER;
        DWORD avg = 44100;
        if (wfx.size() >= 16) avg = ((WAVEFORMATEX *)wfx.data())->nAvgBytesPerSec;
        if (!avg) avg = 1;
        ULARGE_INTEGER u; u.LowPart = m_ftBase.dwLowDateTime; u.HighPart = m_ftBase.dwHighDateTime;
        u.QuadPart += (*pq * 10000000ull) / avg;
        pft->dwLowDateTime = u.LowPart; pft->dwHighDateTime = u.HighPart;
        return S_OK;
    }
    STDMETHODIMP WaveFormatGet(PSDATA pd) {
        if (!pd) return E_POINTER;
        if (wfx.empty()) {
            // Same as speech.dll's AudioDestFile before a format is set
            // (observed via --sink proxy): the engine then calls WaveFormatSet.
            pd->pData = NULL; pd->dwSize = 0;
            AddEv("audio", "WaveFormatGet", false, 0, "\"hr\":\"0x80040302\",\"returned\":\"AUDERR_NEEDWAVEFORMAT\"");
            return AUDERR_NEEDWAVEFORMAT;
        }
        pd->pData = CoTaskMemAlloc(wfx.size()); memcpy(pd->pData, wfx.data(), wfx.size()); pd->dwSize = (DWORD)wfx.size();
        AddEv("audio", "WaveFormatGet", false, 0, "\"format\":" + WfxJson(wfx));
        return S_OK;
    }
    STDMETHODIMP WaveFormatSet(SDATA d) {
        if (!d.pData || d.dwSize < 16) return E_INVALIDARG;
        std::vector<BYTE> nw((BYTE *)d.pData, (BYTE *)d.pData + d.dwSize);
        AddEv("audio", "WaveFormatSet", false, 0, "\"format\":" + WfxJson(nw));
        EnterCriticalSection(&m_cs);
        if (!pcm.empty() && nw != wfx) fprintf(stderr, "warning: wave format changed after %u bytes of audio\n", (unsigned)pcm.size());
        wfx = nw;
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }

    // IAudioDest
    STDMETHODIMP FreeSpace(DWORD *pdw, BOOL *pfEOF) {
        EnterCriticalSection(&m_cs);
        QWORD pend = written - played;
        DWORD fr = pend >= bufSize ? 0 : (DWORD)(bufSize - pend);
        BOOL eof = (pend == 0);
        if (fr < bufSize) { m_wantFree = true; }
        LeaveCriticalSection(&m_cs);
        if (pdw) *pdw = fr;
        if (pfEOF) *pfEOF = eof;
        if (g_trace) Trace("audio FreeSpace -> %lu eof=%d", fr, eof);
        if (fr < bufSize) Kick();
        return S_OK;
    }
    STDMETHODIMP DataSet(PVOID pv, DWORD dw) {
        if (!pv && dw) return E_POINTER;
        EnterCriticalSection(&m_cs);
        pcm.insert(pcm.end(), (BYTE *)pv, (BYTE *)pv + dw);
        written += dw; nDataSet++;
        if (dw) m_startAllowed = true;
        SyncPos();
        LeaveCriticalSection(&m_cs);
        AddEv("audio", "DataSet", false, 0, Fmt("\"bytes\":%lu", dw));
        Kick();
        return S_OK;
    }
    STDMETHODIMP BookMark(DWORD id) {
        EnterCriticalSection(&m_cs);
        m_bm.push_back({ written, id }); nBookMark++;
        LeaveCriticalSection(&m_cs);
        AddEv("audio", "BookMark", false, 0, Fmt("\"id\":%lu,\"pos\":", id) + U64(written));
        Kick();
        return S_OK;
    }
};

// ===========================================================================
// Logging proxy around speech.dll's AudioDestFile (sink "proxy")
// ===========================================================================
struct ProxyMarks { CRITICAL_SECTION cs; std::deque<std::pair<DWORD, QWORD>> q; ProxyMarks() { InitializeCriticalSection(&cs); } };
static ProxyMarks g_pm;
class CDestNotifyProxy : public IAudioDestNotifySink {
    LONG m_ref = 1;
    IAudioDestNotifySink *m_real;
public:
    CDestNotifyProxy(IAudioDestNotifySink *r) : m_real(r) { m_real->AddRef(); }
    ~CDestNotifyProxy() { m_real->Release(); }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (riid == IID_IUnknown || riid == IID_IAudioDestNotifySink) { *ppv = this; AddRef(); return S_OK; }
        return m_real->QueryInterface(riid, ppv);
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }
    STDMETHODIMP AudioStop(WORD w) { AddEv("dest", "AudioStop", false, 0, Fmt("\"reason\":%u", w)); return m_real->AudioStop(w); }
    STDMETHODIMP AudioStart() { AddEv("dest", "AudioStart", false, 0, ""); return m_real->AudioStart(); }
    STDMETHODIMP FreeSpace(DWORD d, BOOL e) { AddEv("dest", "FreeSpace", false, 0, Fmt("\"bytes\":%lu,\"eof\":%d", d, e)); return m_real->FreeSpace(d, e); }
    STDMETHODIMP BookMark(DWORD id, BOOL f) {
        QWORD pos = 0; bool found = false;
        EnterCriticalSection(&g_pm.cs);
        for (auto it = g_pm.q.begin(); it != g_pm.q.end(); ++it) if (it->first == id) { pos = it->second; found = true; g_pm.q.erase(it); break; }
        LeaveCriticalSection(&g_pm.cs);
        bool main = GetCurrentThreadId() == g_mainTid;
        if (found && main) { g_bmPos = pos; g_bmDepth++; }
        AddEv("dest", "BookMark", false, 0, Fmt("\"id\":%lu,\"flushed\":%d", id, f));
        HRESULT hr = m_real->BookMark(id, f);
        if (found && main) g_bmDepth--;
        return hr;
    }
};

class CAudioProxy : public IAudio, public IAudioDest {
    LONG m_ref = 1;
    IAudio *m_a; IAudioDest *m_d;
public:
    QWORD written = 0;
    std::vector<BYTE> wfx;
    CAudioProxy(IAudio *a, IAudioDest *d) : m_a(a), m_d(d) { m_a->AddRef(); m_d->AddRef(); }
    ~CAudioProxy() { m_a->Release(); m_d->Release(); }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) {
        if (riid == IID_IUnknown || riid == IID_IAudio) *ppv = static_cast<IAudio *>(this);
        else if (riid == IID_IAudioDest) *ppv = static_cast<IAudioDest *>(this);
        else {
            HRESULT hr = m_a->QueryInterface(riid, ppv);
            AddEv("audio", "QueryInterface", false, 0, "\"iid\":" + J(GuidStr(riid)) + Fmt(",\"hr\":\"0x%08lx\",\"forwarded\":1", hr));
            return hr;
        }
        AddRef(); return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() { LONG r = InterlockedDecrement(&m_ref); if (!r) delete this; return r; }
#define PX(name, call, extra) { HRESULT hr = call; AddEv("audio", name, false, 0, Fmt("\"hr\":\"0x%08lx\"", hr) + (extra)); return hr; }
    STDMETHODIMP Flush() PX("Flush", m_a->Flush(), "")
    STDMETHODIMP LevelGet(DWORD *p) { HRESULT hr = m_a->LevelGet(p); AddEv("audio", "LevelGet", false, 0, Fmt("\"hr\":\"0x%08lx\",\"level\":%lu", hr, p ? *p : 0)); return hr; }
    STDMETHODIMP LevelSet(DWORD d) PX("LevelSet", m_a->LevelSet(d), Fmt(",\"level\":%lu", d))
    STDMETHODIMP PassNotify(PVOID pv, IID iid) {
        PVOID use = pv;
        CDestNotifyProxy *px = NULL;
        if (iid == IID_IAudioDestNotifySink && pv) { px = new CDestNotifyProxy((IAudioDestNotifySink *)pv); use = px; }
        HRESULT hr = m_a->PassNotify(use, iid);
        if (px) px->Release();
        AddEv("audio", "PassNotify", false, 0, Fmt("\"hr\":\"0x%08lx\",\"iid\":", hr) + J(GuidStr(iid)));
        return hr;
    }
    STDMETHODIMP PosnGet(PQWORD p) { HRESULT hr = m_a->PosnGet(p); if (g_trace) Trace("audio PosnGet hr=%08lx -> %llu", hr, p ? (unsigned long long)*p : 0ull); return hr; }
    STDMETHODIMP Claim() PX("Claim", m_a->Claim(), "")
    STDMETHODIMP UnClaim() PX("UnClaim", m_a->UnClaim(), "")
    STDMETHODIMP Start() PX("Start", m_a->Start(), "")
    STDMETHODIMP Stop() PX("Stop", m_a->Stop(), "")
    STDMETHODIMP TotalGet(PQWORD p) { HRESULT hr = m_a->TotalGet(p); if (g_trace) Trace("audio TotalGet hr=%08lx -> %llu", hr, p ? (unsigned long long)*p : 0ull); return hr; }
    STDMETHODIMP ToFileTime(PQWORD pq, FILETIME *pft) { return m_a->ToFileTime(pq, pft); }
    STDMETHODIMP WaveFormatGet(PSDATA pd) {
        HRESULT hr = m_a->WaveFormatGet(pd);
        std::vector<BYTE> w; if (SUCCEEDED(hr) && pd && pd->pData) w.assign((BYTE *)pd->pData, (BYTE *)pd->pData + pd->dwSize);
        AddEv("audio", "WaveFormatGet", false, 0, Fmt("\"hr\":\"0x%08lx\",\"format\":", hr) + WfxJson(w));
        return hr;
    }
    STDMETHODIMP WaveFormatSet(SDATA d) {
        HRESULT hr = m_a->WaveFormatSet(d);
        std::vector<BYTE> w; if (d.pData) w.assign((BYTE *)d.pData, (BYTE *)d.pData + d.dwSize);
        if (SUCCEEDED(hr)) wfx = w;
        AddEv("audio", "WaveFormatSet", false, 0, Fmt("\"hr\":\"0x%08lx\",\"format\":", hr) + WfxJson(w));
        return hr;
    }
    STDMETHODIMP FreeSpace(DWORD *pdw, BOOL *pf) {
        HRESULT hr = m_d->FreeSpace(pdw, pf);
        if (g_trace) Trace("audio FreeSpace hr=%08lx -> %lu eof=%d", hr, pdw ? *pdw : 0, pf ? *pf : -1);
        return hr;
    }
    STDMETHODIMP DataSet(PVOID pv, DWORD dw) {
        HRESULT hr = m_d->DataSet(pv, dw);
        if (SUCCEEDED(hr)) { written += dw; g_curWritten = written; }
        AddEv("audio", "DataSet", false, 0, Fmt("\"hr\":\"0x%08lx\",\"bytes\":%lu", hr, dw));
        return hr;
    }
    STDMETHODIMP BookMark(DWORD id) {
        EnterCriticalSection(&g_pm.cs); g_pm.q.push_back(std::make_pair(id, written)); LeaveCriticalSection(&g_pm.cs);
        HRESULT hr = m_d->BookMark(id);
        AddEv("audio", "BookMark", false, 0, Fmt("\"hr\":\"0x%08lx\",\"id\":%lu,\"pos\":%llu", hr, id, (unsigned long long)written));
        return hr;
    }
#undef PX
};

// ===========================================================================
// Engine access: SAPI4 enumerator, or an engine DLL loaded directly
// ===========================================================================
static std::wstring g_engineDll;      // --engine-dll
static GUID         g_engineClsid = GUID_NULL;
static bool         g_haveEngineClsid = false;
static std::wstring g_voiceDir;       // --voice-dir (redirects msttssyn's *.vce/*.cfg scan)
static HMODULE      g_engineMod = NULL;
static char         g_fakeModulePathA[MAX_PATH * 2];
static bool         g_rebase = false;      // --rebase: occupy the DLL's preferred base so the loader relocates it

// Reserve the preferred image range of the PE file at `path` (so LoadLibrary must relocate it).
// Returns the reservation (release it after the load) or NULL when the header cannot be read.
static void *ReservePreferredBase(const std::wstring &path, DWORD *base, DWORD *size) {
    *base = 0; *size = 0;
    HANDLE f = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return NULL;
    BYTE hdr[4096]; DWORD got = 0;
    BOOL ok = ReadFile(f, hdr, sizeof hdr, &got, NULL);
    CloseHandle(f);
    if (!ok || got < 0x40 || hdr[0] != 'M' || hdr[1] != 'Z') return NULL;
    DWORD pe = *(DWORD *)(hdr + 0x3c);
    if (pe + 0x60 > got || memcmp(hdr + pe, "PE\0\0", 4) != 0) return NULL;
    *base = *(DWORD *)(hdr + pe + 24 + 28);
    *size = *(DWORD *)(hdr + pe + 24 + 56);
    return VirtualAlloc((void *)(ULONG_PTR)*base, *size, MEM_RESERVE, PAGE_NOACCESS);
}

static DWORD WINAPI Hook_GetModuleFileNameA(HMODULE h, LPSTR buf, DWORD n) {
    if (h == g_engineMod && g_fakeModulePathA[0] && buf && n) {
        lstrcpynA(buf, g_fakeModulePathA, (int)n);
        Trace("hook GetModuleFileNameA(engine) -> %s", buf);
        return (DWORD)lstrlenA(buf);
    }
    return GetModuleFileNameA(h, buf, n);
}

static bool HookIAT(HMODULE mod, const char *dllName, const char *fn, void *repl, void **orig) {
    BYTE *base = (BYTE *)mod;
    IMAGE_DOS_HEADER *dos = (IMAGE_DOS_HEADER *)base;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    IMAGE_DATA_DIRECTORY &dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return false;
    void *k32 = (void *)GetProcAddress(GetModuleHandleA("kernel32.dll"), fn);
    void *kb = GetModuleHandleA("kernelbase.dll") ? (void *)GetProcAddress(GetModuleHandleA("kernelbase.dll"), fn) : NULL;
    for (IMAGE_IMPORT_DESCRIPTOR *imp = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress); imp->Name; imp++) {
        if (_stricmp((char *)(base + imp->Name), dllName)) continue;
        IMAGE_THUNK_DATA *thunk = (IMAGE_THUNK_DATA *)(base + imp->FirstThunk);
        IMAGE_THUNK_DATA *names = imp->OriginalFirstThunk ? (IMAGE_THUNK_DATA *)(base + imp->OriginalFirstThunk) : NULL;
        for (int i = 0; thunk[i].u1.Function; i++) {
            bool match = false;
            if (names && !IMAGE_SNAP_BY_ORDINAL(names[i].u1.Ordinal)) {
                IMAGE_IMPORT_BY_NAME *ibn = (IMAGE_IMPORT_BY_NAME *)(base + names[i].u1.AddressOfData);
                match = strcmp((char *)ibn->Name, fn) == 0;
            } else {
                match = (void *)thunk[i].u1.Function == k32 || (kb && (void *)thunk[i].u1.Function == kb);
            }
            if (match) {
                DWORD old;
                VirtualProtect(&thunk[i].u1.Function, sizeof(DWORD), PAGE_READWRITE, &old);
                if (orig) *orig = (void *)thunk[i].u1.Function;
                thunk[i].u1.Function = (DWORD)(DWORD_PTR)repl;
                VirtualProtect(&thunk[i].u1.Function, sizeof(DWORD), old, &old);
                return true;
            }
        }
    }
    return false;
}

// ===========================================================================
// Microsoft engine instrumentation: --dump-segments and --isolated
//
// msttssyn.dll "Microsoft Speech Build 4.0.4.2512" (image base 0x63670000,
// byte-identical in the Sam/Mary/Mike installers and the installed copy).
// Inline detours on four internal routines (VAs from notes/ms-dsp.md §1-3 and
// notes/ms-cart.md §1-2), rebased to the actual load address. The detours only
// COPY data out and call the original code unchanged, so the PCM is unchanged.
//
//   0x63687974 thiscall SenMapr::Utterance(REC *recs, int n)                 ret 8
//              per-utterance driver; REC = 100-byte front-end record
//              (phone, '#' word boundary or '\' control tag).
//   0x636871a4 thiscall SenMapr::BuildSegments(REC *recs, int n, int *prev,
//              int next, {S *p; DWORD bytes} *out)                          ret 0x14
//              one word's phones -> 0x50-byte synthesis segments S.
//   0x63681cb2 thiscall BackEnd::Segment(S *s, {float *p; DWORD bytes} *buf,
//              int *nout)                                                     ret 0xc
//              synthesis thread: one S (also \Pau silences) -> nout clipped
//              float samples, which 0x63681b7e converts and queues as PCM.
//   0x636819e6 thiscall BackEnd::ApplyCfg(int n)                             ret 4
//              selects CFG variant n (0 = Normal) for the audio effects.
//
// S layout (ms-dsp.md §2.3): char name[16] @0, short unit @0x10, float dur_s
// @0x14, int n @0x18, float t[5] @0x1c (fraction of dur), short f0_hz[5] @0x30,
// float amp[5] @0x3c.  REC layout as read by 0x636871a4: char name[16] @0,
// float d @0x10 (duration factor, ms-dsp.md §3.2), int n @0x14, float t[5]
// @0x18, float f0[5] @0x2c, float amp[5] @0x40 (rec_amp), 16 more bytes.
// ===========================================================================
static const DWORD MS_IMAGE_BASE = 0x63670000;
static bool         g_dumpSegments = false;   // --dump-segments FILE
static std::wstring g_dumpPath;
static bool         g_isolated = false;       // --isolated: behave as if SAPI 4 (speech.dll) were absent
static bool         g_msInstrumented = false;
static std::string  g_msInstrumentError;
static std::vector<std::string> g_blockedCoCreate;

struct DumpSeg {
    BYTE s[0x50];
    int nout;            // samples produced (after rate conversion)
    int utt, word, pos;  // -1 when the segment was not built by BuildSegments (e.g. \Pau=\ silence)
    bool hasRec;
    BYTE rec[100];       // BuildSegments input record for this position (pos < n)
    DWORD tid;
};
struct DumpPending { BYTE s[0x50]; int utt, word, pos; bool hasRec; BYTE rec[100]; };
struct DumpUtt { std::vector<BYTE> recs; int n; DWORD tid; };
struct DumpCfg { size_t beforeSeg; int index; DWORD tid; };
static CRITICAL_SECTION g_dumpcs;
static std::vector<DumpSeg> g_dumpSegs;
static std::deque<DumpPending> g_dumpPending;
static std::vector<DumpUtt> g_dumpUtts;
static std::vector<DumpCfg> g_dumpCfgs;
static int g_dumpCurWord = 0;
static int g_dumpResync = 0;      // pending segments dropped while re-synchronising (engine abort/flush)

typedef int(__fastcall *PFN_MS_SEG)(void *self, void *edx, BYTE *s, DWORD *buf, int *nout);
typedef int(__fastcall *PFN_MS_UTT)(void *self, void *edx, BYTE *recs, int n);
typedef int(__fastcall *PFN_MS_BUILD)(void *self, void *edx, BYTE *recs, int n, int *prev, int next, DWORD *out);
typedef int(__fastcall *PFN_MS_CFG)(void *self, void *edx, int n);
static PFN_MS_SEG   g_msSeg = NULL;
static PFN_MS_UTT   g_msUtt = NULL;
static PFN_MS_BUILD g_msBuild = NULL;
static PFN_MS_CFG   g_msCfg = NULL;

static int __fastcall Det_MsUtterance(void *self, void *edx, BYTE *recs, int n) {
    if (recs && n > 0 && n < 100000) {
        DumpUtt u; u.n = n; u.tid = GetCurrentThreadId();
        u.recs.assign(recs, recs + (size_t)n * 100);
        EnterCriticalSection(&g_dumpcs);
        g_dumpUtts.push_back(u); g_dumpCurWord = 0;
        LeaveCriticalSection(&g_dumpcs);
    }
    return g_msUtt(self, edx, recs, n);
}

static int __fastcall Det_MsBuild(void *self, void *edx, BYTE *recs, int n, int *prev, int next, DWORD *out) {
    std::vector<BYTE> in;
    if (recs && n > 0 && n < 100000) in.assign(recs, recs + (size_t)n * 100);
    int r = g_msBuild(self, edx, recs, n, prev, next, out);
    if (out && out[0]) {
        size_t cnt = out[1] / 0x50;        // same count 0x6368571f derives before posting
        EnterCriticalSection(&g_dumpcs);
        int utt = (int)g_dumpUtts.size() - 1, word = g_dumpCurWord++;
        for (size_t j = 0; j < cnt; j++) {
            DumpPending p; memcpy(p.s, (BYTE *)(DWORD_PTR)out[0] + j * 0x50, 0x50);
            p.utt = utt; p.word = word; p.pos = (int)j;
            p.hasRec = (int)j < n && !in.empty();
            if (p.hasRec) memcpy(p.rec, in.data() + j * 100, 100);
            g_dumpPending.push_back(p);
        }
        LeaveCriticalSection(&g_dumpcs);
    }
    return r;
}

static int __fastcall Det_MsSegment(void *self, void *edx, BYTE *s, DWORD *buf, int *nout) {
    DumpSeg d = {};
    if (s) memcpy(d.s, s, 0x50);
    int r = g_msSeg(self, edx, s, buf, nout);
    d.nout = nout ? *nout : 0;
    d.utt = d.word = d.pos = -1; d.tid = GetCurrentThreadId();
    EnterCriticalSection(&g_dumpcs);
    // Segments reach the synthesis thread in the order BuildSegments produced them
    // (0x6368571f posts verbatim 0x50-byte copies). Pair them by content.
    for (size_t k = 0; k < g_dumpPending.size() && k < 64; k++) {
        if (memcmp(g_dumpPending[k].s, d.s, 0x50) == 0) {
            const DumpPending &p = g_dumpPending[k];
            d.utt = p.utt; d.word = p.word; d.pos = p.pos; d.hasRec = p.hasRec;
            if (p.hasRec) memcpy(d.rec, p.rec, 100);
            g_dumpResync += (int)k;
            g_dumpPending.erase(g_dumpPending.begin(), g_dumpPending.begin() + k + 1);
            break;
        }
    }
    g_dumpSegs.push_back(d);
    LeaveCriticalSection(&g_dumpcs);
    return r;
}

static int __fastcall Det_MsCfg(void *self, void *edx, int n) {
    EnterCriticalSection(&g_dumpcs);
    g_dumpCfgs.push_back({ g_dumpSegs.size(), n, GetCurrentThreadId() });
    LeaveCriticalSection(&g_dumpcs);
    return g_msCfg(self, edx, n);
}

// Overwrite `len` (>= 5) prologue bytes at `target` with a jmp to `hook`; the
// returned trampoline runs the saved bytes and jumps back. The saved bytes are
// position-independent (push/mov/sub, or mov eax,imm32 whose imm was already
// relocated by the loader), so they can run from the trampoline unchanged.
static void *InstallDetour(BYTE *target, int len, void *hook) {
    BYTE *t = (BYTE *)VirtualAlloc(NULL, 64, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!t) return NULL;
    memcpy(t, target, len);
    t[len] = 0xE9;
    *(DWORD *)(t + len + 1) = (DWORD)(DWORD_PTR)(target + len) - (DWORD)(DWORD_PTR)(t + len + 5);
    DWORD old;
    if (!VirtualProtect(target, len, PAGE_EXECUTE_READWRITE, &old)) return NULL;
    target[0] = 0xE9;
    *(DWORD *)(target + 1) = (DWORD)(DWORD_PTR)hook - (DWORD)(DWORD_PTR)(target + 5);
    for (int i = 5; i < len; i++) target[i] = 0x90;
    VirtualProtect(target, len, old, &old);
    FlushInstructionCache(GetCurrentProcess(), target, len);
    return t;
}

static HRESULT STDAPICALLTYPE Hook_EngineCoCreateInstance(REFCLSID clsid, LPUNKNOWN outer, DWORD ctx, REFIID iid, LPVOID *ppv) {
    // --isolated: the only COM objects msttssyn.dll creates are speech.dll's "Phoneme
    // Converter" (BP=/EP= markup parser 0x636837a4) and "Lexicon Dialog" (ITTSDialogs),
    // notes/sapi4-oracle.md §8.1; pretend SAPI 4 is absent. Text and IPA rendering never ask.
    (void)outer; (void)ctx; (void)iid;
    std::string g = GuidStr(clsid);
    EnterCriticalSection(&g_dumpcs); g_blockedCoCreate.push_back(g); LeaveCriticalSection(&g_dumpcs);
    fprintf(stderr, "[isolated] blocked engine CoCreateInstance(%s) -> REGDB_E_CLASSNOTREG\n", g.c_str());
    if (ppv) *ppv = NULL;
    return REGDB_E_CLASSNOTREG;
}

static bool IsMsEngineModule(const wchar_t *path) {
    const wchar_t *b = wcsrchr(path, L'\\');
    b = b ? b + 1 : path;
    return _wcsicmp(b, L"msttssyn.dll") == 0;
}

// hooks::g_onModuleLoaded callback: runs for every foreign module as it loads.
static void OnEngineModuleLoaded(HMODULE mod, const wchar_t *path) {
    if (!IsMsEngineModule(path)) return;
    if (g_isolated && !HookIAT(mod, "ole32.dll", "CoCreateInstance", (void *)Hook_EngineCoCreateInstance, NULL))
        g_msInstrumentError = "could not hook CoCreateInstance for --isolated";
    if (!g_dumpSegments || g_msInstrumented) return;
    BYTE *base = (BYTE *)mod;
    DWORD delta = (DWORD)(DWORD_PTR)base - MS_IMAGE_BASE;
    struct Site { DWORD va; BYTE code[6]; int len; void *hook; void **orig; const char *name; } sites[] = {
        { 0x63687974, { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x18 }, 6, (void *)Det_MsUtterance, (void **)&g_msUtt, "Utterance" },
        { 0x636871a4, { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x14 }, 6, (void *)Det_MsBuild, (void **)&g_msBuild, "BuildSegments" },
        { 0x63681cb2, { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x2C }, 6, (void *)Det_MsSegment, (void **)&g_msSeg, "Segment" },
        { 0x636819e6, { 0xB8, 0, 0, 0, 0 }, 5, (void *)Det_MsCfg, (void **)&g_msCfg, "ApplyCfg" },
    };
    *(DWORD *)(sites[3].code + 1) = 0x6369deba + delta;   // mov eax, offset SEH table (relocated)
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    for (auto &s : sites) {
        DWORD rva = s.va - MS_IMAGE_BASE;
        if (rva + 16 > nt->OptionalHeader.SizeOfImage || memcmp(base + rva, s.code, s.len) != 0) {
            g_msInstrumentError = Fmt("%s: unexpected code at 0x%08lx (not msttssyn.dll 4.0.4.2512?)", s.name, s.va);
            return;
        }
    }
    for (auto &s : sites) {
        *s.orig = InstallDetour(base + (s.va - MS_IMAGE_BASE), s.len, s.hook);
        if (!*s.orig) { g_msInstrumentError = Fmt("%s: detour failed", s.name); return; }
    }
    g_msInstrumented = true;
    Trace("instrumented %s at %p (delta 0x%lx)", W2U(path).c_str(), base, delta);
}

// Which of the SAPI 4 runtime / engine modules ended up in this process.
static std::vector<std::wstring> LoadedModules() {
    std::vector<std::wstring> v;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, GetCurrentProcessId());
    if (snap == INVALID_HANDLE_VALUE) return v;
    MODULEENTRY32W me; me.dwSize = sizeof me;
    for (BOOL ok = Module32FirstW(snap, &me); ok; ok = Module32NextW(snap, &me)) v.push_back(me.szExePath);
    CloseHandle(snap);
    return v;
}
static bool SpeechDllLoaded() { return GetModuleHandleW(L"speech.dll") != NULL; }

static std::string F9(float v) { return Fmt("%.9g", (double)v); }
static std::string FloatArr(const BYTE *p, int n) {
    std::string s = "[";
    for (int i = 0; i < n; i++) { float v; memcpy(&v, p + 4 * i, 4); s += (i ? "," : "") + F9(v); }
    return s + "]";
}
static std::string ShortArr(const BYTE *p, int n) {
    std::string s = "[";
    for (int i = 0; i < n; i++) { short v; memcpy(&v, p + 2 * i, 2); s += Fmt("%s%d", i ? "," : "", v); }
    return s + "]";
}
static std::string Hex(const BYTE *p, size_t n) {
    std::string s; s.reserve(n * 2);
    for (size_t i = 0; i < n; i++) s += Fmt("%02x", p[i]);
    return s;
}
static std::string CName(const BYTE *p, size_t max) {
    size_t n = 0; while (n < max && p[n]) n++;
    std::string r((const char *)p, n);
    std::wstring w(r.size(), L'\0');
    int k = MultiByteToWideChar(CP_ACP, 0, r.c_str(), (int)r.size(), &w[0], (int)w.size());
    w.resize(k > 0 ? k : 0);
    return J(w);
}
static int ClampN(int n) { return n < 0 ? 0 : n > 5 ? 5 : n; }
static std::string RecJson(const BYTE *r) {
    float d; int n; memcpy(&d, r + 0x10, 4); memcpy(&n, r + 0x14, 4);
    // tag records ('\...') keep their text in the name field; take up to 0x54 bytes there
    std::string s = "{\"name\":" + CName(r, r[0] == '\\' ? 0x54 : 16);
    if (r[0] != '#' && r[0] != '\\') {
        int m = ClampN(n);
        s += ",\"d\":" + F9(d) + Fmt(",\"n\":%d", n) + ",\"t\":" + FloatArr(r + 0x18, m) +
             ",\"f0\":" + FloatArr(r + 0x2c, m) + ",\"amp\":" + FloatArr(r + 0x40, m);
    }
    return s + ",\"raw\":\"" + Hex(r, 100) + "\"}";
}

static std::wstring RegString(HKEY root, const wchar_t *path, const wchar_t *value) {
    HKEY k;
    if (RegOpenKeyExW(root, path, 0, KEY_READ | KEY_WOW64_32KEY, &k) != ERROR_SUCCESS) return L"";
    wchar_t buf[1024]; DWORD sz = sizeof buf, type = 0;
    std::wstring r;
    if (RegQueryValueExW(k, value, NULL, &type, (BYTE *)buf, &sz) == ERROR_SUCCESS && (type == REG_SZ || type == REG_EXPAND_SZ))
        r.assign(buf, wcsnlen(buf, sz / 2));
    RegCloseKey(k);
    return r;
}

// Engines registered with SAPI4: HKLM\SOFTWARE\Voice\TextToSpeech\Engine (32-bit view)
static std::vector<std::pair<std::wstring, GUID>> RegisteredEngines() {
    std::vector<std::pair<std::wstring, GUID>> out;
    HKEY k;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"SOFTWARE\\Voice\\TextToSpeech\\Engine", 0, KEY_READ | KEY_WOW64_32KEY, &k) != ERROR_SUCCESS) return out;
    for (DWORD i = 0;; i++) {
        wchar_t name[256], val[256]; DWORD nl = 256, vl = sizeof val, type;
        if (RegEnumValueW(k, i, name, &nl, NULL, &type, (BYTE *)val, &vl) != ERROR_SUCCESS) break;
        GUID g;
        if (type == REG_SZ && ParseGuid(val, &g)) out.push_back(std::make_pair(std::wstring(name), g));
    }
    RegCloseKey(k);
    return out;
}

static std::wstring InprocServer(const GUID &clsid) {
    std::wstring key = L"CLSID\\" + U2W(GuidStr(clsid).c_str()) + L"\\InprocServer32";
    return RegString(HKEY_CLASSES_ROOT, key.c_str(), L"");
}

static std::wstring DirName(const std::wstring &p) {
    size_t s = p.find_last_of(L"\\/");
    return s == std::wstring::npos ? L"." : p.substr(0, s);
}
static std::wstring FullPath(const std::wstring &p) {
    wchar_t buf[MAX_PATH * 2];
    DWORD n = GetFullPathNameW(p.c_str(), MAX_PATH * 2, buf, NULL);
    return n ? std::wstring(buf, n) : p;
}

static bool FileExists(const std::wstring &p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}
static std::wstring EnvW(const wchar_t *name) {
    wchar_t buf[MAX_PATH * 2];
    DWORD n = GetEnvironmentVariableW(name, buf, MAX_PATH * 2);
    return n && n < MAX_PATH * 2 ? std::wstring(buf, n) : std::wstring();
}

// msttssyn.dll to use for --voice-file / --voice-dir when --engine-dll is not given:
//   1. the COM-registered engine (HKCR\CLSID\{E0725551-...}\InprocServer32, 32-bit view),
//   2. %VOICEFORGE_MSTTSSYN%,
//   3. the copy inside the unpacked pack: %VOICEFORGE_EXTRACTED%, %VOICEFORGE_PACK%\Decompiled\extracted,
//      or <this exe>\..\..\..\Decompiled\extracted (VoiceForge\tools\sapi4render -> Voices\Decompiled),
//      sub-folder v{Sam,Mary,Mike}VoiceInstaller,
//   4. msttssyn.dll next to this exe.
// The engine needs no SAPI 4 runtime for plain-text rendering (see --isolated).
static std::wstring DefaultMsEngineDll() {
    std::wstring r = InprocServer(CLSID_MSTTSEngine);
    if (!r.empty() && FileExists(r)) return r;
    r = EnvW(L"VOICEFORGE_MSTTSSYN");
    if (!r.empty() && FileExists(r)) return r;
    wchar_t exe[MAX_PATH * 2];
    GetModuleFileNameW(NULL, exe, MAX_PATH * 2);
    std::wstring exeDir = DirName(exe);
    std::vector<std::wstring> roots;
    if (!EnvW(L"VOICEFORGE_EXTRACTED").empty()) roots.push_back(EnvW(L"VOICEFORGE_EXTRACTED"));
    if (!EnvW(L"VOICEFORGE_PACK").empty()) roots.push_back(EnvW(L"VOICEFORGE_PACK") + L"\\Decompiled\\extracted");
    roots.push_back(FullPath(exeDir + L"\\..\\..\\..\\Decompiled\\extracted"));
    for (auto &root : roots)
        for (const wchar_t *sub : { L"vSamVoiceInstaller", L"vMaryVoiceInstaller", L"vMikeVoiceInstaller" }) {
            std::wstring p = root + L"\\" + sub + L"\\msttssyn.dll";
            if (FileExists(p)) return p;
        }
    r = exeDir + L"\\msttssyn.dll";
    return FileExists(r) ? r : std::wstring();
}

typedef HRESULT(STDAPICALLTYPE *PFNDLLGETCLASSOBJECT)(REFCLSID, REFIID, LPVOID *);

static HRESULT GetTTSEnum(ITTSEnumW **pp) {
    *pp = NULL;
    if (g_engineDll.empty()) {
        HRESULT hr = CoCreateInstance(CLSID_TTSEnumerator, NULL, CLSCTX_ALL, IID_ITTSEnumW, (void **)pp);
        if (FAILED(hr)) Die("CoCreateInstance(CLSID_TTSEnumerator) failed 0x%08lx (is SAPI4 speech.dll registered?)", hr);
        return hr;
    }
    std::wstring dll = FullPath(g_engineDll);
    void *reserved = NULL; DWORD prefBase = 0, imgSize = 0;
    if (g_rebase) {
        reserved = ReservePreferredBase(dll, &prefBase, &imgSize);
        if (!reserved) Die("--rebase: cannot reserve the preferred base of %s", W2U(dll).c_str());
    }
    g_engineMod = LoadLibraryExW(dll.c_str(), NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!g_engineMod) Die("LoadLibrary(%s) failed, err=%lu", W2U(dll).c_str(), GetLastError());
    if (g_rebase) {
        VirtualFree(reserved, 0, MEM_RELEASE);
        if ((DWORD)(ULONG_PTR)g_engineMod == prefBase) Die("--rebase: the engine still loaded at its preferred base");
        fprintf(stderr, "[rebase] %s loaded at 0x%08lx (preferred 0x%08lx)\n", W2U(dll).c_str(),
                (unsigned long)(ULONG_PTR)g_engineMod, (unsigned long)prefBase);
    }
    if (!g_voiceDir.empty()) {
        std::string d = W2U(FullPath(g_voiceDir));
        // msttssyn strips the last path component of GetModuleFileNameA(hInst)
        // (0x6367e6d7) and scans "<dir>\*.vce" and "<dir>\*.cfg" (0x6367e0ee).
        int r = WideCharToMultiByte(CP_ACP, 0, FullPath(g_voiceDir).c_str(), -1, g_fakeModulePathA, MAX_PATH, NULL, NULL);
        if (!r) Die("voice dir path not representable in the ANSI code page: %s", d.c_str());
        strcat_s(g_fakeModulePathA, "\\msttssyn.dll");
        if (!HookIAT(g_engineMod, "KERNEL32.dll", "GetModuleFileNameA", (void *)Hook_GetModuleFileNameA, NULL))
            Die("could not hook GetModuleFileNameA in %s", W2U(dll).c_str());
        Trace("voice dir redirected to %s", g_fakeModulePathA);
    }
    PFNDLLGETCLASSOBJECT pfn = (PFNDLLGETCLASSOBJECT)GetProcAddress(g_engineMod, "DllGetClassObject");
    if (!pfn) Die("%s has no DllGetClassObject", W2U(dll).c_str());
    std::vector<GUID> tries;
    if (g_haveEngineClsid) tries.push_back(g_engineClsid);
    else {
        tries.push_back(CLSID_MSTTSEngine);
        for (auto &e : RegisteredEngines()) tries.push_back(e.second);
    }
    HRESULT hr = E_FAIL;
    for (auto &c : tries) {
        IClassFactory *cf = NULL;
        hr = pfn(c, IID_IClassFactory, (void **)&cf);
        Trace("DllGetClassObject(%s) -> 0x%08lx", GuidStr(c).c_str(), hr);
        if (FAILED(hr)) continue;
        hr = cf->CreateInstance(NULL, IID_ITTSEnumW, (void **)pp);
        cf->Release();
        Trace("IClassFactory::CreateInstance(ITTSEnumW) -> 0x%08lx", hr);
        if (SUCCEEDED(hr)) { g_engineClsid = c; return hr; }
    }
    Die("engine DLL did not provide ITTSEnumW (last hr 0x%08lx); pass --engine-clsid", hr);
    return hr;
}

static std::vector<TTSMODEINFOW> EnumModes(ITTSEnumW *e) {
    std::vector<TTSMODEINFOW> v;
    e->Reset();
    for (;;) {
        TTSMODEINFOW m; ULONG got = 0;
        memset(&m, 0, sizeof m);
        HRESULT hr = e->Next(1, &m, &got);
        if (hr != S_OK || got != 1) break;
        v.push_back(m);
        if (v.size() > 1000) break;
    }
    return v;
}

static std::string FeatureNames(DWORD f) {
    static const char *n[] = { "ANYWORD", "VOLUME", "SPEED", "PITCH", "TAGGED", "IPAUNICODE", "VISUAL", "WORDPOSITION",
                               "PCOPTIMIZED", "PHONEOPTIMIZED", "FIXEDAUDIO", "SINGLEINSTANCE", "THREADSAFE", "IPATEXTDATA",
                               "PREFERRED", "TRANSPLANTED", "SAPI4" };
    std::string s;
    for (int i = 0; i < 32; i++) if (f & (1u << i)) { if (!s.empty()) s += ","; s += i < 17 ? n[i] : Fmt("bit%d", i); }
    return s;
}
static std::string InterfaceNames(DWORD f) {
    static const char *n[] = { "ILexPronounce", "ITTSAttributes", "ITTSCentral", "ITTSDialogs", "IAttributes", "ILexPronounce2" };
    std::string s;
    for (int i = 0; i < 32; i++) if (f & (1u << i)) { if (!s.empty()) s += ","; s += i < 6 ? n[i] : Fmt("bit%d", i); }
    return s;
}

static std::string ModeJson(const TTSMODEINFOW &m, const char *indent = "") {
    std::string s = "{";
    s += "\"gEngineID\":" + J(GuidStr(m.gEngineID));
    s += ",\"szMfgName\":" + JW(m.szMfgName, TTSI_NAMELEN);
    s += ",\"szProductName\":" + JW(m.szProductName, TTSI_NAMELEN);
    s += ",\"gModeID\":" + J(GuidStr(m.gModeID));
    s += ",\"szModeName\":" + JW(m.szModeName, TTSI_NAMELEN);
    s += Fmt(",\"LanguageID\":%u,\"LanguageHex\":\"0x%04X\"", m.language.LanguageID, m.language.LanguageID);
    s += ",\"szDialect\":" + JW(m.language.szDialect, LANG_LEN);
    s += ",\"szSpeaker\":" + JW(m.szSpeaker, TTSI_NAMELEN);
    s += ",\"szStyle\":" + JW(m.szStyle, TTSI_STYLELEN);
    s += Fmt(",\"wGender\":%u,\"gender\":\"%s\",\"wAge\":%u", m.wGender,
             m.wGender == GENDER_MALE ? "male" : m.wGender == GENDER_FEMALE ? "female" : "neutral", m.wAge);
    s += Fmt(",\"dwFeatures\":\"0x%08lX\",\"features\":", m.dwFeatures) + J(FeatureNames(m.dwFeatures));
    s += Fmt(",\"dwInterfaces\":\"0x%08lX\",\"interfaces\":", m.dwInterfaces) + J(InterfaceNames(m.dwInterfaces));
    s += Fmt(",\"dwEngineFeatures\":\"0x%08lX\"", m.dwEngineFeatures);
    s += "}";
    (void)indent;
    return s;
}

static bool WEq(const WCHAR *a, const std::wstring &b) { return _wcsicmp(a, b.c_str()) == 0; }

static bool FindMode(const std::vector<TTSMODEINFOW> &modes, const std::wstring &want, TTSMODEINFOW *out) {
    GUID g;
    if (ParseGuid(want, &g)) {
        for (auto &m : modes) if (m.gModeID == g) { *out = m; return true; }
        return false;
    }
    for (auto &m : modes) if (WEq(m.szModeName, want)) { *out = m; return true; }
    // substring match (case-insensitive), must be unique
    std::wstring lw = want; std::transform(lw.begin(), lw.end(), lw.begin(), ::towlower);
    const TTSMODEINFOW *hit = NULL; int n = 0;
    for (auto &m : modes) {
        std::wstring nm = m.szModeName; std::transform(nm.begin(), nm.end(), nm.begin(), ::towlower);
        if (nm.find(lw) != std::wstring::npos) { hit = &m; n++; }
    }
    if (n == 1) { *out = *hit; return true; }
    if (n > 1) {
        fprintf(stderr, "voice '%s' is ambiguous:\n", W2U(want).c_str());
        for (auto &m : modes) {
            std::wstring nm = m.szModeName; std::transform(nm.begin(), nm.end(), nm.begin(), ::towlower);
            if (nm.find(lw) != std::wstring::npos) fprintf(stderr, "  %s %s\n", GuidStr(m.gModeID).c_str(), W2U(m.szModeName).c_str());
        }
    }
    return false;
}

// Read VcHeader of a Microsoft .vce / .cfg compound file (mode GUID @0x428, name @0x21C)
static bool ReadVcHeader(const std::wstring &path, GUID *mode, std::wstring *name) {
    IStorage *stg = NULL;
    HRESULT hr = StgOpenStorage(path.c_str(), NULL, STGM_READ | STGM_SHARE_DENY_WRITE, NULL, 0, &stg);
    if (FAILED(hr)) return false;
    IStream *st = NULL;
    hr = stg->OpenStream(L"VcHeader", NULL, STGM_READ | STGM_SHARE_EXCLUSIVE, 0, &st);
    bool ok = false;
    if (SUCCEEDED(hr)) {
        BYTE h[0x8F8]; ULONG got = 0;
        if (SUCCEEDED(st->Read(h, sizeof h, &got)) && got >= 0x438) {
            memcpy(mode, h + 0x428, 16);
            *name = std::wstring((WCHAR *)(h + 0x21C), wcsnlen((WCHAR *)(h + 0x21C), 262));
            ok = true;
        }
        st->Release();
    }
    stg->Release();
    return ok;
}

// ===========================================================================
// message window
// ===========================================================================
static LRESULT CALLBACK WndProc(HWND h, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_SINK_PUMP) { ((CAudioSink *)lp)->Pump(); return 0; }
    return DefWindowProc(h, msg, wp, lp);
}
static void CreateMsgWindow() {
    WNDCLASSW wc = {}; wc.lpfnWndProc = WndProc; wc.hInstance = GetModuleHandle(NULL); wc.lpszClassName = L"sapi4render_msg";
    RegisterClassW(&wc);
    g_hwnd = CreateWindowW(L"sapi4render_msg", L"", 0, 0, 0, 0, 0, HWND_MESSAGE, NULL, wc.hInstance, NULL);
}
static void PumpFor(double ms) {
    double end = NowMs() + ms;
    MSG msg;
    do {
        while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); }
        MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
    } while (NowMs() < end);
}

// Pump until no message has been dispatched for quietMs (at least minMs, at most
// maxMs). The MS engine posts Visual/WordPosition notifications to its own hidden
// window and crashes if ITTSCentral is released while such messages are still
// queued, so every release is preceded by this (a fixed 100 ms pump was flaky
// under load).
static void PumpUntilQuiet(double quietMs, double minMs, double maxMs) {
    double start = NowMs(), last = start;
    MSG msg;
    for (;;) {
        bool any = false;
        while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); any = true; }
        double now = NowMs();
        if (any) last = now;
        if (now - start >= maxMs) break;
        if (now - start >= minMs && now - last >= quietMs) break;
        MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
    }
}

// COM release that survives a crashing 1990s engine: an access violation inside
// the engine's teardown must not lose a render that is already complete.
static DWORD g_teardownFault = 0;
static ULONG GuardedRelease(IUnknown *p) {
    if (!p) return 0;
    __try { return p->Release(); }
    __except (EXCEPTION_EXECUTE_HANDLER) { if (!g_teardownFault) g_teardownFault = GetExceptionCode(); return 0; }
}
static void GuardedPump(double quietMs, double minMs, double maxMs) {
    __try { PumpUntilQuiet(quietMs, minMs, maxMs); }
    __except (EXCEPTION_EXECUTE_HANDLER) { if (!g_teardownFault) g_teardownFault = GetExceptionCode(); }
}

// ===========================================================================
// command line
// ===========================================================================
struct Opts {
    std::wstring cmd;
    std::wstring voice, text, textFile, out, events, tsv, sink = L"custom", charset = L"text";
    bool json = false, noTags = false, haveSet[4] = {}, rel[4] = {};
    double val[4] = {};        // pitch, speed, volume, realtime
    double timeoutS = 120, graceMs = 400;
    bool autoStart = false;
    DWORD bufSize = 0x10000;
    std::wstring voiceFile;
    // lex (1.2)
    std::wstring lexOp, word, pron, script;
    std::vector<std::wstring> statPaths;   // stat (1.2)
    bool charsetSet = false, msgboxSet = false;
    int pos = 0, sense = 0;
    long long lexicon = -1;    // dwLex for ILexPronounce2 AddTo/GetFrom/RemoveFrom; -1 = ILexPronounce
};

static void Usage() {
    fprintf(stderr,
"sapi4render " SAPI4RENDER_VERSION " - SAPI 4 text-to-speech reference renderer (32-bit)\n"
"\n"
"usage:\n"
"  sapi4render list [--json] [engine options]\n"
"  sapi4render render --voice NAME|{GUID} (--text T | --text-file F) --out X.wav\n"
"                     [--events X.json] [--tsv X.tsv] [--sink custom|file|proxy]\n"
"                     [--pitch N|xF] [--speed N|xF] [--volume N|xF] [--realtime N]\n"
"                     [--no-tags] [--charset text|ipa|engine] [--timeout S] [--grace MS]\n"
"                     [--autostart] [--bufsize BYTES] [--trace] [engine options]\n"
"                     [--dump-segments SEGS.json]   (MS engine: every synthesis segment\n"
"                       {name, unit, dur, t[], f0[], amp[]} + front-end phone/word records\n"
"                       with PCM sample offsets; see README)\n"
"  sapi4render attrs  --voice V [engine options]      (ITTSAttributes defaults and clamped ranges)\n"
"  sapi4render phonemes --voice V --text T [engine options]   (ITTSCentral::Phoneme)\n"
"  sapi4render vceinfo FILE.vce|FILE.cfg               (mode GUID/name from VcHeader)\n"
"  sapi4render lex get|add|remove|query|script|render --voice V [engine options]\n"
"                     [--word W] [--pron P] [--charset ipa|text|engine] [--pos N]\n"
"                     [--sense N] [--lexicon N] [--script OPS.tsv]\n"
"                     [--text T|--text-file F --out X.wav]  (render after the edits,\n"
"                       same engine instance)\n"
"                     ILexPronounce(2) on the engine: user pronunciations. Default\n"
"                     charset ipa, --msgbox yes. OPS.tsv: one 'op<TAB>word<TAB>pron\n"
"                     <TAB>pos<TAB>charset<TAB>lexicon' per line (UTF-8, # = comment).\n"
"  sapi4render stat PATH...                            (how files look to this 32-bit,\n"
"                     UAC-virtualized process: exists/size/error per path, JSON)\n"
"\n"
"engine options (bypass the SAPI4 enumerator / registry):\n"
"  --engine-dll PATH     load the engine DLL directly via DllGetClassObject\n"
"  --engine-clsid GUID   engine CLSID (default: MS TTS {E0725551-...}, then registered ones)\n"
"  --voice-dir DIR       (MS engine) scan DIR\\*.vce, DIR\\*.cfg instead of the DLL's folder\n"
"  --voice-file F.vce    (MS engine) = --voice-dir dirname(F) --voice <mode GUID of F>;\n"
"                        engine: --engine-dll, else the registered msttssyn.dll, else\n"
"                        the pack's extracted copy (%%VOICEFORGE_EXTRACTED%%, ..\\..\\..\\Decompiled)\n"
"  --isolated            (with --engine-dll/--voice-file) act as if the SAPI 4 runtime were\n"
"                        absent: engine CoCreateInstance calls fail, exit code 5 if\n"
"                        speech.dll got loaded anyway. Text and IPA rendering need no SAPI 4.\n"
"  --lh-voice-dll {CLSID}=PATH  (L&H TTS3000) load PATH instead of the voice DLL registered\n"
"                        for voice CLSID (HKCR\\CLSID\\{..}\\MiscInfo Name), read-only overlay\n"
"  --reg-override \"KEY|VALUE=DATA\"  generic read-only REG_SZ overlay for engine modules\n"
"  --rebase              (with --engine-dll) reserve the DLL's preferred image base first, so\n"
"                        the loader must relocate it (tests patched DLLs as a relocated load)\n"
"  --overlay FROM=TO     engine file calls under FROM use TO: writes always, reads when\n"
"                        the TO copy exists (e.g. a user lexicon -> a scratch copy)\n"
"  --sandbox             refuse engine file writes outside the --overlay targets\n"
"  --temp-dir DIR        engine tmpnam() scratch names go to DIR (L&H TTS3000 user\n"
"                        dictionary compiler); writable under --sandbox\n"
"  --msgbox yes|no|off   answer engine message boxes automatically (lex: yes)\n"
"\n"
"diagnostics: --trace (engine/audio protocol), --apitrace (registry/LoadLibrary/files)\n"
"The registry is never written: engine RegSetValue/RegCreateKey/RegDelete calls are\n"
"blocked and write-access opens are demoted to read-only (this is also what makes\n"
"L&H TTS3000 enumerate its voices without admin rights).\n"
"\n"
"N = absolute engine units; xF = factor relative to the engine default (e.g. x0.8).\n"
"Text is sent with TTSDATAFLAG_TAGGED unless --no-tags, so \\Pit=\\ \\Spd=\\ \\Vol=\\\n"
"\\Prn=\\ \\Mrk=\\ etc. control tags work.\n");
    exit(1);
}

static double ParseNum(const std::wstring &s, bool *rel) {
    *rel = false;
    std::wstring t = s;
    if (!t.empty() && (t[0] == L'x' || t[0] == L'X')) { *rel = true; t = t.substr(1); }
    wchar_t *end = NULL;
    double v = (t.size() > 2 && t[0] == L'0' && (t[1] == L'x' || t[1] == L'X')) ? (double)wcstoul(t.c_str(), &end, 16) : wcstod(t.c_str(), &end);
    if (!end || *end) Die("bad number '%s'", W2U(s).c_str());
    return v;
}

static Opts ParseArgs(int argc, wchar_t **argv) {
    Opts o;
    if (argc < 2) Usage();
    o.cmd = argv[1];
    for (int i = 2; i < argc; i++) {
        std::wstring a = argv[i];
        auto need = [&](void) -> std::wstring { if (i + 1 >= argc) Die("%s needs a value", W2U(a).c_str()); return argv[++i]; };
        if (a == L"--json") o.json = true;
        else if (a == L"--trace") g_trace = true;
        else if (a == L"--apitrace") hooks::g_apitrace = true;
        else if (a == L"--voice") o.voice = need();
        else if (a == L"--text") o.text = need();
        else if (a == L"--text-file") o.textFile = need();
        else if (a == L"--out") o.out = need();
        else if (a == L"--events") o.events = need();
        else if (a == L"--tsv") o.tsv = need();
        else if (a == L"--sink") o.sink = need();
        else if (a == L"--charset") { o.charset = need(); o.charsetSet = true; }
        else if (a == L"--word") o.word = need();
        else if (a == L"--pron") o.pron = need();
        else if (a == L"--script") o.script = need();
        else if (a == L"--pos") { bool r; o.pos = (int)ParseNum(need(), &r); }
        else if (a == L"--sense") { bool r; o.sense = (int)ParseNum(need(), &r); }
        else if (a == L"--lexicon") { bool r; o.lexicon = (long long)ParseNum(need(), &r); }
        else if (a == L"--overlay") hooks::AddFileOverlay(W2U(need()));
        else if (a == L"--sandbox") hooks::g_sandbox = true;
        else if (a == L"--temp-dir") hooks::SetTempDir(W2U(need()));
        else if (a == L"--msgbox") {
            std::wstring m = need(); o.msgboxSet = true;
            if (m == L"yes" || m == L"ok") hooks::g_msgbox = 1;
            else if (m == L"no" || m == L"cancel") hooks::g_msgbox = 2;
            else if (m == L"off") hooks::g_msgbox = 0;
            else Die("--msgbox takes yes, no or off");
        }
        else if (a == L"--no-tags") o.noTags = true;
        else if (a == L"--autostart") o.autoStart = true;
        else if (a == L"--pitch") { o.val[0] = ParseNum(need(), &o.rel[0]); o.haveSet[0] = true; }
        else if (a == L"--speed") { o.val[1] = ParseNum(need(), &o.rel[1]); o.haveSet[1] = true; }
        else if (a == L"--volume") { o.val[2] = ParseNum(need(), &o.rel[2]); o.haveSet[2] = true; }
        else if (a == L"--realtime") { o.val[3] = ParseNum(need(), &o.rel[3]); o.haveSet[3] = true; }
        else if (a == L"--timeout") { bool r; o.timeoutS = ParseNum(need(), &r); }
        else if (a == L"--grace") { bool r; o.graceMs = ParseNum(need(), &r); }
        else if (a == L"--bufsize") { bool r; o.bufSize = (DWORD)ParseNum(need(), &r); }
        else if (a == L"--engine-dll") g_engineDll = need();
        else if (a == L"--engine-clsid") { if (!ParseGuid(need(), &g_engineClsid)) Die("bad GUID"); g_haveEngineClsid = true; }
        else if (a == L"--voice-dir") g_voiceDir = need();
        else if (a == L"--voice-file") o.voiceFile = need();
        else if (a == L"--dump-segments") { g_dumpPath = FullPath(need()); g_dumpSegments = true; }
        else if (a == L"--isolated") g_isolated = true;
        else if (a == L"--rebase") g_rebase = true;
        else if (a == L"--reg-override") hooks::AddOverride(W2U(need()));
        else if (a == L"--lh-voice-dll") {
            // {voice CLSID}=C:\path\XXXvm160.dll : L&H TTS3000 reads the voice DLL path from
            // HKCR\CLSID\{voice}\MiscInfo "Name" (RegEnumValueA); serve another path instead.
            std::string v = W2U(need());
            size_t eq = v.find('=');
            if (eq == std::string::npos) Die("--lh-voice-dll needs {CLSID}=path");
            hooks::AddOverride("HKCR\\CLSID\\" + v.substr(0, eq) + "\\MiscInfo|Name=" + v.substr(eq + 1));
        }
        else if (o.cmd == L"vceinfo" && o.voiceFile.empty()) o.voiceFile = a;
        else if (o.cmd == L"lex" && o.lexOp.empty() && !a.empty() && a[0] != L'-') o.lexOp = a;
        else if (o.cmd == L"stat" && !a.empty() && a[0] != L'-') o.statPaths.push_back(a);
        else Die("unknown option %s", W2U(a).c_str());
    }
    if (o.cmd == L"lex") {
        if (o.lexOp.empty()) Die("lex needs an operation: get, add, remove, query or script");
        if (!o.charsetSet) o.charset = L"ipa";
        if (!o.msgboxSet) hooks::g_msgbox = 1;    // headless: never block on an engine dialog
    }
    if (!o.voiceFile.empty() && o.cmd != L"vceinfo") {
        GUID g; std::wstring nm;
        std::wstring vf = FullPath(o.voiceFile);
        if (!ReadVcHeader(vf, &g, &nm)) Die("cannot read VcHeader from %s", W2U(vf).c_str());
        if (g_voiceDir.empty()) g_voiceDir = DirName(vf);
        if (o.voice.empty()) o.voice = U2W(GuidStr(g).c_str());
        if (g_engineDll.empty()) {
            g_engineDll = DefaultMsEngineDll();
            if (g_engineDll.empty()) Die("--voice-file: no msttssyn.dll found (not registered, not in the extracted pack); pass --engine-dll");
        }
    }
    if (!g_voiceDir.empty() && g_engineDll.empty()) {
        g_engineDll = DefaultMsEngineDll();
        if (g_engineDll.empty()) Die("--voice-dir: no msttssyn.dll found (not registered, not in the extracted pack); pass --engine-dll");
    }
    if (g_isolated && g_engineDll.empty() && o.cmd != L"vceinfo")
        Die("--isolated needs --engine-dll, --voice-file or --voice-dir (the SAPI 4 enumerator lives in speech.dll)");
    if (g_dumpSegments && o.cmd != L"render" && o.cmd != L"lex") Die("--dump-segments is a render option");
    return o;
}

static std::wstring ReadTextFile(const std::wstring &p) {
    FILE *f = NULL;
    if (_wfopen_s(&f, p.c_str(), L"rb") || !f) Die("cannot open %s", W2U(p).c_str());
    std::string b; char buf[4096]; size_t r;
    while ((r = fread(buf, 1, sizeof buf, f)) > 0) b.append(buf, r);
    fclose(f);
    if (b.size() >= 2 && (BYTE)b[0] == 0xFF && (BYTE)b[1] == 0xFE)
        return std::wstring((const wchar_t *)(b.data() + 2), (b.size() - 2) / 2);
    if (b.size() >= 3 && (BYTE)b[0] == 0xEF && (BYTE)b[1] == 0xBB && (BYTE)b[2] == 0xBF) b = b.substr(3);
    return U2W(b.c_str(), (int)b.size());
}

// ===========================================================================
// commands
// ===========================================================================
static int CmdList(const Opts &o) {
    ITTSEnumW *e = NULL;
    GetTTSEnum(&e);
    auto modes = EnumModes(e);
    if (hooks::g_apitrace)
        for (auto &m : LoadedModules()) hooks::Log("module %s", W2U(m).c_str());
    if (o.json) {
        printf("{\"tool\":\"sapi4render\",\"version\":\"%s\",\"source\":%s,\"count\":%u,\"modes\":[\n", SAPI4RENDER_VERSION,
               g_engineDll.empty() ? "\"CLSID_TTSEnumerator\"" : J(FullPath(g_engineDll)).c_str(), (unsigned)modes.size());
        for (size_t i = 0; i < modes.size(); i++) {
            std::string eng = InprocServer(modes[i].gEngineID).empty() ? "" : W2U(InprocServer(modes[i].gEngineID));
            std::string s = ModeJson(modes[i]);
            s.pop_back();
            s += ",\"engine_dll\":" + J(eng) + "}";
            printf("  %s%s\n", s.c_str(), i + 1 < modes.size() ? "," : "");
        }
        printf("]}\n");
    } else {
        printf("%u TTS mode(s)%s\n", (unsigned)modes.size(), g_engineDll.empty() ? "" : (" from " + W2U(FullPath(g_engineDll))).c_str());
        for (auto &m : modes) {
            printf("%s  %-30s  engine %s\n", GuidStr(m.gModeID).c_str(), W2U(m.szModeName).c_str(), GuidStr(m.gEngineID).c_str());
            printf("    mfg=\"%s\" product=\"%s\"\n", W2U(m.szMfgName).c_str(), W2U(m.szProductName).c_str());
            printf("    speaker=\"%s\" style=\"%s\"\n", W2U(m.szSpeaker).c_str(), W2U(m.szStyle).c_str());
            printf("    lang=0x%04X \"%s\" gender=%u age=%u features=0x%08lX [%s]\n", m.language.LanguageID,
                   W2U(m.language.szDialect).c_str(), m.wGender, m.wAge, m.dwFeatures, FeatureNames(m.dwFeatures).c_str());
            printf("    interfaces=0x%08lX [%s] engineFeatures=0x%08lX\n", m.dwInterfaces, InterfaceNames(m.dwInterfaces).c_str(), m.dwEngineFeatures);
        }
    }
    e->Release();
    return 0;
}

static ITTSCentralW *SelectVoice(const Opts &o, TTSMODEINFOW *mode, IUnknown *audio, ITTSEnumW **penum) {
    ITTSEnumW *e = NULL;
    GetTTSEnum(&e);
    auto modes = EnumModes(e);
    if (o.voice.empty()) Die("--voice is required");
    if (!FindMode(modes, o.voice, mode)) Die("voice '%s' not found (%u modes; try 'list')", W2U(o.voice).c_str(), (unsigned)modes.size());
    ITTSCentralW *c = NULL;
    HRESULT hr = e->Select(mode->gModeID, &c, audio);
    if (FAILED(hr) || !c) Die("ITTSEnum::Select(%s) failed 0x%08lx %s", GuidStr(mode->gModeID).c_str(), hr, HrName(hr));
    *penum = e;
    return c;
}

struct AttrVals { bool ok[4]; DWORD v[4]; HRESULT hr[4]; };
static AttrVals GetAttrs(ITTSAttributesW *a) {
    AttrVals r = {};
    if (!a) return r;
    WORD p = 0; Trace("PitchGet"); r.hr[0] = a->PitchGet(&p); r.v[0] = p; r.ok[0] = SUCCEEDED(r.hr[0]);
    Trace("SpeedGet"); r.hr[1] = a->SpeedGet(&r.v[1]); r.ok[1] = SUCCEEDED(r.hr[1]);
    Trace("VolumeGet"); r.hr[2] = a->VolumeGet(&r.v[2]); r.ok[2] = SUCCEEDED(r.hr[2]);
    Trace("RealTimeGet"); r.hr[3] = a->RealTimeGet(&r.v[3]); r.ok[3] = SUCCEEDED(r.hr[3]);
    Trace("attrs hr %08lx %08lx %08lx %08lx", r.hr[0], r.hr[1], r.hr[2], r.hr[3]);
    return r;
}
static std::string AttrJson(const AttrVals &a) {
    static const char *n[] = { "pitch", "speed", "volume", "realtime" };
    std::string s = "{";
    for (int i = 0; i < 4; i++) {
        if (i) s += ",";
        if (a.ok[i]) s += Fmt("\"%s\":%lu", n[i], a.v[i]);
        else s += Fmt("\"%s\":null", n[i]);
    }
    return s + "}";
}
static HRESULT SetAttr(ITTSAttributesW *a, int i, DWORD v) {
    switch (i) {
    case 0: return a->PitchSet((WORD)(v > 0xFFFF ? 0xFFFF : v));
    case 1: return a->SpeedSet(v);
    case 2: return a->VolumeSet(v);
    case 3: return a->RealTimeSet(v);
    }
    return E_INVALIDARG;
}

static int CmdAttrs(const Opts &o) {
    CAudioSink *sink = new CAudioSink();
    TTSMODEINFOW mode; ITTSEnumW *e = NULL;
    ITTSCentralW *c = SelectVoice(o, &mode, static_cast<IAudio *>(sink), &e);
    ITTSAttributesW *a = NULL;
    HRESULT hr = c->QueryInterface(IID_ITTSAttributesW, (void **)&a);
    printf("{\"mode\":%s,\n", ModeJson(mode).c_str());
    if (FAILED(hr)) { printf("\"error\":\"no ITTSAttributesW 0x%08lx\"}\n", hr); return 1; }
    AttrVals def = GetAttrs(a);
    printf(" \"default\":%s,\n", AttrJson(def).c_str());
    static const char *n[] = { "pitch", "speed", "volume", "realtime" };
    printf(" \"ranges\":{");
    for (int i = 0; i < 4; i++) {
        if (!def.ok[i]) { printf("%s\"%s\":null", i ? "," : "", n[i]); continue; }
        HRESULT h1 = SetAttr(a, i, 0);
        AttrVals lo = GetAttrs(a);
        HRESULT h2 = SetAttr(a, i, i == 0 ? 0xFFFF : 0xFFFFFFFF);
        AttrVals hi = GetAttrs(a);
        SetAttr(a, i, def.v[i]);
        printf("%s\"%s\":{\"set_min_hr\":\"0x%08lx\",\"min\":%lu,\"set_max_hr\":\"0x%08lx\",\"max\":%lu}", i ? "," : "", n[i], h1, lo.v[i], h2, hi.v[i]);
    }
    printf("}}\n");
    fflush(stdout);
    GuardedPump(100, 100, 3000);
    Trace("release attr"); GuardedRelease(a);
    Trace("release central"); GuardedRelease(c);
    Trace("release enum"); GuardedRelease(e);
    GuardedPump(50, 100, 3000);
    Trace("release sink"); sink->Release();
    GuardedPump(30, 50, 1000);
    Trace("attrs done");
    return 0;
}

static int CmdPhonemes(const Opts &o) {
    CAudioSink *sink = new CAudioSink();
    TTSMODEINFOW mode; ITTSEnumW *e = NULL;
    ITTSCentralW *c = SelectVoice(o, &mode, static_cast<IAudio *>(sink), &e);
    std::wstring text = o.textFile.empty() ? o.text : ReadTextFile(o.textFile);
    printf("{\"mode\":%s,\"text\":%s,\"results\":[", J(W2U(mode.szModeName)).c_str(), J(text).c_str());
    const char *csn[] = { "text", "ipa", "engine" };
    bool first = true;
    for (int cs = 1; cs <= 2; cs++) {
        SDATA in; in.pData = (PVOID)text.c_str(); in.dwSize = (DWORD)((text.size() + 1) * sizeof(WCHAR));
        SDATA outd = { NULL, 0 };
        HRESULT hr = c->Phoneme((VOICECHARSET)cs, 0, in, &outd);
        std::string res = "null", cps;
        if (SUCCEEDED(hr) && outd.pData) {
            size_t n = outd.dwSize / 2; const WCHAR *w = (const WCHAR *)outd.pData;
            while (n && !w[n - 1]) n--;
            res = J(W2U(w, (int)n));
            for (size_t i = 0; i < n; i++) cps += Fmt("%s%u", i ? "," : "", (unsigned)w[i]);
            CoTaskMemFree(outd.pData);
        }
        printf("%s\n {\"charset\":\"%s\",\"hr\":\"0x%08lx\",\"phonemes\":%s,\"codepoints\":[%s]}", first ? "" : ",", csn[cs], hr, res.c_str(), cps.c_str());
        first = false;
    }
    printf("]}\n");
    fflush(stdout);
    GuardedPump(100, 100, 3000);  // the MS engine crashes if released with its own messages still queued
    GuardedRelease(c); GuardedRelease(e);
    GuardedPump(50, 100, 3000);
    sink->Release();
    GuardedPump(30, 50, 1000);
    return 0;
}

static int CmdVceInfo(const Opts &o) {
    GUID g; std::wstring nm;
    if (o.voiceFile.empty()) Usage();
    if (!ReadVcHeader(FullPath(o.voiceFile), &g, &nm)) Die("cannot read VcHeader");
    printf("{\"file\":%s,\"gModeID\":%s,\"name\":%s}\n", J(FullPath(o.voiceFile)).c_str(), J(GuidStr(g)).c_str(), J(nm).c_str());
    return 0;
}

static void WriteEvents(const Opts &o, const TTSMODEINFOW &mode, const std::string &attrsBefore, const std::string &attrsAfter,
                        const std::string &setLog, const std::vector<BYTE> &wfx, size_t pcmBytes, const std::string &sinkStats,
                        HRESULT hrText, double renderMs, const std::string &status) {
    std::vector<Ev> ev;
    EnterCriticalSection(&g_evcs); ev = g_ev; LeaveCriticalSection(&g_evcs);
    DWORD rate = 22050, blk = 2;
    if (wfx.size() >= 16) { rate = ((WAVEFORMATEX *)wfx.data())->nSamplesPerSec; blk = ((WAVEFORMATEX *)wfx.data())->nBlockAlign; if (!blk) blk = 2; }
    DWORD avg = rate * blk;
    if (!o.events.empty()) {
        FILE *f = NULL;
        if (_wfopen_s(&f, o.events.c_str(), L"wb") || !f) Die("cannot write %s", W2U(o.events).c_str());
        fprintf(f, "{\n\"tool\":\"sapi4render\",\"version\":\"%s\",\n", SAPI4RENDER_VERSION);
        fprintf(f, "\"engine_source\":%s,\n", g_engineDll.empty() ? "\"CLSID_TTSEnumerator\"" : J(FullPath(g_engineDll)).c_str());
        if (!g_voiceDir.empty()) fprintf(f, "\"voice_dir\":%s,\n", J(FullPath(g_voiceDir)).c_str());
        fprintf(f, "\"mode\":%s,\n", ModeJson(mode).c_str());
        fprintf(f, "\"text\":%s,\n\"tagged\":%s,\"charset\":%s,\n", J(g_text).c_str(), o.noTags ? "false" : "true", J(o.charset).c_str());
        fprintf(f, "\"sink\":%s,\n\"TextData_hr\":\"0x%08lx\",\"status\":%s,\"render_ms\":%.1f,\n", J(o.sink).c_str(), hrText, J(status).c_str(), renderMs);
        fprintf(f, "\"attributes_default\":%s,\n\"attributes_used\":%s,\n\"attribute_sets\":[%s],\n", attrsBefore.c_str(), attrsAfter.c_str(), setLog.c_str());
        fprintf(f, "\"wave\":{\"file\":%s,\"format\":%s,\"data_bytes\":%u,\"samples\":%u,\"seconds\":%.4f},\n",
                J(o.out).c_str(), WfxJson(wfx).c_str(), (unsigned)pcmBytes, (unsigned)(pcmBytes / blk), avg ? (double)pcmBytes / avg : 0.0);
        fprintf(f, "\"sink_stats\":%s,\n", sinkStats.c_str());
        std::string mods;
        for (auto &m : LoadedModules()) mods += (mods.empty() ? "" : ",") + J(m);
        fprintf(f, "\"process\":{\"isolated\":%s,\"speech_dll_loaded\":%s,\"blocked_cocreate\":%u,\"modules\":[%s]},\n",
                g_isolated ? "true" : "false", SpeechDllLoaded() ? "true" : "false", (unsigned)g_blockedCoCreate.size(), mods.c_str());
        fprintf(f, "\"timestamp_note\":\"qTimeStamp = raw engine value. written/played = bytes in our sink at callback time. bm_pos = byte offset of the audio-object bookmark whose notification synchronously raised this event (exact). stream_pos = bm_pos if present else qTimeStamp; time_s = stream_pos / nAvgBytesPerSec\",\n");
        fprintf(f, "\"events\":[\n");
        for (size_t i = 0; i < ev.size(); i++) {
            const Ev &e = ev[i];
            std::string s = Fmt("{\"seq\":%u,\"ms\":%.2f,\"tid\":%lu,\"src\":\"%s\",\"type\":\"%s\"", (unsigned)i, e.ms, e.tid, e.src.c_str(), e.type.c_str());
            if (e.hasTs) s += ",\"qTimeStamp\":" + U64(e.ts);
            s += ",\"written\":" + U64(e.written) + ",\"played\":" + U64(e.played);
            if (e.hasBm) s += ",\"bm_pos\":" + U64(e.bmPos);
            if (e.hasTs || e.hasBm) {
                QWORD sp = e.hasBm ? e.bmPos : e.ts;
                s += ",\"stream_pos\":" + U64(sp) + Fmt(",\"time_s\":%.5f", avg ? (double)sp / avg : 0.0);
            }
            if (!e.extra.empty()) s += "," + e.extra;
            s += "}";
            fprintf(f, "  %s%s\n", s.c_str(), i + 1 < ev.size() ? "," : "");
        }
        fprintf(f, "]}\n");
        fclose(f);
    }
    if (!o.tsv.empty()) {
        FILE *f = NULL;
        if (_wfopen_s(&f, o.tsv.c_str(), L"wb") || !f) Die("cannot write %s", W2U(o.tsv).c_str());
        fprintf(f, "seq\tms\tsrc\ttype\tqTimeStamp\twritten\tplayed\tbm_pos\tstream_pos\ttime_s\tdetail\n");
        for (size_t i = 0; i < ev.size(); i++) {
            const Ev &e = ev[i];
            if (e.src == "audio" && e.type == "DataSet") continue;   // keep the TSV readable
            QWORD sp = e.hasBm ? e.bmPos : e.ts;
            bool hasSp = e.hasBm || e.hasTs;
            std::string c_ts = e.hasTs ? U64(e.ts) : "", c_bm = e.hasBm ? U64(e.bmPos) : "", c_sp = hasSp ? U64(sp) : "";
            std::string c_t = hasSp ? Fmt("%.5f", avg ? (double)sp / avg : 0.0) : "";
            fprintf(f, "%u\t%.2f\t%s\t%s\t%s\t%llu\t%llu\t%s\t%s\t%s\t%s\n", (unsigned)i, e.ms, e.src.c_str(), e.type.c_str(),
                    c_ts.c_str(), (unsigned long long)e.written, (unsigned long long)e.played,
                    c_bm.c_str(), c_sp.c_str(), c_t.c_str(), e.extra.c_str());
        }
        fclose(f);
    }
}

static void WriteSegmentDump(const TTSMODEINFOW &mode, const std::vector<BYTE> &wfx, size_t pcmBytes, const std::string &status) {
    FILE *f = NULL;
    if (_wfopen_s(&f, g_dumpPath.c_str(), L"wb") || !f) Die("cannot write %s", W2U(g_dumpPath).c_str());
    EnterCriticalSection(&g_dumpcs);
    DWORD rate = 22050, blk = 2;
    if (wfx.size() >= 16) { rate = ((WAVEFORMATEX *)wfx.data())->nSamplesPerSec; blk = ((WAVEFORMATEX *)wfx.data())->nBlockAlign; if (!blk) blk = 2; }
    unsigned long long total = 0;
    for (auto &d : g_dumpSegs) total += (unsigned)(d.nout > 0 ? d.nout : 0);
    size_t pcmSamples = pcmBytes / blk;
    fprintf(f, "{\n\"tool\":\"sapi4render\",\"version\":\"%s\",\"format\":\"voiceforge.segments/1\",\n", SAPI4RENDER_VERSION);
    fprintf(f, "\"engine_dll\":%s,\"instrumented\":%s,\"error\":%s,\n", J(FullPath(g_engineDll.empty() ? L"(SAPI4 enumerator)" : g_engineDll)).c_str(),
            g_msInstrumented ? "true" : "false", J(g_msInstrumentError).c_str());
    fprintf(f, "\"mode\":%s,\n\"text\":%s,\"status\":%s,\n", ModeJson(mode).c_str(), J(g_text).c_str(), J(status).c_str());
    fprintf(f, "\"sample_rate\":%lu,\"block_align\":%lu,\"segment_samples\":%llu,\"pcm_samples\":%u,\"consistent\":%s,\"resync_dropped\":%d,\n",
            rate, blk, total, (unsigned)pcmSamples, total == pcmSamples ? "true" : "false", g_dumpResync);
    fprintf(f, "\"note\":\"segments: every S record the synthesis thread rendered (0x63681cb2), in order; offset/out_samples locate its audio in the PCM. "
               "Re-render with voiceforge.ms.synth starting from a fresh state (noise position 0, filter memory 0) and applying cfg_events before segment before_segment. "
               "utt/word/pos link a segment to utterances[utt] and its BuildSegments call; -1 = not built by the front end (\\\\Pau silence). rec = the front-end record of that phone.\",\n");
    fprintf(f, "\"cfg_events\":[");
    for (size_t i = 0; i < g_dumpCfgs.size(); i++)
        fprintf(f, "%s{\"before_segment\":%u,\"index\":%d}", i ? "," : "", (unsigned)g_dumpCfgs[i].beforeSeg, g_dumpCfgs[i].index);
    fprintf(f, "],\n\"utterances\":[\n");
    for (size_t u = 0; u < g_dumpUtts.size(); u++) {
        fprintf(f, " {\"index\":%u,\"n_records\":%d,\"records\":[\n", (unsigned)u, g_dumpUtts[u].n);
        for (int i = 0; i < g_dumpUtts[u].n; i++)
            fprintf(f, "  %s%s\n", RecJson(g_dumpUtts[u].recs.data() + (size_t)i * 100).c_str(), i + 1 < g_dumpUtts[u].n ? "," : "");
        fprintf(f, " ]}%s\n", u + 1 < g_dumpUtts.size() ? "," : "");
    }
    fprintf(f, "],\n\"segments\":[\n");
    unsigned long long off = 0;
    for (size_t i = 0; i < g_dumpSegs.size(); i++) {
        const DumpSeg &d = g_dumpSegs[i];
        short unit; float dur; int n;
        memcpy(&unit, d.s + 0x10, 2); memcpy(&dur, d.s + 0x14, 4); memcpy(&n, d.s + 0x18, 4);
        int m = ClampN(n);
        std::string s = Fmt(" {\"i\":%u,\"name\":", (unsigned)i) + CName(d.s, 16) + Fmt(",\"unit\":%d,\"dur\":", unit) + F9(dur) +
                        Fmt(",\"n\":%d,\"t\":", n) + FloatArr(d.s + 0x1c, m) + ",\"f0\":" + ShortArr(d.s + 0x30, m) +
                        ",\"amp\":" + FloatArr(d.s + 0x3c, m) + Fmt(",\"offset\":%llu,\"out_samples\":%d,\"utt\":%d,\"word\":%d,\"pos\":%d",
                                                                     off, d.nout, d.utt, d.word, d.pos) +
                        ",\"raw\":\"" + Hex(d.s, 0x50) + "\"";
        if (d.hasRec) s += ",\"rec\":" + RecJson(d.rec);
        fprintf(f, "%s}%s\n", s.c_str(), i + 1 < g_dumpSegs.size() ? "," : "");
        off += (unsigned)(d.nout > 0 ? d.nout : 0);
    }
    fprintf(f, "]}\n");
    LeaveCriticalSection(&g_dumpcs);
    fclose(f);
}

static std::string FileLogJson();

static int CmdRender(const Opts &o) {
    if (o.out.empty()) Die("--out is required");
    g_text = o.textFile.empty() ? o.text : ReadTextFile(o.textFile);
    if (g_text.empty()) Die("no text");
    VOICECHARSET cs = CHARSET_TEXT;
    if (o.charset == L"ipa") cs = CHARSET_IPAPHONETIC;
    else if (o.charset == L"engine") cs = CHARSET_ENGINEPHONETIC;
    else if (o.charset != L"text") Die("bad --charset");

    CAudioSink *sink = NULL;
    CAudioProxy *proxy = NULL;
    IUnknown *audioUnk = NULL;
    IAudioFile *af = NULL;
    std::wstring outFull = FullPath(o.out);
    if (o.sink == L"custom") {
        sink = new CAudioSink();
        sink->autoStart = o.autoStart;
        sink->bufSize = o.bufSize;
        audioUnk = static_cast<IAudio *>(sink);
    } else if (o.sink == L"file" || o.sink == L"proxy") {
        HRESULT hr = CoCreateInstance(CLSID_AudioDestFile, NULL, CLSCTX_ALL, IID_IAudioFile, (void **)&af);
        if (FAILED(hr)) Die("CoCreateInstance(CLSID_AudioDestFile) failed 0x%08lx", hr);
        DeleteFileW(outFull.c_str());
        hr = af->Set(outFull.c_str(), 1);
        if (FAILED(hr)) Die("IAudioFile::Set failed 0x%08lx", hr);
        WORD rt = 0xFFFF; HRESULT hrg = af->RealTimeGet(&rt);
        Trace("IAudioFile::RealTimeGet hr=%08lx value=0x%04x", hrg, rt);
        if (o.sink == L"file") audioUnk = af;
        else {
            IAudio *ia = NULL; IAudioDest *id = NULL;
            af->QueryInterface(IID_IAudio, (void **)&ia);
            af->QueryInterface(IID_IAudioDest, (void **)&id);
            if (!ia || !id) Die("AudioDestFile lacks IAudio/IAudioDest");
            proxy = new CAudioProxy(ia, id);
            ia->Release(); id->Release();
            audioUnk = static_cast<IAudio *>(proxy);
        }
    } else Die("bad --sink (custom|file|proxy)");

    TTSMODEINFOW mode; ITTSEnumW *e = NULL;
    double t0 = NowMs();
    ITTSCentralW *c = SelectVoice(o, &mode, audioUnk, &e);
    Trace("selected %s %s", GuidStr(mode.gModeID).c_str(), W2U(mode.szModeName).c_str());

    CTTSNotify *tn = new CTTSNotify();
    DWORD key = 0;
    HRESULT hrReg2 = c->Register(static_cast<ITTSNotifySink2W *>(tn), IID_ITTSNotifySink2W, &key);
    HRESULT hrReg = hrReg2;
    const char *regIid = "ITTSNotifySink2W";
    if (FAILED(hrReg2)) {
        Trace("Register(ITTSNotifySink2W) failed 0x%08lx, trying ITTSNotifySinkW", hrReg2);
        hrReg = c->Register(static_cast<ITTSNotifySinkW *>(tn), IID_ITTSNotifySinkW, &key);
        regIid = "ITTSNotifySinkW";
    }
    AddEv("app", "Register", false, 0, Fmt("\"hr\":\"0x%08lx\",\"iid\":\"%s\",\"sink2_hr\":\"0x%08lx\"", hrReg, regIid, hrReg2));
    ITTSAttributesW *attr = NULL;
    c->QueryInterface(IID_ITTSAttributesW, (void **)&attr);
    AttrVals def = GetAttrs(attr);
    std::string setLog;
    static const char *an[] = { "pitch", "speed", "volume", "realtime" };
    for (int i = 0; i < 4; i++) {
        if (!o.haveSet[i]) continue;
        if (!attr) Die("engine has no ITTSAttributesW");
        double v = o.rel[i] ? (double)def.v[i] * o.val[i] : o.val[i];
        if (v < 0) v = 0;
        if (v > 4294967295.0) v = 4294967295.0;
        DWORD dv = (DWORD)(v + 0.5);
        if (i == 2 && o.rel[i]) {
            // volume = two 16-bit channel levels (low = left, high = right): scale each one;
            // scaling the whole DWORD would move bits from the right word into the left one.
            auto sc = [&](DWORD w) -> DWORD { double x = w * o.val[i]; x = x < 0 ? 0 : x > 65535 ? 65535 : x; return (DWORD)(x + 0.5); };
            dv = sc(def.v[2] & 0xFFFF) | (sc(def.v[2] >> 16) << 16);
        }
        HRESULT hr = SetAttr(attr, i, dv);
        AttrVals now = GetAttrs(attr);
        if (!setLog.empty()) setLog += ",";
        setLog += Fmt("{\"attr\":\"%s\",\"requested\":%lu,\"hr\":\"0x%08lx\",\"readback\":%lu}", an[i], dv, hr, now.v[i]);
    }
    AttrVals used = GetAttrs(attr);
    if (!setLog.empty()) PumpFor(30);   // let AttribChanged notifications arrive

    CBufNotify *bn = new CBufNotify();
    SDATA d; d.pData = (PVOID)g_text.c_str(); d.dwSize = (DWORD)((g_text.size() + 1) * sizeof(WCHAR));
    double tStart = NowMs();
    HRESULT hrText = c->TextData(cs, o.noTags ? 0 : TTSDATAFLAG_TAGGED, d, static_cast<ITTSBufNotifySink *>(bn), IID_ITTSBufNotifySink);
    AddEv("app", "TextData", false, 0, Fmt("\"hr\":\"0x%08lx\"", hrText));
    if (FAILED(hrText)) fprintf(stderr, "TextData failed 0x%08lx %s\n", hrText, HrName(hrText));

    // wait for completion
    std::string status = SUCCEEDED(hrText) ? "timeout" : "textdata_failed";
    MSG msg;
    double deadline = tStart + o.timeoutS * 1000.0;
    double doneAt = -1;
    while (NowMs() < deadline && SUCCEEDED(hrText)) {
        while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); }
        if (sink) sink->Pump();
        bool bufDone = bn->nDone > 0;
        bool audioDone = (tn->nAudioStart == 0 && tn->nAudioStop == 0) ? true : (tn->nAudioStop >= tn->nAudioStart);
        bool sinkIdle = sink ? sink->Idle() : true;
        if (bufDone && audioDone && sinkIdle) {
            if (doneAt < 0) doneAt = NowMs();
            double last; EnterCriticalSection(&g_evcs); last = g_lastEventMs; LeaveCriticalSection(&g_evcs);
            if (NowMs() - doneAt > o.graceMs && NowMs() - last > o.graceMs) { status = "done"; break; }
        } else doneAt = -1;
        MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
    }
    double renderMs = NowMs() - tStart;
    if (status != "done") fprintf(stderr, "warning: render ended with status '%s' (TextDataDone=%ld AudioStart=%ld AudioStop=%ld)\n",
                                  status.c_str(), bn->nDone, tn->nAudioStart, tn->nAudioStop);

    // collect & tear down
    std::vector<BYTE> wfx, pcm;
    std::string sinkStats = "{}";
    if (sink) {
        wfx = sink->wfx; pcm = sink->pcm;
        sinkStats = Fmt("{\"Claim\":%d,\"UnClaim\":%d,\"Start\":%d,\"Stop\":%d,\"Flush\":%d,\"DataSet\":%d,\"BookMark\":%d,\"AudioStopSent\":%d,\"written\":%llu,\"levelSets\":%u}",
                        sink->nClaim, sink->nUnClaim, sink->nStart, sink->nStop, sink->nFlush, sink->nDataSet, sink->nBookMark, sink->nAudioStopSent,
                        (unsigned long long)sink->written, (unsigned)sink->levelChanges.size());
    }
    // The audio is complete: write the WAV (custom sink) and the segment dump
    // before the engine is torn down, so a teardown fault cannot lose them.
    if (sink && !WriteWav(outFull, wfx, pcm.data(), pcm.size())) Die("cannot write %s", W2U(outFull).c_str());
    if (g_dumpSegments && sink) WriteSegmentDump(mode, wfx, pcm.size(), status);

    c->UnRegister(key);
    GuardedPump(100, 100, 3000);
    GuardedRelease(attr);
    GuardedRelease(c);
    GuardedRelease(e);
    GuardedPump(50, 100, 3000);
    if (sink) sink->Release();
    if (proxy) { proxy->Release(); }
    if (af) af->Release();
    GuardedPump(30, 50, 1000);
    tn->Release(); bn->Release();
    if (g_teardownFault) fprintf(stderr, "warning: engine fault 0x%08lx during teardown (render output is complete)\n", g_teardownFault);

    if (!sink) {
        if (!ReadWav(outFull, wfx, pcm)) fprintf(stderr, "warning: AudioDestFile output %s unreadable\n", W2U(outFull).c_str());
        if (proxy) sinkStats = Fmt("{\"written_via_proxy\":%llu}", (unsigned long long)g_curWritten);
        if (g_dumpSegments) WriteSegmentDump(mode, wfx, pcm.size(), status);
    }
    WriteEvents(o, mode, AttrJson(def), AttrJson(used), setLog, wfx, pcm.size(), sinkStats, hrText, renderMs, status);

    size_t nVis = 0, nWord = 0;
    for (auto &ev : g_ev) { if (ev.type == "Visual") nVis++; if (ev.type == "WordPosition") nWord++; }
    DWORD blk = wfx.size() >= 16 ? ((WAVEFORMATEX *)wfx.data())->nBlockAlign : 2;
    DWORD rate = wfx.size() >= 16 ? ((WAVEFORMATEX *)wfx.data())->nSamplesPerSec : 0;
    size_t nSeg; EnterCriticalSection(&g_dumpcs); nSeg = g_dumpSegs.size(); LeaveCriticalSection(&g_dumpcs);
    printf("{\"status\":\"%s\",\"voice\":%s,\"out\":%s,\"rate\":%lu,\"bytes\":%u,\"seconds\":%.3f,\"visual\":%u,\"words\":%u,\"render_ms\":%.0f",
           status.c_str(), J(W2U(mode.szModeName)).c_str(), J(outFull).c_str(), rate, (unsigned)pcm.size(),
           rate && blk ? (double)pcm.size() / blk / rate : 0.0, (unsigned)nVis, (unsigned)nWord, renderMs);
    printf(",\"speech_dll_loaded\":%s,\"teardown_fault\":\"0x%08lx\"", SpeechDllLoaded() ? "true" : "false", g_teardownFault);
    if (g_dumpSegments) printf(",\"segments\":%u,\"instrumented\":%s", (unsigned)nSeg, g_msInstrumented ? "true" : "false");
    if (hooks::g_sandbox || hooks::g_msgbox || (hooks::g_fileOverlays && !hooks::g_fileOverlays->empty()))
        printf(",\"blocked_file_writes\":%ld,\"messageboxes\":%ld,\"file_log\":%s", hooks::g_blockedFileWrites, hooks::g_msgboxCount,
               FileLogJson().c_str());
    printf("}\n");
    (void)t0;
    if (g_dumpSegments && !g_msInstrumented) {
        fprintf(stderr, "error: --dump-segments: MS engine not instrumented (%s)\n",
                g_msInstrumentError.empty() ? "msttssyn.dll was not loaded" : g_msInstrumentError.c_str());
        return 4;
    }
    if (g_isolated && SpeechDllLoaded()) { fprintf(stderr, "error: --isolated but speech.dll was loaded\n"); return 5; }
    return status == "done" ? 0 : 3;
}

// ===========================================================================
// lex (1.2): ILexPronounceW / ILexPronounce2W on the engine object (user
// pronunciations). Where each engine keeps the words it adds (docs/formats/lexicons.md):
//   * Microsoft (msttssyn.dll): <engine folder>\Lex\<GetUserNameA>.lex, a text file
//     "[MSTTSUSERLEXVER100]\r\n" + "word\tphones\r\n" lines sorted with _stricmp,
//     loaded at 0x636751e0 when the first engine instance starts and written at
//     0x6367561a when the last one is released (only if changed).
//   * L&H TruVoice (tv_enua.dll): english.dic (NUL-terminated word / pronunciation
//     pairs) at HKCU\Software\L&H\TruVoice\TextToSpeech\Dictionary "ENGLISH", default
//     the engine's InprocServer32 folder; written at 0x1000eb90 when the lexicon
//     interface is released after a change (after a "Save Lexicon in: ... ?" box).
//   * L&H TTS3000 (lhsapi30.dll): a per-instance dictionary %WINDIR%\LHSP\U<n>.DCB
//     compiled at engine start (0x10027e31); see lexicons.md.
// Engine file writes can be pointed at scratch copies with --overlay and fenced
// with --sandbox; message boxes are answered (--msgbox, default yes for lex).
// ===========================================================================
static const char *LexHrName(HRESULT hr) {
    switch ((DWORD)hr) {
    case 0x80040801: return "LEXERR_INVALIDTEXTCHAR";
    case 0x80040802: return "LEXERR_INVALIDSENSE";
    case 0x80040803: return "LEXERR_NOTINLEX";
    case 0x80040804: return "LEXERR_OUTOFDISK";
    case 0x80040805: return "LEXERR_INVALIDPRONCHAR";
    case 0x80040806: return "LEXERR_ALREADYINLEX";
    case 0x80040807: return "LEXERR_PRNBUFTOOSMALL";
    case 0x80040808: return "LEXERR_ENGBUFTOOSMALL";
    case 0x80040809: return "LEXERR_INVALIDLEX";
    }
    return HrName(hr);
}

static bool CharsetOf(const std::wstring &s, VOICECHARSET *cs) {
    if (s == L"text") { *cs = CHARSET_TEXT; return true; }
    if (s == L"ipa") { *cs = CHARSET_IPAPHONETIC; return true; }
    if (s == L"engine") { *cs = CHARSET_ENGINEPHONETIC; return true; }
    return false;
}

struct LexOp { std::wstring op, word, pron, charset; int pos, sense; long long lexicon; int line; };

static std::vector<std::wstring> SplitW(const std::wstring &s, wchar_t sep) {
    std::vector<std::wstring> v; size_t a = 0;
    for (;;) {
        size_t b = s.find(sep, a);
        v.push_back(s.substr(a, b == std::wstring::npos ? std::wstring::npos : b - a));
        if (b == std::wstring::npos) break;
        a = b + 1;
    }
    return v;
}

static std::vector<LexOp> LexOps(const Opts &o) {
    std::vector<LexOp> v;
    static const wchar_t *known[] = { L"get", L"add", L"remove", L"query" };
    auto check = [&](const LexOp &x) {
        for (auto k : known) if (x.op == k) {
            VOICECHARSET cs;
            if (!CharsetOf(x.charset, &cs)) Die("lex: bad charset '%s' (line %d)", W2U(x.charset).c_str(), x.line);
            if (x.op != L"query" && x.word.empty()) Die("lex %s needs a word (line %d)", W2U(x.op).c_str(), x.line);
            if (x.op == L"add" && x.pron.empty()) Die("lex add needs a pronunciation (line %d)", x.line);
            return;
        }
        Die("lex: unknown operation '%s' (line %d)", W2U(x.op).c_str(), x.line);
    };
    if (o.lexOp == L"render") {          // no lexicon edits: render with the lexicon as it is (or as overlaid)
        if (o.out.empty()) Die("lex render needs --out and --text/--text-file");
        return v;
    }
    if (o.lexOp == L"script") {
        if (o.script.empty()) Die("lex script needs --script FILE");
        std::wstring all = ReadTextFile(o.script);
        int ln = 0;
        for (std::wstring line : SplitW(all, L'\n')) {
            ln++;
            if (!line.empty() && line.back() == L'\r') line.pop_back();
            if (line.empty() || line[0] == L'#') continue;
            auto c = SplitW(line, L'\t');
            LexOp x = { c[0], c.size() > 1 ? c[1] : L"", c.size() > 2 ? c[2] : L"", o.charset, o.pos, o.sense, o.lexicon, ln };
            if (c.size() > 3 && !c[3].empty()) x.pos = _wtoi(c[3].c_str());
            if (c.size() > 4 && !c[4].empty()) x.charset = c[4];
            if (c.size() > 5 && !c[5].empty()) x.lexicon = _wtoi64(c[5].c_str());
            check(x);
            v.push_back(x);
        }
    } else {
        LexOp x = { o.lexOp, o.word, o.pron, o.charset, o.pos, o.sense, o.lexicon, 0 };
        check(x);
        v.push_back(x);
    }
    return v;
}

// Engine calls guarded against faults (plain functions: no C++ unwinding inside __try).
static DWORD g_lexFault = 0;
static HRESULT LexAddG(ILexPronounceW *lp, ILexPronounce2W *lp2, long long lex, VOICECHARSET cs, LPCWSTR w, LPCWSTR p, int pos) {
    __try {
        if (lex >= 0) return lp2 ? lp2->AddTo((DWORD)lex, cs, w, p, (VOICEPARTOFSPEECH)pos, NULL, 0) : E_NOINTERFACE;
        return lp ? lp->Add(cs, w, p, (VOICEPARTOFSPEECH)pos, NULL, 0) : E_NOINTERFACE;
    } __except (EXCEPTION_EXECUTE_HANDLER) { if (!g_lexFault) g_lexFault = GetExceptionCode(); return E_UNEXPECTED; }
}
static HRESULT LexGetG(ILexPronounceW *lp, ILexPronounce2W *lp2, long long lex, VOICECHARSET cs, LPCWSTR w, WORD sense,
                       LPWSTR buf, DWORD bufBytes, DWORD *need, VOICEPARTOFSPEECH *pos, BYTE *info, DWORD infoBytes, DWORD *needInfo) {
    __try {
        if (lex >= 0) return lp2 ? lp2->GetFrom((DWORD)lex, cs, w, sense, buf, bufBytes, need, pos, info, infoBytes, needInfo) : E_NOINTERFACE;
        return lp ? lp->Get(cs, w, sense, buf, bufBytes, need, pos, info, infoBytes, needInfo) : E_NOINTERFACE;
    } __except (EXCEPTION_EXECUTE_HANDLER) { if (!g_lexFault) g_lexFault = GetExceptionCode(); return E_UNEXPECTED; }
}
static HRESULT LexRemoveG(ILexPronounceW *lp, ILexPronounce2W *lp2, long long lex, LPCWSTR w, WORD sense) {
    __try {
        if (lex >= 0) return lp2 ? lp2->RemoveFrom((DWORD)lex, w, sense) : E_NOINTERFACE;
        return lp ? lp->Remove(w, sense) : E_NOINTERFACE;
    } __except (EXCEPTION_EXECUTE_HANDLER) { if (!g_lexFault) g_lexFault = GetExceptionCode(); return E_UNEXPECTED; }
}
static HRESULT LexQueryG(ILexPronounce2W *lp2, BOOL eng, DWORD *out) {
    __try { return lp2 ? lp2->QueryLexicons(eng, out) : E_NOINTERFACE; }
    __except (EXCEPTION_EXECUTE_HANDLER) { if (!g_lexFault) g_lexFault = GetExceptionCode(); return E_UNEXPECTED; }
}

static std::string HrJson(HRESULT hr) {
    return Fmt(",\"hr\":\"0x%08lx\",\"hr_name\":", (unsigned long)hr) + J(std::string(LexHrName(hr))) + (SUCCEEDED(hr) ? ",\"ok\":true" : ",\"ok\":false");
}

static std::string RunLexOp(ILexPronounceW *lp, ILexPronounce2W *lp2, const LexOp &x) {
    std::string r = "{\"op\":" + J(x.op);
    if (x.op != L"query") r += ",\"word\":" + J(x.word);
    if (x.lexicon >= 0) r += Fmt(",\"lexicon\":%lld", x.lexicon);
    VOICECHARSET cs = CHARSET_IPAPHONETIC;
    CharsetOf(x.charset, &cs);
    if (x.op == L"add") {
        HRESULT hr = LexAddG(lp, lp2, x.lexicon, cs, x.word.c_str(), x.pron.c_str(), x.pos);
        r += ",\"pron\":" + J(x.pron) + ",\"charset\":" + J(x.charset) + Fmt(",\"pos\":%d", x.pos) + HrJson(hr);
    } else if (x.op == L"get") {
        std::vector<WCHAR> buf(8192, 0);
        std::vector<BYTE> info(4096, 0);
        DWORD need = 0, needInfo = 0; VOICEPARTOFSPEECH pos = VPS_UNKNOWN;
        // size in bytes (SAPI 4); the buffer is twice as large in case an engine counts characters
        HRESULT hr = LexGetG(lp, lp2, x.lexicon, cs, x.word.c_str(), (WORD)x.sense, buf.data(), 8192, &need, &pos,
                             info.data(), 2048, &needInfo);
        r += ",\"charset\":" + J(x.charset) + HrJson(hr);
        if (SUCCEEDED(hr)) {
            size_t n = 0; while (n < 8191 && buf[n]) n++;
            std::string cps;
            for (size_t i = 0; i < n; i++) cps += Fmt("%s%u", i ? "," : "", (unsigned)buf[i]);
            DWORD ni = needInfo > 2048 ? 2048 : needInfo;
            r += ",\"pron\":" + J(W2U(buf.data(), (int)n)) + ",\"codepoints\":[" + cps + "]" +
                 Fmt(",\"pos\":%d,\"needed\":%lu,\"engine_info_bytes\":%lu,\"engine_info\":\"", (int)pos, need, needInfo) + Hex(info.data(), ni) + "\"";
        }
    } else if (x.op == L"remove") {
        HRESULT hr = LexRemoveG(lp, lp2, x.lexicon, x.word.c_str(), (WORD)x.sense);
        r += HrJson(hr);
    } else if (x.op == L"query") {
        DWORD a = 0, b = 0;
        HRESULT h1 = LexQueryG(lp2, TRUE, &a), h2 = LexQueryG(lp2, FALSE, &b);
        r += Fmt(",\"engine_lexicons\":%lu,\"engine_hr\":\"0x%08lx\",\"user_lexicons\":%lu,\"user_hr\":\"0x%08lx\"", a, h1, b, h2) + HrJson(h1);
    }
    return r + "}";
}

// Render `text` on an already selected engine instance (lex --out): same protocol as
// CmdRender with the custom sink, so the words just added are in effect.
static std::string LexRender(ITTSCentralW *c, CAudioSink *sink, const Opts &o, const TTSMODEINFOW &mode, int *rc) {
    g_text = o.textFile.empty() ? o.text : ReadTextFile(o.textFile);
    std::wstring outFull = FullPath(o.out);
    CTTSNotify *tn = new CTTSNotify(); CBufNotify *bn = new CBufNotify();
    DWORD key = 0;
    if (FAILED(c->Register(static_cast<ITTSNotifySink2W *>(tn), IID_ITTSNotifySink2W, &key)))
        c->Register(static_cast<ITTSNotifySinkW *>(tn), IID_ITTSNotifySinkW, &key);
    SDATA d; d.pData = (PVOID)g_text.c_str(); d.dwSize = (DWORD)((g_text.size() + 1) * sizeof(WCHAR));
    double tStart = NowMs();
    HRESULT hrText = c->TextData(CHARSET_TEXT, o.noTags ? 0 : TTSDATAFLAG_TAGGED, d, static_cast<ITTSBufNotifySink *>(bn), IID_ITTSBufNotifySink);
    std::string status = SUCCEEDED(hrText) ? "timeout" : "textdata_failed";
    MSG msg; double doneAt = -1;
    while (NowMs() < tStart + o.timeoutS * 1000.0 && SUCCEEDED(hrText)) {
        while (PeekMessage(&msg, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&msg); DispatchMessage(&msg); }
        sink->Pump();
        bool audioDone = (tn->nAudioStart == 0 && tn->nAudioStop == 0) ? true : (tn->nAudioStop >= tn->nAudioStart);
        if (bn->nDone > 0 && audioDone && sink->Idle()) {
            if (doneAt < 0) doneAt = NowMs();
            double last; EnterCriticalSection(&g_evcs); last = g_lastEventMs; LeaveCriticalSection(&g_evcs);
            if (NowMs() - doneAt > o.graceMs && NowMs() - last > o.graceMs) { status = "done"; break; }
        } else doneAt = -1;
        MsgWaitForMultipleObjects(0, NULL, FALSE, 5, QS_ALLINPUT);
    }
    if (!WriteWav(outFull, sink->wfx, sink->pcm.data(), sink->pcm.size())) Die("cannot write %s", W2U(outFull).c_str());
    if (g_dumpSegments) WriteSegmentDump(mode, sink->wfx, sink->pcm.size(), status);
    c->UnRegister(key);
    DWORD rate = sink->wfx.size() >= 16 ? ((WAVEFORMATEX *)sink->wfx.data())->nSamplesPerSec : 0;
    DWORD blk = sink->wfx.size() >= 16 ? ((WAVEFORMATEX *)sink->wfx.data())->nBlockAlign : 2;
    *rc = status == "done" ? 0 : 3;
    size_t nSeg; EnterCriticalSection(&g_dumpcs); nSeg = g_dumpSegs.size(); LeaveCriticalSection(&g_dumpcs);
    std::string seg = g_dumpSegments ? Fmt(",\"segments\":%u,\"instrumented\":%s", (unsigned)nSeg, g_msInstrumented ? "true" : "false") : "";
    return Fmt("{\"status\":\"%s\",\"out\":", status.c_str()) + J(outFull) +
           Fmt(",\"rate\":%lu,\"bytes\":%u,\"seconds\":%.3f,\"TextData_hr\":\"0x%08lx\"", rate, (unsigned)sink->pcm.size(),
               rate && blk ? (double)sink->pcm.size() / blk / rate : 0.0, (unsigned long)hrText) + seg + "}";
}

static std::string FileLogJson() {
    std::string s = "[";
    EnterCriticalSection(&hooks::g_cs);
    if (hooks::g_fileLog)
        for (size_t i = 0; i < hooks::g_fileLog->size(); i++) s += (i ? "," : "") + (*hooks::g_fileLog)[i];
    LeaveCriticalSection(&hooks::g_cs);
    return s + "]";
}

static int CmdLex(const Opts &o) {
    std::vector<LexOp> ops = LexOps(o);
    if (!o.out.empty() && o.text.empty() && o.textFile.empty()) Die("lex --out needs --text or --text-file");
    CAudioSink *sink = new CAudioSink();
    sink->autoStart = o.autoStart; sink->bufSize = o.bufSize;
    TTSMODEINFOW mode; ITTSEnumW *e = NULL;
    ITTSCentralW *c = SelectVoice(o, &mode, static_cast<IAudio *>(sink), &e);
    ILexPronounceW *lp = NULL; ILexPronounce2W *lp2 = NULL;
    HRESULT hrLp = c->QueryInterface(IID_ILexPronounceW, (void **)&lp);
    HRESULT hrLp2 = c->QueryInterface(IID_ILexPronounce2W, (void **)&lp2);
    std::string results;
    for (size_t i = 0; i < ops.size(); i++) {
        results += (i ? ",\n  " : "  ") + RunLexOp(lp, lp2, ops[i]);
        PumpFor(1);
    }
    int renderRc = 0;
    std::string render = "null";
    if (!o.out.empty()) render = LexRender(c, sink, o, mode, &renderRc);
    // Teardown: TruVoice writes its dictionary when the lexicon interface is released,
    // the Microsoft engine when the last engine instance is released.
    GuardedPump(100, 100, 3000);
    GuardedRelease(lp2); GuardedRelease(lp);
    GuardedPump(50, 50, 3000);
    GuardedRelease(c); GuardedRelease(e);
    GuardedPump(50, 100, 3000);
    sink->Release();
    GuardedPump(30, 50, 1000);
    printf("{\"tool\":\"sapi4render\",\"version\":\"%s\",\"command\":\"lex\",\"engine_source\":%s,\n", SAPI4RENDER_VERSION,
           g_engineDll.empty() ? "\"CLSID_TTSEnumerator\"" : J(FullPath(g_engineDll)).c_str());
    printf(" \"mode\":%s,\n", ModeJson(mode).c_str());
    printf(" \"interfaces\":{\"ILexPronounceW\":\"0x%08lx\",\"ILexPronounce2W\":\"0x%08lx\"},\n", (unsigned long)hrLp, (unsigned long)hrLp2);
    printf(" \"results\":[\n%s],\n", results.c_str());
    printf(" \"render\":%s,\n", render.c_str());
    printf(" \"engine_fault\":\"0x%08lx\",\"teardown_fault\":\"0x%08lx\",\"blocked_registry_writes\":%ld,\"blocked_file_writes\":%ld,\"messageboxes\":%ld,\n",
           g_lexFault, g_teardownFault, hooks::g_blockedWrites, hooks::g_blockedFileWrites, hooks::g_msgboxCount);
    printf(" \"file_log\":%s}\n", FileLogJson().c_str());
    fflush(stdout);
    return renderRc;
}

// stat (1.2): how files look to THIS process. sapi4render is a 32-bit program without a UAC
// manifest, so like MS Agent's AgentSvr.exe it runs with file virtualization (token flag
// TokenVirtualizationEnabled) and sees %LOCALAPPDATA%\VirtualStore copies of files in the
// folders Windows virtualizes. voiceforge.lexicon uses this to find out which engine folders
// are virtualized on this PC (C:\Windows\lhsp\tv is; ...\microsoft shared\SpeechEngines\TTS
// was not on Windows 11 26200). Read-only: it only opens the paths for reading.
static int CmdStat(const Opts &o) {
    DWORD virt = 0, n = 0; HANDLE tok = NULL;
    BOOL haveVirt = FALSE;
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &tok)) {
        haveVirt = GetTokenInformation(tok, (TOKEN_INFORMATION_CLASS)24 /*TokenVirtualizationEnabled*/, &virt, sizeof virt, &n);
        CloseHandle(tok);
    }
    printf("{\"tool\":\"sapi4render\",\"version\":\"%s\",\"command\":\"stat\",\"virtualization\":%s,\"paths\":[",
           SAPI4RENDER_VERSION, haveVirt ? (virt ? "true" : "false") : "null");
    for (size_t i = 0; i < o.statPaths.size(); i++) {
        const std::wstring &p = o.statPaths[i];
        WIN32_FILE_ATTRIBUTE_DATA ad;
        BOOL ok = GetFileAttributesExW(p.c_str(), GetFileExInfoStandard, &ad);
        DWORD err = ok ? 0 : GetLastError();
        HANDLE h = CreateFileW(p.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
                               FILE_FLAG_BACKUP_SEMANTICS, NULL);
        DWORD oerr = h == INVALID_HANDLE_VALUE ? GetLastError() : 0;
        if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
        unsigned long long size = ok ? (((unsigned long long)ad.nFileSizeHigh << 32) | ad.nFileSizeLow) : 0;
        printf("%s\n {\"path\":%s,\"exists\":%s,\"dir\":%s,\"size\":%llu,\"error\":%lu,\"open_error\":%lu}", i ? "," : "",
               J(p).c_str(), ok ? "true" : "false", ok && (ad.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ? "true" : "false",
               size, err, oerr);
    }
    printf("]}\n");
    return 0;
}

int wmain(int argc, wchar_t **argv) {
    QueryPerformanceFrequency(&g_qpf); QueryPerformanceCounter(&g_qp0);
    g_mainTid = GetCurrentThreadId();
    InitializeCriticalSection(&g_evcs);
    InitializeCriticalSection(&g_dumpcs);
    Opts o = ParseArgs(argc, argv);
    if (o.cmd == L"vceinfo") return CmdVceInfo(o);
    if (o.cmd == L"stat") { int r = CmdStat(o); fflush(stdout); return r; }
    // Registry write guard for speech.dll and every engine DLL (+ optional API trace),
    // plus the msttssyn.dll instrumentation for --dump-segments / --isolated.
    hooks::g_onModuleLoaded = OnEngineModuleLoaded;
    hooks::Install(hooks::g_apitrace);
    HRESULT hr = CoInitialize(NULL);
    if (FAILED(hr)) Die("CoInitialize failed 0x%08lx", hr);
    CreateMsgWindow();
    int rc = 1;
    if (o.cmd == L"list") rc = CmdList(o);
    else if (o.cmd == L"render") rc = CmdRender(o);
    else if (o.cmd == L"attrs") rc = CmdAttrs(o);
    else if (o.cmd == L"phonemes") rc = CmdPhonemes(o);
    else if (o.cmd == L"lex") rc = CmdLex(o);
    else Usage();
    fflush(stdout);
    // Some 1990s engines crash in DLL_PROCESS_DETACH or CoUninitialize when
    // their worker threads are still alive; exit without unloading them.
    TerminateProcess(GetCurrentProcess(), (UINT)rc);
    return rc;
}
