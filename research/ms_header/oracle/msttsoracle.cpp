// msttsoracle: drive a PRIVATE copy of msttssyn.dll (no registry, no install).
// The engine scans the directory of its own module for *.vce / *.cfg, so copying msttssyn.dll
// next to custom voice files and calling its DllGetClassObject directly lets us see exactly what
// the original engine does with them.
//
//   msttsoracle <dir\msttssyn.dll> enum  <out.bin>                    -> N x TTSMODEINFOW (2800 B each)
//   msttsoracle <dir\msttssyn.dll> speak <{mode-guid}> <out.wav> <text> -> synthesize via SAPI4 file audio dest
//
// Build: build.cmd (x86, MSVC).  Only reads the registry (CoCreateInstance of speech.dll's
// "Audio Destination to File Object" for the speak command).
#include <windows.h>
#include <objbase.h>
#include <stdio.h>

typedef struct { LANGID LanguageID; WCHAR szDialect[64]; } LANGUAGEW;
typedef struct {
    GUID gEngineID; WCHAR szMfgName[262]; WCHAR szProductName[262]; GUID gModeID; WCHAR szModeName[262];
    LANGUAGEW language; WCHAR szSpeaker[262]; WCHAR szStyle[262]; WORD wGender; WORD wAge;
    DWORD dwFeatures; DWORD dwInterfaces; DWORD dwEngineFeatures;
} TTSMODEINFOW;
static_assert(sizeof(TTSMODEINFOW) == 2800, "TTSMODEINFOW size");
typedef struct { PVOID pData; DWORD dwSize; } SDATA;
typedef unsigned __int64 QWORD;

struct ITTSCentralW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Inject(const WCHAR*) = 0;
    virtual HRESULT STDMETHODCALLTYPE ModeGet(TTSMODEINFOW*) = 0;
    virtual HRESULT STDMETHODCALLTYPE Phoneme(DWORD, DWORD, SDATA, SDATA*) = 0;
    virtual HRESULT STDMETHODCALLTYPE PosnGet(QWORD*) = 0;
    virtual HRESULT STDMETHODCALLTYPE TextData(DWORD eCharSet, DWORD dwFlags, SDATA dText, PVOID pNotify, IID iid) = 0;
    virtual HRESULT STDMETHODCALLTYPE ToFileTime(QWORD*, FILETIME*) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioPause() = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioResume() = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioReset() = 0;
    virtual HRESULT STDMETHODCALLTYPE Register(PVOID, IID, DWORD*) = 0;
    virtual HRESULT STDMETHODCALLTYPE UnRegister(DWORD) = 0;
};
struct ITTSEnumW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Next(ULONG, TTSMODEINFOW*, ULONG*) = 0;
    virtual HRESULT STDMETHODCALLTYPE Skip(ULONG) = 0;
    virtual HRESULT STDMETHODCALLTYPE Reset() = 0;
    virtual HRESULT STDMETHODCALLTYPE Clone(ITTSEnumW**) = 0;
    virtual HRESULT STDMETHODCALLTYPE Select(GUID, ITTSCentralW**, IUnknown*) = 0;
};
struct ITTSAttributesW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE PitchGet(WORD*) = 0;
    virtual HRESULT STDMETHODCALLTYPE PitchSet(WORD) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeGet(DWORD*) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeSet(DWORD) = 0;
    virtual HRESULT STDMETHODCALLTYPE SpeedGet(DWORD*) = 0;
    virtual HRESULT STDMETHODCALLTYPE SpeedSet(DWORD) = 0;
    virtual HRESULT STDMETHODCALLTYPE VolumeGet(DWORD*) = 0;
    virtual HRESULT STDMETHODCALLTYPE VolumeSet(DWORD) = 0;
};
struct IAudioFile : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Register(IUnknown*) = 0;
    virtual HRESULT STDMETHODCALLTYPE Set(LPCWSTR, DWORD) = 0;
    virtual HRESULT STDMETHODCALLTYPE Add(LPCWSTR, DWORD) = 0;
    virtual HRESULT STDMETHODCALLTYPE Flush() = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeSet(WORD) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeGet(WORD*) = 0;
};

