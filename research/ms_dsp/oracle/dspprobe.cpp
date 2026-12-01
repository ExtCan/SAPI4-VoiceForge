// dspprobe.cpp - 32-bit oracle harness for msttssyn.dll (Microsoft Speech Build 4.0.4.2512)
// Loads a COPY of msttssyn.dll with LoadLibrary (no COM registration, no registry access)
// and calls internal synthesis back-end routines directly by RVA, so that the numpy
// re-implementation (synth.py) can be checked sample-by-sample against the original code.
//
// Build (x86):  cl /nologo /O2 /EHsc dspprobe.cpp   (inside vcvars32)
//
// Commands:
//   dspprobe <dll> ifft    <in.f32> <out.f32>                 512-pt halfcomplex inverse FFT (0x63684b60)
//   dspprobe <dll> lsf     <in.f32> <out.f32> <order>         LSF->LPC (0x63678470), in = k*order floats
//   dspprobe <dll> pmap    <in.f32> <Lt> <out.f32>            period length mapping (0x6367131b)
//   dspprobe <dll> noise   <Inventory.bin> <out.i8>           noise table built at inventory load (inv+0x3c)
//   dspprobe <dll> decode  <Inventory.bin> <unit> <out.bin> [flags]   unit decoder (0x636719fa)
//   dspprobe <dll> synth   <Inventory.bin> <segs.txt> <out.f32> [flags] full back-end (0x636715e2) per segment
//        segs.txt lines: unit dur_sec npts  t_0 f0_0 amp_0  t_1 f0_1 amp_1 ...   (t = fraction 0..1 of dur)
//   dspprobe <dll> fir     <in.f32> <coef.f32> <out.f32>      CFG FIR post filter (0x63671943)
//   dspprobe <dll> iir     <in.f32> <coef.f32> <out.f32>      CFG IIR post filter (0x636719a0)
//   dspprobe <dll> reverb  <in.f32> <preset> <out.f32>        CFG type-4 effect (ctor 0x6367fee8, init 0x6367fdf5, run 0x63680189)
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

static const DWORD IMAGEBASE = 0x63670000;
static BYTE* g_base = 0;
static void* fn(DWORD va) { return g_base + (va - IMAGEBASE); }

static std::vector<BYTE> readfile(const char* p) {
    std::vector<BYTE> v; FILE* f = fopen(p, "rb"); if (!f) { fprintf(stderr, "cannot open %s\n", p); exit(2); }
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET); v.resize(n); if (n) fread(&v[0], 1, n, f); fclose(f); return v;
}
static void writefile(const char* p, const void* d, size_t n) {
    FILE* f = fopen(p, "wb"); if (!f) { fprintf(stderr, "cannot write %s\n", p); exit(2); } fwrite(d, 1, n, f); fclose(f);
}

// ---- minimal fake IStream (the inventory parser only calls IStream::Read = vtable slot 3) ----
struct FakeStream;
typedef HRESULT (__stdcall *ReadFn)(FakeStream*, void*, ULONG, ULONG*);
struct FakeVtbl { void* qi; void* addref; void* release; ReadFn read; };
struct FakeStream { FakeVtbl* vt; const BYTE* data; size_t size; size_t pos; };
static HRESULT __stdcall FS_Read(FakeStream* s, void* pv, ULONG cb, ULONG* got) {
    size_t n = cb; if (s->pos + n > s->size) n = s->size - s->pos;
    memcpy(pv, s->data + s->pos, n); s->pos += n; if (got) *got = (ULONG)n; return n == cb ? S_OK : S_FALSE;
}
static ULONG __stdcall FS_AddRef(void*) { return 1; }
static FakeVtbl g_vt = { 0, (void*)FS_AddRef, (void*)FS_AddRef, FS_Read };

typedef void*  (__stdcall *InvParseFn)(void* stream);                         // 0x636720f4
typedef void*  (__stdcall *DecodeFn)(int unit, void* inv, void* synth);        // 0x636719fa
typedef int    (__thiscall *SynthInitFn)(void* self, void* inv, int flag);     // 0x63671063
typedef int    (__thiscall *SynthRunFn)(void* self, void* req);                // 0x636715e2
typedef void   (__stdcall *IfftFn)(float* x, int n, int log2n, float* sintab); // 0x63684b60
typedef void   (__stdcall *SinTabFn)(int n, float* buf);                       // 0x636850c0
typedef float* (__stdcall *FadeFn)(int n);                                     // 0x63685172
typedef void   (__stdcall *LsfFn)(float* lsf, float* lpc, int order, int idx); // 0x63678470
typedef void   (__stdcall *PmapFn)(float* src, int ls, float* dst, int lt, float* fade, int fadelen); // 0x6367131b
typedef void   (__stdcall *FirFn)(float* x, int n, float* coef, float* mem, int len);   // 0x63671943 / 0x636719a0
typedef void*  (__thiscall *RevCtorFn)(void* self);                                     // 0x6367fee8
typedef short  (__thiscall *RevInitFn)(void* self, int preset, int sr);                // 0x6367fdf5
typedef void   (__thiscall *RevRunFn)(void* self, float* buf, int n);                   // 0x63680189

