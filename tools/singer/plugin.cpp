// plugin.cpp - VoiceForge Singer, the VST3 instrument (plugin.h).
#include "plugin.h"

#include <algorithm>
#include <cmath>
#include <cstring>

#include "pluginterfaces/base/ibstream.h"
#include "pluginterfaces/vst/ivstevents.h"
#include "pluginterfaces/vst/ivstprocesscontext.h"

#include "../fantasiax/fxjson.h"
#include "ids.h"
#include "jsonw.h"
#include "view.h"

using namespace Steinberg;
using namespace Steinberg::Vst;

namespace vfs {

static const double kStopFade = 0.01;            // session.STOP_FADE
static const int64_t kStopFadeMax = 4096;        // samples (0.01 s up to 384 kHz)
static const DWORD kStartDelayMs = 1000;         // a plugin list scan opens and closes plugins quickly
static const DWORD kExportReadyMs = 120000;
static const DWORD kExportAckMs = 60000;

SingerPlugin::SingerPlugin() : m_link(new SingerLink(this)) {
    for (auto &s : m_stop) {
        s = Edit::create(0, kStopFadeMax, 0);
        if (s) s->builtin = true;
    }
    m_mono.assign((size_t)m_cap, 0.0f);
}

SingerPlugin::~SingerPlugin() {
    m_link.reset();                              // stops the singer if terminate() did not
    for (auto &s : m_stop) Edit::destroy(s);
}

tresult PLUGIN_API SingerPlugin::initialize(FUnknown *context) {
    tresult r = SingleComponentEffect::initialize(context);
    if (r != kResultOk) return r;
    addEventInput(STR16("Notes"), 1);
    addAudioOutput(STR16("Voice"), SpeakerArr::kStereo);
    m_timer = Timer::create(this, 100);
    return kResultOk;
}

tresult PLUGIN_API SingerPlugin::terminate() {
    if (m_timer) {
        m_timer->stop();
        m_timer->release();
        m_timer = nullptr;
    }
    m_link->stop();
    m_sched.clear(INT64_MIN, *m_link);
    m_link->drain();
    return SingleComponentEffect::terminate();
}

tresult PLUGIN_API SingerPlugin::setActive(TBool state) {
    if (state) {
        m_link->start(m_rate, m_offlineMode ? 0 : kStartDelayMs);
    } else {
        m_link->cancelPending();
        m_sched.clear(INT64_MIN, *m_link);       // (no processing while inactive)
        m_wasPlaying = m_prevPlaying = false;
    }
    return SingleComponentEffect::setActive(state);
}

tresult PLUGIN_API SingerPlugin::setBusArrangements(SpeakerArrangement *inputs, int32 numIns,
                                                   SpeakerArrangement *outputs, int32 numOuts) {
    (void)inputs;
    if (numIns != 0 || numOuts != 1) return kResultFalse;
    if (outputs[0] != SpeakerArr::kStereo && outputs[0] != SpeakerArr::kMono) return kResultFalse;
    if (auto *bus = FCast<AudioBus>(audioOutputs.at(0))) {
        bus->setArrangement(outputs[0]);
        return kResultTrue;
    }
    return kResultFalse;
}

tresult PLUGIN_API SingerPlugin::canProcessSampleSize(int32 symbolicSampleSize) {
    return symbolicSampleSize == kSample32 ? kResultTrue : kResultFalse;
}

uint32 PLUGIN_API SingerPlugin::getLatencySamples() {
    m_latencyAsked = true;
    return (uint32)std::llround(m_latencyS.load() * m_rate);
}

uint32 PLUGIN_API SingerPlugin::getTailSamples() {
    return kInfiniteTail;                        // the singer needs every block, notes or not
}

tresult PLUGIN_API SingerPlugin::setupProcessing(ProcessSetup &setup) {
    tresult r = SingleComponentEffect::setupProcessing(setup);
    int rate = (int)std::llround(setup.sampleRate);
    if (rate < 8000 || rate > 768000) return kResultFalse;
    m_offlineMode = setup.processMode == kOffline;
    m_cap = std::max<int32_t>(1024, std::min<int32_t>(setup.maxSamplesPerBlock, 1 << 16));
    m_mono.assign((size_t)m_cap, 0.0f);
    if (rate != m_rate) {
        m_rate = rate;
        m_link->rehello(rate);                   // a session at the new rate (only when it runs)
    }
    return r;
}

tresult PLUGIN_API SingerPlugin::setProcessing(TBool state) {
    (void)state;
    return kResultOk;
}

// ------------------------------------------------------------------------------------------- process
tresult PLUGIN_API SingerPlugin::process(ProcessData &data) {
    int32 n = data.numSamples;
    if (data.numOutputs < 1 || n <= 0) return kResultOk;     // (a flush: nothing to play)
    AudioBusBuffers &bus = data.outputs[0];
    float **ch = bus.channelBuffers32;
    int32 nch = bus.numChannels;
    if (!ch || nch <= 0) return kResultOk;
    if (data.symbolicSampleSize != kSample32) return kResultFalse;

    ProcessContext *ctx = data.processContext;
    uint32 st = ctx ? ctx->state : 0;
    bool playing = (st & ProcessContext::kPlaying) != 0;
    double ppq = (st & ProcessContext::kProjectTimeMusicValid) ? ctx->projectTimeMusic : NAN;
    double tempo = ((st & ProcessContext::kTempoValid) && ctx->tempo > 0) ? ctx->tempo : 120.0;
    bool cycle = (st & ProcessContext::kCycleActive) && (st & ProcessContext::kCycleValid) &&
                 ctx->cycleEndMusic > ctx->cycleStartMusic;
    double loopA = cycle ? ctx->cycleStartMusic : 0.0, loopB = cycle ? ctx->cycleEndMusic : 0.0;
    m_playing.store(playing);

    m_nev = 0;
    if (IEventList *ev = data.inputEvents) {
        int32 count = ev->getEventCount();
        for (int32 i = 0; i < count && m_nev < kMaxEvents; i++) {
            Event e;
            if (ev->getEvent(i, e) != kResultOk) continue;
            int32_t off = std::max<int32_t>(0, std::min<int32_t>(e.sampleOffset, n - 1));
            if (e.type == Event::kNoteOnEvent) {
                int vel = (int)std::lround(e.noteOn.velocity * 127.0f);
                m_events[m_nev++] = NoteEvent{off, e.noteOn.pitch, std::max(1, std::min(127, vel)), true};
            } else if (e.type == Event::kNoteOffEvent) {
                m_events[m_nev++] = NoteEvent{off, e.noteOff.pitch, 0, false};
            }
        }
    }

    // an export that FL Studio does not mark as one (it renders much faster than real time) is treated as one
    if (playing && !m_prevPlaying) {
        LARGE_INTEGER q;
        QueryPerformanceCounter(&q);
        m_playStartQpc = q.QuadPart;
        m_playSamples = 0;
        m_fastRender = false;
    }
    if (!playing) m_fastRender = false;
    if (playing && !m_offlineMode && !m_fastRender) {
        m_playSamples += n;
        LARGE_INTEGER q, f;
        QueryPerformanceCounter(&q);
        QueryPerformanceFrequency(&f);
        double wall = (double)(q.QuadPart - m_playStartQpc) / (double)f.QuadPart;
        if ((double)m_playSamples / m_rate - wall > 1.5) m_fastRender = true;
    }
    m_prevPlaying = playing;
    bool offline = m_offlineMode || m_fastRender;
    m_offlineNow.store(offline);

    for (int32 done = 0; done < n;) {
        int32 k = std::min<int32>(n - done, m_cap);
        double p = std::isfinite(ppq) ? ppq + (double)done / m_rate * tempo / 60.0 : NAN;
        runChunk(done, k, playing, p, tempo, cycle, loopA, loopB, offline, ch, nch);
        done += k;
    }

    bool silent = true;
    for (int32 c = 0; c < nch && silent; c++) {
        if (!ch[c]) continue;
        for (int32 i = 0; i < n; i++)
            if (ch[c][i] != 0.0f) {
                silent = false;
                break;
            }
    }
    bus.silenceFlags = silent ? ((nch >= 64) ? ~0ull : ((1ull << nch) - 1)) : 0;
    return kResultOk;
}

void SingerPlugin::runChunk(int32_t off, int32_t k, bool playing, double ppq, double tempo, bool cycle,
                            double loopA, double loopB, bool offline, float **ch, int32_t nch) {
    uint32_t rs = m_link->readySession();
    if (rs != m_gen) resetForSession(rs);
    // an export waits for the singer to be ready (it may start before any window opened)
    if (offline && !m_offlineBroken) {
        int s = m_link->state();
        if (s == kOff) m_link->start(m_rate, 0);
        if (m_link->state() != kReady && m_link->state() != kFailed) {
            if (!m_link->waitReady(kExportReadyMs)) m_offlineBroken = true;
            rs = m_link->readySession();
            if (rs != m_gen) resetForSession(rs);
        }
    }
    // the block, to the singer
    bool sent = false;
    if (m_link->ready() && m_link->readySession() == m_gen) {
        FixedText j(m_frame + 8, sizeof(m_frame) - 8);
        j.raw("{\"type\":\"block\",\"session\":");
        j.num((int64_t)m_gen);
        j.raw(",\"t\":");
        j.num(m_T);
        j.raw(",\"n\":");
        j.num((int64_t)k);
        j.raw(playing ? ",\"playing\":true,\"ppq\":" : ",\"playing\":false,\"ppq\":");
        if (playing && std::isfinite(ppq)) j.num(ppq);
        else j.raw("null");
        j.raw(",\"tempo\":");
        j.num(tempo);
        j.raw(offline ? ",\"offline\":true,\"events\":[" : ",\"offline\":false,\"events\":[");
        bool first = true;
        for (int i = 0; i < m_nev; i++) {
            const NoteEvent &e = m_events[i];
            if (e.offset < off || e.offset >= off + k) continue;
            j.raw(first ? "[\"" : ",[\"");
            first = false;
            j.raw(e.on ? "on\"," : "off\",");
            j.num((int64_t)(e.offset - off));
            j.raw(",");
            j.num((int64_t)e.pitch);
            j.raw(",");
            j.num((int64_t)e.velocity);
            j.raw("]");
        }
        j.raw("]");
        if (cycle && playing) {
            j.raw(",\"loop\":[");
            j.num(loopA);
            j.raw(",");
            j.num(loopB);
            j.raw("]");
        }
        j.raw("}");
        if (j.ok()) {
            uint32_t hl = (uint32_t)j.size(), pl = 0;
            memcpy(m_frame, &hl, 4);
            memcpy(m_frame + 4, &pl, 4);
            sent = m_link->sendFrame(m_frame, 8 + hl);
        }
    }
    // its edits (an export waits for all of this block's)
    if (sent && offline && !m_offlineBroken) {
        if (!m_link->waitAck(m_gen, m_T, kExportAckMs)) m_offlineBroken = true;
    }
    applyEdits();
    if (m_wasPlaying && !playing) fadeOut();
    m_wasPlaying = playing;
    if (!playing) m_offlineBroken = false;
    // play
    float *mono = m_mono.data();
    m_sched.read(m_T, k, mono);
    for (int32_t c = 0; c < nch; c++)
        if (ch[c]) memcpy(ch[c] + off, mono, (size_t)k * sizeof(float));
    m_sched.forget(m_T + k, *m_link);
    m_T += k;
}

void SingerPlugin::resetForSession(uint32_t session) {
    m_sched.clear(INT64_MIN, *m_link);
    m_T = 0;
    m_gen = session;
    m_offlineBroken = false;
}

void SingerPlugin::applyEdits() {
    Edit *e;
    while (m_link->popEdit(e)) {
        if (e->gen != m_gen) {
            m_link->release(e);                  // from an earlier session
            continue;
        }
        m_sched.apply(e, m_T, true, *m_link);
    }
}

void SingerPlugin::fadeOut() {
    int64_t fade = (int64_t)(kStopFade * m_rate);
    Edit *s = nullptr;
    for (Edit *x : m_stop)
        if (x && x->refs == 0 && !s) s = x;
    if (s && fade <= s->headCap) {
        s->t0 = m_T;
        s->fade = fade;
        s->n = 0;
        m_sched.apply(s, 0, false, *m_link);
        m_sched.clear(m_T + fade, *m_link);
    } else {
        m_sched.clear(m_T, *m_link);
    }
}

// ------------------------------------------------------------------------------------------- the singer
std::string SingerPlugin::helloJson(int rate, uint32_t session, uint64_t &settingsVersion) {
    std::lock_guard<std::mutex> g(m_lock);
    settingsVersion = m_settingsVersion;
    std::string o = "{\"type\":\"hello\",\"v\":1,\"rate\":" + std::to_string(rate) +
                    ",\"session\":" + std::to_string(session) + ",\"settings\":" + m_settings.toJson() +
                    ",\"state\":" + (m_learned.empty() ? std::string("{}") : m_learned) + "}";
    return o;
}

void SingerPlugin::onLearned(const std::string &stateJson) {
    {
        std::lock_guard<std::mutex> g(m_lock);
        if (stateJson == m_learned) return;
        m_learned = stateJson;
    }
    m_learnedChanged = true;
}

void SingerPlugin::onTimer(Timer *) {
    // a new lookahead from the singer goes to FL Studio while it is stopped
    double lat = m_link->latency();
    if (lat > 0 && m_link->ready() && !m_playing.load() && std::fabs(lat - m_latencyS.load()) > 1e-9) {
        m_latencyS = lat;
        m_latencyAsked = false;
        m_latencyChangedAt = GetTickCount64();
        if (componentHandler) componentHandler->restartComponent(kLatencyChanged);
    }
    if (m_learnedChanged.exchange(false)) setDirty();
    if (m_view) m_view->tick();
}

void SingerPlugin::setDirty() {
    if (!componentHandler) return;
    FUnknownPtr<IComponentHandler2> h2(componentHandler);
    if (h2) h2->setDirty(true);
}

// ------------------------------------------------------------------------------------------- the window
Settings SingerPlugin::settings() {
    std::lock_guard<std::mutex> g(m_lock);
    return m_settings;
}

void SingerPlugin::changeSettings(const Settings &s) {
    std::string json;
    uint64_t v;
    {
        std::lock_guard<std::mutex> g(m_lock);
        if (s == m_settings) return;
        m_settings = s;
        v = ++m_settingsVersion;
        json = "{\"type\":\"settings\",\"settings\":" + s.toJson() + "}";
    }
    m_link->setSettings(json, v);
    setDirty();
}

Snapshot SingerPlugin::snapshot() {
    Snapshot s;
    s.link = m_link->info();
    s.reportedLatency = m_latencyS.load();
    s.latencyNotTaken = !m_latencyAsked.load() && GetTickCount64() - m_latencyChangedAt > 2000;
    s.playing = m_playing.load();
    s.offline = m_offlineNow.load();
    s.dropped = m_link->dropped();
    return s;
}

void SingerPlugin::forgetSong() {
    {
        std::lock_guard<std::mutex> g(m_lock);
        m_learned.clear();
    }
    m_link->send("{\"type\":\"forget\"}");
    setDirty();
}

void SingerPlugin::restartSinger() { m_link->restart(m_rate); }

void SingerPlugin::refreshVoices() { m_link->send("{\"type\":\"voices\",\"engines\":true}"); }

// ------------------------------------------------------------------------------------------- state
std::string SingerPlugin::stateJson() {
    Snapshot snap = snapshot();
    std::lock_guard<std::mutex> g(m_lock);
    std::string o = "{\"format\":";
    jsonString(o, VFS_NAME);
    o += ",\"v\":" + std::to_string(VFS_STATE_VERSION) + ",\"plugin\":";
    jsonString(o, VFS_VERSION);
    o += ",\"settings\":" + m_settings.toJson();
    o += ",\"learned\":" + (m_learned.empty() ? std::string("null") : m_learned);
    o += ",\"latency\":" + jsonNumber(m_latencyS.load());
    // for information only (the test host reads it; loading ignores it)
    const LinkInfo &i = snap.link;
    static const char *names[] = {"off", "waiting", "starting", "ready", "failed", "stopped"};
    o += ",\"status\":{\"singer\":";
    jsonString(o, names[std::max(0, std::min(5, i.state))]);
    o += ",\"message\":";
    jsonString(o, toUtf8(i.message));
    o += ",\"session\":" + std::to_string(m_link->readySession());
    o += ",\"notes\":" + std::to_string(i.notes) + ",\"phrases\":" + std::to_string(i.phrases) +
         ",\"phrases_ready\":" + std::to_string(i.phrasesReady) + ",\"syllables\":" + std::to_string(i.syllables) +
         ",\"late\":" + std::to_string(i.late) + ",\"singer_latency\":" + jsonNumber(i.latency) +
         ",\"latency_taken\":" + (snap.latencyNotTaken ? "false" : "true") +
         ",\"dropped\":" + std::to_string(snap.dropped) + ",\"errors\":[";
    for (size_t k = 0; k < i.errors.size(); k++) {
        if (k) o += ',';
        jsonString(o, i.errors[k]);
    }
    o += "]}}";
    return o;
}

tresult PLUGIN_API SingerPlugin::getState(IBStream *state) {
    if (!state) return kInvalidArgument;
    std::string json = stateJson();
    uint32_t hdr[2] = {VFS_STATE_VERSION, (uint32_t)json.size()};
    int32 n = 0;
    if (state->write((void *)VFS_STATE_MAGIC, 4, &n) != kResultOk || n != 4) return kResultFalse;
    if (state->write(hdr, 8, &n) != kResultOk || n != 8) return kResultFalse;
    if (state->write((void *)json.data(), (int32)json.size(), &n) != kResultOk || n != (int32)json.size())
        return kResultFalse;
    return kResultOk;
}

tresult PLUGIN_API SingerPlugin::setState(IBStream *state) {
    if (!state) return kInvalidArgument;
    char magic[4];
    uint32_t hdr[2];
    int32 n = 0;
    if (state->read(magic, 4, &n) != kResultOk || n != 4 || memcmp(magic, VFS_STATE_MAGIC, 4) != 0) return kResultFalse;
    if (state->read(hdr, 8, &n) != kResultOk || n != 8) return kResultFalse;
    if (hdr[1] > (64u << 20)) return kResultFalse;
    std::string json(hdr[1], '\0');
    if (hdr[1] && (state->read(&json[0], (int32)hdr[1], &n) != kResultOk || n != (int32)hdr[1])) return kResultFalse;
    fxjson::Value v;
    std::string err;
    if (!fxjson::Parse(json, v, err) || !v.isObj()) return kResultFalse;
    Settings s;
    if (const fxjson::Value *x = v.get("settings")) s.fromJson(*x);
    std::string learned;
    if (const fxjson::Value *x = v.get("learned"))
        if (x->isObj()) learned = json.substr(x->begin, x->end - x->begin);
    {
        std::lock_guard<std::mutex> g(m_lock);
        m_settings = s;
        ++m_settingsVersion;
        m_learned = learned;
    }
    if (const fxjson::Value *x = v.get("latency"))
        if (x->isNum() && x->n > 0 && x->n <= 2.0 && !m_playing.load()) m_latencyS = x->n;
    m_link->rehello(m_rate);                     // a running singer starts over with these (else: at its start)
    if (m_view) m_view->settingsChanged();
    return kResultOk;
}

// ------------------------------------------------------------------------------------------- the window
IPlugView *PLUGIN_API SingerPlugin::createView(FIDString name) {
    if (name && strcmp(name, ViewType::kEditor) == 0) return new SingerView(this);
    return nullptr;
}

}  // namespace vfs
