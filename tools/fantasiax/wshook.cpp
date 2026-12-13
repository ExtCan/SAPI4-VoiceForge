// wshook.cpp - the Microsoft engine's synthesis segments, live, for the Wave Synth modes (see wshook.h).
#define NOMINMAX
#include "wshook.h"
#include <tlhelp32.h>
#include <string.h>
#include <stdarg.h>
#include <stdio.h>
#include <algorithm>
#include <deque>
#include <new>

namespace {

// msttssyn.dll "Microsoft Speech Build 4.0.4.2512" (the Sam, Mary and Mike installers carry the same file)
const DWORD MS_IMAGE_BASE = 0x63670000;
const DWORD MS_TIMESTAMP = 0x369bd86f;
const DWORD MS_SIZE_OF_IMAGE = 0xd2000;
// BackEnd::Segment(S *s, {float *p; DWORD bytes} *buf, int *nout), thiscall, ret 0Ch: one S record ->
// nout samples (at the stream's rate), which its caller (0x63681b7e) converts and queues as PCM after it
// returns. Its first instructions: push ebp / mov ebp,esp / sub esp,2Ch / and [ebp-8],0 / push ebx /
// mov ebx,ecx / push esi / push edi / push ecx (no relocated address among them).
const DWORD MS_SEGMENT_VA = 0x63681cb2;
const BYTE MS_SEGMENT_CODE[16] = { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x2C, 0x83, 0x65, 0xF8, 0x00, 0x53, 0x8B, 0xD9, 0x56, 0x57, 0x51 };
const int PATCH = 6;                   // whole instructions the jump replaces (push, mov, sub)

const size_t CAP_UNCLAIMED = 16384;    // records of an engine no Wave Synth mode reads (about 25 minutes of speech)
const size_t CAP_CLAIMED = 65536;
const size_t MAX_QUEUES = 64;

struct Rec {
    unsigned char s[WSHOOK_RECORD_BYTES];
    int nout;
};

struct Queue {
    void *backend = nullptr;           // the engine object (BackEnd *) whose records these are
    const void *owner = nullptr;       // the Wave Synth audio proxy that reads them, once known
    std::deque<Rec> q;
    ULONGLONG tick = 0;                // when the last record came
};

typedef int(__fastcall *PFN_SEGMENT)(void *self, void *edx, unsigned char *s, void *buf, int *nout);

INIT_ONCE g_once = INIT_ONCE_STATIC_INIT;
CRITICAL_SECTION g_cs;                 // everything below
PFN_SEGMENT g_orig = nullptr;          // the trampoline: the engine's own BackEnd::Segment
HMODULE g_mod = nullptr;               // the module patched
std::string g_failed;                  // why the patch was refused (not tried again)
volatile LONG g_owners = 0;            // Wave Synth proxies alive: records are kept only while there are some
std::vector<Queue *> g_queues;

BOOL CALLBACK InitCs(PINIT_ONCE, PVOID, PVOID *) {
    InitializeCriticalSection(&g_cs);
    return TRUE;
}
void Init() { InitOnceExecuteOnce(&g_once, InitCs, NULL, NULL); }

std::string Fmt(const char *fmt, ...) {
    char b[512];
    va_list ap; va_start(ap, fmt);
    _vsnprintf_s(b, sizeof b, _TRUNCATE, fmt, ap);
    va_end(ap);
    return b;
}

// caller holds g_cs
Queue *QueueOf(void *backend) {
    for (Queue *x : g_queues) if (x->backend == backend) return x;
    if (g_queues.size() >= MAX_QUEUES) {
        // forget the queue of the engine heard from least recently that no Wave Synth mode reads
        size_t old = g_queues.size();
        for (size_t i = 0; i < g_queues.size(); i++)
            if (!g_queues[i]->owner && (old == g_queues.size() || g_queues[i]->tick < g_queues[old]->tick)) old = i;
        if (old == g_queues.size()) return nullptr;
        delete g_queues[old];
        g_queues.erase(g_queues.begin() + (ptrdiff_t)old);
    }
    Queue *n = new Queue();
    n->backend = backend;
    g_queues.push_back(n);
    return n;
}

void Push(void *backend, const Rec &r) {
    EnterCriticalSection(&g_cs);
    try {
        Queue *f = QueueOf(backend);
        if (f) {
            f->q.push_back(r);
            f->tick = GetTickCount64();
            size_t cap = f->owner ? CAP_CLAIMED : CAP_UNCLAIMED;
            while (f->q.size() > cap) f->q.pop_front();
        }
    } catch (...) {
        // out of memory: this record is lost; the line it belongs to is spoken with the reader's voice
    }
    LeaveCriticalSection(&g_cs);
}

// The engine's BackEnd::Segment with a copy of what it did. Runs on the engine's synthesis thread.
int __fastcall Detour(void *self, void *edx, unsigned char *s, void *buf, int *nout) {
    if (!g_owners || !s) return g_orig(self, edx, s, buf, nout);
    Rec r;
    memcpy(r.s, s, WSHOOK_RECORD_BYTES);          // before the call, as sapi4render reads it
    int ret = g_orig(self, edx, s, buf, nout);
    r.nout = nout && *nout > 0 ? *nout : 0;
    Push(self, r);                                 // before the caller turns the samples into PCM
    return ret;
}

// A run q[i..j) of records whose sample counts add up to the utterance's length, and how many of the
// utterance's bookmark positions are phone boundaries in it.
struct Cand {
    Queue *f = nullptr;
    size_t i = 0, j = 0;
    size_t score = 0;
};

// How many of the (sorted, distinct) mark positions are boundaries of the run q[i..j): 0, then each
// record's end.
size_t Score(const std::deque<Rec> &q, size_t i, size_t j, const std::vector<long long> &marks) {
    size_t k = 0, hit = 0;
    long long b = 0;
    for (size_t r = i; ; r++) {
        while (k < marks.size() && marks[k] < b) k++;
        if (k < marks.size() && marks[k] == b) { hit++; k++; }
        if (r >= j || k >= marks.size()) break;
        b += q[r].nout;
    }
    return hit;
}

// The best run of queue f adding up to n (n > 0) into best: more marks on its boundaries wins; between
// runs that carry as many, the earlier one in a queue, the queue heard from last between queues.
void BestRun(Queue *f, long long n, const std::vector<long long> &marks, Cand &best) {
    const std::deque<Rec> &q = f->q;
    size_t i = 0, j = 0;
    long long s = 0;
    while (i < q.size()) {
        while (j < q.size() && s < n) s += q[j++].nout;
        if (s < n) return;                         // the queue ends before n
        if (s == n) {
            size_t sc = Score(q, i, j, marks);
            if (!best.f || sc > best.score || (sc == best.score && best.f != f && f->tick > best.f->tick)) {
                best.f = f; best.i = i; best.j = j; best.score = sc;
            }
        }
        s -= q[i++].nout;
    }
}

// Suspends every other thread of the process; a thread standing inside the bytes about to be replaced
// is moved to the same instruction in the trampoline. No heap use while they are suspended.
void Freeze(std::vector<HANDLE> &frozen, BYTE *target, BYTE *tramp) {
    std::vector<DWORD> ids;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    if (snap != INVALID_HANDLE_VALUE) {
        THREADENTRY32 te; te.dwSize = sizeof te;
        DWORD pid = GetCurrentProcessId(), me = GetCurrentThreadId();
        for (BOOL ok = Thread32First(snap, &te); ok; ok = Thread32Next(snap, &te))
            if (te.th32OwnerProcessID == pid && te.th32ThreadID != me) ids.push_back(te.th32ThreadID);
        CloseHandle(snap);
    }
    frozen.reserve(ids.size());
    for (DWORD id : ids) {
        HANDLE h = OpenThread(THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_SET_CONTEXT, FALSE, id);
        if (!h) continue;
        if (SuspendThread(h) == (DWORD)-1) { CloseHandle(h); continue; }
        frozen.push_back(h);
        CONTEXT c;
        memset(&c, 0, sizeof c);
        c.ContextFlags = CONTEXT_CONTROL;          // also waits until the thread has really stopped
        if (GetThreadContext(h, &c)) {
            DWORD ip = c.Eip, t = (DWORD)(DWORD_PTR)target;
            if (ip > t && ip < t + PATCH) {
                c.Eip = (DWORD)(DWORD_PTR)tramp + (ip - t);
                SetThreadContext(h, &c);
            }
        }
    }
}

void Thaw(std::vector<HANDLE> &frozen) {
    for (HANDLE h : frozen) { ResumeThread(h); CloseHandle(h); }
    frozen.clear();
}

}  // namespace