static void* load_inventory(const char* path) {
    static std::vector<BYTE> data; data = readfile(path);
    static FakeStream s; s.vt = &g_vt; s.data = &data[0]; s.size = data.size(); s.pos = 0;
    void* inv = ((InvParseFn)fn(0x636720f4))(&s);
    if (!inv) { fprintf(stderr, "inventory parse failed\n"); exit(3); }
    return inv;
}

struct Req {            // request record built by 0x63681cb2 and consumed by 0x636715e2
    char* name;         // +0x00 phone name (unused by the DSP)
    int unit;           // +0x04 unit id (0 = silence)
    float dur;          // +0x08 duration in seconds
    int npts;           // +0x0c number of prosody points
    float* times;       // +0x10 point positions in OUTPUT samples
    float* f0;          // +0x14 F0 in Hz at each point
    float* amp;         // +0x18 amplitude multiplier at each point
    int nout;           // +0x1c out: number of samples produced
};

int main(int argc, char** argv) {
    if (argc < 3) { fprintf(stderr, "usage: dspprobe <msttssyn.dll> <cmd> ...\n"); return 1; }
    HMODULE h = LoadLibraryA(argv[1]);
    if (!h) { fprintf(stderr, "LoadLibrary failed %lu\n", GetLastError()); return 1; }
    g_base = (BYTE*)h;
    const char* cmd = argv[2];
    if (!strcmp(cmd, "ifft")) {
        std::vector<BYTE> in = readfile(argv[3]); int n = (int)(in.size() / 4);
        std::vector<float> tab(2 * 512); ((SinTabFn)fn(0x636850c0))(512, &tab[0]);
        for (int off = 0; off + 512 <= n; off += 512) ((IfftFn)fn(0x63684b60))((float*)&in[off * 4], 512, 9, &tab[0]);
        writefile(argv[4], &in[0], in.size());
    } else if (!strcmp(cmd, "lsf")) {
        std::vector<BYTE> in = readfile(argv[3]); int order = atoi(argv[5]); int k = (int)(in.size() / 4 / order);
        std::vector<float> out(k * (order + 1));
        for (int i = 0; i < k; i++) {
            std::vector<float> tmp((float*)&in[i * order * 4], (float*)&in[(i + 1) * order * 4]);
            ((LsfFn)fn(0x63678470))(&tmp[0], &out[i * (order + 1)], order, i);
        }
        writefile(argv[4], &out[0], out.size() * 4);
    } else if (!strcmp(cmd, "pmap")) {
        std::vector<BYTE> in = readfile(argv[3]); int ls = (int)(in.size() / 4); int lt = atoi(argv[4]);
        float* fade = ((FadeFn)fn(0x63685172))(512);
        std::vector<float> out(lt);
        ((PmapFn)fn(0x6367131b))((float*)&in[0], ls, &out[0], lt, fade, 512);
        writefile(argv[5], &out[0], out.size() * 4);
    } else if (!strcmp(cmd, "noise")) {
        BYTE* inv = (BYTE*)load_inventory(argv[3]);
        int sr = *(int*)(inv + 4);
        writefile(argv[4], *(void**)(inv + 0x3c), sr);
    } else if (!strcmp(cmd, "decode")) {
        BYTE* inv = (BYTE*)load_inventory(argv[3]);
        int unit = atoi(argv[4]);
        BYTE synth[0x40]; memset(synth, 0, sizeof synth);
        if (argc > 6) *(int*)(synth + 0x24) = atoi(argv[6]);
        BYTE* D = (BYTE*)((DecodeFn)fn(0x636719fa))(unit, inv, synth);
        if (!D) { fprintf(stderr, "decode failed\n"); return 4; }
        int n = *(int*)D, total = *(int*)(D + 4), order = *(int*)(D + 8);
        FILE* f = fopen(argv[5], "wb");
        fwrite(&n, 4, 1, f); fwrite(&total, 4, 1, f); fwrite(&order, 4, 1, f);
        fwrite(*(float**)(D + 0xc), 4, n, f);                  // signed period lengths
        fwrite(*(float**)(D + 0x10), 4, n * (order + 1), f);   // LPC per period
        fwrite(*(float**)(D + 0x18), 4, n, f);                 // gain per period
        fwrite(*(float**)(D + 0x14), 4, total, f);             // excitation
        fclose(f);
        printf("unit %d: n=%d total=%d order=%d noisepos=%d\n", unit, n, total, order, *(int*)(synth + 0x20));
    } else if (!strcmp(cmd, "synth")) {
        BYTE* inv = (BYTE*)load_inventory(argv[3]);
        BYTE* synth = (BYTE*)calloc(1, 0x40);
        ((SynthInitFn)fn(0x63671063))(synth, inv, 0);
        if (argc > 6) *(int*)(synth + 0x24) = atoi(argv[6]);
        int cap = 22050 * 30; float* buf = (float*)calloc(cap, 4);
        std::vector<float> all;
        FILE* f = fopen(argv[4], "r"); if (!f) { fprintf(stderr, "no segs\n"); return 2; }
        char line[4096]; int segi = 0;
        while (fgets(line, sizeof line, f)) {
            if (line[0] == '#' || strlen(line) < 3) continue;
            char* p = line; int unit = strtol(p, &p, 10); float dur = (float)strtod(p, &p); int np = strtol(p, &p, 10);
            std::vector<float> t(np + 1), f0(np + 1), a(np + 1);
            for (int i = 0; i < np; i++) { float tf = (float)strtod(p, &p); t[i] = (float)((double)tf * (double)dur * 22050.0);   /* x87 double like 0x63681d7c */ f0[i] = (float)(short)strtol(p, &p, 10); a[i] = (float)strtod(p, &p); }
            Req r; memset(&r, 0, sizeof r); char nm[16] = "X"; r.name = nm; r.unit = unit; r.dur = dur; r.npts = np;
            r.times = &t[0]; r.f0 = &f0[0]; r.amp = &a[0];
            *(int*)(synth + 0x0c) = 1; *(float**)(synth + 0x18) = buf; *(int*)(synth + 0x1c) = cap;
            int ok = ((SynthRunFn)fn(0x636715e2))(synth, &r);
            printf("seg %d unit %d ok=%d nout=%d noisepos=%d\n", segi++, unit, ok, r.nout, *(int*)(synth + 0x20));
            if (!ok) return 5;
            all.insert(all.end(), buf, buf + r.nout);
        }
        fclose(f);
        writefile(argv[5], all.empty() ? (void*)"" : &all[0], all.size() * 4);
    } else if (!strcmp(cmd, "fir") || !strcmp(cmd, "iir")) {
        std::vector<BYTE> in = readfile(argv[3]); std::vector<BYTE> c = readfile(argv[4]);
        int n = (int)(in.size() / 4), len = (int)(c.size() / 4);
        std::vector<float> mem(len + 1, 0.0f);
        ((FirFn)fn(!strcmp(cmd, "fir") ? 0x63671943 : 0x636719a0))((float*)&in[0], n, (float*)&c[0], &mem[0], len);
        writefile(argv[5], &in[0], in.size());
    } else if (!strcmp(cmd, "reverb")) {
        std::vector<BYTE> in = readfile(argv[3]); int preset = atoi(argv[4]); int n = (int)(in.size() / 4);
        BYTE* obj = (BYTE*)calloc(1, 0x40);
        ((RevCtorFn)fn(0x6367fee8))(obj);
        short r = ((RevInitFn)fn(0x6367fdf5))(obj, preset, 22050);
        if (r) { fprintf(stderr, "reverb init failed %d\n", r); return 6; }
        static std::vector<BYTE> taps;
        if (argc > 6) {   // optional CFG type-6 taps file (float32 coefficients) -> 0x6367fe99(count, coef)
            typedef void (__thiscall *TapsFn)(void*, int, float*);
            taps = readfile(argv[6]);
            ((TapsFn)fn(0x6367fe99))(obj, (int)(taps.size() / 4), (float*)&taps[0]);
        }
        ((RevRunFn)fn(0x63680189))(obj, (float*)&in[0], n);
        writefile(argv[5], &in[0], in.size());
    } else if (!strcmp(cmd, "resample")) {
        // dspprobe <dll> resample <kind 0..3> <in.f32> <out.f32> <chunk>
        // kind 0: 22050->8000 (ctor 0x63678180 reset 0x636781b6 run 0x636781cf)
        //      1: 11025->8000 (0x63677eb8 / 0x63677eee / 0x63677f07)
        //      2: 8000->11025 (0x636782e4 / 0x6367831a / 0x63678333)
        //      3: 22050->16000 (0x6367801c / 0x63678052 / 0x6367806b)
        static const DWORD tab[4][3] = { {0x63678180, 0x636781b6, 0x636781cf}, {0x63677eb8, 0x63677eee, 0x63677f07},
                                         {0x636782e4, 0x6367831a, 0x63678333}, {0x6367801c, 0x63678052, 0x6367806b} };
        int kind = atoi(argv[3]); std::vector<BYTE> in = readfile(argv[4]); int n = (int)(in.size() / 4); int chunk = atoi(argv[6]);
        typedef void (__thiscall *V0)(void*);
        typedef int (__thiscall *Run)(void*, float*, float**, int);
        BYTE* obj = (BYTE*)calloc(1, 0x400);
        ((V0)fn(tab[kind][0]))(obj); ((V0)fn(tab[kind][1]))(obj);
        std::vector<float> out;
        for (int o = 0; o < n; o += chunk) {
            int m = n - o < chunk ? n - o : chunk;
            float* res = 0;
            int k = ((Run)fn(tab[kind][2]))(obj, (float*)&in[o * 4], &res, m);
            out.insert(out.end(), res, res + k);
            // buffer belongs to msvcrt.dll heap: leaked on purpose
        }
        writefile(argv[5], out.empty() ? (void*)"" : &out[0], out.size() * 4);
    } else { fprintf(stderr, "unknown cmd\n"); return 1; }
    return 0;
}
