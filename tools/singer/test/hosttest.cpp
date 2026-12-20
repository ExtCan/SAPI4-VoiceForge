// hosttest.cpp - a small VST3 host for the tests and the listening samples: loads VoiceForge Singer.vst3,
// plays a song through it as FL Studio would (in real time, or as an export where every block waits for the
// singer), writes what it sang and reports what the plugin did. It can also open the plugin's window and save
// a picture of it.
//
// Usage: hosttest.exe "path\VoiceForge Singer.vst3" job.json
// The job (all optional):
//   "rate": 48000, "block": 512, "mode": "offline" | "realtime" | "none" (no song: only load, and the window),
//   "settings": {...} (the plugin's settings, as it saves them: voice, lyrics, latency, run_out, params),
//   "state_in": "file" (a saved plugin state, as state_out wrote it; instead of settings),
//   "tempo": 120, "notes": [[start beat, length in beats, MIDI pitch, velocity 1..127], ...],
//   "passes": 1, "between": 1.0 (s stopped before each pass), "preroll": 0.3, "start": 0, "end": (last note),
//   "rate2": a sample rate for the passes after the first (as when you change FL Studio's audio settings),
//   "reload": true (before the second pass the plugin gets its own state again, as when a project is loaded),
//   "wait_ready": 120 (s to wait for the singer before a real-time song; 0: do not wait),
//   "out_wav": "file.wav" (16-bit), "out_raw": "file.f32" (float32; ".2" etc. added for passes after the first),
//   "state_out": "file" (the plugin's state after the song), "editor_png": "file.bmp" (a picture of the window,
//   "editor_ms" after opening it; "editor_scale": a content scale factor; "editor_x" / "editor_y": where on the
//   screen, default off it; "editor_capture": "print" (default) or "dwm"), "editor_lyrics": text typed into the
//   window's lyrics box (the settings change as if you typed it).
// Prints one line of JSON: what happened.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "pluginterfaces/gui/iplugview.h"
#include "pluginterfaces/gui/iplugviewcontentscalesupport.h"
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivstcomponent.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstevents.h"
#include "pluginterfaces/vst/ivstprocesscontext.h"
#include "public.sdk/source/common/memorystream.h"
#include "public.sdk/source/vst/hosting/eventlist.h"
#include "public.sdk/source/vst/hosting/hostclasses.h"
#include "public.sdk/source/vst/hosting/module.h"

#include "../../fantasiax/fxjson.h"
#include "../jsonw.h"

using namespace Steinberg;
using namespace Steinberg::Vst;

