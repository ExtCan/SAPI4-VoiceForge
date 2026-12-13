// agentspeak.exe - drive the Microsoft Agent 2.0 server (AgentSvr.exe) over COM.
//
// A 32-bit console helper for VoiceForge (voiceforge/agent/msagent.py wraps it). It loads a
// character (.acs), shows it, makes it speak text through a SAPI 4 TTS mode or play a sound file
// (.wav / .lwv "linguistically enhanced wave", see docs/formats/lwv.md), waits for completion,
// optionally captures the character's screen rectangle as PNG frames while it talks (evidence of
// the lip-sync mouth animation), then hides and unloads it.
//
// The Agent server interfaces are declared below in vtable order. They were generated from the
// type library embedded in C:\Windows\msagent\AgentSvr.exe (LoadTypeLibEx; IAgentEx
// {48D12BA0-5B77-11D1-9EC1-00C04FD7081F}, IAgentCharacterEx {98BBE491-2EED-11D1-ACAC-00C04FD97575},
// IAgentNotifySinkEx {08C75162-3C9C-11D1-91FE-00C04FD701A5}); see docs/formats/lwv.md.
//
// Safety: this program never writes the registry. The Agent server it starts may update its own
// per-user settings, which is normal Agent behaviour.
//
// Output: one JSON object per line on stdout (events, captures), the last line is the summary.
// Exit codes: 0 ok, 2 usage, 3 Agent server unavailable, 4 character load failed,
//             5 request failed, 6 timeout.
#define WIN32_LEAN_AND_MEAN
#ifndef _CRT_SECURE_NO_WARNINGS
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <windows.h>
#include <ole2.h>
#include <oleauto.h>
#include <stdio.h>
#include <stdlib.h>
#include <string>
#include <vector>
#include <map>
#include <tlhelp32.h>

#define AGENTSPEAK_VERSION "1.1"

// --------------------------------------------------------------------------------------------
// Agent server interfaces (vtable order from AgentSvr.exe's typelib; index = vtable slot)
// --------------------------------------------------------------------------------------------
struct IAgentCharacterEx;

static const CLSID CLSID_AgentServer = {0xD45FD2FC, 0x5C6E, 0x11D1, {0x9E, 0xC1, 0x00, 0xC0, 0x4F, 0xD7, 0x08, 0x1F}};
static const IID IID_IAgentEx = {0x48D12BA0, 0x5B77, 0x11D1, {0x9E, 0xC1, 0x00, 0xC0, 0x4F, 0xD7, 0x08, 0x1F}};
static const IID IID_IAgentCharacterEx = {0x98BBE491, 0x2EED, 0x11D1, {0xAC, 0xAC, 0x00, 0xC0, 0x4F, 0xD9, 0x75, 0x75}};
static const IID IID_IAgentNotifySink = {0x00D18159, 0x8466, 0x11D0, {0xAC, 0x63, 0x00, 0xC0, 0x4F, 0xD9, 0x75, 0x75}};
static const IID IID_IAgentNotifySinkEx = {0x08C75162, 0x3C9C, 0x11D1, {0x91, 0xFE, 0x00, 0xC0, 0x4F, 0xD7, 0x01, 0xA5}};
static const IID IID_IAgentBalloonEx = {0xD7A6D440, 0x8872, 0x11D1, {0x9E, 0xC6, 0x00, 0xC0, 0x4F, 0xD7, 0x08, 0x1F}};

struct IAgentEx : public IDispatch {
    /* 7*/ virtual HRESULT STDMETHODCALLTYPE Load(VARIANT vLoadKey, long *pdwCharID, long *pdwReqID) = 0;
    /* 8*/ virtual HRESULT STDMETHODCALLTYPE Unload(long dwCharID) = 0;
    /* 9*/ virtual HRESULT STDMETHODCALLTYPE Register(IUnknown *punkNotifySink, long *pdwSinkID) = 0;
    /*10*/ virtual HRESULT STDMETHODCALLTYPE Unregister(long dwSinkID) = 0;
    /*11*/ virtual HRESULT STDMETHODCALLTYPE GetCharacter(long dwCharID, IDispatch **ppunkCharacter) = 0;
    /*12*/ virtual HRESULT STDMETHODCALLTYPE GetSuspended(long *pbSuspended) = 0;
    /*13*/ virtual HRESULT STDMETHODCALLTYPE GetCharacterEx(long dwCharID, IAgentCharacterEx **ppCharacterEx) = 0;
    /*14*/ virtual HRESULT STDMETHODCALLTYPE GetVersion(short *psMajor, short *psMinor) = 0;
    /*15*/ virtual HRESULT STDMETHODCALLTYPE ShowDefaultCharacterProperties(short x, short y, long bUseDefaultPosition) = 0;
};