static const GUID CLSID_MSTTS = {0xE0725551, 0x286F, 0x11d0, {0x8E, 0x73, 0x00, 0xA0, 0xC9, 0x08, 0x33, 0x63}};
static const GUID IID_ITTSEnumW_ = {0x6B837B20, 0x4A47, 0x101B, {0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F}};
static const GUID CLSID_AudioDestFile = {0xD4623720, 0xE4B9, 0x11cf, {0x8D, 0x56, 0x00, 0xA0, 0xC9, 0x03, 0x4A, 0x7E}};
static const GUID IID_IAudioFile_ = {0xFD7C2320, 0x3D6D, 0x11b9, {0xC0, 0x00, 0xFE, 0xD6, 0xCB, 0xA3, 0xB1, 0xA9}};
static const GUID IID_ITTSAttributesW_ = {0x1287A280, 0x4A47, 0x101B, {0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F}};
static const GUID IID_ITTSBufNotifySink_ = {0xe4963d40, 0xc743, 0x11cd, {0x80, 0xe5, 0x00, 0xaa, 0x00, 0x3e, 0x4b, 0x50}};

static volatile LONG g_done = 0;
struct BufSink : public IUnknown {
    LONG ref = 1;
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID r, void** p) override {
        if (r == IID_IUnknown || r == IID_ITTSBufNotifySink_) { *p = this; AddRef(); return S_OK; }
        *p = 0; return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return InterlockedIncrement(&ref); }
    ULONG STDMETHODCALLTYPE Release() override { return InterlockedDecrement(&ref); }
    virtual HRESULT STDMETHODCALLTYPE TextDataDone(QWORD, DWORD) { g_done = 1; return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE TextDataStarted(QWORD) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE BookMark(QWORD, DWORD) { return S_OK; }
    virtual HRESULT STDMETHODCALLTYPE WordPosition(QWORD, DWORD) { return S_OK; }
};

typedef HRESULT(STDAPICALLTYPE* PFNDGCO)(REFCLSID, REFIID, LPVOID*);

static ITTSEnumW* open_enum(const char* dll) {
    HMODULE h = LoadLibraryA(dll);
    if (!h) { fprintf(stderr, "LoadLibrary(%s) failed %lu\n", dll, GetLastError()); return 0; }
    char real[MAX_PATH]; GetModuleFileNameA(h, real, MAX_PATH);
    fprintf(stderr, "engine module: %s\n", real);
    PFNDGCO dgco = (PFNDGCO)GetProcAddress(h, "DllGetClassObject");
    IClassFactory* cf = 0;
    HRESULT hr = dgco(CLSID_MSTTS, IID_IClassFactory, (void**)&cf);
    if (FAILED(hr)) { fprintf(stderr, "DllGetClassObject hr=%08lx\n", hr); return 0; }
    ITTSEnumW* e = 0;
    hr = cf->CreateInstance(0, IID_ITTSEnumW_, (void**)&e);
    cf->Release();
    if (FAILED(hr)) { fprintf(stderr, "CreateInstance(ITTSEnumW) hr=%08lx\n", hr); return 0; }
    return e;
}

