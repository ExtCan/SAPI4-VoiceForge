// link.h - the singer (python -m voiceforge.singer serve) that the plugin starts, and the messages between
// them (docs/SINGER.md, voiceforge/singer/protocol.py).
//
// Threads: the session thread finds VoiceForge and Python, starts the singer, sends `hello` and then reads
// the singer's messages until the pipe closes; the writer thread sends what the plugin queued (block
// messages from the audio thread, settings and requests from the window) and frees played-out edits; the
// audio thread only uses lock-free queues and atomics (spsc.h).
//
// Sessions: every `hello` starts a new singer session with a number (`session`), which the singer
// repeats in `ready` and the plugin puts in every `block`; the singer ignores blocks of an older session,
// and the plugin drops edits of an older one. So the plugin can start over (a new sample rate, a project
// loaded) without the two ever mixing up their sample counts.
#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "schedule.h"
#include "spsc.h"

namespace vfs {

enum LinkState { kOff = 0, kWaiting, kStarting, kReady, kFailed, kStopped };

struct VoiceItem {
    std::string key, label, group;   // UTF-8
};

// What the window shows (a copy).
struct LinkInfo {
    int state = kOff;
    std::wstring message;            // what it is doing, or what went wrong
    std::wstring folder;             // the VoiceForge folder
    std::wstring python;             // the Python that runs the singer, and where it was found
    bool haveStatus = false;         // the singer's last status:
    std::string voice;
    int notes = 0, phrases = 0, phrasesReady = 0, syllables = 0, late = 0, renderMs = 0;
    double latency = 0.0;            // seconds
    bool autoLatency = true;
    std::string range;               // "C3 to G4" (where the voice sings best), when known
    std::vector<std::string> problems;   // the singer's own (status)
    std::vector<std::string> errors;     // `error` messages, newest last
    uint32_t version = 0;            // changes whenever anything here does
};

class LinkClient {
public:
    virtual ~LinkClient() {}
    // The `hello` message (full JSON) for a new session, and the settings version it carries.
    virtual std::string helloJson(int rate, uint32_t session, uint64_t &settingsVersion) = 0;
    // The learned notes changed (the singer's `state` value, JSON). Reader thread.
    virtual void onLearned(const std::string &stateJson) = 0;
};

class SingerLink : public Trash {
public:
    explicit SingerLink(LinkClient *client);
    ~SingerLink() override;

    // --- control: the UI thread (an export's audio thread may also start it)
    void start(int rate, DWORD delayMs);      // nothing when it runs or is starting
    void stop();                              // `bye`, then ends the process (at most ~3 s)
    void restart(int rate);
    void cancelPending();                     // stops a start that is still waiting out its delay
    void rehello(int rate);                   // a new session: the client's current settings and state
    void setSettings(const std::string &json, uint64_t version);   // the newest settings message
    void send(const std::string &json);       // forget, voices, get_state...
    bool waitReady(DWORD ms);                 // true once ready (false: timed out, failed or stopped)
    LinkInfo info();
    std::vector<VoiceItem> voices(uint32_t &version);
    int state() const { return m_state.load(); }
    std::wstring logPath() const { return m_logPath; }

    // --- the audio thread
    uint32_t readySession() const { return m_readySession.load(std::memory_order_acquire); }
    bool ready() const { return m_state.load(std::memory_order_acquire) == kReady; }
    bool sendFrame(const char *frame, size_t n);   // a whole frame, or false (no room)
    bool popEdit(Edit *&e) { return m_edits.pop(e); }
    void release(Edit *e) override;                // Trash: freed later, off the audio thread
    bool waitAck(uint32_t session, int64_t t, DWORD ms);
    double latency() const { return m_latency.load(); }   // the singer's lookahead (s); 0 before it said
    uint32_t dropped() const { return m_dropped.load(); }

    // Frees what is left in the queues; only when no thread runs (after stop()).
    void drain();

private:
    LinkClient *m_client;
    std::mutex m_ctl;                    // start / stop / rehello
    std::thread m_run, m_writer;
    HANDLE m_cancel, m_wake, m_quit, m_ackEvent, m_readyEvent;
    std::mutex m_procLock;               // the process handles
    HANDLE m_job = nullptr, m_proc = nullptr, m_to = nullptr, m_from = nullptr;
    std::atomic<bool> m_stopping{false};
    std::atomic<int> m_state{kOff};
    std::atomic<uint32_t> m_sessionSent{0}, m_readySession{0}, m_ackSession{0};
    std::atomic<int64_t> m_ackT{-1};
    std::atomic<double> m_latency{0.0};
    std::atomic<uint32_t> m_dropped{0};
    SpscQueue<Edit *> m_edits{4096};      // reader -> audio
    SpscQueue<Edit *> m_trash{8192};      // audio -> writer
    std::vector<Edit *> m_overflow;       // (audio thread, only when m_trash is full)
    SpscBytes m_blocks{1u << 22};         // audio -> writer: block frames
    std::mutex m_outLock;                 // the window's messages
    std::vector<std::string> m_out;
    std::string m_settings;
    uint64_t m_settingsVersion = 0, m_sentSettings = 0;
    std::mutex m_infoLock;
    LinkInfo m_info;
    std::vector<VoiceItem> m_voices;
    uint32_t m_voicesVersion = 0;
    std::wstring m_logPath;
    int m_rate = 48000;

    void run(DWORD delayMs, int rate);
    void writerLoop();
    void readLoop();
    bool readExact(void *buf, size_t n);
    bool writeAll(const std::string &bytes);
    void handle(const std::string &head);
    void setState(int s, const std::wstring &msg);
    void addError(const std::string &text);
    void logLine(const std::wstring &line);
    std::wstring logTail();
    void drainTrash();
    void endProcess(DWORD graceMs);
    void closeHandles();
};

// One frame: u32 header length, u32 payload length (0), the header.
std::string frame(const std::string &json);

}  // namespace vfs
