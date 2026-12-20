// link.cpp - the singer process and its messages (link.h).
#include "link.h"

#include <algorithm>
#include <cstring>

#include "../fantasiax/fxjson.h"
#include "jsonw.h"
#include "pyfind.h"

namespace vfs {

static const uint32_t kMaxHeader = 1u << 20;     // protocol.MAX_HEADER
static const uint32_t kMaxPayload = 1u << 28;    // protocol.MAX_PAYLOAD
static const int kMaxErrors = 20;

std::string frame(const std::string &json) {
    std::string f(8, '\0');
    uint32_t hl = (uint32_t)json.size(), pl = 0;
    memcpy(&f[0], &hl, 4);
    memcpy(&f[4], &pl, 4);
    f += json;
    return f;
}

static double numberOf(const fxjson::Value &v, const char *key, double dflt) {
    const fxjson::Value *x = v.get(key);
    return (x && x->isNum()) ? x->n : dflt;
}

static std::string stringOf(const fxjson::Value &v, const char *key) {
    const fxjson::Value *x = v.get(key);
    return (x && x->isStr()) ? x->s : std::string();
}

SingerLink::SingerLink(LinkClient *client) : m_client(client) {
    m_cancel = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    m_wake = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    m_quit = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    m_ackEvent = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    m_readyEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    wchar_t buf[4096];
    DWORD n = GetEnvironmentVariableW(L"VOICEFORGE_SINGER_LOG", buf, 4096);
    if (n && n < 4096) {
        m_logPath.assign(buf, n);
    } else {
        n = GetTempPathW(4096, buf);
        m_logPath = std::wstring(buf, (n && n < 4096) ? n : 0) + L"VoiceForge-singer.log";
    }
    // (the singer runs in the VoiceForge folder: a relative path would put its log there)
    n = GetFullPathNameW(m_logPath.c_str(), 4096, buf, nullptr);
    if (n && n < 4096) m_logPath.assign(buf, n);
    m_overflow.reserve(1024);
}

SingerLink::~SingerLink() {
    stop();
    drain();
    for (HANDLE h : {m_cancel, m_wake, m_quit, m_ackEvent, m_readyEvent})
        if (h) CloseHandle(h);
}

// ------------------------------------------------------------------------------------------ control
void SingerLink::start(int rate, DWORD delayMs) {
    std::lock_guard<std::mutex> g(m_ctl);
    int s = m_state.load();
    if (s == kWaiting || s == kStarting || s == kReady) return;
    if (m_run.joinable()) m_run.join();              // a session that has ended
    closeHandles();
    ResetEvent(m_cancel);
    ResetEvent(m_quit);
    ResetEvent(m_readyEvent);
    m_rate = rate;
    m_stopping = false;
    setState(kWaiting, delayMs ? L"The singer starts in a moment." : L"Starting the singer...");
    m_run = std::thread(&SingerLink::run, this, delayMs, rate);
}

void SingerLink::cancelPending() {
    if (m_state.load() == kWaiting) SetEvent(m_cancel);
}

void SingerLink::stop() {
    std::lock_guard<std::mutex> g(m_ctl);
    m_stopping = true;
    bool hadProc;
    {
        std::lock_guard<std::mutex> p(m_procLock);
        SetEvent(m_cancel);
        hadProc = m_proc != nullptr;
    }
    if (hadProc) {
        {
            std::lock_guard<std::mutex> o(m_outLock);
            m_out.push_back(frame("{\"type\":\"bye\"}"));
        }
        SetEvent(m_wake);
        endProcess(2500);
    }
    if (m_run.joinable()) m_run.join();
    if (m_writer.joinable()) m_writer.join();
    closeHandles();
    setState(kOff, L"");
    m_stopping = false;
}

void SingerLink::restart(int rate) {
    stop();
    start(rate, 0);
}

void SingerLink::endProcess(DWORD graceMs) {
    // (not waiting under m_procLock: the writer thread needs it to send the bye. The handles stay open until
    // closeHandles(), which only stop() and start() call, after this.)
    HANDLE proc, job;
    {
        std::lock_guard<std::mutex> p(m_procLock);
        proc = m_proc;
        job = m_job;
    }
    if (!proc) return;
    if (WaitForSingleObject(proc, graceMs) != WAIT_OBJECT_0) {
        logLine(L"the singer did not stop by itself: ending it");
        if (job) TerminateJobObject(job, 1);
        else TerminateProcess(proc, 1);
        WaitForSingleObject(proc, 2000);
    }
    // its helpers (the background renderer...) end with the job
    if (job) TerminateJobObject(job, 0);
}

void SingerLink::closeHandles() {
    std::lock_guard<std::mutex> p(m_procLock);
    for (HANDLE *h : {&m_to, &m_from, &m_proc, &m_job}) {
        if (*h) CloseHandle(*h);
        *h = nullptr;
    }
}

void SingerLink::rehello(int rate) {
    std::lock_guard<std::mutex> g(m_ctl);
    {
        std::lock_guard<std::mutex> p(m_procLock);
        if (!m_proc || m_stopping) return;           // not running: the next start sends a hello anyway
    }
    m_rate = rate;
    uint64_t sv = 0;
    uint32_t session = m_sessionSent.fetch_add(1) + 1;
    std::string hello = m_client->helloJson(rate, session, sv);
    {
        std::lock_guard<std::mutex> o(m_outLock);
        m_out.push_back(frame(hello));
        if (sv > m_sentSettings) m_sentSettings = sv;
    }
    if (m_state.load() == kReady) setState(kStarting, L"The singer is getting ready again...");
    SetEvent(m_wake);
}

void SingerLink::setSettings(const std::string &json, uint64_t version) {
    {
        std::lock_guard<std::mutex> o(m_outLock);
        if (version <= m_settingsVersion) return;
        m_settings = frame(json);
        m_settingsVersion = version;
    }
    SetEvent(m_wake);
}

void SingerLink::send(const std::string &json) {
    int s = m_state.load();
    if (s != kStarting && s != kReady) return;
    {
        std::lock_guard<std::mutex> o(m_outLock);
        m_out.push_back(frame(json));
    }
    SetEvent(m_wake);
}

bool SingerLink::waitReady(DWORD ms) {
    DWORD start = GetTickCount();
    for (;;) {
        int s = m_state.load();
        if (s == kReady) return true;
        if (s == kFailed || s == kStopped || s == kOff) return false;
        DWORD el = GetTickCount() - start;
        if (el >= ms) return false;
        WaitForSingleObject(m_readyEvent, std::min<DWORD>(50, ms - el));
    }
}

LinkInfo SingerLink::info() {
    std::lock_guard<std::mutex> g(m_infoLock);
    return m_info;
}

std::vector<VoiceItem> SingerLink::voices(uint32_t &version) {
    std::lock_guard<std::mutex> g(m_infoLock);
    version = m_voicesVersion;
    return m_voices;
}

void SingerLink::setState(int s, const std::wstring &msg) {
    m_state.store(s, std::memory_order_release);
    std::lock_guard<std::mutex> g(m_infoLock);
    m_info.state = s;
    m_info.message = msg;
    m_info.version++;
}

void SingerLink::addError(const std::string &text) {
    std::lock_guard<std::mutex> g(m_infoLock);
    m_info.errors.push_back(text);
    if ((int)m_info.errors.size() > kMaxErrors) m_info.errors.erase(m_info.errors.begin());
    m_info.version++;
}

// ------------------------------------------------------------------------------------------ audio side
bool SingerLink::sendFrame(const char *f, size_t n) {
    if (!m_blocks.write(f, n)) {
        m_dropped.fetch_add(1);
        return false;
    }
    SetEvent(m_wake);
    return true;
}

void SingerLink::release(Edit *e) {
    if (!m_trash.push(e)) m_overflow.push_back(e);   // (only when the writer has been stuck for long)
}

bool SingerLink::waitAck(uint32_t session, int64_t t, DWORD ms) {
    DWORD start = GetTickCount();
    for (;;) {
        if (m_ackSession.load(std::memory_order_acquire) == session && m_ackT.load(std::memory_order_acquire) >= t)
            return true;
        if (m_state.load() != kReady || m_readySession.load() != session) return false;
        DWORD el = GetTickCount() - start;
        if (el >= ms) return false;
        WaitForSingleObject(m_ackEvent, std::min<DWORD>(20, ms - el));
    }
}

void SingerLink::drainTrash() {
    Edit *e;
    while (m_trash.pop(e)) Edit::destroy(e);
}

void SingerLink::drain() {
    Edit *e;
    while (m_edits.pop(e)) Edit::destroy(e);
    drainTrash();
    for (Edit *x : m_overflow) Edit::destroy(x);
    m_overflow.clear();
}

// ------------------------------------------------------------------------------------------ the session
void SingerLink::run(DWORD delayMs, int rate) {
    if (WaitForSingleObject(m_cancel, delayMs) == WAIT_OBJECT_0) {
        setState(kOff, L"");
        return;
    }
    setState(kStarting, L"Looking for VoiceForge...");
    std::wstring why;
    std::wstring dir = findVoiceForge(why);
    if (dir.empty()) {
        logLine(L"cannot start the singer: " + why);
        setState(kFailed, why);
        return;
    }
    {
        std::lock_guard<std::mutex> g(m_infoLock);
        m_info.folder = dir;
    }
    setState(kStarting, L"Looking for Python...");
    PythonFound py;
    if (!findPython(dir, m_cancel, py, why)) {
        if (why == L"cancelled") {
            setState(kOff, L"");
        } else {
            logLine(L"cannot start the singer: " + why);
            setState(kFailed, why);
        }
        return;
    }
    {
        std::lock_guard<std::mutex> g(m_infoLock);
        m_info.python = py.exe + L" (Python " + py.version + L", found through " + py.origin + L")";
    }
    setState(kStarting, L"Starting the singer...");

    SECURITY_ATTRIBUTES sa = {sizeof(sa), nullptr, TRUE};
    HANDLE inR = nullptr, inW = nullptr, outR = nullptr, outW = nullptr;
    if (!CreatePipe(&inR, &inW, &sa, 1 << 18)) {
        setState(kFailed, L"Could not make a pipe for the singer.");
        return;
    }
    if (!CreatePipe(&outR, &outW, &sa, 1 << 20)) {
        CloseHandle(inR);
        CloseHandle(inW);
        setState(kFailed, L"Could not make a pipe for the singer.");
        return;
    }
    SetHandleInformation(inW, HANDLE_FLAG_INHERIT, 0);
    SetHandleInformation(outR, HANDLE_FLAG_INHERIT, 0);
    // the log: started afresh when it has grown large; the singer's standard error goes there too, so a
    // Python that fails before its own logging starts still says why
    WIN32_FILE_ATTRIBUTE_DATA fa;
    if (GetFileAttributesExW(m_logPath.c_str(), GetFileExInfoStandard, &fa) && fa.nFileSizeHigh == 0 &&
        fa.nFileSizeLow > (4u << 20))
        MoveFileExW(m_logPath.c_str(), (m_logPath + L".old").c_str(), MOVEFILE_REPLACE_EXISTING);
    HANDLE errH = CreateFileW(m_logPath.c_str(), FILE_APPEND_DATA,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, &sa, OPEN_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    if (errH == INVALID_HANDLE_VALUE) errH = nullptr;
    std::wstring cmd;
    appendArg(cmd, py.exe);
    for (const wchar_t *a : {L"-X", L"utf8", L"-m", L"voiceforge.singer", L"serve", L"--log"}) appendArg(cmd, a);
    appendArg(cmd, m_logPath);
    std::wstring env = singerEnvironment(dir);
    HANDLE job = CreateJobObjectW(nullptr, nullptr);
    if (job) {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION li = {};
        li.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject(job, JobObjectExtendedLimitInformation, &li, sizeof(li));
    }
    PROCESS_INFORMATION pi = {};
    bool ok = startHidden(cmd, dir, &env, inR, outW, errH, true, pi);
    DWORD err = GetLastError();
    CloseHandle(inR);
    CloseHandle(outW);
    if (errH) CloseHandle(errH);
    if (!ok) {
        CloseHandle(inW);
        CloseHandle(outR);
        if (job) CloseHandle(job);
        logLine(L"could not start " + cmd + L" (Windows error " + std::to_wstring(err) + L")");
        setState(kFailed, L"Could not start Python (" + py.exe + L"), Windows error " + std::to_wstring(err) + L".");
        return;
    }
    if (job && !AssignProcessToJobObject(job, pi.hProcess)) {
        CloseHandle(job);                             // (it is still ended at stop())
        job = nullptr;
    }
    {
        std::lock_guard<std::mutex> p(m_procLock);
        if (WaitForSingleObject(m_cancel, 0) == WAIT_OBJECT_0) {   // stop() came meanwhile
            TerminateProcess(pi.hProcess, 1);
            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
            CloseHandle(inW);
            CloseHandle(outR);
            if (job) CloseHandle(job);
            setState(kOff, L"");
            return;
        }
        m_job = job;
        m_proc = pi.hProcess;
        m_to = inW;
        m_from = outR;
    }
    ResumeThread(pi.hThread);
    CloseHandle(pi.hThread);
    logLine(L"started the singer: " + cmd + L" in " + dir);

    // hello first (it carries the settings and the learned notes: what was queued before is in it)
    uint64_t sv = 0;
    uint32_t session = m_sessionSent.fetch_add(1) + 1;
    std::string hello = m_client->helloJson(rate, session, sv);
    {
        std::lock_guard<std::mutex> o(m_outLock);
        m_out.clear();
        if (sv > m_sentSettings) m_sentSettings = sv;
    }
    writeAll(frame(hello));
    setState(kStarting, L"The singer is getting the voice ready...");
    m_writer = std::thread(&SingerLink::writerLoop, this);
    readLoop();

    // the singer's output closed: it stopped, or was stopped
    SetEvent(m_quit);
    if (m_writer.joinable()) m_writer.join();
    DWORD code = STILL_ACTIVE;
    HANDLE proc;
    {
        std::lock_guard<std::mutex> p(m_procLock);
        proc = m_proc;
    }
    if (proc) {
        WaitForSingleObject(proc, 3000);
        GetExitCodeProcess(proc, &code);
    }
    if (m_stopping) {
        setState(kOff, L"");
    } else {
        logLine(L"the singer stopped (exit code " + std::to_wstring(code) + L")");
        setState(kFailed, L"The singer stopped (exit code " + std::to_wstring(code) + L"). Its log ends with: " +
                              logTail());
    }
}

bool SingerLink::writeAll(const std::string &bytes) {
    HANDLE h;
    {
        std::lock_guard<std::mutex> p(m_procLock);
        h = m_to;
    }
    if (!h) return false;
    size_t done = 0;
    while (done < bytes.size()) {
        DWORD n = 0, want = (DWORD)std::min<size_t>(bytes.size() - done, 1u << 20);
        if (!WriteFile(h, bytes.data() + done, want, &n, nullptr) || !n) return false;
        done += n;
    }
    return true;
}

void SingerLink::writerLoop() {
    std::string out;
    HANDLE waits[2] = {m_wake, m_quit};
    for (;;) {
        DWORD w = WaitForMultipleObjects(2, waits, FALSE, 50);
        bool quit = (w == WAIT_OBJECT_0 + 1);
        drainTrash();
        out.clear();
        m_blocks.readAll(out);                        // blocks first: a new hello must follow the old blocks
        {
            std::lock_guard<std::mutex> o(m_outLock);
            for (auto &m : m_out) out += m;
            m_out.clear();
            if (m_settingsVersion > m_sentSettings && !m_settings.empty()) {
                out += m_settings;
                m_sentSettings = m_settingsVersion;
            }
        }
        if (!out.empty() && !writeAll(out)) break;    // the singer is gone
        if (quit) break;
    }
    drainTrash();
}

bool SingerLink::readExact(void *buf, size_t n) {
    HANDLE h;
    {
        std::lock_guard<std::mutex> p(m_procLock);
        h = m_from;
    }
    if (!h) return false;
    char *p = static_cast<char *>(buf);
    size_t got = 0;
    while (got < n) {
        DWORD r = 0, want = (DWORD)std::min<size_t>(n - got, 1u << 24);
        if (!ReadFile(h, p + got, want, &r, nullptr) || !r) return false;
        got += r;
    }
    return true;
}

void SingerLink::readLoop() {
    std::string head;
    std::vector<char> skip;
    for (;;) {
        uint32_t hdr[2];
        if (!readExact(hdr, 8)) return;
        uint32_t hl = hdr[0], pl = hdr[1];
        if (!hl || hl > kMaxHeader || pl > kMaxPayload) {
            addError("a message from the singer could not be read (it is stopped)");
            return;
        }
        head.resize(hl);
        if (!readExact(&head[0], hl)) return;
        if (!pl) {
            handle(head);
            continue;
        }
        fxjson::Value v;
        std::string err;
        bool isEdit = fxjson::Parse(head, v, err) && v.isObj() && stringOf(v, "type") == "edit";
        int64_t n = isEdit ? (int64_t)numberOf(v, "n", -1) : -1;
        if (isEdit && n >= 0 && (uint64_t)n * 4 == pl) {
            int64_t fade = (int64_t)numberOf(v, "fade", 0);
            fade = std::max<int64_t>(0, std::min<int64_t>(fade, m_rate));   // (never above a second)
            Edit *e = Edit::create((int64_t)numberOf(v, "t0", 0), fade, n);
            if (e) {
                if (!readExact(e->pcm, pl)) {
                    Edit::destroy(e);
                    return;
                }
                e->gen = m_readySession.load(std::memory_order_acquire);
                std::string how = stringOf(v, "how");
                strncpy_s(e->how, sizeof(e->how), how.c_str(), _TRUNCATE);
                int tries = 0;
                while (!m_edits.push(e)) {             // the audio thread has not taken the earlier ones yet
                    if (++tries > 2000 || m_stopping) {
                        Edit::destroy(e);
                        e = nullptr;
                        addError("an edit was dropped: FL Studio did not play the plugin for 2 seconds");
                        break;
                    }
                    Sleep(1);
                }
                continue;
            }
            addError("not enough memory for a take from the singer");
        }
        // a payload this plugin does not use: skip it
        skip.resize(std::min<size_t>(pl, 1u << 20));
        size_t left = pl;
        while (left) {
            size_t k = std::min(left, skip.size());
            if (!readExact(skip.data(), k)) return;
            left -= k;
        }
    }
}

void SingerLink::handle(const std::string &head) {
    fxjson::Value v;
    std::string err;
    if (!fxjson::Parse(head, v, err) || !v.isObj()) {
        addError("a message from the singer could not be read: " + err);
        return;
    }
    std::string type = stringOf(v, "type");
    auto takeStatus = [&](const fxjson::Value &st) {
        std::lock_guard<std::mutex> g(m_infoLock);
        LinkInfo &i = m_info;
        i.haveStatus = true;
        i.voice = stringOf(st, "voice");
        i.notes = (int)numberOf(st, "notes", 0);
        i.phrases = (int)numberOf(st, "phrases", 0);
        i.phrasesReady = (int)numberOf(st, "ready", 0);
        i.syllables = (int)numberOf(st, "syllables", 0);
        i.late = (int)numberOf(st, "late", 0);
        i.renderMs = (int)numberOf(st, "render_ms", 0);
        i.latency = numberOf(st, "latency", i.latency);
        const fxjson::Value *a = st.get("auto");
        i.autoLatency = !(a && a->t == fxjson::Value::Bool && !a->b);
        i.range = stringOf(st, "range");
        i.problems.clear();
        if (const fxjson::Value *p = st.get("problems"))
            if (p->isArr())
                for (auto &x : p->a)
                    if (x.isStr()) i.problems.push_back(x.s);
        i.version++;
        if (i.latency > 0) m_latency.store(i.latency);
    };
    if (type == "ready") {
        uint32_t s = (uint32_t)numberOf(v, "session", (double)m_sessionSent.load());
        if (const fxjson::Value *st = v.get("status"))
            if (st->isObj()) takeStatus(*st);
        double lat = numberOf(v, "latency", 0.0);
        if (lat > 0) m_latency.store(lat);
        m_readySession.store(s, std::memory_order_release);
        setState(kReady, L"");
        SetEvent(m_readyEvent);
        send("{\"type\":\"voices\",\"engines\":true}");
    } else if (type == "status") {
        takeStatus(v);
    } else if (type == "ack") {
        // (the time first: a waiter on the old session never sees the new session with the old time)
        m_ackT.store((int64_t)numberOf(v, "t", -1), std::memory_order_release);
        m_ackSession.store((uint32_t)numberOf(v, "session", (double)m_readySession.load()), std::memory_order_release);
        SetEvent(m_ackEvent);
    } else if (type == "state") {
        if (const fxjson::Value *st = v.get("state"))
            m_client->onLearned(head.substr(st->begin, st->end - st->begin));
    } else if (type == "voices") {
        std::vector<VoiceItem> list;
        if (const fxjson::Value *vs = v.get("voices"))
            if (vs->isArr())
                for (auto &x : vs->a)
                    if (x.isObj()) list.push_back(VoiceItem{stringOf(x, "key"), stringOf(x, "label"), stringOf(x, "group")});
        std::lock_guard<std::mutex> g(m_infoLock);
        m_voices = std::move(list);
        m_voicesVersion++;
        m_info.version++;
    } else if (type == "error") {
        addError(stringOf(v, "text"));
    }
}

// ------------------------------------------------------------------------------------------ the log
void SingerLink::logLine(const std::wstring &line) {
    HANDLE f = CreateFileW(m_logPath.c_str(), FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (f == INVALID_HANDLE_VALUE) return;
    SYSTEMTIME t;
    GetLocalTime(&t);
    char stamp[64];
    sprintf_s(stamp, "%04d-%02d-%02d %02d:%02d:%02d,%03d plugin %lu INFO: ", t.wYear, t.wMonth, t.wDay, t.wHour,
              t.wMinute, t.wSecond, t.wMilliseconds, GetCurrentProcessId());
    std::string s = stamp + toUtf8(line) + "\n";
    DWORD n;
    WriteFile(f, s.data(), (DWORD)s.size(), &n, nullptr);
    CloseHandle(f);
}

std::wstring SingerLink::logTail() {
    HANDLE f = CreateFileW(m_logPath.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, 0, nullptr);
    if (f == INVALID_HANDLE_VALUE) return std::wstring();
    LARGE_INTEGER size;
    GetFileSizeEx(f, &size);
    LARGE_INTEGER pos;
    pos.QuadPart = size.QuadPart > 1500 ? size.QuadPart - 1500 : 0;
    SetFilePointerEx(f, pos, nullptr, FILE_BEGIN);
    char buf[1600];
    DWORD got = 0;
    ReadFile(f, buf, sizeof(buf) - 1, &got, nullptr);
    CloseHandle(f);
    std::wstring text = fromUtf8(std::string(buf, got));
    // the last three lines
    std::vector<std::wstring> lines;
    size_t a = 0;
    while (a < text.size()) {
        size_t b = text.find(L'\n', a);
        if (b == std::wstring::npos) b = text.size();
        std::wstring l = text.substr(a, b - a);
        while (!l.empty() && (l.back() == L'\r' || l.back() == L' ')) l.pop_back();
        if (!l.empty()) lines.push_back(l);
        a = b + 1;
    }
    std::wstring out;
    for (size_t i = lines.size() > 3 ? lines.size() - 3 : 0; i < lines.size(); i++) out += lines[i] + L"\n";
    return out;
}

}  // namespace vfs
