// fxjson.h - a small strict JSON reader for FantasiaX.json (RFC 8259 subset: no comments).
//
// Values keep the byte span [begin, end) of their source text, so a sub-tree such as a mode's
// "chain" array can be handed verbatim to the effect library (fx_chain_create takes the same JSON
// that voiceforge.fx.chain_to_json writes; ARCHITECTURE.md section 10).
#pragma once
#include <string>
#include <vector>
#include <utility>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>

namespace fxjson {

struct Value {
    enum Type { Null, Bool, Num, Str, Arr, Obj };
    Type t = Null;
    bool b = false;
    double n = 0;
    std::string s;                                       // UTF-8
    std::vector<Value> a;
    std::vector<std::pair<std::string, Value>> o;
    size_t begin = 0, end = 0;                           // source span

    const Value *get(const char *key) const {
        if (t != Obj) return nullptr;
        for (auto &kv : o) if (kv.first == key) return &kv.second;
        return nullptr;
    }
    bool isStr() const { return t == Str; }
    bool isNum() const { return t == Num; }
    bool isArr() const { return t == Arr; }
    bool isObj() const { return t == Obj; }
};

class Parser {
public:
    Parser(const std::string &text) : m_s(text) {}
    bool parse(Value &out, std::string &err) {
        m_p = 0;
        skipWs();
        if (!value(out, 0)) { err = m_err; return false; }
        skipWs();
        if (m_p != m_s.size()) { err = at("trailing characters after the JSON value"); return false; }
        return true;
    }

private:
    const std::string &m_s;
    size_t m_p = 0;
    std::string m_err;

    std::string at(const char *what) const {
        size_t line = 1, col = 1;
        for (size_t i = 0; i < m_p && i < m_s.size(); i++) { if (m_s[i] == '\n') { line++; col = 1; } else col++; }
        return std::string(what) + " (line " + std::to_string(line) + ", column " + std::to_string(col) + ")";
    }
    bool fail(const char *what) { if (m_err.empty()) m_err = at(what); return false; }
    void skipWs() { while (m_p < m_s.size() && (m_s[m_p] == ' ' || m_s[m_p] == '\t' || m_s[m_p] == '\r' || m_s[m_p] == '\n')) m_p++; }
    bool lit(const char *w) {
        size_t n = strlen(w);
        if (m_s.compare(m_p, n, w) != 0) return false;
        m_p += n; return true;
    }

    bool value(Value &v, int depth) {
        if (depth > 64) return fail("JSON nested too deeply");
        if (m_p >= m_s.size()) return fail("unexpected end of JSON");
        v.begin = m_p;
        char c = m_s[m_p];
        bool ok;
        if (c == '{') ok = object(v, depth);
        else if (c == '[') ok = array(v, depth);
        else if (c == '"') { v.t = Value::Str; ok = string(v.s); }
        else if (c == 't') { ok = lit("true") || fail("bad literal"); v.t = Value::Bool; v.b = true; }
        else if (c == 'f') { ok = lit("false") || fail("bad literal"); v.t = Value::Bool; v.b = false; }
        else if (c == 'n') { ok = lit("null") || fail("bad literal"); v.t = Value::Null; }
        else ok = number(v);
        v.end = m_p;
        return ok;
    }

    bool number(Value &v) {
        size_t st = m_p;
        if (m_p < m_s.size() && m_s[m_p] == '-') m_p++;
        if (m_p >= m_s.size() || !isdigit((unsigned char)m_s[m_p])) return fail("expected a value");
        while (m_p < m_s.size() && (isdigit((unsigned char)m_s[m_p]) || strchr(".eE+-", m_s[m_p]))) m_p++;
        std::string t = m_s.substr(st, m_p - st);
        char *e = nullptr;
        v.n = strtod(t.c_str(), &e);
        if (!e || *e) return fail("bad number");
        v.t = Value::Num;
        return true;
    }

