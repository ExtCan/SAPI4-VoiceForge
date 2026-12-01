/* cart_oracle.c - drive the REAL Microsoft TTS engine (msttssyn.dll 4.0.4.2512, x86) as an oracle
 * for the PhoneFile / TreeImage loaders and the CART lookup.
 *
 * It LoadLibrary()s msttssyn.dll and calls three internal (non-exported) stdcall functions by
 * RVA (image base 0x63670000):
 *   0x6367f73d  HRESULT PhoneTable_Load(IStorage*, const char* streamName, PhoneTable** out)
 *   0x636732fa  HRESULT TreeImage_Load(IStorage*, const char* streamName, PhoneTable*, Tree** out)
 *   0x63674184  int     Tree_Lookup(Tree*, int phone, int left, int right, int wordPos, int state)
 * and writes the engine's answers so the Python prototype (cart.py) can be compared bit-exactly.
 *
 * usage: cart_oracle <msttssyn.dll> <voice.vce> info
 *        cart_oracle <msttssyn.dll> <voice.vce> exhaustive <out.bin>
 *           out.bin = int32 nPhones, then int16 result[phone][left][right][wp] (wp order: 0,'b','e','s')
 *        cart_oracle <msttssyn.dll> <voice.vce|stream-dir> pipeline <phrases.txt> <out.txt>
 *           runs the engine's own 0x636876b2 / 0x63687751 / 0x63686614 on each phrase line
 * <stream-dir>: a folder holding PhoneFile.bin, TreeImage.bin [, AltUnits.bin] -> an in-memory
 * docfile is built, so synthetic (tool-generated) streams can be tested against the real loader.
 * Read-only: opens the compound file with STGM_READ|STGM_SHARE_DENY_WRITE. No registry access.
 */
#define COBJMACROS
#include <windows.h>
#include <objbase.h>
#include <stdio.h>
#include <stdlib.h>

typedef HRESULT (__stdcall *PF_LOAD)(IStorage*, const char*, void**);
typedef HRESULT (__stdcall *TI_LOAD)(IStorage*, const char*, void*, void**);
typedef int     (__stdcall *TI_LOOKUP)(void*, int, int, int, int, int);
typedef HRESULT (__stdcall *AU_LOAD)(IStorage*, const WCHAR*, int, void**);        /* 0x63685b25 */
/* __thiscall members called through __fastcall (ecx=this, edx=dummy, rest on stack, callee pops) */
typedef int (__fastcall *V_NAMEMAP)(void* self, void* edx, void* recs, int n);      /* 0x636876b2 */
typedef int (__fastcall *V_SEGMENT)(void* self, void* edx, void* recs, int n);      /* 0x63687751 */
typedef int (__fastcall *V_ALTUNITS)(void* self, void* edx, void** precs, int* pn);  /* 0x63686614 */
typedef void* (__cdecl *CRT_MALLOC)(size_t);

#define BASE 0x63670000u

/* Build an in-memory compound file from <dir>/PhoneFile.bin, TreeImage.bin, AltUnits.bin, Senone.bin */
static IStorage* storage_from_dir(const char* dir)
{
    static const char* names[] = { "PhoneFile", "TreeImage", "AltUnits", "Senone", "VcHeader" };
    ILockBytes* lb = NULL; IStorage* stg = NULL; int i;
    if (FAILED(CreateILockBytesOnHGlobal(NULL, TRUE, &lb))) return NULL;
    if (FAILED(StgCreateDocfileOnILockBytes(lb, STGM_CREATE | STGM_READWRITE | STGM_SHARE_EXCLUSIVE, 0, &stg))) return NULL;
    for (i = 0; i < 5; i++) {
        char path[MAX_PATH]; WCHAR wn[64]; FILE* f; long sz; char* buf; IStream* st = NULL; ULONG wr;
        sprintf(path, "%s\\%s.bin", dir, names[i]);
        f = fopen(path, "rb");
        if (!f) continue;
        fseek(f, 0, SEEK_END); sz = ftell(f); fseek(f, 0, SEEK_SET);
        buf = (char*)malloc(sz ? sz : 1); fread(buf, 1, sz, f); fclose(f);
        MultiByteToWideChar(CP_ACP, 0, names[i], -1, wn, 64);
        if (SUCCEEDED(IStorage_CreateStream(stg, wn, STGM_CREATE | STGM_READWRITE | STGM_SHARE_EXCLUSIVE, 0, 0, &st))) {
            IStream_Write(st, buf, (ULONG)sz, &wr); IStream_Release(st);
        }
        free(buf);
    }
    return stg;
}

