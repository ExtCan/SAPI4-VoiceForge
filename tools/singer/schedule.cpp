// schedule.cpp - the plugin's schedule (schedule.h; voiceforge/singer/schedule.py does the same).
#include "schedule.h"

#include <cmath>
#include <cstdlib>
#include <cstring>
#include <new>

namespace vfs {

static const double kPi = 3.14159265358979311600;   // numpy.pi

Edit *Edit::create(int64_t t0, int64_t fade, int64_t n) {
    if (n < 0 || fade < 0) return nullptr;
    int64_t cap = headCapacity(fade, n);
    Edit *e = new (std::nothrow) Edit;
    if (!e) return nullptr;
    size_t total = (size_t)(n + cap);
    float *mem = total ? static_cast<float *>(malloc(total * sizeof(float))) : nullptr;
    if (total && !mem) {
        delete e;
        return nullptr;
    }
    e->t0 = t0;
    e->fade = fade;
    e->n = n;
    e->pcm = mem;
    e->head = mem ? mem + n : nullptr;
    e->headCap = cap;
    return e;
}

void Edit::destroy(Edit *e) {
    if (!e) return;
    free(e->pcm);
    delete e;
}

float crossfadeWeight(int64_t i, int64_t n) {
    // (0.5 - 0.5 * cos(pi * (i + 0.5) / n)) in float64, then float32, as numpy computes it
    return (float)(0.5 - 0.5 * std::cos(kPi * ((double)i + 0.5) / (double)n));
}

void Schedule::read(int64_t t, int64_t n, float *out) const {
    if (n <= 0) return;
    memset(out, 0, (size_t)n * sizeof(float));
    int64_t end = t + n;
    for (int i = 0; i < m_count; i++) {
        const Seg &s = m_seg[i];
        if (s.b <= t) continue;
        if (s.a >= end) break;
        int64_t a = s.a > t ? s.a : t;
        int64_t b = s.b < end ? s.b : end;
        memcpy(out + (a - t), s.src + (a - s.a), (size_t)(b - a) * sizeof(float));
    }
}

void Schedule::unref(Edit *e, Trash &trash) {
    if (--e->refs <= 0) {
        e->refs = 0;
        if (!e->builtin) trash.release(e);
    }
}

void Schedule::clear(int64_t t, Trash &trash) {
    // the segments starting at t or later are a suffix (sorted); the one before may run past t
    while (m_count > 0 && m_seg[m_count - 1].a >= t) {
        Edit *o = m_seg[m_count - 1].owner;
        m_count--;
        unref(o, trash);
    }
    if (m_count > 0 && m_seg[m_count - 1].b > t) m_seg[m_count - 1].b = t;
}

void Schedule::forget(int64_t before, Trash &trash) {
    int drop = 0;
    while (drop < m_count && m_seg[drop].b <= before) drop++;
    if (drop) {
        Edit *gone[kMaxSegments];
        for (int i = 0; i < drop; i++) gone[i] = m_seg[i].owner;
        memmove(m_seg, m_seg + drop, (size_t)(m_count - drop) * sizeof(Seg));
        m_count -= drop;
        for (int i = 0; i < drop; i++) unref(gone[i], trash);
    }
    if (m_count > 0 && m_seg[0].a < before) {
        m_seg[0].src += before - m_seg[0].a;
        m_seg[0].a = before;
    }
}

bool Schedule::apply(Edit *e, int64_t now, bool useNow, Trash &trash) {
    int64_t t0 = e->t0, fade = e->fade, len = e->n;
    const float *p = e->pcm;
    bool silent = (len == 0);                   // an empty edit: the new audio is fade samples of silence
    if (silent) len = fade > 0 ? fade : 0;
    if (useNow && t0 < now) {                   // the part before `now` has played already
        int64_t skip = now - t0;
        if (skip >= len) {
            len = 0;
        } else {
            len -= skip;
            if (!silent) p += skip;
        }
        int64_t f = fade - skip;
        if (f < 64) f = 64;
        fade = len < f ? len : f;
        t0 = now;
    }
    if (fade > len) fade = len;
    if (fade < 0) fade = 0;
    if (fade > e->headCap) fade = e->headCap;   // (headCapacity covers every case)
    float *h = e->head;
    if (fade > 0) {
        read(t0, fade, h);                      // what was planned there
        for (int64_t i = 0; i < fade; i++) {
            float w = crossfadeWeight(i, fade);
            float nw = silent ? 0.0f : p[i];
            h[i] = h[i] * (1.0f - w) + nw * w;
        }
    }
    clear(t0, trash);                           // everything from t0 on is replaced
    int need = (fade > 0 ? 1 : 0) + ((!silent && len > fade) ? 1 : 0);
    if (m_count + need > kMaxSegments) {
        if (e->refs <= 0 && !e->builtin) trash.release(e);
        return false;
    }
    if (fade > 0) {
        m_seg[m_count++] = Seg{t0, t0 + fade, h, e};
        e->refs++;
    }
    if (!silent && len > fade) {
        m_seg[m_count++] = Seg{t0 + fade, t0 + len, p + fade, e};
        e->refs++;
    }
    if (e->refs <= 0 && !e->builtin) trash.release(e);
    return true;
}

}  // namespace vfs
