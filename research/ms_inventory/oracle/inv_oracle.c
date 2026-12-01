/*
 * inv_oracle.c - 32-bit test harness that runs the ORIGINAL msttssyn.dll
 * (Microsoft Speech Build 4.0.4.2512) Inventory loader and unit decoder
 * in-process, so the Python re-implementation can be compared bit-for-bit.
 *
 * Nothing is registered, no COM objects are created, nothing is written
 * except the output file named on the command line.
 *
 *   inv_oracle.exe <msttssyn.dll> <Inventory.bin> <out.bin> <first> <last> [whisper [u1,u2,...]]
 *   (with a comma list only the listed units inside first..last are decoded)
 *
 * Engine entry points used (RVA relative to image base 0x63670000):
 *   0x000020f4  Inventory *__stdcall LoadInventory(IStream *s)
 *   0x000019fa  DecUnit   *__stdcall DecodeUnit(int unit, Inventory *inv, Synth *syn)
 *
 * out.bin layout (all little endian):
 *   "INVO" u32 version=1
 *   i32 sampleRate, i32 order, i32 nUnits
 *   u8  noise[sampleRate]                 (Inventory+0x3c table)
 *   i32 count of unit records, then per record:
 *     i32 unit, i32 nFrames, i32 totalSamples, i32 order
 *     f32 period[nFrames]                  (DecUnit+0x0c)
 *     f32 coef[nFrames*(order+1)]          (DecUnit+0x10, coef[0] not set by decoder)
 *     f32 gain[nFrames]                    (DecUnit+0x18)
 *     f32 exc[totalSamples]                (DecUnit+0x14)
 */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct FakeStream {
    void **vtbl;
    unsigned char *data;
    unsigned long size, pos;
} FakeStream;

static HRESULT __stdcall FS_QI(FakeStream *s, void *riid, void **o) { (void)s; (void)riid; if (o) *o = 0; return E_NOINTERFACE; }
static ULONG __stdcall FS_AddRef(FakeStream *s) { (void)s; return 1; }
static ULONG __stdcall FS_Release(FakeStream *s) { (void)s; return 1; }
static HRESULT __stdcall FS_Read(FakeStream *s, void *pv, ULONG cb, ULONG *pcb)
{
    ULONG n = cb;
    if (s->pos + n > s->size) n = s->size - s->pos;
    memcpy(pv, s->data + s->pos, n);
    s->pos += n;
    if (pcb) *pcb = n;
    return n == cb ? S_OK : S_FALSE;
}
static HRESULT __stdcall FS_Other(void) { fprintf(stderr, "unexpected IStream method\n"); ExitProcess(3); return E_FAIL; }

static void *g_vtbl[14] = {
    (void *)FS_QI, (void *)FS_AddRef, (void *)FS_Release, (void *)FS_Read,
    (void *)FS_Other, (void *)FS_Other, (void *)FS_Other, (void *)FS_Other, (void *)FS_Other,
    (void *)FS_Other, (void *)FS_Other, (void *)FS_Other, (void *)FS_Other, (void *)FS_Other
};

typedef void *(__stdcall *LoadInv_t)(void *stream);
typedef void *(__stdcall *DecUnit_t)(int unit, void *inv, void *syn);

typedef struct DecUnit {
    int nFrames;      /* +00 */
    int total;        /* +04 sum of round(|period|) */
    int order;        /* +08 */
    float *period;    /* +0c */
    float *coef;      /* +10 */
    float *exc;       /* +14 */
    float *gain;      /* +18 */
    int zero;         /* +1c */
} DecUnit;

int main(int argc, char **argv)
{
    HMODULE h;
    FILE *f;
    FakeStream st;
    unsigned char *inv;
    unsigned char syn[0x100];
    int first, last, u, cnt = 0, whisper = 0;
    static char list[4096];
    LoadInv_t LoadInv;
    DecUnit_t Dec;
    long fsz;

    if (argc < 6) {
        fprintf(stderr, "usage: %s msttssyn.dll Inventory.bin out.bin first last [whisper]\n", argv[0]);
        return 1;
    }
    first = atoi(argv[4]);
    last = atoi(argv[5]);
    if (argc > 6) whisper = atoi(argv[6]);
    if (argc > 7) { strncpy(list, argv[7], sizeof list - 1); list[sizeof list - 1] = 0; }

    h = LoadLibraryA(argv[1]);
    if (!h) { fprintf(stderr, "LoadLibrary failed %lu\n", GetLastError()); return 2; }
    LoadInv = (LoadInv_t)((unsigned char *)h + 0x20f4);
    Dec = (DecUnit_t)((unsigned char *)h + 0x19fa);

    f = fopen(argv[2], "rb");
    if (!f) { fprintf(stderr, "cannot open %s\n", argv[2]); return 2; }
    fseek(f, 0, SEEK_END); fsz = ftell(f); fseek(f, 0, SEEK_SET);
    st.vtbl = g_vtbl;
    st.data = (unsigned char *)malloc(fsz);
    st.size = (unsigned long)fread(st.data, 1, fsz, f);
    st.pos = 0;
    fclose(f);

    inv = (unsigned char *)LoadInv(&st);
    if (!inv) { fprintf(stderr, "LoadInventory failed\n"); return 2; }
    {
        int rate = *(int *)(inv + 4), order = *(int *)(inv + 0x28), nunits = *(int *)(inv + 0x20);
        unsigned char *noise = *(unsigned char **)(inv + 0x3c);
        long cntpos;
        f = fopen(argv[3], "wb");
        fwrite("INVO", 1, 4, f);
        { int v = 1; fwrite(&v, 4, 1, f); }
        fwrite(&rate, 4, 1, f); fwrite(&order, 4, 1, f); fwrite(&nunits, 4, 1, f);
        fwrite(noise, 1, rate, f);
        cntpos = ftell(f);
        fwrite(&cnt, 4, 1, f);
        if (last > nunits) last = nunits;
        for (u = first; u <= last; u++) {
            DecUnit *d;
            if (list[0]) {               /* comma list given: only decode listed units */
                char buf[16], *p = list;
                int hit = 0;
                while (*p) {
                    int k = 0;
                    while (*p && *p != ',' && k < 15) buf[k++] = *p++;
                    buf[k] = 0;
                    if (*p == ',') p++;
                    if (atoi(buf) == u) { hit = 1; break; }
                }
                if (!hit) continue;
            }
            memset(syn, 0, sizeof syn);
            *(int *)(syn + 0x24) = whisper ? 1 : 0;
            d = (DecUnit *)Dec(u, inv, syn);
            if (!d) { fprintf(stderr, "decode %d failed\n", u); continue; }
            fwrite(&u, 4, 1, f);
            fwrite(&d->nFrames, 4, 1, f);
            fwrite(&d->total, 4, 1, f);
            fwrite(&d->order, 4, 1, f);
            fwrite(d->period, 4, d->nFrames, f);
            fwrite(d->coef, 4, d->nFrames * (d->order + 1), f);
            fwrite(d->gain, 4, d->nFrames, f);
            fwrite(d->exc, 4, d->total, f);
            cnt++;
        }
        fseek(f, cntpos, SEEK_SET);
        fwrite(&cnt, 4, 1, f);
        fclose(f);
        printf("rate=%d order=%d units=%d decoded=%d\n", rate, order, nunits, cnt);
    }
    return 0;
}