namespace {

struct Note {
    double start, length;
    int pitch, velocity;
};

class Handler : public IComponentHandler, public IComponentHandler2 {
public:
    int restarts = 0, latencyRestarts = 0, dirty = 0;
    tresult PLUGIN_API beginEdit(ParamID) override { return kResultOk; }
    tresult PLUGIN_API performEdit(ParamID, ParamValue) override { return kResultOk; }
    tresult PLUGIN_API endEdit(ParamID) override { return kResultOk; }
    tresult PLUGIN_API restartComponent(int32 flags) override {
        restarts++;
        if (flags & kLatencyChanged) latencyRestarts++;
        return kResultOk;
    }
    tresult PLUGIN_API setDirty(TBool) override {
        dirty++;
        return kResultOk;
    }
    tresult PLUGIN_API requestOpenEditor(FIDString) override { return kResultOk; }
    tresult PLUGIN_API startGroupEdit() override { return kResultOk; }
    tresult PLUGIN_API finishGroupEdit() override { return kResultOk; }
    tresult PLUGIN_API queryInterface(const TUID iid, void **obj) override {
        QUERY_INTERFACE(iid, obj, FUnknown::iid, IComponentHandler)
        QUERY_INTERFACE(iid, obj, IComponentHandler::iid, IComponentHandler)
        QUERY_INTERFACE(iid, obj, IComponentHandler2::iid, IComponentHandler2)
        *obj = nullptr;
        return kNoInterface;
    }
    uint32 PLUGIN_API addRef() override { return 1; }
    uint32 PLUGIN_API release() override { return 1; }
};

double num(const fxjson::Value &v, const char *k, double d) {
    const fxjson::Value *x = v.get(k);
    return (x && x->isNum()) ? x->n : d;
}

std::string str(const fxjson::Value &v, const char *k) {
    const fxjson::Value *x = v.get(k);
    return (x && x->isStr()) ? x->s : std::string();
}

bool readFile(const std::wstring &path, std::string &out) {
    HANDLE f = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    if (f == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size;
    GetFileSizeEx(f, &size);
    out.resize((size_t)size.QuadPart);
    DWORD got = 0;
    bool ok = size.QuadPart == 0 || (ReadFile(f, &out[0], (DWORD)size.QuadPart, &got, nullptr) && got == size.QuadPart);
    CloseHandle(f);
    return ok;
}

bool writeFile(const std::wstring &path, const void *data, size_t n) {
    HANDLE f = CreateFileW(path.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, 0, nullptr);
    if (f == INVALID_HANDLE_VALUE) return false;
    DWORD put = 0;
    bool ok = n == 0 || (WriteFile(f, data, (DWORD)n, &put, nullptr) && put == n);
    CloseHandle(f);
    return ok;
}

void writeWav(const std::wstring &path, const std::vector<float> &x, int rate) {
    std::vector<char> b(44 + x.size() * 2);
    auto u32 = [&](size_t at, uint32_t v) { memcpy(&b[at], &v, 4); };
    auto u16 = [&](size_t at, uint16_t v) { memcpy(&b[at], &v, 2); };
    memcpy(&b[0], "RIFF", 4);
    u32(4, (uint32_t)(36 + x.size() * 2));
    memcpy(&b[8], "WAVEfmt ", 8);
    u32(16, 16);
    u16(20, 1);
    u16(22, 1);
    u32(24, (uint32_t)rate);
    u32(28, (uint32_t)rate * 2);
    u16(32, 2);
    u16(34, 16);
    memcpy(&b[36], "data", 4);
    u32(40, (uint32_t)(x.size() * 2));
    for (size_t i = 0; i < x.size(); i++) {
        double v = std::max(-1.0, std::min(1.0, (double)x[i]));
        int16_t s = (int16_t)std::lrint(v * 32767.0);
        memcpy(&b[44 + 2 * i], &s, 2);
    }
    writeFile(path, b.data(), b.size());
}

std::wstring passPath(const std::string &base, int k) {
    std::wstring p = vfs::fromUtf8(base);
    if (k == 0) return p;
    size_t dot = p.find_last_of(L'.');
    size_t slash = p.find_last_of(L"\\/");
    std::wstring tag = L"." + std::to_wstring(k + 1);
    if (dot == std::wstring::npos || (slash != std::wstring::npos && dot < slash)) return p + tag;
    return p.substr(0, dot) + tag + p.substr(dot);
}

// Windows messages: the plugin's timer and window need them on this thread.
void pump(DWORD ms) {
    DWORD end = GetTickCount() + ms;
    for (;;) {
        MSG m;
        while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&m);
            DispatchMessageW(&m);
        }
        DWORD now = GetTickCount();
        if ((int)(end - now) <= 0) return;
        MsgWaitForMultipleObjects(0, nullptr, FALSE, end - now, QS_ALLINPUT);
    }
}

std::string stateJson(IComponent *c) {
    MemoryStream s;
    if (c->getState(&s) != kResultOk) return "null";
    const char *d = s.getData();
    int64 n = s.getSize();
    if (n < 12 || memcmp(d, "VFSG", 4) != 0) return "null";
    return std::string(d + 12, (size_t)(n - 12));
}

std::string singerState(IComponent *c) {
    fxjson::Value v;
    std::string err, j = stateJson(c);
    if (!fxjson::Parse(j, v, err)) return "";
    const fxjson::Value *st = v.get("status");
    return st ? str(*st, "singer") : "";
}

