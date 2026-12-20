// spsc.h - lock-free queues between exactly one producer thread and one consumer thread.
//
// The audio thread must never wait or allocate: it hands block messages to the writer thread through
// SpscBytes, takes the singer's edits from the reader thread through SpscQueue<Edit*> and gives the
// played-out edits back (to be freed off the audio thread) through another SpscQueue<Edit*>.
#pragma once
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

namespace vfs {

// A queue of trivially copyable values; capacity is a power of two.
template <typename T>
class SpscQueue {
public:
    explicit SpscQueue(size_t capacityPow2) : m_buf(capacityPow2), m_mask(capacityPow2 - 1) {}
    SpscQueue(const SpscQueue &) = delete;
    SpscQueue &operator=(const SpscQueue &) = delete;

    bool push(const T &v) {                                  // the producer
        size_t h = m_head.load(std::memory_order_relaxed);
        size_t t = m_tail.load(std::memory_order_acquire);
        if (h - t > m_mask) return false;                    // full
        m_buf[h & m_mask] = v;
        m_head.store(h + 1, std::memory_order_release);
        return true;
    }
    bool pop(T &out) {                                       // the consumer
        size_t t = m_tail.load(std::memory_order_relaxed);
        size_t h = m_head.load(std::memory_order_acquire);
        if (t == h) return false;
        out = m_buf[t & m_mask];
        m_tail.store(t + 1, std::memory_order_release);
        return true;
    }

private:
    std::vector<T> m_buf;
    size_t m_mask;
    alignas(64) std::atomic<size_t> m_head{0};
    alignas(64) std::atomic<size_t> m_tail{0};
};

// A ring of bytes that only ever holds whole messages: write() adds a message entirely or not at all, so
// the consumer always finds complete messages between its read position and the producer's.
class SpscBytes {
public:
    explicit SpscBytes(size_t capacityPow2) : m_buf(capacityPow2), m_mask(capacityPow2 - 1) {}
    SpscBytes(const SpscBytes &) = delete;
    SpscBytes &operator=(const SpscBytes &) = delete;

    bool write(const void *data, size_t n) {                // the producer
        size_t h = m_head.load(std::memory_order_relaxed);
        size_t t = m_tail.load(std::memory_order_acquire);
        if (n > m_buf.size() - (h - t)) return false;        // no room for the whole message
        const char *p = static_cast<const char *>(data);
        size_t at = h & m_mask, first = m_buf.size() - at;
        if (first > n) first = n;
        memcpy(&m_buf[at], p, first);
        memcpy(&m_buf[0], p + first, n - first);
        m_head.store(h + n, std::memory_order_release);
        return true;
    }
    size_t readAll(std::string &out) {                       // the consumer: appends what is there
        size_t t = m_tail.load(std::memory_order_relaxed);
        size_t h = m_head.load(std::memory_order_acquire);
        size_t n = h - t;
        if (!n) return 0;
        size_t at = t & m_mask, first = m_buf.size() - at;
        if (first > n) first = n;
        out.append(&m_buf[at], first);
        out.append(&m_buf[0], n - first);
        m_tail.store(h, std::memory_order_release);
        return n;
    }

private:
    std::vector<char> m_buf;
    size_t m_mask;
    alignas(64) std::atomic<size_t> m_head{0};
    alignas(64) std::atomic<size_t> m_tail{0};
};

}  // namespace vfs
