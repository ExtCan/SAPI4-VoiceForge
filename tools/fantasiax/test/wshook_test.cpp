// wshook_test.cpp - how Fantasia X picks the Microsoft reader's phones of each utterance (wshook.cpp,
// compiled with WSHOOK_TEST), without the engine: records pushed as the engine would make them, then taken
// as the audio proxy takes them at UnClaim. Prints one line per check; exit code 0 when all pass.
// Built by build_probe.cmd (32-bit, like Fantasia X); run by tests/test_wavesynth_live.py.
#define NOMINMAX
#include "../wshook.h"
#include <stdio.h>
#include <string.h>
#include <string>
#include <vector>

void WsHookTestPush(void *backend, const unsigned char *rec, int nout);
long WsHookTestQueued(void *backend);

struct Ph { const char *name; int nout; };
typedef std::vector<Ph> Line;
static int g_fail = 0;

static void Check(bool ok, const char *what, const std::string &detail = std::string()) {
    printf("%s %s%s%s\n", ok ? "ok  " : "FAIL", what, detail.empty() ? "" : ": ", detail.c_str());
    if (!ok) g_fail++;
}

static void Push(void *backend, const Line &l) {
    for (const Ph &p : l) {
        unsigned char r[WSHOOK_RECORD_BYTES];
        memset(r, 0xCD, sizeof r);                  // what the engine's memory held: not read
        size_t k = strlen(p.name);
        memcpy(r, p.name, k);
        r[k] = 0;
        short unit = strncmp(p.name, "SIL", 3) == 0 ? 0 : 7;
        int n = 0;
        memcpy(r + 0x10, &unit, 2);
        memcpy(r + 0x18, &n, 4);
        WsHookTestPush(backend, r, p.nout);
    }
}

static long long Sum(const Line &l) { long long s = 0; for (auto &p : l) s += p.nout; return s; }

// the engine's bookmarks of a line: at the start of each phone (not at its end)
static std::vector<long long> Marks(const Line &l) {
    std::vector<long long> m;
    long long s = 0;
    for (auto &p : l) { m.push_back(s); s += p.nout; }
    return m;
}

static std::string Names(const Line &l) {
    std::string s;
    for (auto &p : l) s += std::string(s.empty() ? "" : " ") + p.name + ":" + std::to_string(p.nout);
    return s;
}

static std::string Names(const std::vector<unsigned char> &recs, const std::vector<int> &nout) {
    std::string s;
    for (size_t i = 0; i < nout.size(); i++)
        s += std::string(s.empty() ? "" : " ") + (const char *)&recs[i * WSHOOK_RECORD_BYTES] + ":" + std::to_string(nout[i]);
    return s;
}

// takes the utterance of n samples with these marks; "" when none was found (why in *why)
static std::string Take(const void *owner, long long n, const std::vector<long long> &marks, std::string *why = nullptr) {
    std::vector<unsigned char> recs;
    std::vector<int> nout;
    std::string w;
    if (!WsHookTake(owner, n, marks, recs, nout, w)) { if (why) *why = w; return std::string(); }
    return Names(recs, nout);
}

static Line Cat(const Line &a, const Line &b) { Line r(a); r.insert(r.end(), b.begin(), b.end()); return r; }