void saveBitmap(HWND w, const std::wstring &path, bool dwm) {
    RECT r;
    GetClientRect(w, &r);
    int W = r.right, H = r.bottom;
    HDC wdc = GetDC(w);
    HDC mdc = CreateCompatibleDC(wdc);
    BITMAPINFO bi = {};
    bi.bmiHeader.biSize = sizeof(bi.bmiHeader);
    bi.bmiHeader.biWidth = W;
    bi.bmiHeader.biHeight = -H;
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 32;
    void *bits = nullptr;
    HBITMAP bmp = CreateDIBSection(wdc, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
    HGDIOBJ old = SelectObject(mdc, bmp);
    // WM_PRINT (every control draws itself into the picture), or what the screen compositor has of it
    PrintWindow(w, mdc, PW_CLIENTONLY | (dwm ? PW_RENDERFULLCONTENT : 0));
    BITMAPFILEHEADER fh = {};
    fh.bfType = 0x4D42;
    fh.bfOffBits = sizeof(fh) + sizeof(bi.bmiHeader);
    fh.bfSize = fh.bfOffBits + (DWORD)(W * H * 4);
    std::string out((const char *)&fh, sizeof(fh));
    out.append((const char *)&bi.bmiHeader, sizeof(bi.bmiHeader));
    out.append((const char *)bits, (size_t)W * H * 4);
    writeFile(path, out.data(), out.size());
    SelectObject(mdc, old);
    DeleteObject(bmp);
    DeleteDC(mdc);
    ReleaseDC(w, wdc);
}

BOOL CALLBACK findLyrics(HWND h, LPARAM lp) {
    wchar_t cls[32];
    GetClassNameW(h, cls, 32);
    if (_wcsicmp(cls, L"Edit") == 0 && (GetWindowLongW(h, GWL_STYLE) & ES_MULTILINE) &&
        !(GetWindowLongW(h, GWL_STYLE) & ES_READONLY)) {
        *reinterpret_cast<HWND *>(lp) = h;
        return FALSE;
    }
    return TRUE;
}

}  // namespace