struct IAgentCharacterEx : public IDispatch {
    /* 7*/ virtual HRESULT STDMETHODCALLTYPE GetVisible(long *pbVisible) = 0;
    /* 8*/ virtual HRESULT STDMETHODCALLTYPE SetPosition(long lLeft, long lTop) = 0;
    /* 9*/ virtual HRESULT STDMETHODCALLTYPE GetPosition(long *plLeft, long *plTop) = 0;
    /*10*/ virtual HRESULT STDMETHODCALLTYPE SetSize(long lWidth, long lHeight) = 0;
    /*11*/ virtual HRESULT STDMETHODCALLTYPE GetSize(long *plWidth, long *plHeight) = 0;
    /*12*/ virtual HRESULT STDMETHODCALLTYPE GetName(BSTR *pbszName) = 0;
    /*13*/ virtual HRESULT STDMETHODCALLTYPE GetDescription(BSTR *pbszDescription) = 0;
    /*14*/ virtual HRESULT STDMETHODCALLTYPE GetTTSSpeed(long *pdwSpeed) = 0;
    /*15*/ virtual HRESULT STDMETHODCALLTYPE GetTTSPitch(short *pwPitch) = 0;
    /*16*/ virtual HRESULT STDMETHODCALLTYPE Activate(short sState) = 0;
    /*17*/ virtual HRESULT STDMETHODCALLTYPE SetIdleOn(long bOn) = 0;
    /*18*/ virtual HRESULT STDMETHODCALLTYPE GetIdleOn(long *pbOn) = 0;
    /*19*/ virtual HRESULT STDMETHODCALLTYPE Prepare(long dwType, BSTR bszName, long bQueue, long *pdwReqID) = 0;
    /*20*/ virtual HRESULT STDMETHODCALLTYPE Play(BSTR bszAnimation, long *pdwReqID) = 0;
    /*21*/ virtual HRESULT STDMETHODCALLTYPE Stop(long dwReqID) = 0;
    /*22*/ virtual HRESULT STDMETHODCALLTYPE StopAll(long lTypes) = 0;
    /*23*/ virtual HRESULT STDMETHODCALLTYPE Wait(long dwReqID, long *pdwReqID) = 0;
    /*24*/ virtual HRESULT STDMETHODCALLTYPE Interrupt(long dwReqID, long *pdwReqID) = 0;
    /*25*/ virtual HRESULT STDMETHODCALLTYPE Show(long bFast, long *pdwReqID) = 0;
    /*26*/ virtual HRESULT STDMETHODCALLTYPE Hide(long bFast, long *pdwReqID) = 0;
    /*27*/ virtual HRESULT STDMETHODCALLTYPE Speak(BSTR bszText, BSTR bszUrl, long *pdwReqID) = 0;
    /*28*/ virtual HRESULT STDMETHODCALLTYPE MoveTo(short x, short y, long lSpeed, long *pdwReqID) = 0;
    /*29*/ virtual HRESULT STDMETHODCALLTYPE GestureAt(short x, short y, long *pdwReqID) = 0;
    /*30*/ virtual HRESULT STDMETHODCALLTYPE GetMoveCause(long *pdwCause) = 0;
    /*31*/ virtual HRESULT STDMETHODCALLTYPE GetVisibilityCause(long *pdwCause) = 0;
    /*32*/ virtual HRESULT STDMETHODCALLTYPE HasOtherClients(long *plNumOtherClients) = 0;
    /*33*/ virtual HRESULT STDMETHODCALLTYPE SetSoundEffectsOn(long bOn) = 0;
    /*34*/ virtual HRESULT STDMETHODCALLTYPE GetSoundEffectsOn(long *pbOn) = 0;
    /*35*/ virtual HRESULT STDMETHODCALLTYPE SetName(BSTR bszName) = 0;
    /*36*/ virtual HRESULT STDMETHODCALLTYPE SetDescription(BSTR bszDescription) = 0;
    /*37*/ virtual HRESULT STDMETHODCALLTYPE GetExtraData(BSTR *pbszExtraData) = 0;
    /*38*/ virtual HRESULT STDMETHODCALLTYPE ShowPopupMenu(short x, short y) = 0;
    /*39*/ virtual HRESULT STDMETHODCALLTYPE SetAutoPopupMenu(long bAutoPopupMenu) = 0;
    /*40*/ virtual HRESULT STDMETHODCALLTYPE GetAutoPopupMenu(long *pbAutoPopupMenu) = 0;
    /*41*/ virtual HRESULT STDMETHODCALLTYPE GetHelpFileName(BSTR *pbszName) = 0;
    /*42*/ virtual HRESULT STDMETHODCALLTYPE SetHelpFileName(BSTR bszName) = 0;
    /*43*/ virtual HRESULT STDMETHODCALLTYPE SetHelpModeOn(long bHelpModeOn) = 0;
    /*44*/ virtual HRESULT STDMETHODCALLTYPE GetHelpModeOn(long *pbHelpModeOn) = 0;
    /*45*/ virtual HRESULT STDMETHODCALLTYPE SetHelpContextID(long ulID) = 0;
    /*46*/ virtual HRESULT STDMETHODCALLTYPE GetHelpContextID(long *pulID) = 0;
    /*47*/ virtual HRESULT STDMETHODCALLTYPE GetActive(short *psState) = 0;
    /*48*/ virtual HRESULT STDMETHODCALLTYPE Listen(long bListen) = 0;
    /*49*/ virtual HRESULT STDMETHODCALLTYPE SetLanguageID(long langid) = 0;
    /*50*/ virtual HRESULT STDMETHODCALLTYPE GetLanguageID(long *plangid) = 0;
    /*51*/ virtual HRESULT STDMETHODCALLTYPE GetTTSModeID(BSTR *pbszModeID) = 0;
    /*52*/ virtual HRESULT STDMETHODCALLTYPE SetTTSModeID(BSTR bszModeID) = 0;
    /*53*/ virtual HRESULT STDMETHODCALLTYPE GetSRModeID(BSTR *pbszModeID) = 0;
    /*54*/ virtual HRESULT STDMETHODCALLTYPE SetSRModeID(BSTR bszModeID) = 0;
    /*55*/ virtual HRESULT STDMETHODCALLTYPE GetGUID(BSTR *pbszID) = 0;
    /*56*/ virtual HRESULT STDMETHODCALLTYPE GetOriginalSize(long *plWidth, long *plHeight) = 0;
    /*57*/ virtual HRESULT STDMETHODCALLTYPE Think(BSTR bszText, long *pdwReqID) = 0;
    /*58*/ virtual HRESULT STDMETHODCALLTYPE GetVersion(short *psMajor, short *psMinor) = 0;
    /*59*/ virtual HRESULT STDMETHODCALLTYPE GetAnimationNames(IUnknown **punkEnum) = 0;
    /*60*/ virtual HRESULT STDMETHODCALLTYPE GetSRStatus(long *plStatus) = 0;
};

struct IAgentBalloonEx : public IDispatch {
    /* 7*/ virtual HRESULT STDMETHODCALLTYPE GetEnabled(long *pbEnabled) = 0;
    /* 8*/ virtual HRESULT STDMETHODCALLTYPE GetNumLines(long *plLines) = 0;
    /* 9*/ virtual HRESULT STDMETHODCALLTYPE GetNumCharsPerLine(long *plCharsPerLine) = 0;
    /*10*/ virtual HRESULT STDMETHODCALLTYPE GetFontName(BSTR *pbszFontName) = 0;
    /*11*/ virtual HRESULT STDMETHODCALLTYPE GetFontSize(long *plFontSize) = 0;
    /*12*/ virtual HRESULT STDMETHODCALLTYPE GetFontBold(long *pbFontBold) = 0;
    /*13*/ virtual HRESULT STDMETHODCALLTYPE GetFontItalic(long *pbFontItalic) = 0;
    /*14*/ virtual HRESULT STDMETHODCALLTYPE GetFontStrikethru(long *pbFontStrikethru) = 0;
    /*15*/ virtual HRESULT STDMETHODCALLTYPE GetFontUnderline(long *pbFontUnderline) = 0;
    /*16*/ virtual HRESULT STDMETHODCALLTYPE GetForeColor(long *plFGColor) = 0;
    /*17*/ virtual HRESULT STDMETHODCALLTYPE GetBackColor(long *plBGColor) = 0;
    /*18*/ virtual HRESULT STDMETHODCALLTYPE GetBorderColor(long *plBorderColor) = 0;
    /*19*/ virtual HRESULT STDMETHODCALLTYPE SetVisible(long bVisible) = 0;
    /*20*/ virtual HRESULT STDMETHODCALLTYPE GetVisible(long *pbVisible) = 0;
    /*21*/ virtual HRESULT STDMETHODCALLTYPE SetFontName(BSTR bszFontName) = 0;
    /*22*/ virtual HRESULT STDMETHODCALLTYPE SetFontSize(long lFontSize) = 0;
    /*23*/ virtual HRESULT STDMETHODCALLTYPE SetFontCharSet(short sFontCharSet) = 0;
    /*24*/ virtual HRESULT STDMETHODCALLTYPE GetFontCharSet(short *psFontCharSet) = 0;
    /*25*/ virtual HRESULT STDMETHODCALLTYPE SetStyle(long lStyle) = 0;
    /*26*/ virtual HRESULT STDMETHODCALLTYPE GetStyle(long *plStyle) = 0;
    /*27*/ virtual HRESULT STDMETHODCALLTYPE SetNumLines(long lLines) = 0;
    /*28*/ virtual HRESULT STDMETHODCALLTYPE SetNumCharsPerLine(long lCharsPerLine) = 0;
};