int main() {
    // lines as Microsoft Sam makes them (phone, samples at 22050 Hz): every sentence ends with the same
    // two pauses, which is what makes runs across two lines add up
    const Line X = { { "SIL", 330 }, { "HH", 1102 }, { "EH1", 2450 }, { "L", 1210 }, { "OW1", 4410 }, { "SIL", 330 }, { "SIL", 7938 } };
    const Line Y = { { "SIL", 330 }, { "SIL", 330 }, { "AY1", 4396 }, { "AE1", 1495 }, { "M", 2068 }, { "F", 1702 }, { "AY1", 5571 },
                     { "N", 5321 }, { "SIL", 330 }, { "SIL", 7938 } };
    const Line STOPPED = { { "ER1", 3499 }, { "D", 1564 }, { "Z", 1025 }, { "AE1", 1742 }, { "AO1", 3995 }, { "L", 6868 },
                           { "SIL", 330 }, { "SIL", 7938 } };          // the end of a line stopped by AudioReset
    const Line Z = { { "SIL", 330 }, { "G", 1590 }, { "UH0", 2125 }, { "D", 1301 }, { "B", 1203 }, { "AY1", 10331 }, { "SIL", 330 }, { "SIL", 7938 } };
    int A = 0, C = 0, D = 0;                       // three Wave Synth audio proxies
    void *B1 = (void *)0x1000, *B2 = (void *)0x2000, *B3 = (void *)0x3000, *B4 = (void *)0x4000, *B5 = (void *)0x5000;
    WsHookOpen(&A);
    WsHookOpen(&C);
    WsHookOpen(&D);

    // 1. a line, then its engine's queue belongs to the proxy
    Push(B1, X);
    Check(Take(&A, Sum(X), Marks(X)) == Names(X), "a line is taken whole");
    Check(WsHookTestQueued(B1) == 0, "nothing is left of it");

    // 2. the next line after a stop: the stopped line's end came after the Flush and is first in the queue. A
    //    run from its last two pauses into the next line (without that line's last two pauses) adds up to the
    //    next line's length too; only the right run has every bookmark on a phone boundary.
    WsHookFlush(&A);
    Push(B1, Cat(STOPPED, Y));
    Line swapped(STOPPED.end() - 2, STOPPED.end());
    swapped.insert(swapped.end(), Y.begin(), Y.end() - 2);
    Check(Sum(swapped) == Sum(Y), "(the trap: a run across the two lines adds up to the next line)", std::to_string(Sum(swapped)));
    Check(Take(&A, Sum(Y), Marks(Y)) == Names(Y), "after a stop the next line is the next line");
    Check(WsHookTestQueued(B1) == 0, "the stopped line's end is dropped");

    // 3. the engine has started the line after it already (it runs ahead of the audio)
    Push(B1, Cat(X, Z));
    Check(Take(&A, Sum(X), Marks(X)) == Names(X), "a line followed by the next one's phones");
    Check(WsHookTestQueued(B1) == (long)Z.size(), "the next one's phones stay");
    Check(Take(&A, Sum(Z), Marks(Z)) == Names(Z), "and are the next line");

    // 4. a proxy finds its engine among others: another program's engine (B2) made a line of the same length,
    //    its own (B3) the line it heard
    Line W = { { "SIL", 330 }, { "K", 2000 }, { "AA1", 3000 }, { "T", 1000 }, { "SIL", 7110 } };
    Line X2 = { { "SIL", 330 }, { "S", 2330 }, { "IY1", 3500 }, { "SIL", 330 }, { "SIL", 6950 } };
    Check(Sum(W) == Sum(X2), "(two engines made lines of the same length)");
    Push(B2, W);
    Sleep(30);
    Push(B3, X2);
    Sleep(30);
    Push(B2, W);                                   // B2 is the engine heard from last
    Check(Take(&C, Sum(X2), Marks(X2)) == Names(X2), "a proxy finds its engine's queue by the bookmarks");
    Check(WsHookTestQueued(B2) == 2 * (long)W.size(), "the other engine's phones are left alone");
    Push(B3, X);
    Check(Take(&C, Sum(X), Marks(X)) == Names(X), "and keeps it");

    // 5. the same line in two queues (two characters said the same): the engine heard from last
    Push(B4, X);
    Sleep(30);
    Push(B5, X);
    Check(Take(&D, Sum(X), Marks(X)) == Names(X) && WsHookTestQueued(B5) == 0 && WsHookTestQueued(B4) == (long)X.size(),
          "the same line in two queues: the queue heard from last");

    // 6. phones of no length: in a line, and at its end (the shortest run: those stay for the next line)
    Line Q = { { "SIL", 330 }, { "AX0", 0 }, { "B", 1200 }, { "IY1", 2400 } };
    Push(B1, Q);
    Push(B1, Line{ { "DX", 0 } });
    Check(Take(&A, Sum(Q), Marks(Q)) == Names(Q), "a phone of no length in the line");
    Check(WsHookTestQueued(B1) == 1, "one of no length after the line waits for the next");
    Line Q2 = { { "DX", 0 }, { "SIL", 330 }, { "OW1", 900 } };
    Push(B1, Line(Q2.begin() + 1, Q2.end()));
    Check(Take(&A, Sum(Q2), Marks(Q2)) == Names(Q2), "and starts it");

    // 7. no bookmarks (a client without notification sinks): the first run that adds up
    Push(B1, X);
    Check(Take(&A, Sum(X), std::vector<long long>()) == Names(X), "no bookmarks: the first run that adds up");

    // 8. phones that do not fit: the line is the reader's own audio; its records go; the next line is found again
    std::string why;
    Push(B1, X);
    Check(Take(&A, Sum(X) + 5, Marks(X), &why).empty() && !why.empty(), "no run adds up: not found", why);
    Check(WsHookTestQueued(B1) == 0, "the records that could have been that line are dropped");
    Push(B1, Y);
    std::vector<long long> off = Marks(Y);
    off.push_back(17);
    Check(Take(&A, Sum(Y), off, &why).empty() && why.find("bookmark") != std::string::npos, "a bookmark off every phone boundary: not found", why);
    Push(B1, Z);
    Check(Take(&A, Sum(Z), Marks(Z)) == Names(Z), "the next line is found again");
    Check(Take(&A, 0, std::vector<long long>()).empty() && WsHookTestQueued(B1) == 0, "a line of no samples has no phones");

    // 9. a Flush forgets what was queued
    Push(B1, X);
    WsHookFlush(&A);
    Check(WsHookTestQueued(B1) == 0, "Flush forgets the queued phones");

    // 10. the last proxy gone: nothing is kept
    WsHookClose(&A);
    WsHookClose(&C);
    Check(WsHookTestQueued(B2) == 2 * (long)W.size(), "queues stay while a Wave Synth proxy is alive");
    WsHookClose(&D);
    Check(WsHookTestQueued(B1) == -1 && WsHookTestQueued(B2) == -1 && WsHookTestQueued(B4) == -1, "the last proxy gone: every queue is freed");

    printf("%s\n", g_fail ? "FAILED" : "all passed");
    return g_fail ? 1 : 0;
}