int wmain(int argc, wchar_t **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: hosttest.exe \"VoiceForge Singer.vst3\" job.json\n");
        return 2;
    }
    std::string jobText;
    if (!readFile(argv[2], jobText)) {
        fprintf(stderr, "cannot read the job file\n");
        return 2;
    }
    fxjson::Value job;
    std::string err;
    if (!fxjson::Parse(jobText, job, err) || !job.isObj()) {
        fprintf(stderr, "the job is not JSON: %s\n", err.c_str());
        return 2;
    }
    int rate = (int)num(job, "rate", 48000);
    const int block = (int)num(job, "block", 512);
    std::string mode = str(job, "mode");
    if (mode.empty()) mode = "offline";
    const bool offline = mode == "offline";
    std::string out = "{";

    auto t0 = std::chrono::steady_clock::now();
    auto ms = [&]() { return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count(); };

    std::string why;
    auto module = VST3::Hosting::Module::create(vfs::toUtf8(argv[1]), why);
    if (!module) {
        printf("{\"ok\":false,\"error\":%s}\n", vfs::jsonString("cannot load the plugin: " + why).c_str());
        return 1;
    }
    auto factory = module->getFactory();
    IPtr<IComponent> comp;
    for (auto &ci : factory.classInfos())
        if (ci.category() == kVstAudioEffectClass) {
            comp = factory.createInstance<IComponent>(ci.ID());
            out += "\"class\":" + vfs::jsonString(ci.name()) + ",\"categories\":" + vfs::jsonString(ci.subCategoriesString()) +
                   ",\"version\":" + vfs::jsonString(ci.version()) + ",";
            break;
        }
    if (!comp) {
        printf("{\"ok\":false,\"error\":\"no instrument in the plugin\"}\n");
        return 1;
    }
    HostApplication host;
    if (comp->initialize(static_cast<IHostApplication *>(&host)) != kResultOk) {
        printf("{\"ok\":false,\"error\":\"initialize failed\"}\n");
        return 1;
    }
    FUnknownPtr<IAudioProcessor> proc(comp);
    FUnknownPtr<IEditController> ctl(comp);
    if (!proc || !ctl) {
        printf("{\"ok\":false,\"error\":\"no IAudioProcessor / IEditController\"}\n");
        return 1;
    }
    Handler handler;
    ctl->setComponentHandler(&handler);

    // the saved state: from a file, or made of the job's settings
    std::string stateBytes;
    if (!str(job, "state_in").empty()) {
        if (!readFile(vfs::fromUtf8(str(job, "state_in")), stateBytes)) {
            printf("{\"ok\":false,\"error\":\"cannot read state_in\"}\n");
            return 1;
        }
    } else if (const fxjson::Value *s = job.get("settings")) {
        std::string j = "{\"format\":\"VoiceForge Singer\",\"v\":1,\"settings\":" +
                        jobText.substr(s->begin, s->end - s->begin) + "}";
        uint32_t hdr[2] = {1, (uint32_t)j.size()};
        stateBytes = std::string("VFSG", 4) + std::string((const char *)hdr, 8) + j;
    }
    if (!stateBytes.empty()) {
        MemoryStream ms_(const_cast<char *>(stateBytes.data()), (TSize)stateBytes.size());
        if (comp->setState(&ms_) != kResultOk) {
            printf("{\"ok\":false,\"error\":\"setState refused the state\"}\n");
            return 1;
        }
    }

    SpeakerArrangement stereo = SpeakerArr::kStereo;
    proc->setBusArrangements(nullptr, 0, &stereo, 1);
    ProcessSetup setup = {offline ? kOffline : kRealtime, kSample32, block, (double)rate};
    proc->setupProcessing(setup);
    comp->setActive(true);
    proc->setProcessing(true);
    out += "\"latency_start\":" + std::to_string(proc->getLatencySamples()) + ",";

    std::vector<float> left(block), right(block);
    float *chans[2] = {left.data(), right.data()};
    EventList events(1024);
    ProcessContext ctx = {};
    int64_t samplePos = 0, blocks = 0, slow = 0;
    double maxMs = 0.0, sumMs = 0.0;
    double budgetMs = 1000.0 * block / rate;

    // one block through the plugin
    auto run = [&](bool playing, double ppq, double tempo, std::vector<Event> &evs) -> const float * {
        events.clear();
        std::stable_sort(evs.begin(), evs.end(), [](const Event &a, const Event &b) { return a.sampleOffset < b.sampleOffset; });
        for (auto &e : evs) events.addEvent(e);
        ctx = ProcessContext{};
        ctx.state = ProcessContext::kTempoValid | ProcessContext::kTimeSigValid | ProcessContext::kContTimeValid;
        if (playing) ctx.state |= ProcessContext::kPlaying | ProcessContext::kProjectTimeMusicValid;
        ctx.sampleRate = rate;
        ctx.projectTimeSamples = samplePos;
        ctx.continousTimeSamples = samplePos;
        ctx.projectTimeMusic = playing ? ppq : 0.0;
        ctx.tempo = tempo;
        ctx.timeSigNumerator = 4;
        ctx.timeSigDenominator = 4;
        AudioBusBuffers bus = {};
        bus.numChannels = 2;
        bus.channelBuffers32 = chans;
        ProcessData d;
        d.processMode = offline ? kOffline : kRealtime;
        d.symbolicSampleSize = kSample32;
        d.numSamples = block;
        d.numInputs = 0;
        d.numOutputs = 1;
        d.outputs = &bus;
        d.inputEvents = &events;
        d.processContext = &ctx;
        auto a = std::chrono::steady_clock::now();
        proc->process(d);
        double took = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - a).count();
        maxMs = std::max(maxMs, took);              // (in an export: with the plugin's waits for the singer)
        sumMs += took;
        if (!offline && took > budgetMs * 0.5) slow++;
        blocks++;
        samplePos += block;
        return left.data();
    };

    double readyMs = -1;
    int latencyRestartsSeen = 0;
    auto followLatency = [&]() {
        // a host restarts the processing when the plugin's latency changes (as the VST3 docs ask)
        if (handler.latencyRestarts != latencyRestartsSeen) {
            latencyRestartsSeen = handler.latencyRestarts;
            proc->setProcessing(false);
            comp->setActive(false);
            comp->setActive(true);
            proc->setProcessing(true);
        }
    };

    const fxjson::Value *nv = job.get("notes");
    std::vector<Note> notes;
    if (nv && nv->isArr())
        for (auto &x : nv->a)
            if (x.isArr() && x.a.size() >= 3)
                notes.push_back(Note{x.a[0].n, x.a[1].n, (int)x.a[2].n, x.a.size() > 3 ? (int)x.a[3].n : 100});
    std::string latencies = "[";
    if (mode != "none") {
        const double tempo = num(job, "tempo", 120.0);
        const double beatS = 60.0 / tempo;
        const int passes = (int)num(job, "passes", 1);
        const double between = num(job, "between", 1.0), preroll = num(job, "preroll", 0.3);
        const double start = num(job, "start", 0.0);
        double end = start + 1.0;
        if (!notes.empty()) {
            end = 0.0;
            for (auto &n : notes) end = std::max(end, n.start + n.length);
        }
        end = num(job, "end", end);
        const double waitReady = num(job, "wait_ready", 120.0);
        // real time: wait for the singer, as you would before pressing play (an export does not wait here:
        // the plugin itself waits)
        if (!offline && waitReady > 0) {
            while (ms() < waitReady * 1000.0 && singerState(comp) != "ready" && singerState(comp) != "failed") {
                std::vector<Event> none;
                run(false, 0.0, tempo, none);
                pump((DWORD)std::max(1.0, budgetMs));
            }
        }
        if (singerState(comp) == "ready") readyMs = ms();
        auto pace0 = std::chrono::steady_clock::now();
        int64_t sent = 0;
        auto pace = [&]() {
            sent += block;
            if (offline) {
                pump(0);
                return;
            }
            double ahead = (double)sent / rate * 1000.0 -
                           std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - pace0).count();
            pump(ahead > 0 ? (DWORD)ahead : 0);
        };
        auto waitForSinger = [&]() {
            auto w0 = std::chrono::steady_clock::now();
            auto waited = [&]() {
                return std::chrono::duration<double>(std::chrono::steady_clock::now() - w0).count();
            };
            while (waited() < waitReady && singerState(comp) != "ready" && singerState(comp) != "failed") {
                std::vector<Event> none;
                run(false, 0.0, tempo, none);
                pump((DWORD)std::max(1.0, budgetMs));
            }
        };
        for (int p = 0; p < passes; p++) {
            if (p == 1 && job.get("rate2")) {
                // a new sample rate: the host stops the processing and sets it up again
                proc->setProcessing(false);
                comp->setActive(false);
                rate = (int)num(job, "rate2", rate);
                setup.sampleRate = rate;
                proc->setupProcessing(setup);
                comp->setActive(true);
                proc->setProcessing(true);
                budgetMs = 1000.0 * block / rate;
                if (!offline && waitReady > 0) waitForSinger();
                pace0 = std::chrono::steady_clock::now();
                sent = 0;
            }
            if (p == 1 && job.get("reload")) {
                MemoryStream st;
                comp->getState(&st);
                int64 pos = 0;
                st.seek(0, IBStream::kIBSeekSet, &pos);
                comp->setState(&st);
                if (!offline && waitReady > 0) waitForSinger();
            }
            int stopped = std::max(1, (int)(between * rate / block));
            for (int i = 0; i < stopped; i++) {
                std::vector<Event> none;
                run(false, 0.0, tempo, none);
                pace();
                followLatency();
            }
            int64_t L = proc->getLatencySamples();
            latencies += (p ? "," : "") + std::to_string(L);
            std::vector<float> song;
            double ppq = start;
            double stopAt = end + ((double)L / rate + 1.0) / beatS;
            while (ppq < stopAt) {
                double nxt = ppq + (double)block / rate / beatS;
                std::vector<Event> evs;
                for (auto &n : notes) {
                    for (int k = 0; k < 2; k++) {
                        double beat = k ? n.start + n.length : n.start;
                        if (beat >= ppq && beat < nxt) {
                            int off = (int)std::nearbyint((beat - ppq) * beatS * rate);
                            off = std::min(std::max(off, 0), block - 1);
                            Event e = {};
                            e.busIndex = 0;
                            e.sampleOffset = off;
                            e.ppqPosition = beat;
                            if (k == 0) {
                                e.type = Event::kNoteOnEvent;
                                e.noteOn.pitch = (int16)n.pitch;
                                e.noteOn.velocity = n.velocity / 127.0f;
                                e.noteOn.noteId = -1;
                            } else {
                                e.type = Event::kNoteOffEvent;
                                e.noteOff.pitch = (int16)n.pitch;
                                e.noteOff.velocity = 0.0f;
                                e.noteOff.noteId = -1;
                            }
                            evs.push_back(e);
                        }
                    }
                }
                const float *y = run(true, ppq, tempo, evs);
                song.insert(song.end(), y, y + block);
                pace();
                ppq = nxt;
            }
            std::vector<Event> none;
            run(false, 0.0, tempo, none);
            pace();
            size_t cut = (size_t)std::max<int64_t>(0, L - (int64_t)(preroll * rate));
            std::vector<float> pass(song.begin() + std::min(cut, song.size()), song.end());
            if (!str(job, "out_raw").empty())
                writeFile(passPath(str(job, "out_raw"), p), pass.data(), pass.size() * sizeof(float));
            if (!str(job, "out_wav").empty()) writeWav(passPath(str(job, "out_wav"), p), pass, rate);
        }
    }
    latencies += "]";
    out += "\"latencies\":" + latencies + ",\"ready_ms\":" + vfs::jsonNumber(readyMs) + ",\"blocks\":" +
           std::to_string(blocks) + ",\"max_process_ms\":" + vfs::jsonNumber(maxMs) + ",\"mean_process_ms\":" +
           vfs::jsonNumber(blocks ? sumMs / blocks : 0.0) + ",\"slow_blocks\":" + std::to_string(slow) + ",";

    // the window
    if (!str(job, "editor_png").empty() || job.get("editor_lyrics")) {
        WNDCLASSW wc = {};
        wc.lpfnWndProc = DefWindowProcW;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = L"hosttest";
        wc.hbrBackground = GetSysColorBrush(COLOR_WINDOW);
        RegisterClassW(&wc);
        IPlugView *view = ctl->createView(ViewType::kEditor);
        std::string res = "null";
        if (view) {
            if (job.get("editor_scale")) {
                FUnknownPtr<IPlugViewContentScaleSupport> sc(view);
                if (sc) sc->setContentScaleFactor((float)num(job, "editor_scale", 1.0));
            }
            ViewRect r;
            view->getSize(&r);
            RECT wr = {0, 0, r.getWidth(), r.getHeight()};
            AdjustWindowRect(&wr, WS_OVERLAPPEDWINDOW, FALSE);
            // (off the screen unless the job says where: the tests should not flash windows at you)
            HWND w = CreateWindowW(L"hosttest", L"VoiceForge Singer (test host)", WS_OVERLAPPEDWINDOW,
                                   (int)num(job, "editor_x", -5000), (int)num(job, "editor_y", 100),
                                   wr.right - wr.left, wr.bottom - wr.top, nullptr, nullptr, wc.hInstance, nullptr);
            tresult a = view->attached(w, kPlatformTypeHWND);
            ShowWindow(w, SW_SHOWNOACTIVATE);
            pump((DWORD)num(job, "editor_ms", 1500));
            if (job.get("editor_lyrics")) {
                HWND edit = nullptr;
                EnumChildWindows(w, findLyrics, (LPARAM)&edit);
                if (edit) {
                    SetWindowTextW(edit, vfs::fromUtf8(str(job, "editor_lyrics")).c_str());
                    // (as if you clicked elsewhere: the window takes the text)
                    SendMessageW(GetParent(edit), WM_COMMAND, MAKEWPARAM(GetDlgCtrlID(edit), EN_KILLFOCUS), (LPARAM)edit);
                }
                pump(300);
            }
            if (!str(job, "editor_png").empty())
                saveBitmap(w, vfs::fromUtf8(str(job, "editor_png")), str(job, "editor_capture") == "dwm");
            res = "{\"attached\":" + std::string(a == kResultOk ? "true" : "false") + ",\"width\":" +
                  std::to_string(r.getWidth()) + ",\"height\":" + std::to_string(r.getHeight()) + "}";
            view->removed();
            view->release();
            DestroyWindow(w);
        }
        out += "\"editor\":" + res + ",";
    }

    std::string finalState = stateJson(comp);
    if (!str(job, "state_out").empty()) {
        MemoryStream s;
        comp->getState(&s);
        writeFile(vfs::fromUtf8(str(job, "state_out")), s.getData(), (size_t)s.getSize());
    }
    proc->setProcessing(false);
    comp->setActive(false);
    auto tt = std::chrono::steady_clock::now();
    comp->terminate();
    double termMs = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - tt).count();
    ctl->setComponentHandler(nullptr);
    out += "\"restarts\":" + std::to_string(handler.restarts) + ",\"latency_restarts\":" +
           std::to_string(handler.latencyRestarts) + ",\"dirty\":" + std::to_string(handler.dirty) +
           ",\"terminate_ms\":" + vfs::jsonNumber(termMs) + ",\"state\":" + finalState + ",\"ok\":true}";
    comp = nullptr;
    printf("%s\n", out.c_str());
    return 0;
}
