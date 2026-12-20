// plugin.h - VoiceForge Singer, the VST3 instrument: FL Studio's notes in, the singer's voice out.
//
// One component (processor and controller together: the window reads the plugin's state directly). Every
// audio block it tells the singer what FL Studio did (a `block` message: the transport, the song position,
// the notes) and plays what the singer planned (the schedule, edited by the singer's `edit` messages). It
// reports the singer's lookahead to FL Studio as its latency. docs/SINGER.md has the whole story.
#pragma once
#include <atomic>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "base/source/timer.h"
#include "public.sdk/source/vst/vstsinglecomponenteffect.h"

#include "link.h"
#include "schedule.h"
#include "settings.h"

namespace vfs {

class SingerView;

// What the window shows, in one copy.
struct Snapshot {
    LinkInfo link;
    double reportedLatency = 0.0;    // what FL Studio was told (s)
    bool latencyNotTaken = false;    // FL Studio has not asked for a changed lookahead yet
    bool playing = false;
    bool offline = false;
    uint32_t dropped = 0;            // block messages that did not fit (the singer is stuck)
};

class SingerPlugin : public Steinberg::Vst::SingleComponentEffect,
                     public LinkClient,
                     public Steinberg::ITimerCallback {
public:
    SingerPlugin();
    ~SingerPlugin() override;
    static Steinberg::FUnknown *createInstance(void *) {
        return static_cast<Steinberg::Vst::IAudioProcessor *>(new SingerPlugin);
    }

    // IPluginBase
    Steinberg::tresult PLUGIN_API initialize(Steinberg::FUnknown *context) override;
    Steinberg::tresult PLUGIN_API terminate() override;
    // IComponent
    Steinberg::tresult PLUGIN_API setActive(Steinberg::TBool state) override;
    Steinberg::tresult PLUGIN_API setState(Steinberg::IBStream *state) override;
    Steinberg::tresult PLUGIN_API getState(Steinberg::IBStream *state) override;
    // IAudioProcessor
    Steinberg::tresult PLUGIN_API setBusArrangements(Steinberg::Vst::SpeakerArrangement *inputs,
                                                     Steinberg::int32 numIns,
                                                     Steinberg::Vst::SpeakerArrangement *outputs,
                                                     Steinberg::int32 numOuts) override;
    Steinberg::tresult PLUGIN_API canProcessSampleSize(Steinberg::int32 symbolicSampleSize) override;
    Steinberg::uint32 PLUGIN_API getLatencySamples() override;
    Steinberg::uint32 PLUGIN_API getTailSamples() override;
    Steinberg::tresult PLUGIN_API setupProcessing(Steinberg::Vst::ProcessSetup &setup) override;
    Steinberg::tresult PLUGIN_API setProcessing(Steinberg::TBool state) override;
    Steinberg::tresult PLUGIN_API process(Steinberg::Vst::ProcessData &data) override;
    // IEditController
    Steinberg::IPlugView *PLUGIN_API createView(Steinberg::FIDString name) override;
    // ITimerCallback (the UI thread)
    void onTimer(Steinberg::Timer *timer) override;
    // LinkClient
    std::string helloJson(int rate, uint32_t session, uint64_t &settingsVersion) override;
    void onLearned(const std::string &stateJson) override;

    // --- for the window (the UI thread)
    Settings settings();
    void changeSettings(const Settings &s);
    Snapshot snapshot();
    std::vector<VoiceItem> voices(uint32_t &version) { return m_link->voices(version); }
    void forgetSong();
    void restartSinger();
    void refreshVoices();
    std::wstring logPath() const { return m_link->logPath(); }
    void viewOpened(SingerView *v) { m_view = v; }
    void viewGone(SingerView *v) {
        if (m_view == v) m_view = nullptr;
    }

private:
    static const int kMaxEvents = 1024;
    struct NoteEvent {
        int32_t offset, pitch, velocity;
        bool on;
    };

    std::unique_ptr<SingerLink> m_link;
    Steinberg::Timer *m_timer = nullptr;
    SingerView *m_view = nullptr;

    // settings and learned notes (any thread, under m_lock)
    std::mutex m_lock;
    Settings m_settings;
    uint64_t m_settingsVersion = 1;
    std::string m_learned;                       // the singer's state (JSON), "" = nothing learned
    std::atomic<bool> m_learnedChanged{false};

    // the lookahead reported to FL Studio
    std::atomic<double> m_latencyS{0.75};
    std::atomic<bool> m_latencyAsked{true};
    unsigned long long m_latencyChangedAt = 0;

    // processing (the audio thread, except setup)
    int m_rate = 48000;
    bool m_offlineMode = false;
    int32_t m_cap = 8192;
    std::vector<float> m_mono;
    Schedule m_sched;
    Edit *m_stop[2] = {nullptr, nullptr};        // the fade-outs when FL Studio stops
    int64_t m_T = 0;                             // samples played since this singer session started
    uint32_t m_gen = 0;                          // the singer session this plugin is in step with
    bool m_wasPlaying = false;
    bool m_offlineBroken = false;                // an export stopped waiting for the singer
    std::atomic<bool> m_playing{false};
    std::atomic<bool> m_offlineNow{false};
    bool m_prevPlaying = false, m_fastRender = false;
    long long m_playStartQpc = 0, m_playSamples = 0;
    NoteEvent m_events[kMaxEvents];
    int m_nev = 0;
    char m_frame[1 << 16];

    void runChunk(int32_t off, int32_t k, bool playing, double ppq, double tempo, bool cycle, double loopA,
                  double loopB, bool offline, float **ch, int32_t nch);
    void resetForSession(uint32_t session);
    void applyEdits();
    void fadeOut();
    void setDirty();
    std::string stateJson();
};

}  // namespace vfs
