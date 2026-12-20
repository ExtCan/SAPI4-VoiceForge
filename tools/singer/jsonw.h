// jsonw.h - writing JSON (the messages to the singer, the plugin's saved state) and UTF-8 / UTF-16 helpers.
//
// Numbers use std::to_chars (shortest form that reads back exactly, never locale-dependent, no
// allocation), so the audio thread can write a block message into a fixed buffer.
#pragma once
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <string>

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

namespace vfs {

// A fixed-size text buffer for the audio thread: appends never allocate, and `ok` turns false when it is full.
class FixedText {
public:
    FixedText(char *buf, size_t cap) : m_b(buf), m_cap(cap) {}
    void raw(const char *s) { raw(s, strlen(s)); }
    void raw(const char *s, size_t n) {
        if (!m_ok || m_n + n > m_cap) { m_ok = false; return; }
        memcpy(m_b + m_n, s, n);
        m_n += n;
    }
    void num(int v) { num((int64_t)v); }
    void num(int64_t v) {
        char t[32];
        auto r = std::to_chars(t, t + sizeof(t), v);
        raw(t, (size_t)(r.ptr - t));
    }
    void num(double v) {
        if (!std::isfinite(v)) { raw("null"); return; }
        char t[40];
        auto r = std::to_chars(t, t + sizeof(t), v);
        raw(t, (size_t)(r.ptr - t));
    }
    size_t size() const { return m_n; }
    bool ok() const { return m_ok; }
    char *data() { return m_b; }

private:
    char *m_b;
    size_t m_cap;
    size_t m_n = 0;
    bool m_ok = true;
};

// JSON string literal (with quotes) of UTF-8 text: everything outside printable ASCII is escaped, as
// Python's json.dumps(ensure_ascii=True) does.
inline void jsonString(std::string &o, const std::string &s) {
    static const char *hex = "0123456789abcdef";
    o += '"';
    size_t i = 0;
    while (i < s.size()) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"') { o += "\\\""; i++; continue; }
        if (c == '\\') { o += "\\\\"; i++; continue; }
        if (c >= 0x20 && c < 0x7F) { o += (char)c; i++; continue; }
        unsigned cp;
        size_t len = 1;
        if (c < 0x80) cp = c;
        else if ((c & 0xE0) == 0xC0 && i + 1 < s.size()) { cp = ((c & 0x1F) << 6) | (s[i + 1] & 0x3F); len = 2; }
        else if ((c & 0xF0) == 0xE0 && i + 2 < s.size()) {
            cp = ((c & 0x0F) << 12) | ((s[i + 1] & 0x3F) << 6) | (s[i + 2] & 0x3F);
            len = 3;
        } else if ((c & 0xF8) == 0xF0 && i + 3 < s.size()) {
            cp = ((c & 0x07) << 18) | ((s[i + 1] & 0x3F) << 12) | ((s[i + 2] & 0x3F) << 6) | (s[i + 3] & 0x3F);
            len = 4;
        } else cp = 0xFFFD;
        i += len;
        auto u4 = [&](unsigned u) {
            o += "\\u";
            o += hex[(u >> 12) & 15]; o += hex[(u >> 8) & 15]; o += hex[(u >> 4) & 15]; o += hex[u & 15];
        };
        if (cp == '\n') o += "\\n";
        else if (cp == '\r') o += "\\r";
        else if (cp == '\t') o += "\\t";
        else if (cp >= 0x10000) {
            cp -= 0x10000;
            u4(0xD800 + (cp >> 10));
            u4(0xDC00 + (cp & 0x3FF));
        } else u4(cp);
    }
    o += '"';
}

inline std::string jsonString(const std::string &s) {
    std::string o;
    jsonString(o, s);
    return o;
}

inline std::string jsonNumber(double v) {
    if (!std::isfinite(v)) return "null";
    char t[40];
    auto r = std::to_chars(t, t + sizeof(t), v);
    return std::string(t, r.ptr);
}

inline std::string toUtf8(const std::wstring &w) {
    if (w.empty()) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    std::string s((size_t)n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), &s[0], n, nullptr, nullptr);
    return s;
}

inline std::wstring fromUtf8(const std::string &s) {
    if (s.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    std::wstring w((size_t)n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), &w[0], n);
    return w;
}

}  // namespace vfs