// --------------------------------------------------------------------------------------------
// small utilities
// --------------------------------------------------------------------------------------------
static std::string W2U(const wchar_t *w, int n = -1) {
    if (!w) return std::string();
    int len = WideCharToMultiByte(CP_UTF8, 0, w, n, NULL, 0, NULL, NULL);
    std::string s(len > 0 ? len : 0, '\0');
    if (len > 0) WideCharToMultiByte(CP_UTF8, 0, w, n, &s[0], len, NULL, NULL);
    if (n == -1 && !s.empty() && s.back() == '\0') s.pop_back();
    return s;
}

static std::wstring U2W(const std::string &s) {
    int len = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), NULL, 0);
    std::wstring w(len, L'\0');
    if (len > 0) MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), &w[0], len);
    return w;
}

// JSON string literal (UTF-8 in, escaped out)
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
            if (c < 0x20) { char b[8]; sprintf(b, "\\u%04x", c); o += b; }
            else o += (char)c;
        }
    }
    return o + "\"";
}
static std::string J(const wchar_t *w) { return J(W2U(w)); }
static std::string Jb(BSTR b) { return J(W2U(b ? b : L"")); }

static LARGE_INTEGER g_freq, g_t0;
static double NowMs() {
    LARGE_INTEGER t; QueryPerformanceCounter(&t);
    return (double)(t.QuadPart - g_t0.QuadPart) * 1000.0 / (double)g_freq.QuadPart;
}

static void Emit(const std::string &line) {
    fputs(line.c_str(), stdout); fputc('\n', stdout); fflush(stdout);
}

static std::string Hex(HRESULT hr) { char b[16]; sprintf(b, "0x%08lX", (unsigned long)hr); return b; }

static void LogErr(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    fputs("agentspeak: ", stderr); vfprintf(stderr, fmt, ap); fputc('\n', stderr);
    va_end(ap);
}

// --------------------------------------------------------------------------------------------
// PNG writer (stored deflate blocks; no zlib needed)
// --------------------------------------------------------------------------------------------
static unsigned long g_crc_table[256];
static void CrcInit() {
    for (unsigned long n = 0; n < 256; n++) {
        unsigned long c = n;
        for (int k = 0; k < 8; k++) c = (c & 1) ? 0xEDB88320UL ^ (c >> 1) : c >> 1;
        g_crc_table[n] = c;
    }
}
static unsigned long Crc(const unsigned char *b, size_t n, unsigned long c = 0xFFFFFFFFUL) {
    for (size_t i = 0; i < n; i++) c = g_crc_table[(c ^ b[i]) & 0xFF] ^ (c >> 8);
    return c;
}
static void Be32(std::vector<unsigned char> &v, unsigned long x) {
    v.push_back((x >> 24) & 0xFF); v.push_back((x >> 16) & 0xFF); v.push_back((x >> 8) & 0xFF); v.push_back(x & 0xFF);
}
static void Chunk(FILE *f, const char *type, const std::vector<unsigned char> &data) {
    std::vector<unsigned char> h; Be32(h, (unsigned long)data.size());
    fwrite(h.data(), 1, 4, f);
    std::vector<unsigned char> td(type, type + 4); td.insert(td.end(), data.begin(), data.end());
    fwrite(td.data(), 1, td.size(), f);
    std::vector<unsigned char> c; Be32(c, Crc(td.data(), td.size()) ^ 0xFFFFFFFFUL);
    fwrite(c.data(), 1, 4, f);
}
// rgb: top-down rows of w*3 bytes (R,G,B)
static bool WritePng(const wchar_t *path, int w, int h, const std::vector<unsigned char> &rgb) {
    FILE *f = _wfopen(path, L"wb");
    if (!f) return false;
    static const unsigned char sig[8] = {137, 80, 78, 71, 13, 10, 26, 10};
    fwrite(sig, 1, 8, f);
    std::vector<unsigned char> ihdr; Be32(ihdr, w); Be32(ihdr, h);
    ihdr.push_back(8); ihdr.push_back(2); ihdr.push_back(0); ihdr.push_back(0); ihdr.push_back(0);
    Chunk(f, "IHDR", ihdr);
    std::vector<unsigned char> raw; raw.reserve((size_t)h * (w * 3 + 1));
    for (int y = 0; y < h; y++) { raw.push_back(0); raw.insert(raw.end(), rgb.begin() + (size_t)y * w * 3, rgb.begin() + (size_t)(y + 1) * w * 3); }
    std::vector<unsigned char> z; z.push_back(0x78); z.push_back(0x01);
    size_t pos = 0;
    unsigned long a = 1, b = 0;
    for (unsigned char c : raw) { a = (a + c) % 65521; b = (b + a) % 65521; }
    do {
        size_t n = raw.size() - pos; if (n > 65535) n = 65535;
        bool last = pos + n >= raw.size();
        z.push_back(last ? 1 : 0);
        z.push_back(n & 0xFF); z.push_back((n >> 8) & 0xFF);
        z.push_back(~n & 0xFF); z.push_back((~n >> 8) & 0xFF);
        z.insert(z.end(), raw.begin() + pos, raw.begin() + pos + n);
        pos += n;
    } while (pos < raw.size());
    Be32(z, (b << 16) | a);
    Chunk(f, "IDAT", z);
    Chunk(f, "IEND", std::vector<unsigned char>());
    fclose(f);
    return true;
}

