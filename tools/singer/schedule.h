// schedule.h - what the plugin will play at each sample, and the singer's edits to it.
//
// The same arithmetic as voiceforge/singer/schedule.py (Schedule.apply / read / forget / clear), sample for
// sample, so the singer always knows what the plugin plays (docs/SINGER.md). An edit says: "from sample t0
// on, play these samples instead, cross-fading from what was planned over the first `fade` samples; silence
// after them". Python keeps one buffer; here the schedule is a short list of segments that point into the
// edits' own samples, so applying an edit on the audio thread costs only its cross-fade: no allocation and
// no copy of a long learned phrase.
#pragma once
#include <cstdint>

namespace vfs {

// One edit from the singer (or the plugin's own fade-out when FL Studio stops). Made and freed off the
// audio thread (Edit::create / Edit::destroy); the audio thread only fills `head` and counts `refs`.
struct Edit {
    int64_t t0 = 0;              // first sample it changes
    int64_t fade = 0;            // cross-fade length (samples)
    int64_t n = 0;               // samples in pcm; 0 = fade out to silence over `fade`
    float *pcm = nullptr;        // n samples
    float *head = nullptr;       // headCap samples: the cross-faded start, written when it is applied
    int64_t headCap = 0;
    uint32_t gen = 0;            // the singer session that sent it (an older one's edits are dropped)
    int refs = 0;                // segments that play it (audio thread only)
    bool builtin = false;        // owned by the plugin and reused (never freed through Trash)
    char how[12] = {0};          // the singer's splice kind, for the log

    // The head buffer that any application of this edit can need (skipping a past part can lengthen the
    // cross-fade to 64 samples, never past the samples there are).
    static int64_t headCapacity(int64_t fade, int64_t n) {
        if (fade < 0) fade = 0;
        if (n == 0) return fade;
        int64_t c = fade > 64 ? fade : 64;
        return c < n ? c : n;
    }
    static Edit *create(int64_t t0, int64_t fade, int64_t n);   // pcm left uninitialised; nullptr if no memory
    static void destroy(Edit *e);
};

// Where edits go once nothing plays them any more.
class Trash {
public:
    virtual ~Trash() {}
    virtual void release(Edit *e) = 0;
};

// Weight of the new audio at sample i of an n-sample cross-fade: a raised cosine from 0 to 1
// (schedule.crossfade_weights).
float crossfadeWeight(int64_t i, int64_t n);

class Schedule {
public:
    static const int kMaxSegments = 256;

    // What plays at samples [t, t + n): silence where nothing is planned.
    void read(int64_t t, int64_t n, float *out) const;
    // Schedule.apply(e, now): with useNow, the part before `now` has played already and is skipped (the
    // cross-fade then starts at `now`, at least 64 samples long). Returns false when there was no room
    // for its segments (it is released, nothing changes).
    bool apply(Edit *e, int64_t now, bool useNow, Trash &trash);
    // Drop what plays before sample `before` (the past).
    void forget(int64_t before, Trash &trash);
    // Nothing planned from sample t on.
    void clear(int64_t t, Trash &trash);
    int segments() const { return m_count; }
    int64_t stop() const { return m_count ? m_seg[m_count - 1].b : 0; }

private:
    struct Seg {
        int64_t a, b;            // samples [a, b)
        const float *src;        // the sample at a
        Edit *owner;
    };
    Seg m_seg[kMaxSegments];     // sorted by a, not overlapping
    int m_count = 0;
    void unref(Edit *e, Trash &trash);
};

}  // namespace vfs