int main(int argc, char** argv) {
    if (argc < 4) { fprintf(stderr, "usage: see source\n"); return 2; }
    CoInitialize(0);
    ITTSEnumW* e = open_enum(argv[1]);
    if (!e) return 1;
    if (!strcmp(argv[2], "enum")) {
        FILE* f = fopen(argv[3], "wb");
        TTSMODEINFOW mi; ULONG got = 0; int n = 0;
        while (e->Next(1, &mi, &got) == S_OK && got == 1) {
            fwrite(&mi, sizeof mi, 1, f); n++;
            wprintf(L"mode %d: %s  feat=0x%05lx gender=%u\n", n - 1, mi.szModeName, mi.dwFeatures, mi.wGender);
        }
        fclose(f);
        printf("modes=%d\n", n);
    } else if (!strcmp(argv[2], "speak") && argc >= 6) {
        WCHAR wg[64]; MultiByteToWideChar(CP_ACP, 0, argv[3], -1, wg, 64);
        GUID mode; if (FAILED(CLSIDFromString(wg, &mode))) { fprintf(stderr, "bad guid\n"); return 2; }
        IAudioFile* af = 0;
        HRESULT hr = CoCreateInstance(CLSID_AudioDestFile, 0, CLSCTX_ALL, IID_IAudioFile_, (void**)&af);
        if (FAILED(hr)) { fprintf(stderr, "AudioDestFile hr=%08lx\n", hr); return 1; }
        WCHAR wout[MAX_PATH]; MultiByteToWideChar(CP_ACP, 0, argv[4], -1, wout, MAX_PATH);
        hr = af->Set(wout, 1);
        fprintf(stderr, "IAudioFile::Set hr=%08lx\n", hr);
        af->RealTimeSet(0xFFFF);
        ITTSCentralW* c = 0;
        hr = e->Select(mode, &c, af);
        printf("Select hr=%08lx\n", hr);
        if (FAILED(hr) || !c) return 1;
        TTSMODEINFOW mi; c->ModeGet(&mi);
        wprintf(L"selected: %s\n", mi.szModeName);
        fflush(stdout);
        ITTSAttributesW* at = 0;
        if (SUCCEEDED(c->QueryInterface(IID_ITTSAttributesW_, (void**)&at)) && at) {
            WORD pit = 0; DWORD spd = 0; DWORD vol = 0;
            at->PitchGet(&pit); at->SpeedGet(&spd); at->VolumeGet(&vol);
            printf("attrs: pitch=%u speed=%lu volume=%08lx\n", pit, spd, vol);
            WORD mn = 0, mx = 0; DWORD smn = 0, smx = 0;
            at->PitchSet(0); at->PitchGet(&mn); at->PitchSet(0xFFFF); at->PitchGet(&mx);
            at->SpeedSet(0); at->SpeedGet(&smn); at->SpeedSet(0xFFFFFFFF); at->SpeedGet(&smx);
            printf("ranges: pitch %u..%u speed %lu..%lu\n", mn, mx, smn, smx);
            at->PitchSet(pit); at->SpeedSet(spd);
            if (argc >= 7 && atoi(argv[6]) > 0) { HRESULT h2 = at->SpeedSet(atoi(argv[6])); printf("SpeedSet(%d) hr=%08lx\n", atoi(argv[6]), h2); }
            if (argc >= 8 && atoi(argv[7]) > 0) { HRESULT h2 = at->PitchSet((WORD)atoi(argv[7])); printf("PitchSet(%d) hr=%08lx\n", atoi(argv[7]), h2); }
            at->Release();
        } else printf("no ITTSAttributesW\n");
        fflush(stdout);
        WCHAR wtext[2048]; int L = MultiByteToWideChar(CP_ACP, 0, argv[5], -1, wtext, 2048);
        SDATA sd = {wtext, (DWORD)(L * sizeof(WCHAR))};
        BufSink sink;
        hr = c->TextData(0 /*CHARSET_TEXT*/, 1 /*TTSDATAFLAG_TAGGED*/, sd, &sink, IID_ITTSBufNotifySink_);
        printf("TextData hr=%08lx\n", hr);
        DWORD t0 = GetTickCount();
        while (!g_done && GetTickCount() - t0 < 60000) {
            MSG m; while (PeekMessage(&m, 0, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessage(&m); }
            Sleep(5);
        }
        // let the audio destination drain
        DWORD t1 = GetTickCount();
        while (GetTickCount() - t1 < 1500) { MSG m; while (PeekMessage(&m, 0, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessage(&m); } Sleep(5); }
        printf("done=%ld after %lu ms\n", g_done, GetTickCount() - t0);
        af->Flush();
        c->Release();
        af->Release();
    }
    e->Release();
    CoUninitialize();
    return 0;
}