// The character's own window: a visible top-level window of an AgentSvr.exe process whose screen
// rectangle equals the character rectangle. Capturing it with PrintWindow gives the character
// without whatever lies behind it on the desktop.
struct FindCtx { RECT want; HWND found; std::vector<DWORD> pids; };
static BOOL CALLBACK FindCharWnd(HWND h, LPARAM lp) {
    FindCtx *c = (FindCtx *)lp;
    if (!IsWindowVisible(h)) return TRUE;
    DWORD pid = 0; GetWindowThreadProcessId(h, &pid);
    bool agent = false;
    for (DWORD p : c->pids) if (p == pid) agent = true;
    if (!agent) return TRUE;
    RECT r; GetWindowRect(h, &r);
    if (r.left == c->want.left && r.top == c->want.top && r.right == c->want.right && r.bottom == c->want.bottom) { c->found = h; return FALSE; }
    return TRUE;
}
static HWND FindCharacterWindow(long x, long y, long w, long h) {
    FindCtx c; c.want = {x, y, x + w, y + h}; c.found = NULL;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap != INVALID_HANDLE_VALUE) {
        PROCESSENTRY32W pe; pe.dwSize = sizeof pe;
        for (BOOL ok = Process32FirstW(snap, &pe); ok; ok = Process32NextW(snap, &pe))
            if (_wcsicmp(pe.szExeFile, L"AgentSvr.exe") == 0) c.pids.push_back(pe.th32ProcessID);
        CloseHandle(snap);
    }
    if (!c.pids.empty()) EnumWindows(FindCharWnd, (LPARAM)&c);
    return c.found;
}

// Render a window with PrintWindow (PW_RENDERFULLCONTENT) as top-down RGB.
static bool GrabWindow(HWND hwnd, int w, int h, std::vector<unsigned char> &rgb) {
    if (!hwnd || w <= 0 || h <= 0) return false;
    HDC scr = GetDC(NULL);
    HDC mem = CreateCompatibleDC(scr);
    BITMAPINFO bi = {};
    bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bi.bmiHeader.biWidth = w; bi.bmiHeader.biHeight = -h;
    bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
    void *bits = NULL;
    HBITMAP bmp = CreateDIBSection(scr, &bi, DIB_RGB_COLORS, &bits, NULL, 0);
    bool ok = false;
    if (bmp && bits) {
        HGDIOBJ old = SelectObject(mem, bmp);
        ok = PrintWindow(hwnd, mem, 2 /* PW_RENDERFULLCONTENT */) != 0;
        GdiFlush();
        rgb.resize((size_t)w * h * 3);
        const unsigned char *p = (const unsigned char *)bits;
        unsigned long long sum = 0;
        for (size_t i = 0, n = (size_t)w * h; i < n; i++) {
            rgb[i * 3] = p[i * 4 + 2]; rgb[i * 3 + 1] = p[i * 4 + 1]; rgb[i * 3 + 2] = p[i * 4];
            sum += p[i * 4] + p[i * 4 + 1] + p[i * 4 + 2];
        }
        if (sum == 0) ok = false;   // nothing rendered
        SelectObject(mem, old);
        DeleteObject(bmp);
    }
    DeleteDC(mem);
    ReleaseDC(NULL, scr);
    return ok;
}

// Grab a screen rectangle (CAPTUREBLT so layered windows are included) as top-down RGB.
static bool GrabScreen(int x, int y, int w, int h, std::vector<unsigned char> &rgb) {
    if (w <= 0 || h <= 0) return false;
    HDC scr = GetDC(NULL);
    HDC mem = CreateCompatibleDC(scr);
    BITMAPINFO bi = {};
    bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bi.bmiHeader.biWidth = w; bi.bmiHeader.biHeight = -h;
    bi.bmiHeader.biPlanes = 1; bi.bmiHeader.biBitCount = 32; bi.bmiHeader.biCompression = BI_RGB;
    void *bits = NULL;
    HBITMAP bmp = CreateDIBSection(scr, &bi, DIB_RGB_COLORS, &bits, NULL, 0);
    bool ok = false;
    if (bmp && bits) {
        HGDIOBJ old = SelectObject(mem, bmp);
        ok = BitBlt(mem, 0, 0, w, h, scr, x, y, SRCCOPY | CAPTUREBLT) != 0;
        GdiFlush();
        rgb.resize((size_t)w * h * 3);
        const unsigned char *p = (const unsigned char *)bits;
        for (size_t i = 0, n = (size_t)w * h; i < n; i++) {
            rgb[i * 3] = p[i * 4 + 2]; rgb[i * 3 + 1] = p[i * 4 + 1]; rgb[i * 3 + 2] = p[i * 4];
        }
        SelectObject(mem, old);
        DeleteObject(bmp);
    }
    DeleteDC(mem);
    ReleaseDC(NULL, scr);
    return ok;
}

// --------------------------------------------------------------------------------------------
// notification sink
// --------------------------------------------------------------------------------------------
struct Sink : public IDispatch {
    LONG ref = 1;
    std::map<long, long> completed;   // request id -> hrStatus
    std::vector<long> bookmarks;
    bool verbose = true;
    long posX = 0, posY = 0, sizeW = 0, sizeH = 0;   // last Move/Size notification
    bool moved = false, sized = false;

    // IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_IDispatch || riid == IID_IAgentNotifySink || riid == IID_IAgentNotifySinkEx) {
            *ppv = this; AddRef(); return S_OK;
        }
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&ref); }
    STDMETHODIMP_(ULONG) Release() override { LONG r = InterlockedDecrement(&ref); return r; }   // static lifetime
    // IDispatch (not used by the server; it calls the vtable)
    STDMETHODIMP GetTypeInfoCount(UINT *p) override { if (p) *p = 0; return S_OK; }
    STDMETHODIMP GetTypeInfo(UINT, LCID, ITypeInfo **) override { return E_NOTIMPL; }
    STDMETHODIMP GetIDsOfNames(REFIID, LPOLESTR *, UINT, LCID, DISPID *) override { return E_NOTIMPL; }
    STDMETHODIMP Invoke(DISPID, REFIID, LCID, WORD, DISPPARAMS *, VARIANT *, EXCEPINFO *, UINT *) override { return E_NOTIMPL; }
    // IAgentNotifySink (slots 7..22)
    virtual HRESULT STDMETHODCALLTYPE Command(long, IUnknown *) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE ActivateInputState(long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE Restart() { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE Shutdown() { Ev("Shutdown", ""); return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE VisibleState(long id, long vis, long cause) {
        char b[96]; sprintf(b, ",\"char\":%ld,\"visible\":%ld,\"cause\":%ld", id, vis, cause); Ev("VisibleState", b); return S_OK;
    }
    virtual HRESULT STDMETHODCALLTYPE Click(long, short, long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE DblClick(long, short, long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE DragStart(long, short, long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE DragComplete(long, short, long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE RequestStart(long req) {
        char b[48]; sprintf(b, ",\"req\":%ld", req); Ev("RequestStart", b); return S_OK;
    }
    virtual HRESULT STDMETHODCALLTYPE RequestComplete(long req, long hr) {
        completed[req] = hr;
        char b[64]; sprintf(b, ",\"req\":%ld,\"hr\":\"%s\"", req, Hex(hr).c_str()); Ev("RequestComplete", b); return S_OK;
    }
    virtual HRESULT STDMETHODCALLTYPE BookMark(long id) {
        bookmarks.push_back(id);
        char b[48]; sprintf(b, ",\"mark\":%ld", id); Ev("BookMark", b); return S_OK;
    }
    virtual HRESULT STDMETHODCALLTYPE Idle(long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE Move(long, long x, long y, long) { posX = x; posY = y; moved = true; return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE Size(long, long w, long h) { sizeW = w; sizeH = h; sized = true; return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE BalloonVisibleState(long id, long vis) {
        char b[64]; sprintf(b, ",\"char\":%ld,\"visible\":%ld", id, vis); Ev("BalloonVisibleState", b); return S_OK;
    }
    // IAgentNotifySinkEx (slots 23..27)
    virtual HRESULT STDMETHODCALLTYPE HelpComplete(long, long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE ListeningState(long, long, long) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE DefaultCharacterChange(BSTR) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE AgentPropertyChange() { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE ActiveClientChange(long, long) { return S_OK; }

    void Ev(const char *name, const char *extra) {
        if (!verbose) return;
        char b[64]; sprintf(b, "%.1f", NowMs());
        Emit(std::string("{\"event\":\"") + name + "\",\"t_ms\":" + b + extra + "}");
    }
};

// --------------------------------------------------------------------------------------------
// options
// --------------------------------------------------------------------------------------------
struct Options {
    std::wstring cmd;
    std::wstring character;      // name (chars folder) or path to .acs
    std::wstring text;
    bool haveText = false;
    std::wstring audio;          // .wav / .lwv path or URL
    std::wstring ttsMode;        // {GUID}
    long language = -1;
    long pitch = -1, speed = -1;
    long x = -1, y = -1;
    bool fastShow = false, keep = false, noSoundFx = false, balloonOff = false;
    std::wstring anim;
    long preMs = 300, holdMs = 300;
    std::wstring captureDir;
    long captureMs = 50, captureMax = 400;
    long padL = 0, padT = 0, padR = 0, padB = 0;   // grow the capture rectangle around the character
    double timeoutS = 60.0;
    std::wstring clsid;          // alternative server CLSID (e.g. Double Agent)
    bool captureScreen = false;  // capture the screen rectangle instead of the character window
    std::wstring stopEvent;      // named event: once set, stop the character (StopAll) and finish
};

static void Usage() {
    fputs(
        "agentspeak " AGENTSPEAK_VERSION " - drive the MS Agent 2.0 server over COM\n"
        "usage:\n"
        "  agentspeak version                         server version\n"
        "  agentspeak info  --char NAME|PATH         character details (JSON)\n"
        "  agentspeak speak --char NAME|PATH [--text T | --text-file F] [--audio FILE.wav|.lwv]\n"
        "                   [--tts-mode {GUID}] [--language LANGID] [--pitch HZ] [--speed WPM]\n"
        "                   [--x X --y Y] [--fast-show] [--anim NAME] [--keep] [--no-sound-fx]\n"
        "                   [--balloon-off] [--pre-ms N] [--hold-ms N] [--capture DIR]\n"
        "                   [--capture-ms N] [--capture-max N] [--capture-pad L,T,R,B]\n"
        "                   [--capture-screen] [--timeout S] [--clsid {GUID}] [--stop-event NAME]\n"
        "NAME is a file in C:\\Windows\\msagent\\chars (\".acs\" optional). Output: JSON lines.\n"
        "--stop-event: a named event the caller sets to stop the performance (exit code 7).\n", stderr);
}

static bool ParseArgs(int argc, wchar_t **argv, Options &o) {
    if (argc < 2) return false;
    o.cmd = argv[1];
    for (int i = 2; i < argc; i++) {
        std::wstring a = argv[i];
        auto next = [&](std::wstring &dst) -> bool { if (i + 1 >= argc) return false; dst = argv[++i]; return true; };
        auto nextl = [&](long &dst) -> bool { if (i + 1 >= argc) return false; dst = wcstol(argv[++i], NULL, 0); return true; };
        std::wstring tmp;
        if (a == L"--char") { if (!next(o.character)) return false; }
        else if (a == L"--text") { if (!next(o.text)) return false; o.haveText = true; }
        else if (a == L"--text-file") {
            if (!next(tmp)) return false;
            FILE *f = _wfopen(tmp.c_str(), L"rb");
            if (!f) { LogErr("cannot read %ls", tmp.c_str()); return false; }
            std::string s; char buf[4096]; size_t n;
            while ((n = fread(buf, 1, sizeof buf, f)) > 0) s.append(buf, n);
            fclose(f);
            if (s.size() >= 3 && (unsigned char)s[0] == 0xEF && (unsigned char)s[1] == 0xBB && (unsigned char)s[2] == 0xBF) s = s.substr(3);
            o.text = U2W(s); o.haveText = true;
        }
        else if (a == L"--audio") { if (!next(o.audio)) return false; }
        else if (a == L"--tts-mode") { if (!next(o.ttsMode)) return false; }
        else if (a == L"--language") { if (!nextl(o.language)) return false; }
        else if (a == L"--pitch") { if (!nextl(o.pitch)) return false; }
        else if (a == L"--speed") { if (!nextl(o.speed)) return false; }
        else if (a == L"--x") { if (!nextl(o.x)) return false; }
        else if (a == L"--y") { if (!nextl(o.y)) return false; }
        else if (a == L"--fast-show") o.fastShow = true;
        else if (a == L"--keep") o.keep = true;
        else if (a == L"--stop-event") { if (!next(o.stopEvent)) return false; }
        else if (a == L"--no-sound-fx") o.noSoundFx = true;
        else if (a == L"--balloon-off") o.balloonOff = true;
        else if (a == L"--anim") { if (!next(o.anim)) return false; }
        else if (a == L"--pre-ms") { if (!nextl(o.preMs)) return false; }
        else if (a == L"--hold-ms") { if (!nextl(o.holdMs)) return false; }
        else if (a == L"--capture") { if (!next(o.captureDir)) return false; }
        else if (a == L"--capture-ms") { if (!nextl(o.captureMs)) return false; }
        else if (a == L"--capture-max") { if (!nextl(o.captureMax)) return false; }
        else if (a == L"--capture-pad") {
            if (!next(tmp)) return false;
            if (swscanf(tmp.c_str(), L"%ld,%ld,%ld,%ld", &o.padL, &o.padT, &o.padR, &o.padB) != 4) { LogErr("--capture-pad needs L,T,R,B"); return false; }
        }
        else if (a == L"--timeout") { if (!next(tmp)) return false; o.timeoutS = _wtof(tmp.c_str()); }
        else if (a == L"--clsid") { if (!next(o.clsid)) return false; }
        else if (a == L"--capture-screen") o.captureScreen = true;
        else { LogErr("unknown option %ls", a.c_str()); return false; }
    }
    if (o.captureMs < 10) o.captureMs = 10;
    if (o.timeoutS <= 0) o.timeoutS = 60.0;
    return true;
}

static std::wstring CharPath(const std::wstring &c) {
    if (c.find(L'\\') != std::wstring::npos || c.find(L'/') != std::wstring::npos || c.find(L':') != std::wstring::npos) {
        wchar_t full[MAX_PATH * 2]; DWORD n = GetFullPathNameW(c.c_str(), MAX_PATH * 2, full, NULL);
        return n ? std::wstring(full) : c;
    }
    wchar_t win[MAX_PATH]; GetWindowsDirectoryW(win, MAX_PATH);
    std::wstring p = std::wstring(win) + L"\\msagent\\chars\\" + c;
    size_t dot = c.rfind(L'.');
    if (dot == std::wstring::npos || _wcsicmp(c.substr(dot).c_str(), L".acs") != 0) p += L".acs";
    return p;
}

// --------------------------------------------------------------------------------------------
// session
// --------------------------------------------------------------------------------------------
struct Session {
    Options &o;
    IAgentEx *agent = NULL;
    IAgentCharacterEx *ch = NULL;
    Sink sink;
    long sinkId = 0, charId = 0;
    struct Frame { double t; const char *phase; long x, y, w, h; std::vector<unsigned char> rgb; };
    std::vector<Frame> frames;        // kept in memory while the character talks, written afterwards
    int captures = 0;
    double nextCapture = 0;
    long rx = 0, ry = 0, rw = 0, rh = 0; // cached character rectangle (screen)
    bool haveRect = false;
    HWND charWnd = NULL;
    int captureFailures = 0;     // frames that could not be grabbed
    std::string captureSource;

    HANDLE stop = NULL;          // --stop-event, opened by CmdSpeak
    bool stopped = false;

    explicit Session(Options &opt) : o(opt) {}
    ~Session() { if (stop) CloseHandle(stop); }

    // True once the caller has set the stop event (checked without waiting).
    bool StopNow() {
        if (!stopped && stop && WaitForSingleObject(stop, 0) == WAIT_OBJECT_0) stopped = true;
        return stopped;
    }

    void WaitInput(DWORD ms) {
        if (stop && !stopped) MsgWaitForMultipleObjects(1, &stop, FALSE, ms, QS_ALLINPUT);
        else MsgWaitForMultipleObjects(0, NULL, FALSE, ms, QS_ALLINPUT);
    }

    // Pump messages until request `req` completes (or the deadline passes). While pumping, take
    // a capture every captureMs when capturing is on. Returns the request's hrStatus,
    // HRESULT_FROM_WIN32(ERROR_TIMEOUT), or E_ABORT when the stop event is set (`stoppable`).
    HRESULT WaitReq(long req, double timeoutMs, bool capture, bool stoppable = true) {
        double end = NowMs() + timeoutMs;
        for (;;) {
            auto it = sink.completed.find(req);
            if (it != sink.completed.end()) return it->second;
            if (stoppable && StopNow()) return E_ABORT;
            double now = NowMs();
            if (now >= end) return HRESULT_FROM_WIN32(ERROR_TIMEOUT);
            if (capture && !o.captureDir.empty() && now >= nextCapture) { Capture("speak"); nextCapture = now + o.captureMs; }
            MSG m;
            while (PeekMessageW(&m, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); }
            WaitInput(5);
        }
    }

    void Pump(double ms, bool capture, const char *phase) {
        double end = NowMs() + ms;
        while (NowMs() < end && !StopNow()) {
            double now = NowMs();
            if (capture && !o.captureDir.empty() && now >= nextCapture) { Capture(phase); nextCapture = now + o.captureMs; }
            MSG m;
            while (PeekMessageW(&m, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); }
            WaitInput(5);
        }
    }

    // Cache the character rectangle once (and follow Move/Size notifications) so captures never
    // wait on a cross-process call while the server is busy streaming audio.
    void RefreshRect() {
        if (!ch) return;
        long x = 0, y = 0, w = 0, h = 0;
        if (SUCCEEDED(ch->GetPosition(&x, &y)) && SUCCEEDED(ch->GetSize(&w, &h))) { rx = x; ry = y; rw = w; rh = h; haveRect = true; }
        sink.moved = sink.sized = false;
    }

    void Capture(const char *phase) {
        if (!ch || (int)frames.size() >= o.captureMax) return;
        if (!haveRect) RefreshRect();
        if (sink.moved) { rx = sink.posX; ry = sink.posY; sink.moved = false; }
        if (sink.sized) { rw = sink.sizeW; rh = sink.sizeH; sink.sized = false; }
        Frame f;
        f.t = NowMs(); f.phase = phase;
        f.x = rx - o.padL; f.y = ry - o.padT; f.w = rw + o.padL + o.padR; f.h = rh + o.padT + o.padB;
        bool pad = o.padL || o.padT || o.padR || o.padB;
        if (!o.captureScreen && !pad) {
            // character window only; never fall back to the screen (it would show the desktop)
            if (!charWnd || !IsWindow(charWnd)) charWnd = FindCharacterWindow(rx, ry, rw, rh);
            if (!GrabWindow(charWnd, f.w, f.h, f.rgb)) { charWnd = NULL; captureFailures++; return; }
            captureSource = "window";
        } else {
            if (!GrabScreen(f.x, f.y, f.w, f.h, f.rgb)) { captureFailures++; return; }
            captureSource = "screen";
        }
        frames.push_back(std::move(f));
    }

    // Write the captured frames as PNG files and emit one "capture" event per frame (with the mean
    // absolute RGB difference to the previous frame, a quick motion measure).
    void FlushCaptures() {
        const std::vector<unsigned char> *prev = NULL;
        for (size_t i = 0; i < frames.size(); i++) {
            Frame &f = frames[i];
            double diff = 0;
            if (prev && prev->size() == f.rgb.size() && !f.rgb.empty()) {
                unsigned long long sum = 0;
                for (size_t k = 0; k < f.rgb.size(); k++) sum += (unsigned)abs((int)f.rgb[k] - (int)(*prev)[k]);
                diff = (double)sum / (double)f.rgb.size();
            }
            prev = &f.rgb;
            wchar_t name[64]; swprintf(name, 64, L"frame_%04d.png", (int)i);
            std::wstring path = o.captureDir + L"\\" + name;
            if (!WritePng(path.c_str(), f.w, f.h, f.rgb)) { LogErr("cannot write %ls", path.c_str()); continue; }
            char b[256];
            sprintf(b, "{\"event\":\"capture\",\"t_ms\":%.1f,\"phase\":\"%s\",\"index\":%d,\"x\":%ld,\"y\":%ld,\"w\":%ld,\"h\":%ld,\"diff\":%.3f,\"file\":",
                    f.t, f.phase, (int)i, f.x, f.y, f.w, f.h, diff);
            Emit(std::string(b) + J(path.c_str()) + "}");
            captures++;
        }
        frames.clear();
    }

    int Connect() {
        HRESULT hr;
        CLSID clsid = CLSID_AgentServer;
        if (!o.clsid.empty() && FAILED(CLSIDFromString(o.clsid.c_str(), &clsid))) { LogErr("bad --clsid"); return 2; }
        hr = CoCreateInstance(clsid, NULL, CLSCTX_SERVER, IID_IAgentEx, (void **)&agent);
        if (FAILED(hr)) {
            LogErr("cannot start the Agent server (CoCreateInstance %s)", Hex(hr).c_str());
            Emit("{\"ok\":false,\"error\":\"agent server unavailable\",\"hr\":\"" + Hex(hr) + "\"}");
            return 3;
        }
        hr = agent->Register((IUnknown *)(IDispatch *)&sink, &sinkId);
        if (FAILED(hr)) LogErr("Register(sink) failed %s (no completion events)", Hex(hr).c_str());
        return 0;
    }

    int LoadChar() {
        std::wstring path = CharPath(o.character);
        if (GetFileAttributesW(path.c_str()) == INVALID_FILE_ATTRIBUTES) {
            LogErr("character file not found: %ls", path.c_str());
            Emit("{\"ok\":false,\"error\":\"character not found\",\"path\":" + J(path.c_str()) + "}");
            return 4;
        }
        VARIANT v; VariantInit(&v); v.vt = VT_BSTR; v.bstrVal = SysAllocString(path.c_str());
        long req = 0;
        HRESULT hr = agent->Load(v, &charId, &req);
        VariantClear(&v);
        if (FAILED(hr)) {
            LogErr("Load(%ls) failed %s", path.c_str(), Hex(hr).c_str());
            Emit("{\"ok\":false,\"error\":\"load failed\",\"hr\":\"" + Hex(hr) + "\",\"path\":" + J(path.c_str()) + "}");
            return 4;
        }
        if (req) {
            HRESULT st = WaitReq(req, o.timeoutS * 1000.0, false);
            if (FAILED(st)) {
                Emit("{\"ok\":false,\"error\":\"load failed\",\"hr\":\"" + Hex(st) + "\",\"path\":" + J(path.c_str()) + "}");
                return 4;
            }
        }
        hr = agent->GetCharacterEx(charId, &ch);
        if (FAILED(hr) || !ch) { LogErr("GetCharacterEx failed %s", Hex(hr).c_str()); return 4; }
        char b[64]; sprintf(b, ",\"char\":%ld,\"req\":%ld,\"path\":", charId, req);
        Emit(std::string("{\"event\":\"loaded\",\"t_ms\":") + std::to_string(NowMs()) + b + J(path.c_str()) + "}");
        return 0;
    }

    std::string InfoJson() {
        BSTR name = NULL, desc = NULL, mode = NULL, guid = NULL;
        long spd = 0, w = 0, h = 0, ow = 0, oh = 0, lang = 0, x = 0, y = 0, sfx = 0;
        short pit = 0, vmaj = 0, vmin = 0;
        ch->GetName(&name); ch->GetDescription(&desc); ch->GetTTSModeID(&mode); ch->GetGUID(&guid);
        ch->GetTTSSpeed(&spd); ch->GetTTSPitch(&pit); ch->GetSize(&w, &h); ch->GetOriginalSize(&ow, &oh);
        ch->GetLanguageID(&lang); ch->GetPosition(&x, &y); ch->GetVersion(&vmaj, &vmin); ch->GetSoundEffectsOn(&sfx);
        std::string anims = "[";
        IUnknown *pu = NULL;
        if (SUCCEEDED(ch->GetAnimationNames(&pu)) && pu) {
            IEnumVARIANT *en = NULL;
            if (SUCCEEDED(pu->QueryInterface(IID_IEnumVARIANT, (void **)&en)) && en) {
                VARIANT vv; ULONG got = 0; bool first = true;
                VariantInit(&vv);
                while (en->Next(1, &vv, &got) == S_OK && got == 1) {
                    if (vv.vt == VT_BSTR) { if (!first) anims += ","; anims += Jb(vv.bstrVal); first = false; }
                    VariantClear(&vv);
                }
                en->Release();
            }
            pu->Release();
        }
        anims += "]";
        char b[512];
        sprintf(b, ",\"tts_speed\":%ld,\"tts_pitch\":%d,\"width\":%ld,\"height\":%ld,\"original_width\":%ld,\"original_height\":%ld,"
                   "\"language\":%ld,\"x\":%ld,\"y\":%ld,\"char_version\":\"%d.%d\",\"sound_effects\":%ld",
                spd, pit, w, h, ow, oh, lang, x, y, vmaj, vmin, sfx);
        std::string s = "{\"name\":" + Jb(name) + ",\"description\":" + Jb(desc) + ",\"tts_mode\":" + Jb(mode) +
                        ",\"guid\":" + Jb(guid) + b + ",\"animations\":" + anims + "}";
        SysFreeString(name); SysFreeString(desc); SysFreeString(mode); SysFreeString(guid);
        return s;
    }

    void Cleanup() {
        if (ch) {
            if (!o.keep) {
                long req = 0;
                if (SUCCEEDED(ch->Hide(0, &req)) && req) WaitReq(req, 10000, false, false);
            }
            ch->Release(); ch = NULL;
        }
        if (agent) {
            if (charId && !o.keep) agent->Unload(charId);
            if (sinkId) agent->Unregister(sinkId);
            agent->Release(); agent = NULL;
        }
    }
};

static int CmdVersion(Options &o) {
    Session s(o);
    int rc = s.Connect();
    if (rc) return rc;
    short ma = 0, mi = 0;
    s.agent->GetVersion(&ma, &mi);
    char b[128]; sprintf(b, "{\"ok\":true,\"tool\":\"agentspeak\",\"version\":\"%s\",\"agent_version\":\"%d.%d\"}", AGENTSPEAK_VERSION, ma, mi);
    Emit(b);
    s.Cleanup();
    return 0;
}

static int CmdInfo(Options &o) {
    if (o.character.empty()) { Usage(); return 2; }
    Session s(o);
    s.sink.verbose = false;
    int rc = s.Connect();
    if (rc) return rc;
    rc = s.LoadChar();
    if (rc) { s.Cleanup(); return rc; }
    o.keep = true;   // never shown, nothing to hide
    Emit("{\"ok\":true,\"info\":" + s.InfoJson() + "}");
    s.agent->Unload(s.charId); s.charId = 0;
    s.Cleanup();
    return 0;
}

static int CmdSpeak(Options &o) {
    if (o.character.empty() || (!o.haveText && o.audio.empty())) { Usage(); return 2; }
    Session s(o);
    int rc = s.Connect();
    if (rc) return rc;
    rc = s.LoadChar();
    if (rc) { s.Cleanup(); return rc; }
    HRESULT hr;
    int result = 0;
    std::string err;
    if (!o.captureDir.empty()) CreateDirectoryW(o.captureDir.c_str(), NULL);
    if (!o.stopEvent.empty()) {
        s.stop = OpenEventW(SYNCHRONIZE, FALSE, o.stopEvent.c_str());
        if (!s.stop) LogErr("cannot open the stop event (error %lu); Cancel will not stop the character", GetLastError());
    }
    if (o.language >= 0) { hr = s.ch->SetLanguageID(o.language); if (FAILED(hr)) LogErr("SetLanguageID failed %s", Hex(hr).c_str()); }
    if (!o.ttsMode.empty()) {
        BSTR b = SysAllocString(o.ttsMode.c_str());
        hr = s.ch->SetTTSModeID(b);
        SysFreeString(b);
        if (FAILED(hr)) {
            LogErr("SetTTSModeID(%ls) failed %s", o.ttsMode.c_str(), Hex(hr).c_str());
            Emit("{\"event\":\"error\",\"what\":\"SetTTSModeID\",\"hr\":\"" + Hex(hr) + "\"}");
            s.Cleanup();
            Emit("{\"ok\":false,\"error\":\"SetTTSModeID failed\",\"hr\":\"" + Hex(hr) + "\"}");
            return 5;
        }
    }
    if (o.noSoundFx) s.ch->SetSoundEffectsOn(0);
    if (o.balloonOff) {
        IAgentBalloonEx *bal = NULL;
        if (SUCCEEDED(s.ch->QueryInterface(IID_IAgentBalloonEx, (void **)&bal)) && bal) {
            long st = 0; bal->GetStyle(&st); bal->SetStyle(st & ~1L); bal->Release();
        }
    }
    if (o.x >= 0 && o.y >= 0) s.ch->SetPosition(o.x, o.y);
    std::string info = s.InfoJson();
    Emit("{\"event\":\"character\",\"info\":" + info + "}");
    long req = 0;
    double tShow = NowMs();
    hr = s.ch->Show(o.fastShow ? 1 : 0, &req);
    if (SUCCEEDED(hr) && req) s.WaitReq(req, 15000, false);
    double showMs = NowMs() - tShow;
    s.RefreshRect();
    if (!o.anim.empty() && !s.StopNow()) {
        BSTR a = SysAllocString(o.anim.c_str());
        if (SUCCEEDED(s.ch->Play(a, &req)) && req) s.WaitReq(req, 15000, false);
        SysFreeString(a);
    }
    s.nextCapture = 0;
    s.Pump((double)o.preMs, true, "pre");
    // text with optional \Pit=\ \Spd=\ tags (Agent passes them to the TTS engine)
    std::wstring text = o.text;
    if (o.speed > 0) text = L"\\Spd=" + std::to_wstring(o.speed) + L"\\" + text;
    if (o.pitch > 0) text = L"\\Pit=" + std::to_wstring(o.pitch) + L"\\" + text;
    BSTR bt = SysAllocString(text.c_str());
    std::wstring url = o.audio;
    if (!url.empty() && url.find(L"://") == std::wstring::npos) {
        wchar_t full[MAX_PATH * 2]; DWORD n = GetFullPathNameW(url.c_str(), MAX_PATH * 2, full, NULL);
        if (n) url = full;
    }
    BSTR bu = SysAllocString(url.c_str());
    double t0 = NowMs();
    long speakReq = 0;
    hr = s.StopNow() ? E_ABORT : s.ch->Speak(bt, bu, &speakReq);
    SysFreeString(bt); SysFreeString(bu);
    HRESULT st = hr;
    double speakMs = 0;
    if (s.stopped) {
        err = "stopped"; result = 7; s.ch->StopAll(0xFFFFFFFF);
    } else if (FAILED(hr)) {
        LogErr("Speak failed %s", Hex(hr).c_str());
        err = "Speak failed"; result = 5;
    } else {
        Emit("{\"event\":\"speak\",\"t_ms\":" + std::to_string(t0) + ",\"req\":" + std::to_string(speakReq) +
             ",\"text\":" + J(W2U(text.c_str())) + ",\"audio\":" + J(W2U(url.c_str())) + "}");
        st = s.WaitReq(speakReq, o.timeoutS * 1000.0, true);
        speakMs = NowMs() - t0;
        if (st == HRESULT_FROM_WIN32(ERROR_TIMEOUT)) { err = "timeout"; result = 6; s.ch->StopAll(0xFFFFFFFF); }
        else if (st == E_ABORT && s.stopped) { err = "stopped"; result = 7; s.ch->StopAll(0xFFFFFFFF); }
        else if (FAILED(st)) { err = "speak request failed"; result = 5; }
    }
    s.Pump((double)o.holdMs, true, "post");
    s.FlushCaptures();
    int caps = s.captures;
    s.Cleanup();
    char b[512];
    sprintf(b, "{\"ok\":%s,\"tool\":\"agentspeak\",\"speak_req\":%ld,\"hr\":\"%s\",\"show_ms\":%.1f,\"speak_ms\":%.1f,\"captures\":%d,\"bookmarks\":%u",
            result == 0 ? "true" : "false", speakReq, Hex(st).c_str(), showMs, speakMs, caps, (unsigned)s.sink.bookmarks.size());
    std::string line = b;
    if (!err.empty()) line += ",\"error\":" + J(err);
    if (!s.captureSource.empty()) line += ",\"capture_source\":" + J(s.captureSource);
    if (!o.captureDir.empty()) line += ",\"capture_failures\":" + std::to_string(s.captureFailures);
    line += ",\"character\":" + info + "}";
    Emit(line);
    return result;
}

int wmain(int argc, wchar_t **argv) {
    QueryPerformanceFrequency(&g_freq); QueryPerformanceCounter(&g_t0);
    CrcInit();
    Options o;
    if (!ParseArgs(argc, argv, o)) { Usage(); return 2; }
    HRESULT hr = CoInitialize(NULL);
    if (FAILED(hr)) { LogErr("CoInitialize failed %s", Hex(hr).c_str()); return 3; }
    int rc;
    if (o.cmd == L"version") rc = CmdVersion(o);
    else if (o.cmd == L"info") rc = CmdInfo(o);
    else if (o.cmd == L"speak") rc = CmdSpeak(o);
    else { Usage(); rc = 2; }
    CoUninitialize();
    return rc;
}