    static void putUtf8(std::string &o, unsigned cp) {
        if (cp < 0x80) o += (char)cp;
        else if (cp < 0x800) { o += (char)(0xC0 | (cp >> 6)); o += (char)(0x80 | (cp & 0x3F)); }
        else if (cp < 0x10000) { o += (char)(0xE0 | (cp >> 12)); o += (char)(0x80 | ((cp >> 6) & 0x3F)); o += (char)(0x80 | (cp & 0x3F)); }
        else { o += (char)(0xF0 | (cp >> 18)); o += (char)(0x80 | ((cp >> 12) & 0x3F)); o += (char)(0x80 | ((cp >> 6) & 0x3F)); o += (char)(0x80 | (cp & 0x3F)); }
    }
    bool hex4(unsigned &u) {
        if (m_p + 4 > m_s.size()) return fail("bad \\u escape");
        u = 0;
        for (int i = 0; i < 4; i++) {
            char c = m_s[m_p++];
            u <<= 4;
            if (c >= '0' && c <= '9') u |= c - '0';
            else if (c >= 'a' && c <= 'f') u |= c - 'a' + 10;
            else if (c >= 'A' && c <= 'F') u |= c - 'A' + 10;
            else return fail("bad \\u escape");
        }
        return true;
    }
    bool string(std::string &o) {
        m_p++;                                           // opening quote
        while (m_p < m_s.size()) {
            unsigned char c = (unsigned char)m_s[m_p++];
            if (c == '"') return true;
            if (c < 0x20) return fail("control character in a JSON string");
            if (c != '\\') { o += (char)c; continue; }
            if (m_p >= m_s.size()) break;
            char e = m_s[m_p++];
            switch (e) {
            case '"': o += '"'; break;
            case '\\': o += '\\'; break;
            case '/': o += '/'; break;
            case 'b': o += '\b'; break;
            case 'f': o += '\f'; break;
            case 'n': o += '\n'; break;
            case 'r': o += '\r'; break;
            case 't': o += '\t'; break;
            case 'u': {
                unsigned u;
                if (!hex4(u)) return false;
                if (u >= 0xD800 && u < 0xDC00 && m_p + 6 <= m_s.size() && m_s[m_p] == '\\' && m_s[m_p + 1] == 'u') {
                    m_p += 2;
                    unsigned lo;
                    if (!hex4(lo)) return false;
                    if (lo >= 0xDC00 && lo < 0xE000) u = 0x10000 + ((u - 0xD800) << 10) + (lo - 0xDC00);
                    else { putUtf8(o, 0xFFFD); u = lo; }
                }
                putUtf8(o, u);
                break;
            }
            default: return fail("bad escape in a JSON string");
            }
        }
        return fail("unterminated JSON string");
    }
    bool array(Value &v, int depth) {
        v.t = Value::Arr;
        m_p++;
        skipWs();
        if (m_p < m_s.size() && m_s[m_p] == ']') { m_p++; return true; }
        for (;;) {
            skipWs();
            Value item;
            if (!value(item, depth + 1)) return false;
            v.a.push_back(std::move(item));
            skipWs();
            if (m_p >= m_s.size()) return fail("unterminated JSON array");
            if (m_s[m_p] == ',') { m_p++; continue; }
            if (m_s[m_p] == ']') { m_p++; return true; }
            return fail("expected , or ] in a JSON array");
        }
    }
    bool object(Value &v, int depth) {
        v.t = Value::Obj;
        m_p++;
        skipWs();
        if (m_p < m_s.size() && m_s[m_p] == '}') { m_p++; return true; }
        for (;;) {
            skipWs();
            if (m_p >= m_s.size() || m_s[m_p] != '"') return fail("expected a key in a JSON object");
            std::string key;
            if (!string(key)) return false;
            skipWs();
            if (m_p >= m_s.size() || m_s[m_p] != ':') return fail("expected : in a JSON object");
            m_p++;
            skipWs();
            Value item;
            if (!value(item, depth + 1)) return false;
            v.o.emplace_back(std::move(key), std::move(item));
            skipWs();
            if (m_p >= m_s.size()) return fail("unterminated JSON object");
            if (m_s[m_p] == ',') { m_p++; continue; }
            if (m_s[m_p] == '}') { m_p++; return true; }
            return fail("expected , or } in a JSON object");
        }
    }
};

inline bool Parse(const std::string &text, Value &out, std::string &err) {
    Parser p(text);
    return p.parse(out, err);
}

}  // namespace fxjson