bool WsHookInstall(HMODULE mod, std::string &why) {
    Init();
    EnterCriticalSection(&g_cs);
    bool ok = false;
    if (g_mod) {
        ok = g_mod == mod;
        if (!ok) why = "another copy of msttssyn.dll is patched already (one per program)";
    } else if (!g_failed.empty()) {
        why = g_failed;
    } else if (!mod) {
        why = "the engine is not loaded";
    } else {
        BYTE *base = (BYTE *)mod;
        const IMAGE_DOS_HEADER *dos = (const IMAGE_DOS_HEADER *)base;
        const IMAGE_NT_HEADERS32 *nt = dos->e_magic == IMAGE_DOS_SIGNATURE ? (const IMAGE_NT_HEADERS32 *)(base + dos->e_lfanew) : nullptr;
        BYTE *target = base + (MS_SEGMENT_VA - MS_IMAGE_BASE);
        if (!nt || nt->Signature != IMAGE_NT_SIGNATURE || nt->FileHeader.Machine != IMAGE_FILE_MACHINE_I386 ||
            nt->FileHeader.TimeDateStamp != MS_TIMESTAMP || nt->OptionalHeader.SizeOfImage != MS_SIZE_OF_IMAGE) {
            g_failed = Fmt("the reader's engine is not msttssyn.dll 4.0.4.2512 (time stamp 0x%08lx)",
                           nt ? (unsigned long)nt->FileHeader.TimeDateStamp : 0ul);
        } else if (memcmp(target, MS_SEGMENT_CODE, sizeof MS_SEGMENT_CODE) != 0) {
            g_failed = target[0] == 0xE9 ? "another program has patched msttssyn.dll's synthesis already"
                                         : "msttssyn.dll's synthesis code is not the expected code";
        } else {
            BYTE *t = (BYTE *)VirtualAlloc(NULL, 32, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
            DWORD old = 0;
            if (!t) g_failed = "no memory for the trampoline";
            else {
                // the trampoline: the replaced instructions, then a jump back behind them
                memcpy(t, target, PATCH);
                t[PATCH] = 0xE9;
                INT32 back = (INT32)((DWORD_PTR)(target + PATCH) - (DWORD_PTR)(t + PATCH + 5));
                memcpy(t + PATCH + 1, &back, 4);
                if (!VirtualProtect(t, 32, PAGE_EXECUTE_READ, &old)) {
                    g_failed = Fmt("VirtualProtect failed (%lu)", GetLastError());
                    VirtualFree(t, 0, MEM_RELEASE);
                } else {
                    FlushInstructionCache(GetCurrentProcess(), t, 32);
                    g_orig = (PFN_SEGMENT)t;
                    // the jump: 8 bytes written at once (jmp rel32, nop, and the two bytes after) while
                    // every other thread is stopped
                    BYTE nb[8];
                    memcpy(nb, target, 8);
                    nb[0] = 0xE9;
                    INT32 rel = (INT32)((DWORD_PTR)&Detour - (DWORD_PTR)(target + 5));
                    memcpy(nb + 1, &rel, 4);
                    nb[5] = 0x90;
                    LONGLONG cur, nv;
                    memcpy(&cur, target, 8);
                    memcpy(&nv, nb, 8);
                    std::vector<HANDLE> frozen;
                    Freeze(frozen, target, t);
                    if (VirtualProtect(target, 8, PAGE_EXECUTE_READWRITE, &old)) {
                        ok = InterlockedCompareExchange64((volatile LONGLONG *)target, nv, cur) == cur;
                        VirtualProtect(target, 8, old, &old);
                        FlushInstructionCache(GetCurrentProcess(), target, 8);
                    }
                    Thaw(frozen);
                    if (ok) g_mod = mod;
                    else {
                        g_failed = Fmt("msttssyn.dll's code could not be patched in memory (%lu)", GetLastError());
                        g_orig = nullptr;                  // the trampoline stays: harmless, never run
                    }
                }
            }
        }
        if (!ok) why = g_failed;
    }
    LeaveCriticalSection(&g_cs);
    return ok;
}

void WsHookOpen(const void *) {
    Init();
    InterlockedIncrement(&g_owners);
}

void WsHookClose(const void *owner) {
    Init();
    EnterCriticalSection(&g_cs);
    for (Queue *x : g_queues)
        if (x->owner == owner) { x->owner = nullptr; x->q.clear(); }
    if (InterlockedDecrement(&g_owners) <= 0) {
        for (Queue *x : g_queues) delete x;
        g_queues.clear();
    }
    LeaveCriticalSection(&g_cs);
}

void WsHookFlush(const void *owner) {
    Init();
    EnterCriticalSection(&g_cs);
    for (Queue *x : g_queues)
        if (x->owner == owner) x->q.clear();
    LeaveCriticalSection(&g_cs);
}

bool WsHookTake(const void *owner, long long n, const std::vector<long long> &marks, std::vector<unsigned char> &recs,
                std::vector<int> &nout, std::string &why) {
    recs.clear();
    nout.clear();
    if (n <= 0) return true;                       // nothing was spoken: no phones
    Init();
    EnterCriticalSection(&g_cs);
    bool ok = false;
    try {
        std::vector<long long> mk(marks);
        std::sort(mk.begin(), mk.end());
        mk.erase(std::unique(mk.begin(), mk.end()), mk.end());
        Queue *mine = nullptr;
        for (Queue *x : g_queues) if (x->owner == owner) mine = x;
        Cand best;
        if (mine) BestRun(mine, n, mk, best);
        if (!best.f || best.score < mk.size()) {
            // not in its engine's queue (records lost, or the queue was not its engine's): every queue no
            // other Wave Synth mode reads
            if (mine) mine->owner = nullptr;
            for (Queue *x : g_queues)
                if (!x->owner) BestRun(x, n, mk, best);
        }
        if (best.f && best.score == mk.size()) {
            Queue *f = best.f;
            if (mine) mine->owner = nullptr;                 // its queue was another engine's: no longer read
            f->owner = owner;
            recs.resize((best.j - best.i) * WSHOOK_RECORD_BYTES);
            nout.resize(best.j - best.i);
            for (size_t k = best.i; k < best.j; k++) {
                memcpy(&recs[(k - best.i) * WSHOOK_RECORD_BYTES], f->q[k].s, WSHOOK_RECORD_BYTES);
                nout[k - best.i] = f->q[k].nout;
            }
            f->q.erase(f->q.begin(), f->q.begin() + (ptrdiff_t)best.j);
            ok = true;
        } else {
            if (best.f) why = Fmt("the reader's phones that add up to this line's %lld samples do not fit its %u bookmark(s)",
                                  n, (unsigned)mk.size());
            else if (!g_mod) why = "the reader's engine is not patched";
            else why = Fmt("no phones of the reader add up to this line's %lld samples", n);
            if (mine) {
                // forget the records that could have been this line's; look at every queue next time
                long long s = 0;
                while (!mine->q.empty() && s + mine->q.front().nout <= n) { s += mine->q.front().nout; mine->q.pop_front(); }
                mine->owner = nullptr;
            }
        }
    } catch (...) {
        why = "out of memory";
        recs.clear();
        nout.clear();
    }
    LeaveCriticalSection(&g_cs);
    return ok;
}

#ifdef WSHOOK_TEST
// tools/fantasiax/test/wshook_test.cpp: records as if the engine object `backend` had made them, and the
// size of a queue, so that the choice of runs can be tested without the engine
void WsHookTestPush(void *backend, const unsigned char *rec, int nout) {
    Init();
    Rec r;
    memcpy(r.s, rec, WSHOOK_RECORD_BYTES);
    r.nout = nout > 0 ? nout : 0;
    Push(backend, r);
}

long WsHookTestQueued(void *backend) {
    Init();
    EnterCriticalSection(&g_cs);
    long n = -1;
    for (Queue *x : g_queues) if (x->backend == backend) n = (long)x->q.size();
    LeaveCriticalSection(&g_cs);
    return n;
}
#endif