int main(int argc, char** argv)
{
    HMODULE h; char* base; IStorage* stg = NULL; HRESULT hr; void* pt = NULL; void* tree = NULL;
    WCHAR wpath[MAX_PATH];
    PF_LOAD pfLoad; TI_LOAD tiLoad; TI_LOOKUP lookup;
    int n, i;
    if (argc < 4) { fprintf(stderr, "usage: %s dll vce info|exhaustive [out]\n", argv[0]); return 2; }
    h = LoadLibraryA(argv[1]);
    if (!h) { fprintf(stderr, "LoadLibrary failed %lu\n", GetLastError()); return 1; }
    base = (char*)h;
    pfLoad = (PF_LOAD)(base + (0x6367f73d - BASE));
    tiLoad = (TI_LOAD)(base + (0x636732fa - BASE));
    lookup = (TI_LOOKUP)(base + (0x63674184 - BASE));
    CoInitialize(NULL);
    MultiByteToWideChar(CP_ACP, 0, argv[2], -1, wpath, MAX_PATH);
    if (GetFileAttributesA(argv[2]) != INVALID_FILE_ATTRIBUTES && (GetFileAttributesA(argv[2]) & FILE_ATTRIBUTE_DIRECTORY)) {
        stg = storage_from_dir(argv[2]);         /* synthetic voice: <dir>/<Stream>.bin -> in-memory docfile */
        if (!stg) { fprintf(stderr, "could not build in-memory storage\n"); return 1; }
    } else {
        hr = StgOpenStorage(wpath, NULL, STGM_READ | STGM_SHARE_DENY_WRITE, NULL, 0, &stg);
        if (FAILED(hr)) hr = StgOpenStorage(wpath, NULL, STGM_READ | STGM_SHARE_EXCLUSIVE, NULL, 0, &stg);
        if (FAILED(hr)) { fprintf(stderr, "StgOpenStorage %08lx\n", hr); return 1; }
    }
    hr = pfLoad(stg, "PhoneFile", &pt);
    if (FAILED(hr) || !pt) { fprintf(stderr, "PhoneFile load %08lx\n", hr); return 1; }
    hr = tiLoad(stg, "TreeImage", pt, &tree);
    if (FAILED(hr) || !tree) { fprintf(stderr, "TreeImage load %08lx\n", hr); return 1; }
    n = *(int*)((char*)pt + 0x28);           /* number of type-0 (base) phones */
    if (!strcmp(argv[3], "info")) {
        int* t = (int*)tree; unsigned char* ntrees = *(unsigned char**)((char*)tree + 0x38);
        int* offs = *(int**)((char*)tree + 0x30); int* fea = *(int**)tree;
        printf("module_base=%p\n", (void*)h);
        printf("phonetable total=%d base=%d multistate=%d\n", *(int*)((char*)pt + 0x24), n, *(int*)((char*)pt + 0x2c));
        for (i = 0; i < *(int*)((char*)pt + 0x24); i++) {
            char** names = *(char***)((char*)pt + 8);
            unsigned char* bse = *(unsigned char**)((char*)pt + 0xc);
            unsigned char* l = *(unsigned char**)((char*)pt + 0x10);
            unsigned char* r = *(unsigned char**)((char*)pt + 0x14);
            unsigned char* pos = *(unsigned char**)((char*)pt + 0x18);
            unsigned char* ns = *(unsigned char**)((char*)pt + 0x1c);
            int* typ = *(int**)((char*)pt + 0x20);
            printf("phone %d %s base=%d left=%d right=%d pos=%d nstates=%d type=%d\n", i, names[i], bse[i], l[i], r[i], pos[i], ns[i], typ[i]);
        }
        printf("tree +08=%d +0c=%d +10(ntrees)=%d +14=%d +18(SIL)=%d +1c(#)=%d +20(flags)=%d +2c(nph)=%d +50(nq)=%d +58(rowints)=%d\n",
               t[2], t[3], t[4], t[5], t[6], t[7], t[8], t[11], t[20], t[22]);
        printf("fea nfeat=%d nwords=%d wb=%d,%d,%d,%d,%d alloc=%d nstate=%d\n", fea[0], fea[1], fea[2], fea[3], fea[4], fea[5], fea[6], fea[7], fea[8]);
        for (i = 0; i <= t[11]; i++) printf("offs %d %d ntrees=%d\n", i, offs[i], i < t[11] ? ntrees[i] : -1);
        return 0;
    }
    if (!strcmp(argv[3], "exhaustive") && argc > 4) {
        static const int wps[4] = { 0, 'b', 'e', 's' };
        FILE* f = fopen(argv[4], "wb"); int p, l, r, w; short v;
        if (!f) return 1;
        fwrite(&n, 4, 1, f);
        for (p = 0; p < n; p++) for (l = 0; l < n; l++) for (r = 0; r < n; r++) for (w = 0; w < 4; w++) {
            v = (short)lookup(tree, p, l, r, wps[w], 0);
            fwrite(&v, 2, 1, f);
        }
        fclose(f);
        printf("wrote %d^3*4 lookups\n", n);
        return 0;
    }
    if (!strcmp(argv[3], "exhaustive2") && argc > 5) {
        /* int32 nPhones, int32 nStates, int16 result[state][phone][left][right][wp] */
        static const int wps[4] = { 0, 'b', 'e', 's' };
        FILE* f = fopen(argv[4], "wb"); int p, l, r, w, st, ns = atoi(argv[5]); short v;
        if (!f) return 1;
        fwrite(&n, 4, 1, f); fwrite(&ns, 4, 1, f);
        for (st = 0; st < ns; st++)
        for (p = 0; p < n; p++) for (l = 0; l < n; l++) for (r = 0; r < n; r++) for (w = 0; w < 4; w++) {
            v = (short)lookup(tree, p, l, r, wps[w], st);
            fwrite(&v, 2, 1, f);
        }
        fclose(f);
        printf("wrote %d states x %d^3*4 lookups\n", ns, n);
        return 0;
    }
    if (!strcmp(argv[3], "pipeline") && argc > 5) {
        /* fake voice object holding only the fields used by 0x63687751/0x63686614/0x63685d72 */
        AU_LOAD auLoad = (AU_LOAD)(base + (0x63685b25 - BASE));
        V_NAMEMAP nameMap = (V_NAMEMAP)(base + (0x636876b2 - BASE));
        V_SEGMENT segment = (V_SEGMENT)(base + (0x63687751 - BASE));
        V_ALTUNITS altunits = (V_ALTUNITS)(base + (0x63686614 - BASE));
        CRT_MALLOC crtMalloc = (CRT_MALLOC)GetProcAddress(LoadLibraryA("msvcrt.dll"), "malloc");
        char* voice = (char*)calloc(1, 0x1000); void* alt = NULL;
        FILE* in = fopen(argv[4], "r"); FILE* out = fopen(argv[5], "w"); char line[4096];
        int* offs = *(int**)((char*)tree + 0x30); int nunits = ((int*)tree)[2];
        char** names = *(char***)((char*)pt + 8);
        if (!in || !out) return 1;
        auLoad(stg, L"AltUnits", n, &alt);
        *(void**)(voice + 0x290) = pt; *(void**)(voice + 0x294) = tree;
        *(int*)(voice + 0x298) = 1; *(int*)(voice + 0x29c) = n;
        *(int*)(voice + 0x2a0) = ((int*)tree)[6];   /* SIL index (same value the loader stores) */
        *(void**)(voice + 0x2c8) = alt;
        fprintf(out, "altunits_loaded=%d\n", alt != NULL);
        while (fgets(line, sizeof line, in)) {
            char* tok; int nrec = 0, cap = 256, k, nseg; char* recs = (char*)crtMalloc(cap * 100);
            memset(recs, 0, cap * 100);
            for (tok = strtok(line, " \t\r\n"); tok && nrec < cap; tok = strtok(NULL, " \t\r\n")) {
                strncpy(recs + nrec * 100, tok, 15); *(float*)(recs + nrec * 100 + 0x10) = 1.0f; nrec++;
            }
            if (!nrec) continue;
            nameMap(voice, 0, recs, nrec);
            segment(voice, 0, recs, nrec);
            altunits(voice, 0, (void**)&recs, &nrec);
            nseg = 0;
            for (k = 0; k < nrec; k++) if (recs[k * 100] != '#' && recs[k * 100] != 0x5c) nseg++;
            fprintf(out, "PHRASE");
            for (k = 0; k < nrec; k++) fprintf(out, " %s", recs + k * 100);
            fprintf(out, "\n");
            for (k = 0; k < nseg; k++) {
                char* sg = *(char**)(voice + 0x25c) + k * 0x4c;
                int ph = *(int*)sg, sen = *(int*)(sg + 4);
                short forced = (*(short**)(voice + 0x264))[k];
                int unit;
                if (ph == ((int*)tree)[6]) unit = 0;
                else if (forced > nunits) unit = forced;
                else if (ph < 0 || ph >= n) unit = -9999;
                else unit = (unsigned short)(offs[ph] - n + sen + 1);   /* 0x636874d9 */
                fprintf(out, "SEG %d %s %d %d %d\n", k, (ph >= 0 && ph < n) ? names[ph] : "?", sen, forced, unit);
            }
        }
        fclose(out);
        return 0;
    }
    return 2;
}
